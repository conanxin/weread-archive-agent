from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

import wereadlab as app
from test_chapter_worker import FixtureProvider, fixture_workspace, run
from test_reading_fidelity import MultiProvider
from tools.cached_source_parity import verify_cached_source
from tools.repair_epub_images import repair_epub_images

USED, LOST, STYLE = (b"\x89PNG\r\n\x1a\n" + bytes([n]) * 5000 for n in (1, 2, 3))


class Base(unittest.TestCase):
    provider = MultiProvider

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.book, self.catalog, self.db, cookie = fixture_workspace(self.root)
        done = run(self.provider(), self.catalog, self.db, cookie, limit=2, repairer=lambda src, dest, **_:
                   repair_epub_images(src, dest, downloader=lambda url: self.fail("network")))
        self.assertEqual(done["complete"], 2)
        self.title = json.loads(self.catalog.read_text(encoding="utf-8"))["book"]["title"]

    def build(self):
        db = self.book / "chapters.sqlite"
        return app.build_book(db, formats={"epub"}, reading_edition=True)


class SparePictureTests(Base):
    provider = FixtureProvider

    def add_pictures(self):
        for ordinal in (1, 2):
            self.add_to(ordinal)

    def add_to(self, ordinal):
        """used.png is shown, spare.png repeats it, style.png is for CSS, lost.png is unique."""
        path = self.book / "chapters" / f"{ordinal:04d}.epub"
        with zipfile.ZipFile(path) as z:
            files = {name: z.read(name) for name in z.namelist()}
        names = {"used": USED, "spare": USED, "style": STYLE, "stylecopy": STYLE, "lost": LOST}
        items = "".join(f'<item id="{n}" href="images/{n}.png" media-type="image/png"/>' for n in names)
        for name in files:
            if name.endswith(".opf"):
                folder = name.rpartition("/")[0]
                files[name] = files[name].replace(b"</manifest>", (
                    items + '<item id="s" href="s.css" media-type="text/css"/></manifest>').encode())
        page = next(n for n in files if n.endswith("c1.xhtml"))
        files[page] = files[page].replace(b"</body>", b'<p><img src="images/used.png"/></p></body>')
        files.update({f"{folder}/images/{n}.png": data for n, data in names.items()})
        files[f"{folder}/s.css"] = b"p { background: url(images/style.png) }"
        with zipfile.ZipFile(path, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE chapters SET artifact_sha256=? WHERE ordinal=?",
                       (hashlib.sha256(path.read_bytes()).hexdigest(), ordinal))
            db.commit()

    def test_only_identical_spare_pictures_are_left_out(self):
        self.add_pictures()
        report = self.build()
        # Each chapter: one copy of the shown picture and one of the CSS picture.
        self.assertEqual(report["duplicate_images_omitted"], {"count": 4, "bytes": 4 * len(USED)})
        with zipfile.ZipFile(report["artifacts"]["epub"]) as z:
            packed = [z.read(n) for n in z.namelist() if n.startswith("OEBPS/assets/")]
            self.assertEqual(z.read("OEBPS/content.opf").count(b"image/png"), 6)
        self.assertEqual([packed.count(data) for data in (USED, STYLE, LOST)], [2, 2, 2])

    def test_parity_accepts_spares_but_not_a_vanished_picture(self):
        self.add_pictures()
        epub = Path(self.build()["artifacts"]["epub"])
        self.assertEqual(verify_cached_source(self.book, epub, heading_policy="reading")["issue_codes"], {})
        with zipfile.ZipFile(epub) as z:
            files = {n: z.read(n) for n in z.namelist()}
        files = {n: STYLE if data == LOST else data for n, data in files.items()}
        with zipfile.ZipFile(epub, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        self.assertIn("IMAGE_MANIFEST_HASH_MULTISET_MISMATCH",
                      verify_cached_source(self.book, epub, heading_policy="reading")["issue_codes"])


class MakeBookTests(Base):
    def make(self, *args, **patches):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.multiple(app, LIBRARY=self.book.parent, **patches), \
             redirect_stdout(out), redirect_stderr(err):
            code = app.main(["make-book", *args])
        return code, out.getvalue(), err.getvalue()

    def test_title_builds_everything_and_answers_briefly(self):
        code, out, err = self.make(self.title[:3], "--json")
        data = json.loads(out)
        self.assertEqual((code, data["status"]), (0, "BOOK_FILES_READY_COMPLETENESS_UNVERIFIED"))
        self.assertEqual(set(data["files"]), {"epub", "md", "txt"})
        self.assertEqual(data["segments"]["compared"], 4)
        self.assertEqual(data["segments"]["differences"], [])
        self.assertEqual((data["format_audit"], data["problems"]), ("FORMAT_AUDIT_PASS", []))
        self.assertLess(len(out), 3000)
        self.assertIn("正在", err)
        (self.book / "final/reading/book.pdf").write_bytes(b"%PDF-old")
        code, out, _ = self.make(str(self.book))
        self.assertEqual(code, 0)
        self.assertIn("已生成：", out)
        self.assertIn("PDF 是以前生成的", out)

    def test_missing_pdf_parts_stop_before_any_work(self):
        code, out, _ = self.make(str(self.book), "--pdf", calibre=lambda: None)
        self.assertEqual(code, 2)
        self.assertIn("Calibre", out)
        self.assertFalse((self.book / "final").exists())
        with mock.patch.object(app.importlib.util, "find_spec", return_value=None):
            code, out, _ = self.make(str(self.book), "--pdf", "--json", calibre=lambda: "x")
        data = json.loads(out)
        self.assertEqual((data["status"], data["missing"]), ("PDF_COMPONENTS_MISSING", ["PyMuPDF", "Pillow"]))
        self.assertIn("-m pip install", data["install"][0])

    def test_failed_conversion_is_reported_and_the_other_files_stay(self):
        failed = subprocess.CompletedProcess([], 1, "", "")
        with mock.patch.object(app, "missing_pdf_parts", return_value=[]):
            code, out, _ = self.make(str(self.book), "--pdf", calibre=lambda: "x", run=lambda *a, **k: failed)
        self.assertEqual(code, 2)
        self.assertIn("转换 PDF 失败", out)
        self.assertTrue((self.book / "final/reading/book.epub").is_file())

    def test_failed_rebuild_names_the_chapter_and_keeps_the_good_report(self):
        self.make(str(self.book))
        report = self.book / "final/reading/book.report.json"
        good = report.read_bytes()
        with mock.patch("tools.chapter_bodies.verify_checkpoint", side_effect=ET.ParseError("duplicate attribute")):
            code, out, _ = self.make(str(self.book), "--json")
        data = json.loads(out)
        self.assertEqual((code, data["error_code"], data["ordinal"]), (2, "CHAPTER_MARKUP_INVALID", 1))
        self.assertEqual(report.read_bytes(), good)
        self.assertTrue(report.with_name("book.error.json").is_file())
        self.make(str(self.book))
        self.assertFalse(report.with_name("book.error.json").exists())

    def test_open_output_is_noticed_first(self):
        self.build()
        with mock.patch.object(Path, "open", side_effect=PermissionError):
            self.assertEqual(self.build()["status"], "OUTPUT_IN_USE")

    def test_unknown_ambiguous_and_unfinished_books(self):
        self.assertIn("BOOK_NOT_FOUND", self.make("没有这本书")[1])
        other = self.book.parent / "second"
        other.mkdir()
        (other / "catalog.json").write_bytes(self.catalog.read_bytes())
        (other / "chapters.sqlite").write_bytes(self.db.read_bytes())
        code, out, _ = self.make(self.title)
        self.assertEqual(code, 2)
        self.assertIn(str(other), out)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE chapters SET state='PENDING' WHERE ordinal=2")
            db.commit()
        code, out, _ = self.make(str(self.book))
        self.assertEqual(code, 2)
        self.assertIn("待采 1", out)


if __name__ == "__main__":
    unittest.main()
