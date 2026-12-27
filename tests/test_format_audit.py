"""All test chapters are original synthetic fixtures."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET
from contextlib import redirect_stdout
from zipfile import ZipFile

import wereadlab
from test_chapter_worker import fixture_workspace, run
from test_reading_fidelity import MultiProvider
from tools.chapter_bodies import evidence, verify_parts
from tools.format_audit import audit
from tools.heading_rules import container_role, reading_heading
from tools.repair_epub_images import repair_epub_images


class Structures(unittest.TestCase):
    group = ('<div class="textborder"><h2 class="fourthTitle title-l">甲</h2>'
             '<h2 class="secondTitle sigil_not_in_toc">乙</h2></div>')

    def test_equivalent_heading_shapes(self):
        for token in ("border", "textborder"):
            group = self.group.replace("textborder", token)
            self.assertEqual(container_role(ET.fromstring(group)), "heading")
            result, reason = reading_heading("<body><h1>甲 乙</h1>"+group+"</body>", catalog_title="甲乙")
            self.assertEqual(reason, "exact")
            self.assertEqual(result, "<body>"+group+"</body>")

    def test_same_style_column_not_title(self):
        for extra in ("<p>正文</p>", "<figure><img src='a'/></figure>", "尾文", "<p/>"):
            group = self.group.replace("</div>", extra+"</div>")
            markup = "<body><h1>甲乙</h1>"+group+"</body>"
            self.assertNotEqual(container_role(ET.fromstring(group)), "heading")
            self.assertEqual(reading_heading(markup, catalog_title="甲乙")[0], markup)

    def test_unproven_heading_stays(self):
        for group in (self.group.replace("乙", "丙"), self.group.replace("乙", "<img src='a'/>")):
            markup = "<body><h1>甲乙</h1>"+group+"</body>"
            self.assertEqual(reading_heading(markup, catalog_title="甲乙")[0], markup)


class Segments(unittest.TestCase):
    def check(self, first, second, markup):
        proof = evidence("<body>"+first+"</body><body>"+second+"</body>")
        self.assertNotIn("甲", json.dumps(proof, ensure_ascii=False))
        return verify_parts("<body><h1>T</h1>"+markup+"</body>", proof, raw=True)

    def test_moved_boundary_same_joined_text(self):
        with self.assertRaisesRegex(ValueError, "PART_MISMATCH"):
            self.check("甲乙", "丙", '甲<div data-wr-body="2">乙丙</div>')

    def test_equal_length_replacement(self):
        with self.assertRaisesRegex(ValueError, "PART_MISMATCH"):
            self.check("甲", "乙", '丙<div data-wr-body="2">乙</div>')

    def test_plate_only_part(self):
        image = '<img src="a.png"/>'
        result = self.check("甲", image, '甲<div data-wr-body="2">'+image+'</div>')
        self.assertEqual(result[1]["non_note_images"], 1)
        with self.assertRaisesRegex(ValueError, "PART_MISMATCH"):
            self.check("甲", image, '甲'+image+'<div data-wr-body="2"></div>')

    def test_duplicate_skipped_and_nested(self):
        for s in ('甲<div data-wr-body="3">乙</div>', '甲乙', '甲<p><div data-wr-body="2">乙</div></p>',
                  '甲<div data-wr-body="2">乙</div><div data-wr-body="2"/>'):
            with self.assertRaises(ValueError):
                self.check("甲", "乙", s)


class IndependentFormats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book, catalog, db, cookie = fixture_workspace(Path(self.tmp.name))

        def repair(src, dest, **kw):
            return repair_epub_images(src, dest, downloader=lambda _: self.fail("network"))

        r = run(MultiProvider(), catalog, db, cookie, limit=2, repairer=repair)
        self.assertEqual(r["complete"], 2)
        s = io.StringIO()
        with redirect_stdout(s):
            result = wereadlab.main(["book", "assemble", "--reading-edition", "--db", str(db),
                                    "--format", "md", "--format", "txt", "--json"])
        self.assertEqual(result, 0, s.getvalue())
        report = json.loads(s.getvalue())
        self.assertEqual(report["format_audit"]["status"], "FORMAT_AUDIT_PASS")
        self.files = {k: Path(v) for k,v in report["artifacts"].items()}

    def test_missing_same_paragraph_twice(self):
        for name in ("txt", "md"):
            path = self.files[name]
            path.write_text(path.read_text(encoding="utf-8").replace("抬头", ""), encoding="utf-8")
        report = audit(self.book, **self.files)
        self.assertEqual(report["status"], "FORMAT_AUDIT_REVIEW")
        self.assertTrue(report["formats"]["epub"]["ok"])
        for name in ("txt", "md"):
            self.assertEqual(report["formats"][name]["issues"]["first_mismatch"], 1)
        self.assertNotIn("抬头", repr(report))

    def test_epub_loses_marker_only(self):
        dest = self.book / "wrong.epub"
        with ZipFile(self.files["epub"]) as z, ZipFile(dest,"w") as w:
            for name in z.namelist():
                w.writestr(name, z.read(name).replace(b'data-wr-body="2"', b'data-wr-body="4"'))
        r = audit(self.book, epub=dest, txt=self.files["txt"])
        self.assertEqual(r["formats"]["epub"]["issues"]["boundaries"], [1, 2])
        differences = r["formats"]["epub"]["issues"]["segments"]
        self.assertEqual([(d["ordinal"], d["part"]) for d in differences], [(1, 2), (2, 2)])
        self.assertTrue(r["formats"]["txt"]["ok"])

    def test_unreadable_output_does_not_abort_siblings(self):
        r = audit(self.book, pdf=self.book/"missing.pdf", txt=self.files["txt"])
        self.assertFalse(r["formats"]["pdf"]["ok"])
        self.assertTrue(r["formats"]["txt"]["ok"])

    def test_swapped_markdown_image_bytes(self):
        from tools.format_audit import Chapter, check_markdown
        import hashlib
        expected = ["@" + hashlib.sha256(b).hexdigest() + "@" for b in (b"a", b"b")]
        chapter = Chapter(1, md="".join(expected), book_title="Title")
        path = self.book / "plates.zip"
        with ZipFile(path, "w") as z:
            z.writestr("book.md", "# Title\n![](one.png)![](two.png)")
            z.writestr("one.png", b"b")
            z.writestr("two.png", b"a")
        self.assertEqual(check_markdown(path, [chapter], False), {"first_mismatch": 1})

    def test_no_receipt_does_not_silently_pass(self):
        (self.book / "chapters/0001.bodies.json").unlink()
        with self.assertRaisesRegex(ValueError, "MISSING_MULTI_BODY_RECEIPT"):
            audit(self.book, txt=self.files["txt"])
