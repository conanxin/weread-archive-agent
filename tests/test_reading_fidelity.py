"""Synthetic regressions. No account, network, or private book is needed."""
from contextlib import redirect_stdout
from io import StringIO
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

import wereadlab
from test_chapter_worker import FixtureProvider, fixture_workspace, run, make_one_chapter
from tools.book_assembly import assemble_book
from tools.chapter_bodies import merge_bodies
from tools.glyph_candidates import review
from tools.heading_rules import reading_heading
from tools.inline_glyphs import inline_candidate, label_images, glyph_context
from tools.pdf_compare import compare_pdfs
from tools.reading_toc import ReadingTOC
from tools.repair_epub_images import repair_epub_images
from tools.source_parity_audit import _chapter_xhtml, compare_xhtml


class NavigationTests(unittest.TestCase):
    def test_first_essay_and_following_chapters_share_parent(self):
        toc = ReadingTOC()
        a = toc.add(1, '<body><h1>甲辑</h1><h2 id="begin">甲 &amp; 乙</h2></body>', "甲辑")
        b = toc.add(2, '<body><h2>丙</h2><h3>一</h3><h3>二</h3></body>', "丙")
        toc.add(3, '<body><h1>后记</h1></body>', "后记")
        self.assertEqual([r[0] for r in toc.links], [1, 2, 2, 3, 3, 1])
        self.assertEqual(len(toc.roots), 2)
        self.assertEqual(len(toc.roots[0].children), 2)
        self.assertIn('id="begin"', a)
        self.assertEqual(len(set(e.get("id") for e in ET.fromstring(b))), 3)
        nav, ncx = toc.markup()
        toc.check("<nav><ol>" + nav + "</ol></nav>", "<ncx><navMap>" + ncx + "</navMap></ncx>")
        with self.assertRaisesRegex(ValueError, "READING_TOC_MISMATCH"):
            toc.check("<nav><ol>" + nav + "</ol></nav>", "<ncx><navMap/></ncx>")

    def test_split_title_duplicate_non_target_ids_and_repeated_sections(self):
        source = ('<body><h1>甲 部</h1><h1 class="topic"><span id="common">甲</span>'
                  '<br/><span id="common">部</span></h1><h2>一</h2><h2>一</h2></body>')
        text, status = reading_heading(source, catalog_title="甲 部")
        self.assertEqual(status, "exact")
        self.assertIn("<br/>", text)
        toc = ReadingTOC()
        edited = toc.add(7, text, "甲 部")
        self.assertEqual(len(toc.links), 3)
        self.assertNotEqual(toc.links[1][2], toc.links[2][2])
        self.assertEqual(edited.count('id="common"'), 2)
        self.assertEqual(toc.summary()["review_ordinals"], [])

    def test_unknown_or_conflicting_target_keeps_chapter_link(self):
        for doc in ['<h2 id="same">章</h2><p id="same"/>', '<h1>他</h1>', '<p>开头</p>']:
            toc = ReadingTOC()
            text = "<body>" + doc + "</body>"
            self.assertEqual(toc.add(1, text, "章"), text)
            self.assertEqual(toc.links, [(1, "章", "text/chapter_0001.xhtml")])
            self.assertEqual(toc.fallback, [1])

    def test_id_collision_and_inline_note(self):
        toc = ReadingTOC()
        markup = ('<body><h1>文<span class="weread-note-marker">〔注：题〕</span>集</h1>'
                  '<p id="wr-h-1-1"/><aside><h2>旁注</h2></aside></body>')
        updated = toc.add(1, markup, "文集")
        self.assertIn('id="wr-h-1-1-x"', updated)
        self.assertIn("〔注：题〕", updated)
        self.assertEqual(len(toc.links), 1)


class ChapterTests(unittest.TestCase):
    def test_two_documents_and_anchors(self):
        first = '<html><body><p id="x">甲</p></body></html>'
        second = ('<?xml version="1.0"?><html><body class="preface">'
                  '<a href="#x">往下</a><p id="x">乙</p><img src="a.gif"/></body></html>')
        merged, parts = merge_bodies(first + second)
        root = ET.fromstring(merged)
        self.assertEqual(len(root.findall("body")), 1)
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[1]["images"], 1)
        self.assertIn('href="#wr-b2-x"', merged)
        self.assertIn('id="wr-b2-x"', merged)
        self.assertIn('class="preface"', merged)
        self.assertLess(merged.index("甲"), merged.index("乙"))
        self.assertNotIn("甲", repr(parts))

    def test_nested_note_brackets_and_literal_text_survive(self):
        source = ('<body><p>〔注：书中原话〕</p></body>'
                  '<body><img src="Images/note.png" alt="据〔甲〕本"/></body>')
        written = ('<body><h1>章</h1><p>〔注：书中原话〕</p>'
                   '<span class="weread-note-marker">〔注：据〔甲〕本〕</span></body>')
        self.assertTrue(compare_xhtml(source, written)["exact"])
        self.assertFalse(compare_xhtml(source, written.replace("〔甲〕", "甲"))["exact"])

    def test_one_document_and_plain_text_unchanged(self):
        for text in ("合成纯文本", '<html><body><p data-test="1">甲</p></body></html>'):
            self.assertEqual(merge_bodies(text)[0], text)

    def test_comment_script_and_bad_boundaries(self):
        raw = '<!--<body>bad</body>--><script>"<body>"</script><body>甲</body><body>乙</body>'
        result, parts = merge_bodies(raw)
        self.assertEqual(len(parts), 2)
        self.assertNotIn("bad", result)
        for text in ("<body>甲<body>乙</body>", "<body>甲</body><body>乙", "</body>"):
            with self.assertRaisesRegex(ValueError, "BODY_STRUCTURE_INVALID"):
                merge_bodies(text)

    def test_worker_merges_before_first_body_only_writer_and_repairs_note(self):
        with tempfile.TemporaryDirectory() as temp:
            directory, cat, db, cookie = fixture_workspace(Path(temp))
            provider = MultiProvider()
            def offline(src, dst, **kwargs):
                return repair_epub_images(src, dst, downloader=lambda url: self.fail("unexpected request"))
            receipt = run(provider, cat, db, cookie, limit=2, repairer=offline)
            self.assertEqual(receipt["complete"], 2, receipt.get("failures"))
            file = directory/"chapters/0001.epub"
            self.assertTrue(compare_xhtml(provider.markup, _chapter_xhtml(file))["exact"])
            data = json.loads(file.with_suffix(".bodies.json").read_bytes())
            self.assertEqual(len(data["bodies"]), 2)
            self.assertNotIn("献词", str(data))
            self.assertEqual(data["bodies"][1]["note_characters"], 2)
            out = directory/"final/reading/book.epub"
            result = assemble_book(db_path=db, catalog_path=cat, output=out,
                                   reading_edition=True, inspector=wereadlab.inspect_epub)
            self.assertEqual(len(result["source_bodies"]["multi_body"]), 2)
            self.assertEqual(result["toc"]["entries"], 4)
            self.assertEqual(result["toc"]["depth"], 2)
            text = wereadlab.markdown_from_epub(out, out.parent, include_text=True)
            self.assertEqual(Path(text["txt"]).read_text(encoding="utf-8").count("〔注：译者〕"), 2)

    def test_writer_losing_text_or_image_never_publishes(self):
        for mode in ("text", "image"):
            with self.subTest(mode), tempfile.TemporaryDirectory() as temp:
                folder, cat, db, cookie = fixture_workspace(Path(temp))
                provider = MultiProvider()
                provider.drop = mode
                report = run(provider, cat, db, cookie, limit=1)
                self.assertEqual(report["failures"][0]["reason_code"], f"BODY_{mode.upper()}_MISMATCH")
                self.assertFalse((folder/"chapters/0001.epub").exists())


class MultiProvider(FixtureProvider):
    markup = ('<body><p>' + '原稿' * 70 + '</p></body><body><h2>献词</h2>'
              '<p>抬头<img src="Images/note.png" alt="译者"/></p></body>')
    drop = None

    def fetch_chapter(self, *a, **kw):
        return kw["chapter"]["title"], self.markup, "", []

    def write_epub(self, target, *, title, author, chapters, css):
        inner = re.search("<body>(.*?)</body>", chapters[0][1], re.S)[1]
        if self.drop == "text":
            inner = inner.replace("抬头", "")
        if self.drop == "image":
            inner = re.sub("<img[^>]+>", "", inner)
        make_one_chapter(target, "", with_remote_image=False)
        with zipfile.ZipFile(target) as z:
            data = {name:z.read(name) for name in z.namelist()}
        data["OEBPS/c1.xhtml"] = f"<html><body><h1>{title}</h1>{inner}</body></html>".encode()
        with zipfile.ZipFile(target, "w") as z:
            for name, value in data.items():
                z.writestr(name, value)


class GlyphTests(unittest.TestCase):
    def test_tiny_inline_bitmap_but_not_illustration_or_note(self):
        header = b"GIF89a" + bytes([45, 0, 53, 0])
        self.assertTrue(inline_candidate({}, inside_text=True, header=header))
        self.assertFalse(inline_candidate({}, header=header))
        for attrs in ({"class": "icon"}, {"src": "../Images/note.png"}, {"alt": "风景图"}):
            self.assertFalse(inline_candidate(attrs, inside_text=True, header=header))
        self.assertFalse(inline_candidate({}, inside_text=True, header=b"GIF89a" + bytes([45, 1, 53, 1])))

    def test_unmarked_first_image_needs_text_in_same_paragraph(self):
        from tools.inline_glyphs import GlyphIndex
        data = b"GIF89a" + bytes([45, 0, 53, 0])
        index = GlyphIndex({})
        writer = wereadlab.MarkdownWriter("c.xhtml", {"a.gif"}, {}, glyphs=index,
                                         prefix=lambda _: data, read_image=lambda _: data)
        writer.feed('<body><p><img src="a.gif"/></p><p>正文</p>'
                    '<p><img src="a.gif"/><span>续文</span></p></body>')
        self.assertEqual([r["image_index"] for r in index.rows], [2])
        self.assertEqual(glyph_context(writer.parts), {1: "【□】续文"})

    def test_context_is_local_and_bounded(self):
        self.assertEqual(glyph_context(["\n前", {"id": 9}, "后\n其他"]), {9: "前【□】后"})

    def test_confirmed_alt_and_conflict(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"a.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("a", b"glyph")
            assets = [("a", "OEBPS/assets/1", path, "image/png")]
            mapping = {hashlib.sha256(b"glyph").hexdigest(): "𠀀"}
            img = '<img class="s-pic" src="../assets/1" alt=""/>'
            chapters = [(1, img, ""), (2, img.replace('alt=""', 'alt="山"'), "")]
            self.assertEqual(label_images(chapters, assets, mapping), 0)
            chapters.pop()
            self.assertEqual(label_images(chapters, assets, mapping), 1)
            self.assertIn('alt="𠀀"', chapters[0][1])

    @unittest.skipUnless(all(importlib.util.find_spec(x) for x in ["PIL", "numpy"]), "optional glyph dependencies")
    def test_same_ink_different_padding_suggests_without_assigning(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rows = []
            for i in (0, 1):
                im = Image.new("L", (45+i*5, 45+i*8), 255)
                ImageDraw.Draw(im).rectangle((12, 10, 26, 22), fill=0)
                p = root/f"{i}.png"
                im.save(p)
                rows.append(dict(image=p.name, character=None if i else "甲",
                                 sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
                                 evidence="unknown" if i else "map"))
            report = root/"glyphs.json"
            report.write_text(json.dumps({"occurrences": rows}), encoding="utf-8")
            before = report.read_bytes()
            candidates = review(report, [])["candidates"]
            self.assertEqual(candidates[rows[1]["sha256"]][0]["char"], "甲")
            self.assertEqual(report.read_bytes(), before)


@unittest.skipUnless(importlib.util.find_spec("fitz"), "optional PDF dependency")
class PdfTests(unittest.TestCase):
    def setUp(self):
        import fitz
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.b = [Path(tmp.name)/x for x in ("a.pdf", "b.pdf")]
        with fitz.open() as doc:
            doc.new_page(width=120, height=160)
            doc.new_page(width=120, height=160)
            doc[0].insert_text((10, 30), "fixture")
            doc.set_toc([[1, "entry", 1]])
            doc[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(9, 10, 74, 30), "page": 1})
            doc.save(self.a)

    def change(self, edit):
        import fitz
        with fitz.open(self.a) as doc:
            edit(doc)
            doc.save(self.b)
        return compare_pdfs(self.a, self.b)

    def test_identity_and_rewrite(self):
        self.assertEqual(compare_pdfs(self.a, self.a)["status"], "PDF_IDENTICAL")
        r = self.change(lambda d: d.set_metadata({"title": "new"}))
        self.assertEqual(r["status"], "PDF_READING_EQUIVALENT")
        self.assertFalse(r["byte_identical"])

    def test_pixel_only_change(self):
        def paint(doc):
            import fitz
            image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8), False)
            image.clear_with(50)
            doc[1].insert_image(fitz.Rect(5, 10, 55, 60), pixmap=image)
        r = self.change(paint)
        self.assertEqual(r["changed_pages"]["pixels"], [2])
        self.assertEqual(r["changed_pages"]["text"], [])
        self.assertEqual(r["status"], "PDF_DIFFERENT")

    def test_missing_page_and_invisible_text(self):
        r = self.change(lambda d: d.delete_page(1))
        self.assertEqual(r["unpaired_pages"], [2])
        r = self.change(lambda d: d[1].insert_text((10, 60), "hidden", render_mode=3))
        self.assertEqual(r["changed_pages"]["text"], [2])
        self.assertEqual(r["changed_pages"]["pixels"], [])
        self.assertNotIn("hidden", repr(r))

    def test_wrong_target_same_pixels(self):
        def edit(doc):
            page = doc[0]
            link = page.get_links()[0]
            link["page"] = 0
            page.update_link(link)
            doc.set_toc([[1, "entry", 2]])
        r = self.change(edit)
        self.assertEqual(r["changed_pages"]["links"], [1])
        self.assertFalse(r["bookmarks_equal"])
        self.assertEqual(r["changed_pages"]["pixels"], [])

    def test_bad_file_json(self):
        self.b.write_bytes(b"broken")
        capture = StringIO()
        with redirect_stdout(capture):
            status = wereadlab.main(["pdf-compare", str(self.a), str(self.b), "--json"])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(capture.getvalue())["status"], "PDF_COMPARE_ERROR")
