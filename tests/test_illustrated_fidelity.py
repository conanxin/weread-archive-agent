"""Synthetic source, interrupted checkpoint, title and panel regression cases."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import fitz

from test_bordered_chapters_and_plates import png
from test_chapter_worker import fixture_workspace, run
from test_reading_fidelity import MultiProvider
from tools.chapter_bodies import evidence, merge_bodies
from tools.format_audit import Chapter, check_pdf
from tools.heading_rules import reading_heading, split_plate
from tools.plate_layout import apply_plates
from tools.reading_toc import ReadingTOC
from tools.repair_epub_images import repair_epub_images


class MarkupTests(unittest.TestCase):
    def test_same_value_and_unreferenced_id(self):
        markup = ('<body><p id="a">甲</p><p id="a">乙</p>'
                  '<img alt="文字 id=\'a\'" src="A" data-w="10" data-w=\'10\''
                  ' data-ratio="0.3" data-ratio="0.3" data-w-new="3" data-w-new="3"/>'
                  '</body><body><p id="b">丙</p></body>')
        counts = {}
        clean, stats = merge_bodies(markup, repairs=counts)
        self.assertEqual(counts, {"renamed_ids": 1, "image_attributes": 3})
        self.assertEqual(stats[0]["images"], 1)
        self.assertEqual(clean, merge_bodies(markup)[0])
        self.assertEqual(clean, merge_bodies(clean)[0])
        tree = ET.fromstring(clean)
        self.assertEqual(tree.find(".//img").get("alt"), "文字 id='a'")
        ids = [node.get("id") for node in tree.iter("p")]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids[0], "a")
        self.assertEqual(evidence(clean)["text_sha256"], evidence(markup)["text_sha256"])
        conflict = markup.replace('id="b"', f'id="{ids[1]}"')
        self.assertIn(ids[1]+"-x", merge_bodies(conflict)[0])

    def test_duplicate_target_is_never_guessed(self):
        for link in ('<a href="#a"/>', '<a href="ch.xhtml#%61"/>',
                     '<p aria-labelledby="a b"/>', '<p style="fill:url(#a)"/>'):
            with self.subTest(link), self.assertRaisesRegex(ValueError, "BODY_DUPLICATE_ID_REFERENCED"):
                merge_bodies('<body><p id="a"/><p id="a"/>'+link+'</body>')

    def test_conflicting_image_or_ordinary_attribute_stops(self):
        for node in ('<img src="a" src="b"/>', '<img src="a" data-w="1" data-w="2"/>',
                     '<p class="same" class="same"/>', '<img id="c" id="c" src="a"/>'):
            with self.subTest(node), self.assertRaisesRegex(ValueError, "BODY_ATTRIBUTE_CONFLICT"):
                merge_bodies("<body>"+node+"</body>")

    def test_worker_reports_location_without_attribute_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            book, cat, db, cookie = fixture_workspace(Path(tmp))
            provider = MultiProvider()
            provider.markup = '<body>甲</body><body><img src="hidden" src="other"/></body>'
            result = run(provider, cat, db, cookie)
            self.assertEqual(result["failures"], [dict(ordinal=1, body=2,
                             tag_offset=provider.markup.index("<img"), reason_code="BODY_ATTRIBUTE_CONFLICT")])
            self.assertFalse((book/"chapters/0001.epub").exists())

    def test_retry_rechecks_raw_and_finished_boundaries(self):
        for damage in ("raw", "final", "receipt", "proof", "none"):
            with self.subTest(damage), tempfile.TemporaryDirectory() as tmp:
                book, cat, db, cookie = fixture_workspace(Path(tmp))
                provider = MultiProvider()
                provider.markup = ('<body><p>'+"合成正文"*45+'</p></body><body>'
                                   '<img src="https://res.weread.qq.com/wrepub/a.png"/></body>')

                def repair(src, dst, **kw):
                    return repair_epub_images(src, dst, downloader=lambda _: (png(), ".png", "image/png"))

                self.assertEqual(run(provider, cat, db, cookie, repairer=repair)["complete"], 1)
                final = book/"chapters/0001.epub"
                receipt = final.with_suffix(".bodies.json")
                if damage == "raw":
                    final.unlink()
                if damage in {"raw", "final"}:
                    target = final if damage == "final" else final.with_suffix(".partial.epub")
                    with ZipFile(target) as z:
                        files = {name: z.read(name) for name in z.namelist()}
                    name = "OEBPS/c1.xhtml"
                    files[name] = files[name].split(b'<div data-wr-body="2">')[0]+b"</body></html>"
                    with ZipFile(target, "w") as z:
                        for key, data in files.items():
                            z.writestr(key, data)
                if damage == "receipt":
                    receipt.unlink()
                if damage == "proof":
                    proof = json.loads(receipt.read_bytes())
                    proof["parts"].pop()
                    receipt.write_text(json.dumps(proof), encoding="utf-8")
                with closing(sqlite3.connect(db)) as conn:
                    conn.execute("UPDATE chapters SET state='PENDING' WHERE ordinal=1")
                    conn.commit()
                result = run(provider, cat, db, cookie, repairer=repair)
                if damage == "none":
                    self.assertEqual(result["complete"], 1)
                else:
                    self.assertEqual(result["complete"], 0, result)
                    self.assertEqual(result["failures"][0]["reason_code"],
                                     {"proof": "BODY_PART", "receipt": "MISSING_MULTI_BODY_RECEIPT"}
                                     .get(damage, "BODY_IMAGE_MISMATCH"))


class IllustratedLayout(unittest.TestCase):
    title = ('<p class="bleed-pic"><img src="top"/></p>'
             '<h1 class="thirdTitle center"><span id="a">一</span></h1>'
             '<h1 class="firstTitle sigil_not_in_toc"><span id="b">群山</span></h1>'
             '<p class="bleed-pic1"><img src="bottom"/></p>')
    panel = '<div class="qrbodyPic"><img src="a"/></div>'

    def test_anchored_lines_keep_both_spans_and_one_entry(self):
        body = "<body>"+self.title+'<div data-wr-body="2">导读</div></body>'
        markup = body.replace("<body>", "<body><h1>一 群山</h1>")
        self.assertEqual(reading_heading(markup, catalog_title="一 群山"), (body, "exact"))
        self.assertTrue(split_plate(ET.fromstring(body), "一 群山"))
        toc = ReadingTOC()
        output = toc.add(1, body, "一 群山")
        self.assertEqual(len(toc.links), 1)
        self.assertEqual(toc.fallback, [])
        self.assertIn('<span id="a">一</span>', output)
        self.assertIn('<span id="b">群山</span>', output)
        self.assertLess(output.index('src="top"'), output.index("群山"))

    def test_prose_notes_or_changed_text_prevent_removal(self):
        for variant in (self.title.replace("群山", "海"), self.title.replace("群山", ""),
                        self.title.replace('id="b"', 'class="note"'),
                        self.title.replace("</h1>", "</h1>夹文", 1),
                        self.title.replace("</p>", "图题</p>", 1)):
            markup = "<body><h1>一 群山</h1>"+variant+"</body>"
            self.assertEqual(reading_heading(markup, catalog_title="一 群山")[0], markup)

    def test_adjacent_only_and_same_size(self):
        panel = self.panel
        images = {"a": png(800, 130), "b": png(700, 120), "c": png(800, 220), "d": png(60, 10)}
        for gap in ("正文", "<p>题注</p>", '<div data-wr-body="2"/>',
                    panel.replace("qrbodyPic", "qrbodyPic force-page-break"),
                    panel.replace("/>", "/>正文"), panel.replace("/>", ' class="s-pic"/>')):
            text = "<body>"+panel+gap+panel+"</body>"
            self.assertEqual(apply_plates(text, "卷", images.get), (text, 0))
        for src in "bcd":
            text = "<body>"+panel+panel.replace('"a"', f'"{src}"')+"</body>"
            self.assertEqual(apply_plates(text, "卷", images.get), (text, 0))

    def test_height_budget_and_preserved_references(self):
        groups = []
        text = "<body>"+self.panel*9+"</body>"
        edited, count = apply_plates(text, "卷", lambda _: png(800, 130), scrolls=groups)
        self.assertEqual(count, 0)
        self.assertEqual(groups, [list(range(7)), [7, 8]])
        self.assertEqual(len(ET.fromstring(edited).findall(".//img")), 9)
        self.assertEqual(edited.count('class="wr-scroll"'), 2)
        self.assertEqual(apply_plates(edited, "卷", lambda _: png(800, 130))[0], edited)

    def test_pdf_split_detected_even_when_all_pixels_pass(self):
        image = png(800, 130)
        chapter = Chapter(3, images=[("pic", 0), ("pic", 0)], scrolls=[[0, 1]])
        with tempfile.TemporaryDirectory() as tmp:
            for split in (False, True):
                path = Path(tmp)/f"{split}.pdf"
                with fitz.open() as doc:
                    page = doc.new_page()
                    page.insert_image((10, 10, 410, 75), stream=image)
                    if split:
                        page = doc.new_page()
                    page.insert_image((10, 80, 410, 145), stream=image)
                    doc.save(path)
                issues, report = check_pdf(path, [chapter], {"pic": (image, "p.png")})
                self.assertEqual(report["aspect_checked"], 2)
                self.assertEqual(issues, {"split_scroll": [{"ordinal": 3, "pages": [1, 2]}]} if split else {})
