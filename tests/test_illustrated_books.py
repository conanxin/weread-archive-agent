"""Generated fixtures only. No network, account, font or source book is needed."""
from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from zipfile import ZipFile

import wereadlab as app
from test_chapter_worker import FixtureProvider, fixture_workspace, run
from test_wereadlab import make_book
from tools.book_assembly import assemble_book
from tools.cached_source_parity import read_body
from tools.glyph_candidates import review
from tools.heading_rules import dedupe_with_policy, reading_heading
from tools.image_refs import image_dimensions, xml_images
from tools.inline_glyphs import GlyphIndex, inline_candidate
from tools.pdf_images import check_conversion, check_images
from tools.reading_toc import ReadingTOC


class HeadingTests(unittest.TestCase):
    def test_only_reading_removes_plain_prefix_and_keeps_anchor(self):
        toc = ReadingTOC()
        toc.add(1, "<body><h1>卷</h1></body>", "卷")
        for i, attrs in enumerate(('class="secondTitle-1" id="inner"',
                                   "id='inner' class='secondTitle-1'", 'id="inner"'), 2):
            body = f'<h2 {attrs}>甲 乙</h2><p>甲乙</p></body>'
            raw = "<body><h1>甲乙</h1>" + body
            self.assertEqual(dedupe_with_policy(raw, catalog_title="甲乙", policy="v13"), (raw, False))
            got, reason = reading_heading(raw, catalog_title="甲乙")
            self.assertEqual((got, reason), ("<body>" + body, "exact"))
            self.assertEqual(toc.add(i, got, "甲乙"), got)
            self.assertTrue(toc.links[-1][2].endswith("#inner"))
        self.assertEqual([x[0] for x in toc.links], [1, 2, 2, 2])

    def test_projections_do_not_modify_notes(self):
        note = '<span class="weread-note-marker">〔注：原注〕</span>'
        heading = '<h2 id="t" class="secondTitle-1">甲' + note + '</h2>'
        got = reading_heading('<body><h1>甲</h1>' + heading + '</body>', catalog_title="甲")
        self.assertEqual(got, ("<body>" + heading + "</body>", "annotated"))

    def test_ambiguous_pairs_remain(self):
        for after in ('<h2 id="k">甲乙</h2>', '<h2 id="k">甲<img src="x"/></h2>',
                      '<h2 id="k" class="other">甲</h2>', '<h2 id="">甲</h2>',
                      '<h2 id="k" title="乙">甲</h2>', '<p>题记</p><h2 id="k">甲</h2>'):
            raw = '<body><h1>甲</h1>' + after + '</body>'
            self.assertEqual(reading_heading(raw, catalog_title="甲")[0], raw)
        raw = '<body><h1>甲</h1><h2 id="k">甲</h2></body>'
        self.assertEqual(reading_heading(raw, catalog_title="乙")[0], raw)


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ep = self.root / "book.epub"


class NestedTests(Temp):
    def test_order_across_namespaces_depth_and_repetitions(self):
        inner = ('<div><a><img src="images/a.jpg"/></a><span>'
                 '<svg:svg xmlns:svg="http://www.w3.org/2000/svg" '
                 'xmlns:xlink="http://www.w3.org/1999/xlink">'
                 '<svg:g><svg:image xlink:href="images/a.jpg"/></svg:g>'
                 '</svg:svg></span></div>')
        make_book(self.ep, extra_images=inner)
        result = app.inspect_epub(self.ep)
        self.assertEqual((result["xml_checked"], result["image_references"]), (1, 3))
        self.assertFalse(result["image_scan_mismatches"])
        result = app.markdown_from_epub(self.ep, self.root)
        self.assertEqual((result["images"], result["non_glyph_references"]), (1, 3))

    def test_deeply_nested_images_do_not_depend_on_recursion_limit(self):
        self.assertEqual(xml_images('<div>' * 1100 + '<img src="f"/>' + '</div>' * 1100), ["f"])

    def test_xml_independent_of_stream_and_named_entities(self):
        raw = ('<body>&nbsp;<p><a><img src="a"/></a></p><svg><image href="b"/></svg>'
               '<span><img src="a"/></span><!--<img src="x"/>--></body>')
        self.assertEqual(xml_images(raw), ["a", "b", "a"])
        self.assertEqual([i["src"] for i in read_body(raw).images], ["a", "b", "a"])
        self.assertIsNone(xml_images("<p><img>"))

    def test_independent_xml_catches_zero_against_zero(self):
        make_book(self.ep)
        with mock.patch.object(app, "is_image", return_value=False):
            result = app.inspect_epub(self.ep)
            self.assertEqual(result["status"], "STRUCTURE_INCOMPLETE")
            self.assertEqual(result["image_scan_mismatches"], [1])
            with self.assertRaisesRegex(ValueError, "IMAGE_TRAVERSAL"):
                app.markdown_from_epub(self.ep, self.root)

    def test_missing_source_and_missing_nested_file_are_not_silent(self):
        make_book(self.ep, extra_images='<p><span><img/><img src="lost.png"/></span></p>')
        r = app.inspect_epub(self.ep)
        self.assertEqual(r["status"], "STRUCTURE_INCOMPLETE")
        self.assertEqual(r["broken_image_references"], 2)

    def test_provider_drops_one_nested_image_in_single_body(self):
        class Lossy(FixtureProvider):
            def fetch_chapter(self, client, **kwargs):
                return "合成", '<body><p>甲<span><img src="one.png"/></span></p></body>', "", []
        root, cat, db, cookie = fixture_workspace(self.root)
        report = run(Lossy(), cat, db, cookie, limit=1)
        self.assertEqual(report["failures"][0]["reason_code"], "BODY_IMAGE_MISMATCH")
        self.assertFalse((root/"chapters/0001.epub").exists())

    def test_legacy_receipt_shortfall_blocks_assembly(self):
        root, cat, db, cookie = fixture_workspace(self.root)
        run(FixtureProvider(), cat, db, cookie, limit=2)
        receipt = root/"chapters/0001.bodies.json"
        receipt.write_text('{"bodies":[{"images":1,"note_characters":0}]}')
        with self.assertRaisesRegex(ValueError, "IMAGE_COUNT_SHORTFALL"):
            assemble_book(db_path=db, catalog_path=cat, output=self.ep, inspector=app.inspect_epub)
        self.assertFalse(self.ep.exists())


class GlyphTests(Temp):
    def test_h_pic_and_caption_context(self):
        tag = '<img class="h-pic" src="t.png"/>'
        index = GlyphIndex({})
        writer = app.MarkdownWriter("c.xhtml", {"t.png"}, {}, glyphs=index, read_image=lambda _: b"x")
        writer.feed('<body><div class="qrbodyPic">' + tag + '<p class="imgdescript">'
                    '<span>甲' + tag + '乙</span></p></div></body>')
        self.assertEqual(len(index.rows), 1)
        self.assertEqual(index.rows[0]["image_index"], 2)
        self.assertEqual(index.rows[0]["detected_by"], "h-pic")

    def test_dimension_trumps_class_style_and_alt(self):
        header = b"GIF89a" + (24).to_bytes(2, "little") + (800).to_bytes(2, "little")
        for attrs in ({"class": "s-pic"}, {"class": "h-pic"}, {"class": "inline"},
                      {"style": "width:1em", "alt": "字"}):
            self.assertFalse(inline_candidate(attrs, inside_text=True, header=header))
        self.assertFalse(inline_candidate({"class": "h-pic icon"}))

    def test_progressive_jpeg_and_leading_inline(self):
        header = (b"\xff\xd8\xff\xe1\0\x06abcd\xff\xc2\0\x0b\x08\0\x21\0\x23\x01\x01\x11\0")
        self.assertEqual(image_dimensions(header), (35, 33))
        self.assertIsNone(image_dimensions(header[:12]))
        tag = '<img class="inline" src="a.bin"/>'
        index = GlyphIndex({})
        writer = app.MarkdownWriter("c.xhtml", {"a.bin"}, {}, glyphs=index,
                                    prefix=lambda _: header, read_image=lambda _: header)
        writer.feed('<body><p>' + tag + '</p><p>' + tag + '<em>文</em></p></body>')
        self.assertEqual([row["image_index"] for row in index.rows], [2])
        self.assertEqual(index.rows[0]["detected_by"], "inline")

    def test_wide_inline_is_reviewed_not_guessed_from_alt(self):
        raw = b"GIF89a" + bytes((90, 0, 27, 0))
        index = GlyphIndex({})
        index.record(1, 1, {"class": "inline", "alt": "甲"}, raw, "images/1.gif")
        summary = index.finish(self.root)
        self.assertEqual((summary["possible_compounds"], summary["pending"]), (1, 1))
        self.assertIsNone(index.rows[0]["character"])
        (self.root / "images").mkdir(exist_ok=True)
        (self.root / "images" / "1.gif").write_bytes(raw)
        results = review(self.root / "glyphs.json", [])
        self.assertEqual((results["unique_unresolved"], results["skipped_compounds"]), (1, 1))
        self.assertEqual(results["candidates"], {})


@unittest.skipUnless(importlib.util.find_spec("fitz") and importlib.util.find_spec("PIL"),
                     "PyMuPDF and Pillow required")
class PdfTests(Temp):
    def setUp(self):
        super().setUp()
        self.pdf = self.root / "source.pdf"
        self.out = self.root / "restored.pdf"

    def pic(self, color="navy", fmt="JPEG", size=(40, 32), quality=90):
        from PIL import Image
        im = Image.new("RGBA" if fmt == "PNG" else "RGB", size, color)
        buf = io.BytesIO()
        im.save(buf, format=fmt, quality=quality)
        return buf.getvalue()

    def pair(self, sources, draws):
        import fitz
        make_book(self.ep, broken=True)
        with ZipFile(self.ep) as z:
            data = {n: z.read(n) for n in z.namelist()}
        tags = ""
        for i, raw in enumerate(sources):
            name = f"images/{i}.bin"
            data["OEBPS/" + name] = raw
            tags += f'<div><span><img src="{name}"/></span></div>'
        data["OEBPS/c1.xhtml"] = f'<html><body>{tags}</body></html>'.encode()
        with ZipFile(self.ep, "w") as z:
            for name, value in data.items():
                z.writestr(name, value)
        with fitz.open() as doc:
            page = doc.new_page()
            for n, raw in enumerate(draws):
                page.insert_image(fitz.Rect(10, 10+n*50, 70, 50+n*50), stream=raw)
            doc.save(self.pdf)

    def test_repeated_jpeg_occurrences_not_resources(self):
        raw = self.pic()
        self.pair([raw, raw], [raw, raw])
        r = check_images(self.ep, self.pdf, self.out)
        self.assertEqual((r["status"], r["jpeg_exact"]), ("PDF_IMAGES_EXACT", 2))
        self.assertFalse(self.out.exists())

    def test_correct_bytes_wrong_ratio_only_one_repeated_draw(self):
        import fitz
        raw = self.pic(size=(65, 63))
        self.pair([raw, raw], [raw, raw])
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((15, 25), "unchanged")
            ref = page.insert_image((10, 50, 75, 113), stream=raw)
            page.insert_image((10, 150, 75, 215), xref=ref, keep_proportion=False)
            doc.save(self.pdf)
        original = self.pdf.read_bytes()
        issues = check_images(self.ep, self.pdf)
        self.assertEqual(issues["jpeg_exact"], 2)
        self.assertEqual(issues["issue_codes"], {"ASPECT_RATIO_MISMATCH": 1})
        self.assertEqual(issues["examples"][0]["image_index"], 2)
        restored = check_images(self.ep, self.pdf, self.out)
        self.assertEqual(restored["status"], "PDF_IMAGES_RESTORED", restored)
        self.assertEqual(restored["restored_drawings"], 1)
        self.assertEqual(restored["restored_objects"], 0)
        self.assertEqual(restored["restored_pages"], [1])
        self.assertEqual(original, self.pdf.read_bytes())
        with fitz.open(self.out) as doc:
            self.assertEqual(doc[0].get_text().strip(), "unchanged")
            self.assertEqual([i["bbox"] for i in doc[0].get_image_info()],
                             [(10, 50, 75, 113), (10, 151, 75, 214)])

    def test_rotated_draw_axes_and_tolerance(self):
        import fitz
        raw = self.pic(size=(100, 50))
        self.pair([raw, raw], [raw, raw])
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_image((5, 5, 55, 105), stream=raw, rotate=90)
            page.insert_image((12, 110, 115, 160), stream=raw, keep_proportion=False)
            doc.save(self.pdf)
        report = check_images(self.ep, self.pdf)
        self.assertEqual(report["status"], "PDF_IMAGES_EXACT", report)
        self.assertEqual(report["aspect_checked"], 2)

    def test_shared_page_stream_never_rewritten(self):
        import fitz
        raw = self.pic()
        self.pair([raw, raw], [raw, raw])
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_image((5, 5, 100, 100), stream=raw, keep_proportion=False)
            doc.copy_page(0)
            doc.save(self.pdf)
        report = check_images(self.ep, self.pdf, self.out)
        self.assertEqual(report["issue_codes"], {"ASPECT_RATIO_MISMATCH": 2})
        self.assertEqual(report["geometry_repair"], "UNSAFE_OR_AMBIGUOUS_DRAW")
        self.assertFalse(self.out.exists())

    def test_reencoded_changed_bytes_repaired_in_separate_output(self):
        raw, changed = self.pic(), self.pic(quality=78)
        self.pair([raw], [changed])
        old = hashlib.sha256(self.pdf.read_bytes()).digest()
        self.assertEqual(check_images(self.ep, self.pdf)["status"], "PDF_IMAGES_REVIEW")
        self.assertEqual(check_conversion(self.ep, self.pdf)["status"], "PDF_IMAGES_REVIEW")
        result = check_images(self.ep, self.pdf, self.out)
        self.assertEqual(result["status"], "PDF_IMAGES_RESTORED", result)
        self.assertEqual(check_images(self.ep, self.out)["jpeg_exact"], 1)
        self.assertEqual(hashlib.sha256(self.pdf.read_bytes()).digest(), old)

    def test_same_size_siblings_allow_unique_match_only(self):
        self.pair([self.pic("navy"), self.pic("red")],
                  [self.pic("navy", quality=78), self.pic("red", quality=78)])
        result = check_images(self.ep, self.pdf, self.out)
        self.assertEqual(result["restored_objects"], 2, result)

    def test_two_near_twins_cannot_be_distinguished(self):
        self.pair([self.pic(), self.pic(quality=81)], [self.pic(quality=77), self.pic(quality=72)])
        self.assertEqual(check_images(self.ep, self.pdf, self.out)["status"], "PDF_IMAGES_REVIEW")
        self.assertFalse(self.out.exists())

    def test_same_size_swapped_plates_block_repair(self):
        x, y = self.pic("navy"), self.pic("red")
        self.pair([x, y], [y, x])
        self.assertEqual(check_images(self.ep, self.pdf, self.out)["status"], "PDF_IMAGES_REVIEW")
        self.assertFalse(self.out.exists())

    def test_missing_picture_does_not_publish_partial_repairs(self):
        self.pair([self.pic(), self.pic("red")], [self.pic(quality=77)])
        self.assertIn("COUNT_MISMATCH", check_images(self.ep, self.pdf, self.out)["issue_codes"])
        self.assertFalse(self.out.exists())

    def test_alpha_change_is_not_color_rounding(self):
        self.pair([self.pic((0, 0, 0, 128), "PNG")], [self.pic((0, 0, 0, 64), "PNG")])
        r = check_images(self.ep, self.pdf, self.out)
        self.assertIn("PIXELS_OR_ALPHA_DIFFER", r["issue_codes"])
        self.assertFalse(self.out.exists())

    def test_visible_equivalent_rgb_is_restored_without_changing_alpha(self):
        self.pair([self.pic((44, 44, 44, 10), "PNG")], [self.pic((45, 45, 45, 10), "PNG")])
        r = check_conversion(self.ep, self.pdf)
        self.assertEqual(r["status"], "PDF_IMAGES_RESTORED", r)
        self.assertEqual(check_images(self.ep, self.pdf)["pixels_and_alpha_exact"], 1)

    def test_size_and_output_collision(self):
        self.pair([self.pic()], [self.pic(size=(41, 32))])
        self.out.write_bytes(b"untouched")
        self.assertIn("DIMENSION_MISMATCH", check_images(self.ep, self.pdf)["issue_codes"])
        self.assertEqual(check_images(self.ep, self.pdf, self.out)["status"], "PDF_IMAGES_ERROR")
        self.assertEqual(self.out.read_bytes(), b"untouched")

    def test_bad_input_cli_is_structured(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = app.main(["pdf-images", str(self.ep), str(self.pdf), "--json"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "PDF_IMAGES_ERROR")
