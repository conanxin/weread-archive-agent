"""All book fragments, glyphs and TOC pairs here are synthetic."""
import io
import json
from contextlib import redirect_stdout
from hashlib import sha256
from itertools import count
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from test_bordered_chapters_and_plates import png
from test_make_book import Base
import wereadlab as app
from tools.format_audit import check_plain, observe, xml_body
from tools.heading_rules import dedupe_with_policy
from tools.inline_glyphs import GlyphIndex, inline_candidate, render_part
from tools.protected_toc import protect_existing, repair_openings
from tools.reading_toc import ReadingTOC
from tools.region_audit import RegionAudit

PIC = '<p class="bleed-pic"><img src="top.png"/></p>'
TITLE = '<h1 class="firstTitle" id="top">序</h1>'
TAIL = '<p class="bleed-pic1"><img src="bottom.png"/></p>'
DOC = 'text/chapter_0001.xhtml'


def example(path, *, target="top", mismatch=False):
    nav = ('<html xmlns:e="http://www.idpf.org/2007/ops"><body>'
           '<nav e:type="landmarks"><ol><li><a href="text/chapter_0001.xhtml#top">序</a></li></ol></nav>'
           '<nav e:type="toc"><ol><li><a title="&gt;" href="text/chapter_0001.xhtml#top">序</a>'
           '<ol><li><a href="text/chapter_0001.xhtml#child">序</a></li></ol></li></ol>'
           '</nav></body></html>')
    ncx = ("<ncx><navMap><navPoint><navLabel><text>序</text></navLabel>"
           "<content src='text/chapter_0001.xhtml#top'/><navPoint><navLabel><text>序</text></navLabel>"
           "<content src='text/chapter_0001.xhtml#child'/></navPoint></navPoint></navMap></ncx>")
    with ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("OEBPS/nav.xhtml", nav.replace("#top", "#" + target))
        z.writestr("OEBPS/toc.ncx", ncx.replace("#top", "#child" if mismatch else "#" + target))
        z.writestr("OEBPS/" + DOC, "<html><body>" + PIC + TITLE + TAIL +
                   '<h2 id="child">序</h2></body></html>')
        z.writestr("OEBPS/text/top.png", png())
        z.writestr("OEBPS/text/bottom.png", png(300, 400))


class Protection(Base):
    def test_same_count_cannot_flatten_or_retarget(self):
        original = self.root / "custom.epub"
        example(original)
        expected = [(1, "序", DOC), (2, "序", DOC+"#child")]
        protect_existing(original, expected)
        for change in [(1, "序", DOC+"#child"), (2, "序", DOC+"#top"), (2, "乙", DOC+"#child")]:
            with self.assertRaisesRegex(ValueError, "EXISTING_TOC_PROTECTED"):
                protect_existing(original, [expected[0], change])

    def test_make_book_protects_both_output_and_explicit_reference(self):
        folder = self.book / "final/reading"
        folder.mkdir(parents=True)
        dest = folder / "book.epub"
        example(dest)
        before = dest.read_bytes()
        other = self.root / "other"
        args = ["make-book", str(self.book), "--offline-cover", "--json"]
        for extra in [[], ["--output-dir", str(other), "--toc-reference", str(dest)]]:
            with redirect_stdout(io.StringIO()) as stream:
                self.assertEqual(app.main(args + extra), 2)
            self.assertEqual(json.loads(stream.getvalue())["error_code"], "EXISTING_TOC_PROTECTED")
            self.assertFalse((other / "book.epub").exists())
            self.assertEqual(dest.read_bytes(), before)
        with redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(app.main(args + ["--output-dir", str(other)]), 0)
        with redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(app.main(args + ["--output-dir", str(self.root / "again"),
                                              "--toc-reference", str(other / "book.epub")]), 0)
        self.assertTrue(json.loads(stream.getvalue())["toc_reference_verified"])


class Repair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "old.epub"
        self.dest = self.source.with_name("new.epub")

    def test_only_first_link_changed_and_landmarks_preserved(self):
        example(self.source)
        before = self.source.read_bytes()
        self.assertEqual(repair_openings(self.source)["opening_links"], [1])
        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(app.main(["repair-openings", str(self.source), "--output",
                                       str(self.dest), "--json"]), 0)
        self.assertTrue(json.loads(log.getvalue())["written"])
        with ZipFile(self.source) as old, ZipFile(self.dest) as new:
            self.assertEqual(old.namelist(), new.namelist())
            for name in old.namelist():
                raw = old.read(name)
                if name.endswith("nav.xhtml"):
                    raw = raw.replace(b'&gt;" href="text/chapter_0001.xhtml#top"',
                                      b'&gt;" href="text/chapter_0001.xhtml"')
                if name.endswith(".ncx"):
                    raw = raw.replace(b"#top", b"")
                self.assertEqual(new.read(name), raw)
        self.assertEqual(repair_openings(self.dest)["opening_links"], [])
        with self.assertRaises(FileExistsError):
            repair_openings(self.source, self.source)
        self.assertEqual(self.source.read_bytes(), before)

    def test_bad_or_disagreeing_targets_stop_before_writing(self):
        for options in (dict(target="missing"), dict(mismatch=True)):
            example(self.source, **options)
            with self.assertRaises(ValueError):
                repair_openings(self.source, self.dest)
            self.assertFalse(self.dest.exists())

    def test_child_link_is_not_moved(self):
        example(self.source, target="child")
        self.assertFalse(repair_openings(self.source, self.dest)["written"])
        self.assertFalse(self.dest.exists())

    def test_legacy_image_repair_before_comparing_plate_titles(self):
        pic = PIC.replace('src="top.png"', 'src="top.png" width="72" width="72"')
        first = TITLE.replace('firstTitle', 'firstTitle sigil_not_in_toc')
        doc = '<html><body><h1>序</h1>' + pic + first + TAIL + '</body></html>'
        cleaned, changed = dedupe_with_policy(doc, catalog_title="序", policy="reading")
        self.assertTrue(changed)
        self.assertEqual(cleaned, doc.replace("<h1>序</h1>", "").replace(' width="72"', '', 1))
        kept, changed = dedupe_with_policy(doc, catalog_title="另一篇", policy="reading")
        self.assertFalse(changed)
        self.assertIn("<h1>序</h1>", kept)
        with self.assertRaisesRegex(ValueError, "BODY_ATTRIBUTE_CONFLICT"):
            dedupe_with_policy(doc.replace("72", "73", 1), catalog_title="序", policy="reading")

    def test_no_second_body_needed_and_no_implicit_parent(self):
        toc = ReadingTOC()
        original = '<body>' + PIC + TITLE + TAIL + '<h2 id="s">节</h2></body>'
        self.assertEqual(toc.add(1, original, "序"), original)
        toc.add(2, '<body><div class="textborder"><h2 class="secondTitle">1</h2></div></body>', "1")
        self.assertEqual(toc.links[:2], [(1, "序", DOC), (2, "节", DOC+"#s")])
        self.assertEqual(toc.links[2][0], 1)
        self.assertEqual(toc.numbered_children, [])
        for pic in (PIC.replace("</p>", "图注</p>"), PIC.replace('src="top.png"', 'src=""'),
                    "<p>说明</p>" + PIC, PIC.replace("bleed-pic", "icon")):
            plan = ReadingTOC()
            plan.add(1, "<body>" + pic + TITLE + "</body>", "序")
            self.assertEqual(plan.links[0][2], DOC+"#top")


class ReviewedGlyphs(unittest.TestCase):
    def test_exact_digest_is_required_outside_normal_size_band(self):
        for w, h in [(161, 157), (188, 157), (256, 200)]:
            data = png(w, h)
            attrs = {"class": "normal-img-h1"}
            self.assertFalse(inline_candidate(attrs, inside_text=True, header=data))
            self.assertTrue(inline_candidate(attrs, inside_text=True, header=data, mapped=True))
            self.assertFalse(inline_candidate(attrs, header=data, mapped=True))
            self.assertFalse(inline_candidate(attrs, inside_text=True, header=data, mapped=True, plate=True))
        for size in [(257, 220), (240, 140), (700, 800)]:
            self.assertFalse(inline_candidate(attrs, header=png(*size), inside_text=True, mapped=True))

    def test_compound_cannot_be_replaced_with_one_character(self):
        raw = png(240, 100)
        attrs = {"class": "normal-img-h1"}
        self.assertTrue(inline_candidate(attrs, inside_text=True, header=raw))
        idx = GlyphIndex({sha256(raw).hexdigest(): "甲"})
        idx.record(1, 1, attrs, raw, "images/1.png")
        with tempfile.TemporaryDirectory() as d, self.assertRaisesRegex(ValueError, "GLYPH_COMPOUND"):
            idx.finish(Path(d))

    def test_map_converts_only_inline_occurrences_of_same_bytes(self):
        raw = png(180, 160)
        digest = sha256(raw).hexdigest()
        image = '<img class="normal-img-h1" src="a.png"/>'
        doc = '<html><body><p>' + image + '文' + image + '</p><p>' + image + '</p></body></html>'
        for labels, total in [({digest: "甲"}, 2), ({"0"*64: "甲"}, 0)]:
            with tempfile.TemporaryDirectory() as path, ZipFile(io.BytesIO(), "w") as z:
                z.writestr("a.png", raw)
                index = GlyphIndex(labels)
                writer = app.MarkdownWriter("c.xhtml", {"a.png"}, {}, glyphs=index,
                                            prefix=z.read, read_image=z.read)
                writer.feed(doc)
                writer.close()
                result = index.finish(Path(path))
                self.assertEqual(result["resolved"], total)
                md = "".join(render_part(s) for s in writer.parts)
                self.assertEqual(md.count("甲"), total)
                self.assertEqual(md.count("![image]"), 3-total)
                ref = observe(z, "c.xhtml", xml_body(doc), 1, labels=labels, assets={}, glyph_ids=count(1))
                self.assertEqual(ref.txt, "甲文甲" if total else "文")
                self.assertEqual(ref.md.count("@"+digest+"@"), 3-total)
                ref.book_title = "标题"
                self.assertTrue(check_plain("标题\n误", [ref], "txt", False, RegionAudit([ref])))
