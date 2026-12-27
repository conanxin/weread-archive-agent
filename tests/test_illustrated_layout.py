"""Synthetic tests only. No book files or device paths required."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from zipfile import ZipFile

from tools.heading_rules import reading_heading, heading_glyphs
from tools.pdf_layout import body_pages, layout_report

try:
    import fitz
except ImportError:
    fitz = None


class HeadingGroup(unittest.TestCase):
    title = "三 青（缶霝）——器"
    source = ('<div class="border"><h2 class="fourthTitle title-l">三</h2>'
              '<h2 id="keep" class="secondTitle">青<img class="s-pic" alt="" src="g.png"/></h2>'
              '<h2 class="title">——器</h2></div>')

    def run_case(self, group, char="𦉢", title=None):
        title = title or self.title
        markup = f"<body><h1>{title}</h1>{group}</body>"
        result, why = reading_heading(markup, catalog_title=title, glyphs={"g.png": char})
        return result, markup

    def test_only_generated_removed(self):
        for title in (self.title, self.title.replace("（缶霝）", "𦉢")):
            self.assertEqual(self.run_case(self.source, title=title)[0], f"<body>{self.source}</body>")

    def test_unverified_conflict_and_interruption(self):
        for group, char in [(self.source, None), (self.source, "一"),
                            (self.source.replace('alt=""', 'alt="一"'), "𦉢"),
                            ('<p>keep</p>' + self.source, "𦉢"),
                            (self.source.replace("青", "古"), "𦉢"),
                            (self.source.replace("s-pic", "plate"), "𦉢")]:
            result, original = self.run_case(group, char)
            self.assertEqual(result, original)

    def test_verified_image_bytes(self):
        _, s = self.run_case(self.source)
        with ZipFile(io.BytesIO(), "w") as archive:
            archive.writestr("text/g.png", b"fixture")
            key = hashlib.sha256(b"fixture").hexdigest()
            self.assertEqual(heading_glyphs(s, archive, "text/c.xhtml", {key:"𦉢"}), {"g.png":"𦉢"})
            self.assertFalse(heading_glyphs(s, archive, "text/c.xhtml", {"a"*64:"𦉢"}))

    def test_wrapper_and_plate(self):
        for source in ('<div class="textborder"><h1 class="secondTitle">Intro</h1></div>',
                       '<p class="bleed-pic"><img src="a"/></p><h1 class="firstTitle">Intro</h1>'):
            self.assertEqual(self.run_case(source, title="Intro")[0], f"<body>{source}</body>")
            result, original = self.run_case(source, title="Different")
            self.assertEqual(result, original)


@unittest.skipIf(fitz is None, "PyMuPDF required")
class Layout(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.src = Path(folder.name) / "in.pdf"
        self.dst = self.src.with_name("out.pdf")

    def test_isolated_footer_and_body_numbers(self):
        with fitz.open() as doc:
            for n in range(1, 6):
                page = doc.new_page(width=300, height=400)
                page.insert_text((145, 140), str(n))
                page.insert_text((146, 390), str(n if n < 4 else 185))
            pages, removed = body_pages(doc)
            self.assertEqual(removed, [1, 2, 3])
            self.assertEqual(pages[1].strip(), "2")
            self.assertIn("185", pages[-1])

    def make(self, y=40, different=False):
        with fitz.open() as doc:
            for i in range(2):
                page = doc.new_page(width=300, height=400)
                pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
                pix.clear_with(70 if different and i else 120)
                page.insert_image(fitz.Rect(50, 40, 90, 80), pixmap=pix)
                name = page.get_images()[0][7]
                raw = (f"q\n30 40 240 320 re\nW n\n40 0 0 40 50 {320 if i else y-40} cm\n"
                       f"/{name} Do\nQ\n")
                doc.update_stream(page.get_contents()[0], raw.encode())
            doc.save(self.src)

    def test_clipped_copy_only(self):
        self.make()
        original = self.src.read_bytes()
        self.assertEqual(layout_report(self.src)["clipped_draws"], 1)
        self.assertTrue(layout_report(self.src, self.dst)["written"])
        self.assertEqual(self.src.read_bytes(), original)
        self.assertEqual(layout_report(self.dst)["clipped_draws"], 0)
        with self.assertRaises(FileExistsError):
            layout_report(self.src, self.dst)

    def test_visible_repetition(self):
        self.make(150)
        self.assertFalse(layout_report(self.src, self.dst)["written"])
        self.assertFalse(self.dst.exists())

    def test_same_dimensions_different_images(self):
        self.make(different=True)
        self.assertFalse(layout_report(self.src, self.dst)["written"])


    def make_epub(self, color):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), (color,) * 3).save(buf, format="PNG")
        path = self.src.with_suffix(".epub")
        with ZipFile(path, "w") as z:
            z.writestr("META-INF/container.xml", '<container><rootfile full-path="book.opf"/></container>')
            z.writestr("book.opf", '<package><manifest><item id="c" href="c.xhtml"/></manifest>'
                       '<spine><itemref idref="c"/></spine></package>')
            z.writestr("c.xhtml", '<html><body>123<img src="a.png"/></body></html>')
            z.writestr("a.png", buf.getvalue())
        return path

    def test_automatic_cleanup_requires_exact_image(self):
        from tools.pdf_images import check_conversion
        self.make()
        original = self.src.read_bytes()
        report = check_conversion(self.make_epub(19), self.src)
        self.assertEqual(report["status"], "PDF_IMAGES_REVIEW")
        self.assertEqual(original, self.src.read_bytes())
        report = check_conversion(self.make_epub(120), self.src)
        self.assertEqual(report["status"], "PDF_IMAGES_RESTORED")
        self.assertEqual(report["layout"]["clipped_draws"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows access lists")
    def test_restored_pdf_keeps_the_permissions_of_its_folder(self):
        from tools.pdf_images import check_conversion

        def access(path):
            text = subprocess.run(["icacls", str(path)], capture_output=True, encoding="oem", check=True).stdout
            return sorted(line.strip() for line in text.replace(str(path), "").splitlines()[:-1])
        # A normal folder lets the Users group read; a private temporary one does not.
        subprocess.run(["icacls", str(self.src.parent), "/grant", "*S-1-5-32-545:(OI)(CI)R"],
                       capture_output=True, check=True)
        self.make()
        epub = self.make_epub(120)
        self.assertEqual(check_conversion(epub, self.src)["status"], "PDF_IMAGES_RESTORED")
        self.assertEqual(access(self.src), access(epub))

    def test_body_mismatch_blocks_requested_output(self):
        self.make()
        r = layout_report(self.src, self.dst, self.make_epub(120))
        self.assertFalse(r["body"]["equal"])
        self.assertEqual(r["status"], "PDF_LAYOUT_REVIEW")
        self.assertFalse(self.dst.exists())
