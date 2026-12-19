"""Only synthetic text, bitmaps and locally rendered pages are used here."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import fitz

from test_bordered_chapters_and_plates import png
from tools.chapter_bodies import check_bindings, column_digest, evidence, merge_bodies, verify_parts
from tools.format_audit import Chapter, check_markdown, check_pdf, observe, text_differences, xml_body
from tools.heading_rules import reading_heading
from tools.reading_toc import ReadingTOC


class InterleavedTitle(unittest.TestCase):
    parts = ('<p class="bleed-pic"><img src="a"/></p>'
             '<h1 class="firstTitle" id="top">远山</h1>'
             '<p class="bleed-pic1"><img src="a"/></p>'
             '<h1 class="title" id="sub">——近水</h1>')

    def test_optional_hint_and_both_source_anchors(self):
        for hint in ("", " sigil_not_in_toc"):
            content = self.parts.replace("firstTitle", "firstTitle"+hint)
            title = "远山 ——近水"
            src = '<body><h1>远山——近水</h1>'+content+'</body>'
            clean, reason = reading_heading(src, catalog_title=title)
            self.assertEqual(reason, "exact")
            self.assertEqual(clean, "<body>"+content+"</body>")
            toc = ReadingTOC()
            self.assertEqual(toc.add(1, clean, title), clean)
            self.assertEqual(toc.links, [(1, title, "text/chapter_0001.xhtml#top")])

    def test_no_fuzzy_or_cross_structure_match(self):
        for original, changed in (("近水", "近海"), ("近水", ""), ("——近水", ""),
                                  ("firstTitle", "firstTitle other"), ("远山", "<b>远山</b>"),
                                  ('src="a"', 'src=""'), ("</p>", "图注</p>"),
                                  ("</h1>", "</h1>夹文"), ("bleed-pic1", "plate")):
            with self.subTest(change=changed):
                raw = "<body><h1>远山——近水</h1>"+self.parts.replace(original, changed, 1)+"</body>"
                self.assertEqual(reading_heading(raw, catalog_title="远山——近水")[0], raw)


class Regions(unittest.TestCase):
    def test_column_shift_even_with_no_images_and_identical_text(self):
        opening = '<body>甲<div class="border">'
        proof = evidence(opening + '乙丙</div>丁</body>')
        for edited in ('乙</div>丙丁', '乙戊</div>丁', '乙丙丁</div>'):
            raw = opening + edited + '</body>'
            with self.assertRaisesRegex(ValueError, "BODY_COLUMN_BINDING_MISMATCH"):
                check_bindings(raw, proof)

    def test_column_hash_survives_note_expansion_and_rewritten_path(self):
        raw = ('<body><img src="Images/note.png" alt="甲"/><div class="layout border">'
               '<div class="textborder">乙<img src="a.png"/></div></div></body>')
        edited = raw.replace('<img src="Images/note.png" alt="甲"/>',
                             '<span class="weread-note-marker">〔注：甲〕</span>').replace('a.png', 'b.png')
        self.assertEqual(column_digest(raw), column_digest(edited))
        self.assertNotEqual(column_digest(raw), column_digest(raw.replace("textborder", "ordinary")))
        with self.assertRaisesRegex(ValueError, "BODY_UNCLOSED_COLUMN"):
            column_digest('<body><div class="border">甲</body>')

    def test_second_part_wrap_change_preserves_all_characters(self):
        raw = '<body>甲</body><body><div class="border">乙丙</div>丁</body>'
        merged = merge_bodies(raw)[0]
        proof = evidence(raw)
        verify_parts(merged, proof, raw=True)
        with self.assertRaisesRegex(ValueError, "BODY_PART_MISMATCH_2"):
            verify_parts(merged.replace("丙</div>", "</div>丙"), proof, raw=False)

    def test_closing_marker_and_nesting_count_even_at_same_start(self):
        def read(m):
            return observe(None, "c.xhtml", xml_body('<html><body>甲'+m+'</body></html>'), 1)
        good = read('<div data-wr-body="2">乙丙</div>')
        for variant in ('<div data-wr-body="2">乙</div>丙',
                        '<p data-wr-body="2">乙丙</p>',
                        '<section><div data-wr-body="2">乙丙</div></section>'):
            wrong = read(variant)
            self.assertEqual(good.text, wrong.text)
            self.assertNotEqual(good.boundaries, wrong.boundaries)

    def test_localize_nested_column_in_second_part_after_reused_asset(self):
        html = ('<html><body>甲<img src="a.png"/><div data-wr-body="2"><img src="a.png"/>'
                '<div class="border">乙丙</div>丁</div></body></html>')
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("a.png", png())
            c = observe(archive, "book.xhtml", xml_body(html), 3, assets={}, labels={}, indexed=True)
        for field in ("text", "md", "txt"):
            changed = getattr(c, field).replace("乙", "戊")
            self.assertEqual(text_differences([c], changed, field),
                             {"first_mismatch": 3, "body": 2, "column": 1})

    def test_indexed_markdown_cannot_move_a_repeat_across_anchor(self):
        pic = png()
        token = "@" + sha256(pic).hexdigest() + "@"
        chapters = [Chapter(0, md="甲"+token), Chapter(1, md=token+"乙")]
        with TemporaryDirectory() as td:
            path = Path(td)/"sample.zip"
            for moved in (False, True):
                image = "![](a.png)\n"
                data = ('<a id="p0"></a>\n甲\n'+image+image*int(moved)+
                        '<a id="p1"></a>\n'+image*int(not moved)+'乙')
                with ZipFile(path, "w") as z:
                    z.writestr("book.md", data)
                    z.writestr("a.png", pic)
                issue = check_markdown(path, chapters, True)
                self.assertEqual(bool(issue), moved)
                if moved:
                    self.assertEqual(issue["anchor"], 0)


class PhysicalPositions(unittest.TestCase):
    def test_inline_repeat_inside_one_text_line(self):
        pic = png(40, 40)
        with TemporaryDirectory() as td:
            pdf = Path(td)/"in-line.pdf"
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((30, 80), "AB  CD", fontname="cour", fontsize=10)
                page.insert_image((43, 72, 53, 82), stream=pic)
                doc.save(pdf)
            for pos in (2, 3):
                chapter = Chapter(1, text="ABCD", images=[("a", pos)])
                issues, stats = check_pdf(pdf, [chapter], {"a": (pic, "a.png")})
                self.assertEqual(stats["position_bounded"], 0)
                self.assertEqual(bool(issues), pos != 2)

    def test_same_pixels_same_order_same_count_but_wrong_side_of_text(self):
        pic = png(80, 40)
        chapter = Chapter(2, text="AB", images=[("a", 0), ("a", 1)])
        for page_break in (False, True):
            for moved in (False, True):
                with self.subTest(page_break=page_break, moved=moved), TemporaryDirectory() as td:
                    pdf = Path(td)/"images.pdf"
                    with fitz.open() as doc:
                        page = doc.new_page()
                        page.insert_image((20, 20, 100, 60), stream=pic)
                        page.insert_text((20, 100), "A")
                        if not moved:
                            page.insert_image((20, 120, 100, 160), stream=pic)
                        if page_break:
                            page = doc.new_page()
                        page.insert_text((20, 200), "B")
                        if moved:
                            page.insert_image((20, 230, 100, 270), stream=pic)
                        doc.save(pdf)
                    issues, stats = check_pdf(pdf, [chapter], {"a": (pic, "a.png")})
                    self.assertEqual(stats["position_checked"], 2)
                    if moved:
                        self.assertEqual(set(issues), {"image_positions"})
                        self.assertEqual(issues["image_positions"]["examples"][0]["image_index"], 2)
                    else:
                        self.assertFalse(issues)
