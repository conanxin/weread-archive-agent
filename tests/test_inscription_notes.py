"""Synthetic heading and inscription cases with no user data."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from tools.heading_rules import reading_heading
from tools.inline_glyphs import GlyphIndex, glyph_reason, read_preserve, render_part
from tools.reading_toc import ReadingTOC


class CopyrightTitles(unittest.TestCase):
    wrapper = ('<div class="newCopyRightTitleWrapper">'
               '<h1 id="original" class="newCopyRightTitle">版权信息</h1></div>')

    def original(self, wrapper):
        return '<body><h1>版权信息</h1>' + wrapper + '<p>作者</p></body>'

    def test_preserve_source_id_and_toc(self):
        raw = self.original(self.wrapper)
        out, reason = reading_heading(raw, catalog_title="版权 信息")
        self.assertEqual(reason, "exact")
        self.assertEqual(out, raw.replace("<h1>版权信息</h1>", ""))
        toc = ReadingTOC()
        self.assertEqual(toc.add(1, out, "版权信息"), out)
        self.assertEqual(toc.links, [(1, "版权信息", "text/chapter_0001.xhtml#original")])

    def test_matching_other_words_are_not_a_copyright_heading(self):
        raw = self.original(self.wrapper).replace("版权信息", "专栏")
        self.assertEqual(reading_heading(raw, catalog_title="专栏")[0], raw)

    def test_keep_when_any_one_of_three_titles_differs(self):
        raw = self.original(self.wrapper)
        for markup, title in ((raw, "版本"), (raw.replace("版权信息", "前言", 1), "版权信息"),
                              (self.original(self.wrapper.replace("版权信息", "作者")), "版权信息")):
            self.assertEqual(reading_heading(markup, catalog_title=title)[0], markup)

    def test_preserve_mixed_content_and_ambiguous_structure(self):
        for old, new in (("</h1>", "</h1>尾注"), ("</div>", "<p>正文</p></div>"),
                         ("版权信息", "版权<img src='a'/>信息"), ("</div>", "</div>尾文"),
                         ("<div ", '<div data-wr-body="2" '), ("<h1 ", '<h1 hidden="hidden" '),
                         ("newCopyRightTitleWrapper", "newCopyRightTitleWrapper border")):
            raw = self.original(self.wrapper.replace(old, new))
            with self.subTest(variant=new):
                self.assertEqual(reading_heading(raw, catalog_title="版权信息")[0], raw)


def header(w, h):
    return b"GIF89a" + w.to_bytes(2, "little") + h.to_bytes(2, "little")


class MarginalReadings(unittest.TestCase):
    attrs = {"class": "normal-img-h1"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def evaluate(self, label, size=(32, 30), mapped=None):
        data = header(*size)
        key = sha256(data).hexdigest()
        file = self.folder / "keep.json"
        file.write_text(json.dumps({key: label} if label else {}), encoding="utf-8")
        mapping = {key: mapped} if mapped else {}
        index = GlyphIndex(mapping, read_preserve(file, mapping))
        row = index.record(1, 1, self.attrs, data, "images/0001.gif")
        return index.finish(self.folder), row

    def test_reading_remains_a_picture(self):
        summary, row = self.evaluate("reading:春")
        self.assertEqual((summary["pending"], summary["resolved"]), (0, 0))
        self.assertEqual(row["annotation"], "春")
        self.assertIsNone(row["character"])
        self.assertEqual(render_part(row), "![释读·春 0001](images/0001.gif)")

    def test_emblem_not_a_letter(self):
        summary, row = self.evaluate("emblem")
        self.assertEqual(summary["preserved"], {"emblem": 1})
        self.assertIsNone(row["character"])
        self.assertIn("族徽", render_part(row))

    def test_qualified_unknown_stays_pending(self):
        summary, row = self.evaluate("uncertain:人名")
        self.assertTrue(summary["review_required"])
        self.assertEqual(summary["pending"], 1)
        self.assertIsNone(row["character"])
        self.assertIn("待考字图·人名", render_part(row))

    def test_compounds_do_not_capture_strips_plates_or_isolated_graphics(self):
        for size in [(266, 123), (90, 43)]:
            raw = header(*size)
            self.assertEqual(glyph_reason(self.attrs, inside_text=True, header=raw), "inline-compound")
            self.assertIsNone(glyph_reason(self.attrs, inside_text=True, plate=True, header=raw))
            self.assertIsNone(glyph_reason(self.attrs, header=raw))
        for size in [(720, 15), (500, 230), (200, 25)]:
            self.assertIsNone(glyph_reason(self.attrs, inside_text=True, header=header(*size)))

    def test_wide_item_cannot_accept_a_single_character(self):
        for kwargs in [{"label": None, "mapped": "山"}, {"label": "reading:山"}]:
            with self.assertRaises(ValueError):
                self.evaluate(size=(88, 42), **kwargs)
        with self.assertRaises(ValueError):
            self.evaluate("compound:山河")

    def test_no_unchecked_text_in_markdown_or_review_page(self):
        for label in ("reading", "reading:甲乙", "reading:<", "uncertain:]", "compound:甲",
                      "emblem:草", "uncertain:" + "文" * 13):
            with self.assertRaisesRegex(ValueError, "INVALID_GLYPH_MAP_ENTRY"):
                self.evaluate(label)

    def test_reading_cannot_conflict_with_a_mapping(self):
        with self.assertRaisesRegex(ValueError, "GLYPH_PRESERVE_CONFLICT"):
            self.evaluate("reading:春", mapped="秋")
