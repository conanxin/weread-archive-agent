"""Offline illustrated-book regression. All text, bitmaps and PDFs are synthetic."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from zipfile import ZipFile

import fitz
from PIL import Image

import wereadlab
from test_chapter_worker import BOOK_ID, run
from test_reading_fidelity import MultiProvider
from tools.catalog_snapshot import build_catalog, save_catalog
from tools.chapter_bodies import binding_digest, evidence, merge_bodies, verify_parts
from tools.checkpoint_queue import init_queue
from tools.cross_book_regression import check_books
from tools.format_audit import audit, observe, xml_body
from tools.heading_rules import reading_heading
from tools.inline_glyphs import inline_candidate
from tools.plate_layout import apply_plates, audit_drawings
from tools.note_fidelity import check_notes
from tools.reading_toc import ReadingTOC
from tools.repair_epub_images import repair_epub_images


def png(w=720, h=960):
    out = io.BytesIO()
    Image.new("RGB", (w, h), "blue").save(out, format="PNG")
    return out.getvalue()


class Borders(unittest.TestCase):
    group = ('<div class="layout border"><div><h2 id="a" class="title-l fourthTitle">'
             '<span>山</span></h2><h2 class="secondTitle">河</h2></div></div>')

    def test_only_generated_heading_removed_and_toc_uses_first_anchor(self):
        body = '<body><h1>山河</h1>' + self.group + '<p>后文</p></body>'
        clean, reason = reading_heading(body, catalog_title="山 河")
        self.assertEqual(reason, "exact")
        self.assertEqual(clean, body.replace("<h1>山河</h1>", ""))
        toc = ReadingTOC()
        toc.add(1, clean, "山河")
        self.assertEqual(toc.links, [(1, "山河", "text/chapter_0001.xhtml#a")])

    def test_same_class_with_content_after_inner_div_keeps_heading(self):
        for tail in ('<p>山河</p>', '<div><img src="nested.png"/></div>', '附记'):
            markup = '<body><h1>山河</h1>' + self.group[:-6] + tail + '</div></body>'
            self.assertEqual(reading_heading(markup, catalog_title="山河")[0], markup)

    def test_disagreeing_labels_and_unrecognized_structures_are_preserved(self):
        raw = '<body><h1>山河</h1>' + self.group + '</body>'
        for item in (raw.replace("山河", "别名"), raw.replace("layout", "textborder"),
                     raw.replace("<span>", '<span class="note">'), raw.replace("河</h2>", "川</h2>")):
            self.assertEqual(reading_heading(item, catalog_title="山河")[0], item)

    def test_crossing_border_without_changing_text_offset(self):
        with ZipFile(io.BytesIO(), "w") as z:
            z.writestr("a.png", png())
            pic = '<figure><a><img src="a.png"/></a></figure>'
            def read(inside, outside):
                body = xml_body('<html><body><div class="border"><p>甲</p>' + inside +
                                '</div>' + outside + '<p>乙</p></body></html>')
                return observe(z, "c.xhtml", body, 1)
            a, b = read(pic, ""), read("", pic)
            self.assertEqual((a.text, a.images), (b.text, b.images))
            self.assertNotEqual(a.borders, b.borders)
            column = '<div class="border"><p>甲</p>'
            self.assertNotEqual(binding_digest('<body>' + column + pic + '</div></body>'),
                                binding_digest('<body>' + column + '</div>' + pic + '</body>'))


class ImageBindings(unittest.TestCase):
    def test_note_expansion_does_not_move_image(self):
        raw = '<body>甲<img src="Images/note.png" alt="注释"/><img src="a.png"/></body>'
        fixed = '<body>甲<span class="weread-note-marker">〔注：注释〕</span><img src="a.png"/></body>'
        self.assertEqual(binding_digest(raw), binding_digest(fixed))
        self.assertNotEqual(binding_digest(raw), binding_digest(fixed.replace("注释", "注")))

    def test_namespaced_svg_in_second_part(self):
        raw = ('<body>甲</body><body><svg xmlns:xlink="http://www.w3.org/1999/xlink">'
               '<image xlink:href="a.png"/></svg></body>')
        verify_parts(merge_bodies(raw)[0], evidence(raw), raw=True)

    def test_same_count_and_order_different_offsets(self):
        repeated = '<figure><a><img src="a.png"/></a></figure>' * 2
        a = '<body>甲' + repeated + '乙</body>'
        b = '<body>甲乙' + repeated + '</body>'
        self.assertNotEqual(binding_digest(a), binding_digest(b))
        self.assertEqual(binding_digest(a), binding_digest(a.replace("甲", "甲\n ")))

    def test_swap_two_image_only_segments_including_svg(self):
        a = '<body><div><svg><image href="a.png"/></svg></div></body>'
        b = a.replace("a.png", "b.png")
        proof = evidence(a + b)
        verify_parts(merge_bodies(a + b)[0], proof, raw=False)
        with self.assertRaisesRegex(ValueError, "BODY_PART_MISMATCH_1"):
            verify_parts(merge_bodies(b + a)[0], proof, raw=False)

    def test_slightly_larger_caption_glyph_does_not_admit_plates(self):
        attrs = {"class": "normal-img-h1"}
        for w, h in ((125, 132), (112, 121)):
            data = png(w, h)
            self.assertTrue(inline_candidate(attrs, header=data, inside_text=True))
            self.assertFalse(inline_candidate({}, header=data, inside_text=True))
            self.assertFalse(inline_candidate(attrs, header=data, inside_text=True, plate=True))
            self.assertFalse(inline_candidate(attrs, header=data))
        self.assertFalse(inline_candidate(attrs, header=png(), inside_text=True))


class FullPageTables(unittest.TestCase):
    image = """<div id="pic"><img title=" style='quoted'" style="width:45%" src="a.png"/></div>"""

    def test_keeps_caption_with_next_image_and_preserves_original_attributes(self):
        body = ('<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>附录</h1>' +
                self.image + '<p>续表</p>\n' + self.image.replace("pic", "next") +
                '<p class="img-note-c">说明</p></body></html>')
        changed, total = apply_plates(body, "附录", lambda _: png())
        self.assertEqual(total, 2)
        root = xml_body(changed)
        self.assertIn("page-break-before:always", root[2].get("style"))
        self.assertIn("page-break-after:avoid", root[2].get("style"))
        self.assertEqual(root[1][0].get("title"), " style='quoted'")
        self.assertEqual(root[3].get("id"), "next")
        self.assertEqual("".join(root.itertext()), "".join(xml_body(body).itertext()))
        for im in root.iter("img"):
            self.assertIn("width:100% !important", im.get("style"))
            self.assertIn("height:auto", im.get("style"))

    def test_skip_prose_strips_small_images_and_ordinary_illustrations(self):
        for title, extra, data in (("名录", "<p>介绍</p>", png()), ("名录", "", png(720, 15)),
                                   ("名录", "", png(100, 120)), ("图版", "", png())):
            body = "<body>" + extra + self.image + "</body>"
            self.assertEqual(apply_plates(body, title, lambda _: data), (body, 0))

    def test_tall_scan_reserves_space_for_title(self):
        body = "<body>" + self.image + "</body>"
        out, count = apply_plates(body, "年表", lambda _: png(720, 1440))
        self.assertEqual(count, 1)
        self.assertIn("width:70% !important", out)

    def test_only_the_forced_tall_image_in_a_separate_part_is_resized(self):
        body = ('<body><p>正文<img src="inline"/></p><div data-wr-body="2">'
                '<div class="bodyPic" style="page-break-before:always;">'
                '<img src="tall"/></div></div></body>')
        changed, count = apply_plates(body, "前言", lambda _: png(330, 516))
        self.assertEqual(count, 1)
        self.assertIn('正文<img src="inline"/>', changed)
        self.assertIn('width:95% !important', changed)
        for other in (body.replace("always", "auto"), body.replace("tall\"/>", 'tall"/>图注')):
            self.assertEqual(apply_plates(other, "前言", lambda _: png(330, 516)), (other, 0))

    def test_actual_pdf_bounding_boxes(self):
        image = png()
        cases = [((80, 60, 530, 660), None), ((80, 60, 380, 460), "UNDERSIZED"),
                 ((80, 60, 530, 460), "DISTORTED"), ((160, 60, 610, 660), "CLIPPED")]
        for bbox, expected in cases:
            with self.subTest(bbox=bbox), fitz.open() as doc:
                page = doc.new_page(width=600, height=840)
                page.insert_image(bbox, stream=image, keep_proportion=False)
                issues, widths = audit_drawings(doc, [(0, 1, (720, 960))])
                self.assertEqual([r["kind"] for r in issues], [expected] if expected else [])
                self.assertEqual(widths, [round((bbox[2] - bbox[0]) / 600, 4)])

    def test_shared_page_and_missing_repeat(self):
        with fitz.open() as doc:
            page = doc.new_page(width=600, height=840)
            for y in (10, 420):
                page.insert_image((80, y, 530, y + 300), stream=png(900, 600))
            issues, _ = audit_drawings(doc, [(i, 2, (900, 600)) for i in range(3)])
            self.assertEqual([r["kind"] for r in issues], ["SHARED_PAGE", "MISSING_DRAW"])


class CrossBook(unittest.TestCase):
    def make(self, root, identity, markup, *, picture=None, reading=None, copyright_page=False):
        directory = root / "library" / identity
        directory.mkdir(parents=True)
        cat, db, cookie = directory / "catalog.json", directory / "chapters.sqlite", root / "cookies.txt"
        cookie.write_text("synthetic test", encoding="utf-8")
        provider = MultiProvider()
        provider.markup = markup
        formal = BOOK_ID + "_" + identity
        provider.read_reader_state = lambda html: SimpleNamespace(book_id=formal)
        if copyright_page:
            provider.chapters[0]["title"] = "版权信息"
        raw = picture or png()
        if reading:
            (directory / "glyph-preserve.json").write_text(
                json.dumps({sha256(raw).hexdigest(): reading}), encoding="utf-8")
        save_catalog(build_catalog(provider.chapters, title="合成测试书", author="作者",
                                   book_id=formal, reader_id=identity, upstream_sha="pinned"), cat)
        init_queue(cat, db)

        def repair(src, dst, **kwargs):
            return repair_epub_images(src, dst, downloader=lambda _: (raw, ".png", "image/png"))

        result = run(provider, cat, db, cookie, limit=2, repairer=repair)
        self.assertEqual(result["complete"], 2, result.get("failures"))
        with redirect_stdout(io.StringIO()) as buf:
            wereadlab.main(["book", "assemble", "--db", str(db), "--reading-edition",
                            "--format", "epub", "--format", "md", "--format", "txt", "--json"])
        report = json.loads(buf.getvalue())
        self.assertEqual(report["format_audit"]["status"], "FORMAT_AUDIT_PASS", report)
        return directory, report

    def test_scroll_and_single_photo_books_with_shared_assets(self):
        pic = ('<div class="qrbodyPic"><img src="https://res.weread.qq.com/wrepub/a.png"'
               ' data-w="800" data-w="800"/></div>')
        intro = '<p id="repeat">甲</p><p id="repeat">' + "样本正文"*45 + "</p>"
        with tempfile.TemporaryDirectory() as tmp:
            first, report = self.make(Path(tmp), "scrolls",
                                      "<body>"+intro+"</body><body>"+pic*3+"</body>", picture=png(800, 130))
            second, other = self.make(Path(tmp), "singles", "<body>"+intro+pic+"文字"+pic+"</body>",
                                      picture=png(800, 130))
            self.assertEqual(report["source_bodies"]["markup_repairs"][0]["counts"],
                             {"image_attributes": 3, "renamed_ids": 1})
            self.assertEqual(report["scroll_layout"][0], {"ordinal": 1, "images": [1, 2, 3]})
            self.assertEqual(other["scroll_layout"], [])
            pair = check_books([first, second])
            self.assertTrue(pair["passed"], pair)
            self.assertEqual(pair["results"][0]["source"]["scroll_panels"], 6)
            with ZipFile(first / "final/reading/book.epub") as archive:
                text = archive.read("OEBPS/text/chapter_0001.xhtml").decode()
                self.assertEqual(text.count('class="wr-scroll"'), 1)
                self.assertEqual(text.count('data-w="800"'), 3)
            epub = first / "final/reading/book.epub"
            proof = check_notes(first, epub, heading_policy="reading")
            self.assertEqual(proof["issue_count"], 0, proof)
            other_epub = Path(tmp) / "extra-block.epub"
            with ZipFile(epub) as src, ZipFile(other_epub, "w") as dst:
                for name in src.namelist():
                    raw = src.read(name)
                    if name.endswith("chapter_0001.xhtml"):
                        raw = raw.replace(b"</body>", b'<div class="wr-scroll"></div></body>')
                    dst.writestr(name, raw)
            failed = check_notes(first, other_epub, heading_policy="reading")
            self.assertIn("BODY_OR_NOTE_ANCHOR_MISMATCH", failed["issue_codes"])
            (first / "chapters/0001.bodies.json").unlink()
            failed = check_books([first, second])
            self.assertFalse(failed["passed"])
            self.assertTrue(failed["results"][1]["passed"])

    def test_same_glyph_different_book_readings_and_title_policy(self):
        wrapper = ('<div class="newCopyRightTitleWrapper">'
                   '<h1 class="newCopyRightTitle">版权信息</h1></div>')
        markup = ('<body>' + wrapper + '<p>' + '合成正文' * 42 +
                  '<img class="normal-img-h1" src="https://res.weread.qq.com/wrepub/a.png"/>后</p></body>')
        with tempfile.TemporaryDirectory() as tmp:
            first, a = self.make(Path(tmp)/"a", "one", markup, picture=png(36, 40),
                                 reading="reading:甲", copyright_page=True)
            second, b = self.make(Path(tmp)/"b", "two", markup, picture=png(36, 40),
                                  reading="uncertain:专名")
            self.assertEqual(a["format_audit"]["source"]["generated_titles"], 1)
            self.assertEqual(b["format_audit"]["source"].get("generated_titles", 0), 0)
            self.assertEqual((a["glyphs"]["pending"], b["glyphs"]["pending"]), (0, 2))
            self.assertEqual(a["format_audit"]["source"]["glyph_reading"], 2)
            self.assertEqual(b["format_audit"]["source"]["glyph_uncertain"], 2)
            self.assertTrue(check_books([first, second])["passed"])
            # Keep the exact same PNG, but silently change only the alt reading.
            md = first / "final/reading/book/fulltext.md"
            data = md.read_text(encoding="utf-8")
            self.assertIn("释读·甲", data)
            md.write_text(data.replace("释读·甲", "释读·乙"), encoding="utf-8")
            report = check_books([first, second])
            self.assertFalse(report["passed"])
            self.assertFalse(report["results"][0]["formats"]["md"])
            self.assertTrue(report["results"][1]["passed"])

    def test_column_continuations_and_same_picture_in_two_editions(self):
        body = "<p>" + "合成正文"*42 + "</p>"
        pic = '<figure><img src="https://res.weread.qq.com/wrepub/r.png"/></figure>'
        column = '<div class="border">甲<div class="border">乙</div>丙</div>'
        split = ('<body>'+body+pic+'</body><body>'+column+pic+'</body><body>'+pic+'</body>')
        with tempfile.TemporaryDirectory() as td:
            a, _ = self.make(Path(td)/"a", "multi", split)
            b, _ = self.make(Path(td)/"b", "one", "<body>"+body+pic+pic+"</body>")
            report = check_books([a, b])
            self.assertTrue(report["passed"], report)
            first, second = [r["source"] for r in report["results"]]
            self.assertEqual(first["column_characters"], 6)
            self.assertEqual(first["continuation_characters"], 6)
            self.assertEqual(first["continuation_images"], 4)
            self.assertEqual(first["image_only_continuations"], 2)
            self.assertEqual(first["repeated_image_references"], 5)
            self.assertEqual(second["repeated_image_references"], 3)
            self.assertNotIn("continuation_characters", second)

            # Move only the closing tag, preserving every character, image and start marker.
            path = a/"final/reading/book.epub"
            with ZipFile(path) as src:
                files = {n: src.read(n) for n in src.namelist()}
            key = "OEBPS/text/chapter_0001.xhtml"
            before = files[key]
            # Keep a well-formed document. Move the last figure out of part 3.
            prefix, marker, tail = before.partition(b'<div data-wr-body="3">')
            self.assertTrue(marker)
            figure, end, rest = tail.partition(b"</div>")
            self.assertIn(b"<figure>", figure)
            files[key] = prefix + marker + end + figure + rest
            with ZipFile(path, "w") as out:
                for name, value in files.items():
                    out.writestr(name, value)
            report = check_books([a, b])
            self.assertFalse(report["passed"])
            self.assertEqual(report["results"][0]["formats"], {"epub": False, "md": True, "txt": True})
            self.assertTrue(report["results"][1]["passed"])

    def test_legacy_receipt_rebuilds_text_only_column_evidence(self):
        raw = '<body><p>'+"合成正文"*42+'</p><div class="border">甲乙</div>丙</body>'
        with tempfile.TemporaryDirectory() as td:
            root, _ = self.make(Path(td), "columns", raw)
            path = root/"chapters/0001.epub"
            receipt = path.with_suffix(".bodies.json")
            proof = json.loads(receipt.read_bytes())
            proof.pop("column_bindings_sha256")
            from tools.chapter_bodies import verify_single_images
            self.assertFalse(verify_single_images(path, proof))
            with ZipFile(path) as z:
                inputs = {name:z.read(name) for name in z.namelist()}
            with ZipFile(path,"w") as z:
                for name, data in inputs.items():
                    z.writestr(name, data.replace("乙</div>".encode(), "</div>乙".encode()))
            with self.assertRaisesRegex(ValueError, "BODY_COLUMN_BINDING_MISMATCH"):
                verify_single_images(path, proof)

    def test_missing_legacy_column_evidence_is_reported_separately(self):
        raw = '<body><div class="border"><p>'+"合成文字"*40+'</p></div></body>'
        with tempfile.TemporaryDirectory() as td:
            root, _ = self.make(Path(td), "missing", raw)
            ep = root/"final/reading/book.epub"
            base = root/"chapters/0001.epub"
            base.with_suffix(".partial.epub").unlink()
            self.assertEqual(audit(root, epub=ep)["status"], "FORMAT_AUDIT_PASS")
            receipt = base.with_suffix(".bodies.json")
            proof = json.loads(receipt.read_bytes())
            proof.pop("column_bindings_sha256")
            receipt.write_text(json.dumps(proof), encoding="utf-8")
            result = audit(root, epub=ep)
            self.assertTrue(result["formats"]["epub"]["ok"])
            self.assertEqual(result["source"]["unverified_column_bindings"], 1)
            self.assertEqual(result["status"], "FORMAT_AUDIT_REVIEW")

    def test_compound_repeated_across_chapters(self):
        markup = ('<body><p class="imgtitle"><img class="normal-img-h1" '
                  'src="https://res.weread.qq.com/wrepub/pair.png"/>' + '合成说明' * 40 + '</p></body>')
        with tempfile.TemporaryDirectory() as tmp:
            root, report = self.make(Path(tmp), "pair", markup, picture=png(266, 123),
                                     reading="compound:甲乙")
            self.assertEqual(report["glyphs"]["preserved"], {"compound": 2})
            self.assertEqual(report["glyphs"]["resolved"], 0)
            txt = (root / "final/reading/book/fulltext.txt").read_text("utf-8")
            self.assertIn("[合图字形·甲乙 0001]", txt)
            self.assertIn("[合图字形·甲乙 0002]", txt)

    def test_unsigned_legacy_single_needs_original_image_evidence(self):
        raw = '<body><p>' + "合成正文" * 42 + '</p><img src="https://res.weread.qq.com/wrepub/a.png"/></body>'
        with tempfile.TemporaryDirectory() as td:
            directory, _ = self.make(Path(td), "legacy", raw)
            receipt = directory / "chapters/0001.bodies.json"
            proof = json.loads(receipt.read_bytes())
            proof.pop("image_bindings_sha256")
            receipt.write_text(json.dumps(proof), encoding="utf-8")
            epub = directory / "final/reading/book.epub"
            self.assertEqual(audit(directory, epub=epub)["status"], "FORMAT_AUDIT_PASS")
            (directory / "chapters/0001.partial.epub").unlink()
            report = audit(directory, epub=epub)
            self.assertEqual(report["source"]["unverified_image_bindings"], 1)
            self.assertEqual(report["status"], "FORMAT_AUDIT_REVIEW")

    def test_different_books_real_assemblies_and_damage_isolation(self):
        text = "<p>" + "合成正文" * 42 + "</p>"
        figure = '<div><figure><a><img src="https://res.weread.qq.com/wrepub/a.png"/></a></figure></div>'
        with tempfile.TemporaryDirectory() as td:
            a, report = self.make(Path(td)/"a", "alpha", '<body><div class="border">' + text +
                                  figure + '</div></body><body>' + figure + '</body>')
            self.assertEqual(len(report["source_bodies"]["image_only_parts"]), 2)
            self.assertEqual(report["format_audit"]["source"]["column_images"], 2)
            b, _ = self.make(Path(td)/"b", "beta", '<body>' + text + figure + '</body>')
            result = check_books([a, b])
            self.assertTrue(result["passed"], result)
            self.assertFalse(check_books([a, b], pdf=True)["passed"])
            for ext in ("md", "txt"):
                p = a / ("final/reading/book/fulltext." + ext)
                p.write_text(p.read_text("utf-8").replace("合成正文", "", 1), "utf-8")
            result = check_books([a, b])
            self.assertFalse(result["passed"])
            for fmt in ("md", "txt"):
                self.assertFalse(result["results"][0]["formats"][fmt])
            self.assertTrue(result["results"][1]["passed"])
