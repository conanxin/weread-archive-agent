"""Synthetic reading editions. No external requests or real book data."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from zipfile import ZipFile

import fitz

from tools.repair_text import Source, correct, repair, repair_live, _pdf_text
import wereadlab


PIC = '<img src="a.jpg"/>'
NOTE = '<img src="Images/note.png?x" alt="a &amp; b"/>'
DOC = "OEBPS/text/chapter_0001.xhtml"


def wrap(body):
    return f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head><body>{body}</body></html>'


def fix(before, raw, title="T"):
    src = Source(raw)
    return correct(wrap(before), title, src, src.project())


class Chapters(unittest.TestCase):
    def test_join_and_caption_then_no_change(self):
        h = '<h1 class="firstTitle" id="anchor">T</h1>'
        pair = '<p class="imgtitle">A &amp; B</p><p class="imgdescript">x &lt; y</p>'
        raw = wrap(h) + wrap('<div>' + PIC + pair + '</div>')
        out, stats = fix('<h1>T</h1>' + h + '<div>' + PIC + '</div>', raw)
        self.assertEqual((stats["duplicate_titles"], stats["caption_blocks"]), (1, 2))
        self.assertEqual(out, wrap(h + '<div>' + PIC + pair + '</div>'))
        self.assertEqual(correct(out, "T", Source(raw), "TA&Bx<y")[0], out)

    def test_real_repetition_survives(self):
        h = "<h1>T</h1><h1>T</h1><p>Echo</p><p>Echo</p>"
        self.assertFalse(fix(h, wrap(h))[1]["changed"])

    def test_heading_anchor_cannot_be_dropped(self):
        with self.assertRaises(ValueError):
            fix('<h1 id="keep">T</h1><h1>T</h1>', wrap('<h1>T</h1>'))

    def test_chapter_drift_or_caption_without_image(self):
        for old, new in [("<p>aa</p>", "<p>a</p>"),
                         ("<p>a</p>", '<p>a</p><p class="imgtitle">b</p>'),
                         ("<p>a</p>"+PIC, PIC+"<p>a</p>")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                fix(old, wrap(new))

    def test_residual_only_at_exact_seam(self):
        a, b = "<p>x</p>", "<p>y</p>"
        junk = '<p>on="1.0" encoding="utf-8" standalone="no"?&amp;gt;</p>'
        result, count = fix(a+junk+b, wrap(a)+wrap(b))
        self.assertEqual(result, wrap(a+b))
        self.assertEqual(count["xml_fragments"], 1)
        with self.assertRaises(ValueError):
            fix(a+junk+b, wrap(a+b))
        self.assertFalse(fix(a+junk+b, wrap(a)+wrap(junk+b))[1]["changed"])

    def test_duplicate_labels_unicode_and_inline_image(self):
        before = '<p>A 乙'+PIC+'B</p><p>C</p>'
        src = wrap('<p>A '+NOTE+'乙'+PIC+'B'+NOTE+'</p><p>C</p>')
        marker = '<span class="weread-note-marker">〔注：a &amp; b〕</span>'
        result, count = fix(before, src)
        self.assertEqual(count["notes_added"], 2)
        self.assertEqual(result, wrap('<p>A'+marker+' 乙'+PIC+'B'+marker+'</p><p>C</p>'))
        self.assertFalse(correct(result, "T", Source(src), Source(src).project())[1]["changed"])

    def test_wrong_paragraph_or_at_start(self):
        with self.assertRaisesRegex(ValueError, "NOTE_POSITION"):
            fix('<p>AB</p>', wrap('<p>A</p><p>B'+NOTE+'</p>'))
        with self.assertRaisesRegex(ValueError, "NOTE_POSITION"):
            fix('<p>A</p><p>B</p>', wrap('<p>A</p><p>'+NOTE+'B</p>'))

    def test_partial_and_moved_notes_rejected(self):
        old = '<p>A<span class="weread-note-marker">〔注：a &amp; b〕</span>B</p>'
        for raw in ['<p>AB'+NOTE+'</p>', '<p>A'+NOTE+'B'+NOTE+'</p>']:
            with self.assertRaisesRegex(ValueError, "NOTE_POSITION"):
                fix(old, wrap(raw))

    def test_empty_label(self):
        with self.assertRaisesRegex(ValueError, "MISSING_NOTE_LABEL"):
            Source(wrap('<p>abc<img src="note.png"/></p>'))

    def test_nonmatching_pdf(self):
        with self.assertRaisesRegex(ValueError, "PDF_SOURCE_DISAGREE"):
            correct(wrap("<p>ABC</p>"), "T", Source(wrap("<p>ABC</p>")), "ABD")

    def test_live_opt_in_and_invalid_list(self):
        capture = io.StringIO()
        with redirect_stdout(capture):
            rc = wereadlab.main(["repair-text", "a.epub", "--book-dir", ".", "--pdf", "a.pdf",
                                 "--chapters", "1", "--json"])
        self.assertNotEqual(rc, 0)
        self.assertEqual(json.loads(capture.getvalue())["status"], "LIVE_OPT_IN_REQUIRED")
        for selection in ["1,1", "0", "1,2,3,4,5,6,7"]:
            with self.assertRaises(ValueError):
                repair_live(None, None, None, selection, None)


class Editions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.a, self.b, self.pdf = root/"in.epub", root/"out.epub", root/"ref.pdf"
        self.refs = {1: ("T", Source(wrap('<h1>T</h1><p>hi</p>')))}
        ident = uuid.uuid5(uuid.NAMESPACE_URL, "weread-personal:123")
        target = DOC[6:]
        with ZipFile(self.a, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
            z.writestr("META-INF/container.xml",
                       '<container><rootfile full-path="OEBPS/content.opf"/></container>')
            z.writestr("OEBPS/content.opf", '<package xmlns="http://www.idpf.org/2007/opf">'
                       f'<metadata><identifier id="bookid">urn:uuid:{ident}</identifier></metadata>'
                       f'<manifest><item id="c" href="{target}" media-type="application/xhtml+xml"/>'
                       '</manifest><spine><itemref idref="c"/></spine></package>')
            z.writestr("OEBPS/nav.xhtml", '<html xmlns:e="http://www.idpf.org/2007/ops">'
                       f'<nav e:type="toc"><ol><li><a href="{target}">T</a></li></ol></nav></html>')
            z.writestr("OEBPS/toc.ncx", '<ncx><navMap><navPoint><navLabel><text>T</text></navLabel>'
                       f'<content src="{target}"/></navPoint></navMap></ncx>')
            z.writestr(DOC, wrap('<h1>T</h1><h1 class="firstTitle">T</h1><p>hi</p>'))
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72, 100), "T hi")
            pdf.set_toc([[1, "T", 1]])
            pdf.save(self.pdf)

    def test_copy_dry_run_and_replay(self):
        original = self.a.read_bytes()
        self.assertFalse(repair(self.a, self.pdf, self.refs, "123")["written"])
        self.assertFalse(self.b.exists())
        self.assertTrue(repair(self.a, self.pdf, self.refs, "123", self.b)["written"])
        self.assertEqual(self.a.read_bytes(), original)
        self.assertEqual(repair(self.b, self.pdf, self.refs, "123")["changed"], 0)
        with self.assertRaises(FileExistsError):
            repair(self.a, self.pdf, self.refs, "123", self.b)

    def test_wrong_book_or_bookmark(self):
        with self.assertRaisesRegex(ValueError, "BOOK_ID_MISMATCH"):
            repair(self.a, self.pdf, self.refs, "456", self.b)
        with fitz.open(self.pdf) as pdf:
            pdf.set_toc([[1, "Other", 1]])
            pdf.saveIncr()
        with self.assertRaisesRegex(ValueError, "PDF_TOC_MISMATCH"):
            repair(self.a, self.pdf, self.refs, "123", self.b)
        self.assertFalse(self.b.exists())

    def test_labelled_footer_join_keeps_body_number(self):
        from tools.pdf_layout import body_pages
        with fitz.open() as pdf:
            pdf.new_page()
            for number in range(1, 4):
                page = pdf.new_page(width=400, height=500)
                page.insert_text((197, 65), str(number))
                page.insert_text((197, 490), str(number))
            pdf.set_page_labels([{"startpage": 0, "style": "i", "firstpagenum": 1},
                                 {"startpage": 1, "style": "D", "firstpagenum": 1}])
            pages, removed = body_pages(pdf)
            self.assertEqual(removed, [2, 3, 4])
            self.assertEqual("".join(_pdf_text(pages, 1, 4).split()), "123")
            with self.assertRaisesRegex(ValueError, "INVALID_PAGE_RANGE"):
                _pdf_text(pages, 0, 5)

    def test_isolated_nonrecurring_label_survives(self):
        from tools.pdf_layout import body_pages
        with fitz.open() as pdf:
            pdf.new_page(width=400, height=500).insert_text((197, 490), "8")
            pdf.set_page_labels([{"startpage": 0, "style": "D", "firstpagenum": 8}])
            pages, removed = body_pages(pdf)
            self.assertEqual(removed, [])
            self.assertEqual(pages[0].strip(), "8")
