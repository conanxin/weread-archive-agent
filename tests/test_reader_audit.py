import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from tools.reader_audit import align, audit_reader, cached_images, compare, inspect_entry, ordered_missing


def inspect(text="甲乙", raw="甲乙", local="甲乙", anchors=(), assets=(), linked=()):
    def markup(s):
        refs = "".join(f'<img src="{key}.jpg"/>' for key in linked)
        return f"<html><body><h1>标题</h1><p>{s}</p>{refs}</body></html>"
    return inspect_entry(f"<html><body><p>{text}</p></body></html>",
                         markup(raw), markup(local), anchors, assets, linked)


class ReaderTests(unittest.TestCase):
    def test_nested(self):
        self.assertEqual(align(["封面", "甲", "一", "二", "乙"], [{"title": "甲"}, {"title": "乙"}]),
                         [["一", "二"], []])

    def test_bad_catalog(self):
        for labels in (["甲", "甲", "乙"], ["乙", "甲"], ["前", "甲", "乙"], ["甲"]):
            with self.assertRaises(ValueError):
                align(labels, [{"title": "甲"}, {"title": "乙"}])

    def test_both_missing(self):
        r = inspect("甲插入乙")
        self.assertFalse(r["match"])
        self.assertEqual(r["raw"]["first_difference"], 2)
        self.assertEqual(r["chapter"]["online_span"], 2)
        self.assertNotIn("插入", str(r))

    def test_one_bad(self):
        self.assertFalse(inspect(raw="甲丙")["match"])
        self.assertFalse(inspect(local="甲丙")["match"])

    def test_anchor_order(self):
        self.assertEqual(ordered_missing("甲乙", ["乙", "甲"]), [2])
        self.assertFalse(inspect(anchors=["丙"])["match"])

    def test_whitespace(self):
        self.assertTrue(inspect(text="甲 乙")["match"])
        self.assertFalse(compare("甲，乙", "甲乙")["text_equal"])

    def test_empty(self):
        self.assertFalse(inspect("", "", "")["match"])

    def test_assets(self):
        self.assertFalse(inspect(assets=[1, 2], linked=[1])["match"])
        self.assertFalse(inspect(assets=[1], linked=[2])["match"])
        self.assertTrue(inspect(assets=[1], linked=[1])["match"])

    def test_linked_only(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "file.epub"
            content = '<body><img src="../images/a" /></body>'
            with ZipFile(path, "w") as z:
                z.writestr("x/a.xhtml", content)
                z.writestr("images/a", b"a")
                z.writestr("images/b", b"b")
            self.assertEqual(len(cached_images(path, content)), 1)

    def test_missing_book(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(audit_reader(root, None, [1], None, None)["status"],
                             "READER_INCONCLUSIVE")
            self.assertFalse(list(root.iterdir()))

    def test_title_and_two_parts(self):
        from unittest.mock import patch
        from tools.reader_audit import rich_check
        rich = "<body>章名</body><body>正文</body>"
        with patch("tools.chapter_bodies.verify_written", side_effect=[None, ValueError()]):
            r = rich_check(rich, None, None, "<html><body>正文</body></html>")
        self.assertTrue(r["txt_omits_first"])
        self.assertTrue(r["raw"])
        self.assertFalse(r["chapter"])

    def test_note_absent_from_plain_text(self):
        from unittest.mock import patch
        from tools.reader_audit import rich_check
        with patch("tools.chapter_bodies.verify_written"):
            check = rich_check('<body>甲<img src="note.png" alt="注释"/>乙</body>',
                               None, None, "<html><body>甲乙</body></html>")
        self.assertEqual(check["txt_omits_note_chars"], 2)

    def test_selection_and_local_hash(self):
        import sqlite3
        from hashlib import sha256
        from unittest.mock import patch
        from tools.reader_audit import checked_book
        with TemporaryDirectory() as tmp, patch("tools.reader_audit._validate_local_identity",
                                              return_value=({}, [{}])):
            root = Path(tmp)
            db = sqlite3.connect(root / "chapters.sqlite")
            db.execute("CREATE TABLE chapters(ordinal,state,artifact_path,artifact_sha256)")
            db.execute("INSERT INTO chapters VALUES(1,'COMPLETE','one',?)",
                       (sha256(b"x").hexdigest(),))
            db.commit()
            db.close()
            (root / "one").write_bytes(b"x")
            checked_book(root, [1])
            for request in ([], [0], [2], [1, 1], list(range(1, 8))):
                with self.assertRaises(ValueError):
                    checked_book(root, request)
            (root / "one").write_bytes(b"y")
            with self.assertRaises(ValueError):
                checked_book(root, [1])
