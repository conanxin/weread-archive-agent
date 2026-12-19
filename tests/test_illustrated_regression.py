"""Offline fixtures for illustrated chapters, including intentionally broken output."""
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from test_wereadlab import make_book
from tools.heading_rules import reading_heading
from tools.reader_audit import inspect_entry, title_gap
from tools.reading_toc import ReadingTOC
from tools.screen_book import classify, verdict
from wereadlab import markdown_from_epub


class IllustratedRegression(unittest.TestCase):
    def test_empty_title_page(self):
        gap = title_gap("甲 乙", "", "甲乙", "甲乙", "甲乙")
        self.assertEqual(gap, "TXT_EMPTY_TITLE_PAGE")
        report = dict(title_difference=gap, reached_end=True, common_gaps=[], aligned=False,
                      screens=[dict(body_tokens=8, picture_tokens=0)],
                      sources={"local": dict(screen_ratio=1, source_ratio=1)})
        report["reasons"] = classify(report, dict(txt="", raw="甲乙", local="甲乙", rich="甲乙"))
        self.assertEqual(report["reasons"], [gap])
        self.assertEqual(verdict(report), "TXT_VARIANT")

    def test_only_title_missing(self):
        self.assertEqual(title_gap("序", "正文", "序正文", "序正文", "序正文"), "TXT_OMITS_TITLE")
        for plain in ("", "文", "序正文"):
            self.assertIsNone(title_gap("序", plain, "序正文", "序正文", "序正文"))
        self.assertIsNone(title_gap("序", "正文", "序正文", "正文", "序正文"))
        self.assertIsNone(title_gap("", "", "", "", ""))

    def test_plate_keeps_all_images_and_anchor(self):
        plate = ('<p id="p" class="bleed-pic"><img src="a"/><img src="a"/></p>'
                 '<h1 id="keep" class="firstTitle">甲 乙</h1>')
        raw = "<body><h1>甲乙</h1>" + plate + "</body>"
        self.assertEqual(reading_heading(raw, catalog_title="甲乙"), ("<body>"+plate+"</body>", "exact"))
        for altered in (raw.replace("</p>", "文</p>"), raw.replace("甲 乙", "甲丙"),
                        raw.replace('src="a"', 'src=""'), raw.replace("<p ", "<p>文</p><p ")):
            self.assertEqual(reading_heading(altered, catalog_title="甲乙")[0], altered)

    def test_group_is_one_toc_entry_with_original_lines(self):
        group = ('<div id="box" class="textborder"><h2 id="number" class="fourthTitle title-l">一</h2>'
                 '<h2 id="name" class="secondTitle sigil_not_in_toc">甲</h2></div>')
        raw = "<body><h1>一 甲</h1>" + group + '<h3 id="sub">乙</h3></body>'
        text, reason = reading_heading(raw, catalog_title="一 甲")
        self.assertEqual(reason, "exact")
        toc = ReadingTOC()
        self.assertIn(group, toc.add(1, text, "一 甲"))
        self.assertEqual([r[1] for r in toc.links], ["一 甲", "乙"])
        self.assertTrue(toc.links[0][2].endswith("#number"))
        self.assertFalse(toc.fallback)
        extra = raw.replace("</div>", "<p>保留</p></div>")
        self.assertEqual(reading_heading(extra, catalog_title="一 甲")[0], extra)

    def test_standalone_group_after_plate(self):
        toc = ReadingTOC()
        toc.add(1, "<body><h1>甲</h1></body>", "甲")
        toc.add(2, '<body><div class="textborder"><h2 class="secondTitle">乙</h2></div></body>', "乙")
        self.assertEqual([r[0] for r in toc.links], [1, 1])

    def test_repeat_replaced_by_other_existing_image(self):
        raw = '<body><h1>甲</h1>乙<img src="a"/><img src="b"/><img src="a"/></body>'
        src = "<html><body>乙</body></html>"
        self.assertTrue(inspect_entry(src, raw, raw, [], [1, 2], [1, 2, 1])["match"])
        self.assertFalse(inspect_entry(src, raw, raw, [], [1, 2], [1, 2, 2])["match"])

    def test_same_bytes_different_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "fixture.epub"
            make_book(path, extra_images='<p>中间</p><img src="images/b.jpg"/><img src="images/a.jpg"/>')
            with ZipFile(path, "a") as book:
                book.writestr("OEBPS/images/b.jpg", book.read("OEBPS/images/a.jpg"))
            result = markdown_from_epub(path, root, include_text=True)
            self.assertEqual((result["images"], result["image_references"], result["repeated_references"]),
                             (1, 3, 2))
            self.assertEqual(Path(result["md"]).read_text("utf-8").count("(images/0001.jpg)"), 3)
            self.assertIn("测试章节", Path(result["txt"]).read_text("utf-8"))

    def test_same_set_missing_occurrence(self):
        raw = '<body><h1>甲</h1>乙<img src="a"/><img src="a"/></body>'
        source = "<html><body>乙</body></html>"
        self.assertTrue(inspect_entry(source, raw, raw, [], [1], [1, 1])["match"])
        self.assertFalse(inspect_entry(source, raw, raw, [], [1], [1])["match"])
