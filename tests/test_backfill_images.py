"""Offline synthetic fixtures for image-only corrections."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image

from tools.backfill_images import backfill_images
from tools.protected_toc import read_trees
import wereadlab


DOC = "OEBPS/text/chapter_0001.xhtml"
OPF = "OEBPS/content.opf"
BODY = ('<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
        '<head><title>题</title></head><body><h1 id="start">题</h1>'
        '<p>甲 &amp; 乙<b id="b">丙</b>丁</p><div><img src="../old.png"/></div></body></html>')


def bitmap(color):
    out = io.BytesIO()
    Image.new("RGBA", (8, 12), color).save(out, format="PNG")
    return out.getvalue()


class Backfill(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "book.epub"
        self.dest = self.root / "new.epub"
        self.plan = self.root / "plan.json"
        images = self.root / "images"
        images.mkdir()
        self.a, self.b, self.old = [sha256(bitmap(c)).hexdigest()
                                   for c in ("red", "#00000000", "blue")]
        for digest, color in [(self.a, "red"), (self.b, "#00000000")]:
            (images / digest).write_bytes(bitmap(color))
        self.fixture()

    def fixture(self, fragment="", body=BODY):
        target = DOC[6:] + fragment
        with ZipFile(self.source, "w") as book:
            book.writestr("mimetype", "application/epub+zip")
            book.writestr("META-INF/container.xml",
                          '<container><rootfile full-path="OEBPS/content.opf"/></container>')
            book.writestr(OPF, '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
                          '<item id="c" href="text/chapter_0001.xhtml" media-type="application/xhtml+xml"/>'
                          '<item id="p" href="old.png" media-type="image/png"/></manifest>'
                          '<spine><itemref idref="c"/></spine></package>')
            book.writestr("OEBPS/nav.xhtml",
                          '<html xmlns:e="http://www.idpf.org/2007/ops"><nav e:type="toc">'
                          f'<ol><li><a href="{target}">题</a></li></ol></nav></html>')
            book.writestr("OEBPS/toc.ncx", '<ncx><navMap><navPoint><navLabel><text>题</text>'
                          f'</navLabel><content src="{target}"/></navPoint></navMap></ncx>')
            book.writestr(DOC, body)
            book.writestr("OEBPS/old.png", bitmap("blue"))
        self.entries = [dict(after_blocks=0, sha256=self.b),
                        dict(text_offset=3, sha256=self.a, alt='"<&'),
                        dict(after_blocks=3, sha256=self.a),
                        dict(after_blocks=3, sha256=self.b)]
        self.row = dict(number=1, insert=self.entries,
                        expected_sha256=[self.b, self.a, self.old, self.a, self.b])
        self.spec = dict(version=1, source_sha256=sha256(self.source.read_bytes()).hexdigest(),
                         chapters=[self.row])

    def apply(self):
        self.plan.write_text(json.dumps(self.spec), encoding="utf-8")
        return backfill_images(self.source, self.plan, self.dest)

    def test_readback_inline_entity_repeated_images_and_continuations(self):
        summary = self.apply()
        self.assertEqual((summary["inserted"], summary["inline"], summary["assets"]), (4, 1, 2))
        with ZipFile(self.source) as before, ZipFile(self.dest) as after:
            self.assertEqual(read_trees(before)[0][-1], read_trees(after)[0][-1])
            for name in before.namelist():
                if name not in (DOC, OPF):
                    self.assertEqual(before.read(name), after.read(name))
            new = after.read(DOC).decode()
            self.assertIn("甲 &amp; ", new)
            self.assertIn('</div><h1 id="start">题</h1>', new)
            img = ET.fromstring(new).find(".//{*}p/{*}img")
            self.assertEqual(img.get("alt"), '"<&')
            self.assertEqual(img.tail, "乙")
            self.assertIn('<b id="b">丙</b>', new)
            self.assertEqual(len(ET.fromstring(new).findall(".//{*}img")), 5)
            self.assertEqual(len(ET.fromstring(after.read(OPF)).findall(".//{*}item")), 4)
        with self.assertRaisesRegex(ValueError, "SOURCE_DIGEST"):
            backfill_images(self.dest, self.plan)

    def test_reject_out_of_order_wrong_slot_and_duplicate_chapter(self):
        for field, value in [("text_offset", 99), ("text_offset", -1), ("text_offset", True),
                             ("after_blocks", 1)]:
            with self.subTest(value=value):
                self.entries[1] = {field: value, "sha256": self.a}
                if field == "after_blocks":
                    self.entries[1]["text_offset"] = 3
                with self.assertRaisesRegex(ValueError, "INSERT_POSITION"):
                    self.apply()
                self.assertFalse(self.dest.exists())
        self.entries[1] = dict(text_offset=3, sha256=self.a)
        self.entries.reverse()
        with self.assertRaisesRegex(ValueError, "UNORDERED_INSERTS"):
            self.apply()
        self.entries.reverse()
        self.spec["chapters"].append(self.row)
        with self.assertRaisesRegex(ValueError, "CHAPTER_NOT_UNIQUE"):
            self.apply()

    def test_guard_original_book_and_opening_link(self):
        self.spec["source_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SOURCE_DIGEST"):
            self.apply()
        self.fixture("#start")
        with self.assertRaisesRegex(ValueError, "OPENING_WOULD_BE_SKIPPED"):
            self.apply()
        self.assertFalse(self.dest.exists())

    def test_bad_order_or_bytes(self):
        self.row["expected_sha256"].pop()
        with self.assertRaisesRegex(ValueError, "IMAGE_SEQUENCE"):
            self.apply()
        (self.root / "images" / self.b).write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "IMAGE_DIGEST"):
            self.apply()
        self.assertFalse(self.dest.exists())

    def test_dry_run_cli_and_exclusive_output(self):
        self.plan.write_text(json.dumps(self.spec), encoding="utf-8")
        args = ["backfill-images", str(self.source), "--plan", str(self.plan), "--json"]
        with redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(wereadlab.main(args), 0)
        self.assertFalse(json.loads(stream.getvalue())["written"])
        self.dest.write_bytes(b"keep")
        with redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(wereadlab.main(args + ["--output", str(self.dest)]), 2)
        self.assertEqual(json.loads(stream.getvalue())["status"], "IMAGE_BACKFILL_REVIEW")
        self.assertEqual(self.dest.read_bytes(), b"keep")

    def test_duplicate_attributes_require_explicit_scope_and_equal_values(self):
        self.fixture(body=BODY.replace('src=', 'data-w="3" data-w="3" src='))
        with self.assertRaisesRegex(ValueError, "INVALID_SPINE_XML"):
            self.apply()
        self.spec["deduplicate_attributes"] = [1]
        self.assertEqual(self.apply()["removed_attributes"], 1)
        with ZipFile(self.dest) as book:
            self.assertEqual(book.read(DOC).count(b'data-w="3"'), 1)
        self.fixture(body=BODY.replace('src=', 'data-w="3" data-w="4" src='))
        self.spec["deduplicate_attributes"] = [1]
        with self.assertRaisesRegex(ValueError, "BODY_ATTRIBUTE_CONFLICT"):
            self.apply()

    def test_reject_unused_cleanup_target(self):
        self.spec["deduplicate_attributes"] = [2]
        with self.assertRaisesRegex(ValueError, "CLEANUP_LIST_MISMATCH"):
            self.apply()

    def test_failed_readback_removes_only_new_output(self):
        with patch("tools.protected_toc.read_trees", side_effect=ValueError("VERIFY")):
            with self.assertRaisesRegex(ValueError, "VERIFY"):
                self.apply()
        self.assertFalse(self.dest.exists())
        self.assertEqual(sha256(self.source.read_bytes()).hexdigest(), self.spec["source_sha256"])
