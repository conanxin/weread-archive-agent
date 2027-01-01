"""Regression cases use only tiny, synthetic XHTML documents and fake media."""
import csv
import hashlib
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from tools.heading_rules import reading_heading, dedupe_with_policy
from tools.illustration_index import IllustrationIndex
from tools.pdf_cover import conversion_source
from tools.reading_toc import ReadingTOC


def frame(heading):
    return ('<body><h1>第一章 甲</h1><p class="bleed-pic"><img src="a"/></p>'
            + heading + '<p class="bleed-pic1"><img src="b"/></p></body>')


LINE = '<h1 class="firstTitle sigil_not_in_toc"><span id="x">第一章甲</span></h1>'


class ReadingStructures(unittest.TestCase):
    def test_preserve_original_plate_and_position(self):
        src = frame(LINE)
        text, reason = reading_heading(src, catalog_title="第一章 甲")
        self.assertEqual(reason, "exact")
        self.assertEqual(text, src.replace("<h1>第一章 甲</h1>", ""))
        for other in [src.replace('src="a"', 'src=""'), src.replace("甲</span>", "乙</span>"),
                      src.replace("</p>", "题注</p>"), src.replace("<span", '<span class="note"'),
                      src.replace("</p>", "</p>正文", 1), src.replace("bleed-pic1", "other")]:
            self.assertEqual(reading_heading(other, catalog_title="第一章甲")[0], other)

    def test_section_requires_active_chapter_and_matching_style(self):
        toc = ReadingTOC()
        section = '<body><h1 class="secondTitle titleUnderline">第一节乙</h1><h2>丙</h2><h3>丁</h3></body>'
        toc.add(1, section, "第一节乙")
        toc.add(2, reading_heading(frame(LINE), catalog_title="第一章甲")[0], "第一章甲")
        toc.add(3, section, "第一节乙")
        toc.add(4, section.replace("第一节", "第二节"), "第二节乙")
        toc.add(5, section.replace("第一节", "前言"), "前言乙")
        self.assertEqual([d for d, _, _ in toc.links], [1, 2, 3, 1, 2, 3, 4, 2, 3, 4, 1, 2, 3])
        self.assertEqual(toc.links[3][2], "text/chapter_0002.xhtml")

    def test_plain_h3_is_reading_only_and_retains_source_id_and_tail(self):
        for attrs in ["", ' id="fig"']:
            original = f'<h3{attrs}>甲 &amp; 乙</h3>\n<p>甲 &amp; 乙</p>'
            src = '<body><h1>甲 &amp; 乙</h1>\n' + original + '</body>'
            self.assertEqual(reading_heading(src, catalog_title="甲 & 乙"),
                             ("<body>\n" + original + "</body>", "exact"))
            self.assertEqual(dedupe_with_policy(src, catalog_title="甲 & 乙", policy="v13")[0], src)
        for gap, heading in [("", "乙"), ("<p>正文</p>", "甲"), ('<img src="x"/>', "甲"),
                             ("", "<span>甲</span>"), ("", '<a href="#n">甲</a>')]:
            src = "<body><h1>甲</h1>" + gap + "<h3>" + heading + "</h3></body>"
            self.assertEqual(reading_heading(src, catalog_title="甲")[0], src)
        src = '<body><h1>甲</h1><h3 class="other">甲</h3></body>'
        self.assertEqual(reading_heading(src, catalog_title="甲")[0], src)

    def test_volume_front_and_internal_anchor(self):
        toc = ReadingTOC()
        rights = ('<body><h1>版权页</h1><div class="newCopyRightTitleWrapper">'
                  '<h1 class="newCopyRightTitle">版权信息</h1></div></body>')
        self.assertIn("版权信息", toc.add(1, rights, "版权页"))
        toc.add(2, '<body><h1 class="kindle-cn-heading-2">导言</h1></body>', "导言")
        toc.add(3, '<body><h1 class="kindle-cn-heading-1">卷甲</h1></body>', "卷甲")
        toc.add(4, '<body><h3 id="p">子目</h3></body>', "子目", deduped=True)
        toc.add(5, '<body><h1 class="kindle-cn-heading-2">分类</h1><h3 id="q">其一</h3></body>', "分类")
        toc.add(6, '<body><h3>其二</h3></body>', "其二", deduped=True)
        toc.include_front({"title": "封面", "selected_for_export": True})
        self.assertEqual(len(toc.links), 7)
        for _ in range(2):
            toc.include_front({"title": "封面", "selected_for_export": False})
        self.assertEqual([d for d, _, _ in toc.links], [1, 1, 1, 1, 2, 2, 3, 3])
        self.assertEqual(toc.links[-2][2], "text/chapter_0005.xhtml#q")
        nav, ncx = toc.markup()
        nav, ncx = "<nav><ol>" + nav + "</ol></nav>", "<ncx><navMap>" + ncx + "</navMap></ncx>"
        toc.check(nav, ncx)
        self.assertEqual([int(e.get("playOrder")) for e in ET.fromstring(ncx).iter("navPoint")],
                         list(range(1, 9)))
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "test.epub"
            with ZipFile(book, "w") as z:
                z.writestr("OEBPS/nav.xhtml", nav)
                z.writestr("OEBPS/toc.ncx", ncx)
            with conversion_source(book, "digest") as body, ZipFile(body) as z:
                for f in z.namelist():
                    self.assertNotIn(b"wr-front", z.read(f))
                    self.assertIn(b"#q", z.read(f))


class ImageIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.index = IllustrationIndex('<nav><a href="text/chapter_0001.xhtml#x">甲 &amp; 乙</a>'
                                       '<a href="text/chapter_0001.xhtml#y">篇内</a></nav>')
        self.assets = {}
        for name in ("p.jpg", "g.png"):
            data = name.encode()
            (self.directory/name).write_bytes(data)
            self.assets[hashlib.sha256(data).digest()] = name

    def test_caption_glyph_reuse_and_escaping(self):
        doc = ('<html><body><h1 id="x">甲</h1><div><img src="p"/>'
               '<p class="kindle-cn-picture-txt-withnote"><span>前<img src="g"/>后</span>尾</p>'
               '</div><h3 id="y">篇内</h3><figure><img src="p"/>'
               '<figcaption>=1&lt;b&gt;<img src="g"/>尾</figcaption></figure></body></html>')
        glyphs = [{"id": i, "image_index": i*2, "image": "g.png"} for i in (1, 2)]
        self.index.add(1, doc, ["p.jpg", "g.png"]*2, glyphs)
        glyphs[1]["character"] = "字"
        report = self.index.write(self.directory, "<甲>", self.assets)
        self.assertEqual([report[k] for k in ("references", "distinct", "plates", "glyphs", "captioned")],
                         [4, 2, 2, 2, 2])
        with Path(report["csv"]).open(encoding="utf-8-sig", newline="") as fp:
            rows = list(csv.DictReader(fp))
        self.assertEqual(rows[0]["图题首段"], "前[待核字图 0001]后尾")
        self.assertEqual(rows[2]["图题首段"], "'=1<b>字尾")
        self.assertEqual(rows[2]["篇目"], "甲 & 乙 · 篇内")
        self.assertEqual(rows[0]["SHA-256"], rows[2]["SHA-256"])
        html = Path(report["html"]).read_text(encoding="utf-8")
        self.assertIn("前[待核字图 0001]后尾", html)
        self.assertIn("&lt;b&gt;字尾", html)
        self.assertNotIn("<甲>", html)

    def test_no_guess_for_ambiguous_images_and_detect_changed_files(self):
        doc = ('<html><body><figure><img src="p"/><img src="g"/>'
               '<figcaption>不分配</figcaption></figure></body></html>')
        self.index.add(1, doc, ["p.jpg", "g.png"], [])
        self.assertEqual(self.index.write(self.directory, "", self.assets)["uncaptioned"], 2)
        (self.directory/"p.jpg").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "INDEX_IMAGE_MISMATCH"):
            self.index.write(self.directory, "", self.assets)
