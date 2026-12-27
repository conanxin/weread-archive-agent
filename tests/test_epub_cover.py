"""Local synthetic covers only. Check actual OPF order independently of the reader."""
import hashlib
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from test_make_book import Base
from tools.make_book import make_book
from tools.cached_source_parity import verify_cached_source
from tools.note_fidelity import check_notes
import wereadlab

try:
    from PIL import Image
except ImportError:
    Image = None


@skipUnless(Image, "Pillow needed for synthetic covers")
class FrontMatter(Base):
    def render(self, **kw):
        return make_book(str(self.book), library=self.root, build=wereadlab.build_book, **kw)

    def test_single_pass_and_separate_output(self):
        cover = self.book / "cover.jpg"
        Image.new("RGB", (25, 36), "blue").save(cover)
        target = self.root / "outside folder"
        calls = []
        original = ZipFile.__init__

        def record(archive, file, *args, **kwargs):
            if str(file).endswith(("book.epub", "book.epub.partial")):
                mode = args[0] if args else kwargs.get("mode", "r")
                if mode != "r":
                    calls.append(mode)
            return original(archive, file, *args, **kwargs)

        with patch.object(ZipFile, "__init__", record):
            report = self.render(destination=target)
        self.assertEqual(calls, ["w"])
        self.assertEqual(report["format_audit"], "FORMAT_AUDIT_PASS")
        self.assertEqual(report["cover_sha256"], hashlib.sha256(cover.read_bytes()).hexdigest())
        self.assertFalse((self.book / "final").exists())
        path = target / "book.epub"
        with ZipFile(path) as z:
            package = ET.fromstring(z.read("OEBPS/content.opf"))
            self.assertEqual([x.get("idref") for x in package.find("{*}spine")],
                             ["wr-front-page", "ch1", "ch2"])
            self.assertEqual(z.read("OEBPS/wr-front.jpg"), cover.read_bytes())
        self.assertEqual(verify_cached_source(self.book, path, heading_policy="reading")["issue_count"], 0)
        self.assertEqual(check_notes(self.book, path, heading_policy="reading")["issue_count"], 0)
        self.assertTrue(Path(report["report"]).exists())

    def test_explicit_png_and_corrupt_rebuild(self):
        cover = self.root / "custom.png"
        Image.new("RGB", (22, 34), "green").save(cover)
        path = Path(self.render(cover=cover)["files"]["epub"]["path"])
        before = path.read_bytes()
        with ZipFile(path) as z:
            self.assertEqual(z.read("OEBPS/wr-front.png"), cover.read_bytes())
        cover.write_bytes(b"bad")
        self.assertEqual(self.render(cover=cover)["error_code"], "COVER_INVALID")
        self.assertEqual(before, path.read_bytes())

    def test_disabled(self):
        (self.book / "cover.jpg").write_bytes(b"bad")
        self.assertIsNone(self.render(no_cover=True)["cover_sha256"])

    def test_changed_image_page_or_order_rejected(self):
        Image.new("RGB", (20, 30)).save(self.book / "cover.jpg")
        path = Path(self.render()["files"]["epub"]["path"])
        for name in ("wr-front.jpg", "wr-front.xhtml", "content.opf"):
            bad = self.root / "bad.epub"
            with ZipFile(path) as src, ZipFile(bad, "w") as dst:
                for key in src.namelist():
                    data = src.read(key)
                    if key == "OEBPS/" + name:
                        data = data.replace(b'<itemref idref="wr-front-page"/>', b'') if name.endswith("opf") else b'x'
                    dst.writestr(key, data)
            self.assertEqual(wereadlab.inspect_epub(bad)["status"], "INVALID_EPUB")

    def test_existing_crlf_is_not_expanded_in_markdown_or_text(self):
        from test_chapter_worker import make_one_chapter
        source = self.root / "lines.epub"
        make_one_chapter(source, "one\r\ntwo", with_remote_image=False)
        result = wereadlab.markdown_from_epub(source, self.root / "lines", include_text=True)
        for kind in ("md", "txt"):
            raw = Path(result[kind]).read_bytes()
            self.assertIn(b"one\r\ntwo", raw)
            self.assertNotIn(b"\r\r\n", raw)
