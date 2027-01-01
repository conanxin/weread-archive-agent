"""Synthetic cross-book checks. No private catalog or network is required."""
import io
from itertools import count
import unittest
from zipfile import ZipFile

from tools.cached_source_parity import BodyReader, read_body
from tools.format_audit import observe, xml_body, text_differences
from tools.heading_rules import reading_heading
from tools.reading_toc import ReadingTOC


def positions(markup):
    return [row["offset"] for row in read_body("<body>" + markup + "</body>").images]


class ImagePositions(unittest.TestCase):
    def test_paths_attributes_and_line_wrap_are_invisible(self):
        a = '甲<img src="a"/>乙<img src="a"/>'
        b = '<div>\n甲   \n<img alt="" src="../long/different.jpg"/>\n乙\n<img src="b"/></div>'
        self.assertEqual(positions(a), [1, 2])
        self.assertEqual(positions(a), positions(b))

    def test_moved_one_character_across_newline(self):
        self.assertEqual(positions('前\n<img src="a"/>后'), [1])
        self.assertEqual(positions('前后\n<img src="a"/>'), [2])

    def test_repeated_with_no_text_and_hidden_text(self):
        self.assertEqual(positions('<img src="x"/><script>hidden</script><img src="x"/>'), [0, 0])

    def test_streaming_normalization(self):
        parser = BodyReader()
        for part in ("<body>e", "<b>\u0301</b> &amp;", '<img src="x"/>', '二<img src="y"/></body>'):
            parser.feed(part)
        parser.close()
        self.assertEqual([r["offset"] for r in parser.images], [2, 3])

    def test_unchanged_image_when_paragraph_is_reformatted(self):
        self.assertEqual(positions('<p>甲乙</p><img src="x"/>'),
                         positions('甲\n<span>乙</span><img src="y"/>'))


class BookShapes(unittest.TestCase):
    split = ('<p class="bleed-pic"><img src="a"/></p>'
             '<h1 id="main" class="firstTitle sigil_not_in_toc">山</h1>'
             '<p class="bleed-pic1"><img src="b"/></p>'
             '<h1 id="sub" class="title">河</h1>')

    def apply(self, fragment, title="山河"):
        raw = f"<body><h1>山 河</h1>{fragment}</body>"
        return raw, reading_heading(raw, catalog_title=title)

    def test_two_plates_preserve_nodes_and_link(self):
        raw, (clean, reason) = self.apply(self.split)
        self.assertEqual(reason, "exact")
        self.assertEqual(clean, "<body>" + self.split + "</body>")
        self.assertEqual(positions(self.split), [0, 1])
        toc = ReadingTOC()
        self.assertEqual(toc.add(1, clean, "山河"), clean)
        self.assertEqual(toc.links, [(1, "山河", "text/chapter_0001.xhtml#main")])
        self.assertFalse(toc.fallback)

    def test_never_remove_unproven_title(self):
        for variant in (self.split.replace("河", "川"), self.split.replace("河", ""),
                        self.split.replace('src="a"', 'src=""'),
                        self.split.replace("</p>", "图注</p>", 1),
                        self.split.replace("</h1>", "</h1>正文", 1),
                        self.split.replace("bleed-pic1", "bodyPic"),
                        self.split.replace("山", "<span>山</span>")):
            with self.subTest(variant=variant):
                raw, (clean, _) = self.apply(variant)
                self.assertEqual(raw, clean)
        raw, (clean, _) = self.apply(self.split, "山")
        self.assertEqual(raw, clean)

    def test_sibling_book_styles_do_not_leak(self):
        for suffix in ("", " sigil_not_in_toc"):
            group = ('<div class="textborder"><h2 class="fourthTitle title-l">山</h2>'
                     f'<h2 class="secondTitle{suffix}">河</h2></div>')
            _, (clean, reason) = self.apply(group)
            self.assertEqual(reason, "exact")
            toc = ReadingTOC()
            toc.add(1, clean, "山河")
            self.assertEqual([x[1] for x in toc.links], ["山河"])
            mixed = group.replace("</div>", "<p>正文</p></div>")
            raw, (clean, _) = self.apply(mixed)
            self.assertEqual(raw, clean)

    def test_single_plate_still_supported(self):
        plate = '<p class="bleed-pic"><img src="a"/></p><h1 class="firstTitle">山河</h1>'
        self.assertEqual(self.apply(plate)[1], ("<body>"+plate+"</body>", "exact"))

    def test_cross_book_glyph_numbers_and_indexed_filename(self):
        with ZipFile(io.BytesIO(), "w") as z:
            z.writestr("pic.png", b"fixture")
            body = xml_body('<html><body><p>甲<img class="h-pic" src="pic.png"/>乙</p></body></html>')
            for _ in range(2):
                seq = count(1)
                parts = [observe(z, "ch.xhtml", body, i, labels={}, assets={}, glyph_ids=seq)
                         for i in (1, 2)]
                self.assertEqual(parts[0].txt, "甲[待核字图0001]乙")
                self.assertEqual(parts[1].txt, "甲[待核字图0002]乙")
                self.assertTrue(text_differences(parts, parts[0].txt * 2, "txt"))
            indexed = observe(z, "ch.xhtml", body, 1, labels={}, assets={}, indexed=True)
            self.assertEqual(indexed.txt, "甲〔图0000.png〕乙")

    def test_verified_glyph_and_unverified_glyph(self):
        group = ('<div class="border"><h2 class="fourthTitle title-l">一</h2>'
                 '<h2 class="secondTitle">石<img class="s-pic" src="g.png"/></h2>'
                 '<h2 class="title">——印</h2></div>')
        title = "一 石（缶霝）——印"
        for glyphs, fallback in [({}, [1]), ({"g.png": "甲"}, [1]), ({"g.png": "𦉢"}, [])]:
            toc = ReadingTOC()
            result = toc.add(1, "<body>"+group+"</body>", title, glyphs=glyphs)
            self.assertEqual(toc.fallback, fallback)
            self.assertEqual([r[1] for r in toc.links], [title])
            self.assertIn('src="g.png"', result)

    def test_duplicate_heading_in_indexed_text_is_not_ignored(self):
        from tools.format_audit import Chapter, check_plain
        chapter = Chapter(4, txt="短序正文", md="短序正文")
        for kind in ("txt", "md"):
            self.assertEqual(check_plain("短序短序正文", [chapter], kind, True), {"first_mismatch": 4})

    def test_diagram_and_missing_marker(self):
        from hashlib import sha256
        with ZipFile(io.BytesIO(), "w") as z:
            z.writestr("a.png", b"figure")
            key = sha256(b"figure").hexdigest()
            body = xml_body('<html><body><img src="a.png" class="h-pic"/></body></html>')
            item = observe(z, "c.xhtml", body, 1, labels={}, assets={}, glyph_ids=count(1),
                           preserve={key: "diagram"})
            self.assertEqual(item.txt, "[示意图0001]")
            self.assertEqual(text_differences([item], "", "txt"), {"first_mismatch": 1})


class LocalBookSuite(unittest.TestCase):
    def test_edition_must_be_one_directory(self):
        from tools.cross_book_regression import check_books
        for name in ("", ".", "..", "../other", "dir/child", "D:\\tmp"):
            with self.assertRaisesRegex(ValueError, "INVALID_EDITION"):
                check_books([], edition=name)

    def test_index_detects_reordered_links_and_wrong_bytes(self):
        from pathlib import Path
        from hashlib import sha256
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools import cross_book_regression as suite
        from tools.illustration_index import IllustrationIndex
        doc = '<html><body><div><img src="a"/><img src="b"/></div></body></html>'
        with TemporaryDirectory() as tmp, patch.object(suite, "documents", return_value=[("doc", doc)]):
            base = Path(tmp)
            output = base / "book"
            (output / "images").mkdir(parents=True)
            assets = {}
            with ZipFile(base / "book.epub", "w") as z:
                for name in ("a", "b"):
                    z.writestr(name, name.encode())
                    assets[sha256(name.encode()).digest()] = "images/" + name
                    (output / "images" / name).write_bytes(name.encode())
            index = IllustrationIndex("<nav/>")
            index.add(1, doc, list(assets.values()), [])
            html = Path(index.write(output, "", assets)["html"])
            self.assertEqual(suite.check_index(base)["references"], 2)
            original = html.read_text(encoding="utf-8")
            html.write_text(original.replace("images/a", "images/b"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "INDEX_LINK_MISMATCH"):
                suite.check_index(base)
            html.write_text(original, encoding="utf-8")
            (output / "images/a").write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "INDEX_ASSET_MISMATCH"):
                suite.check_index(base)

    def test_distinct_books_required_and_failures_do_not_stop_the_batch(self):
        from pathlib import Path
        import json
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools import cross_book_regression as suite
        parity = dict(chapters_expected=2, image_reference_pairs_checked=3,
                      issue_codes={}, status=suite.PASS)
        report = dict(status="FORMAT_AUDIT_PASS", formats={k: {"ok": True} for k in ("md", "epub", "txt")})
        with TemporaryDirectory() as folder, patch.object(suite, "audit", return_value=report), \
                patch.object(suite, "verify_cached_source", return_value=parity):
            a, b = Path(folder)/"a", Path(folder)/"b"
            for directory in [a, b]:
                directory.mkdir()
                (directory/"catalog.json").write_text(json.dumps({"book": {"reader_id": directory.name}}))
            self.assertFalse(suite.check_books([a, b])["passed"])
            report["formats"]["epub"]["navigation"] = {"verified": True}
            report["formats"]["epub"]["image_only"] = {"expected": 1, "matched": 0}
            report["source"] = {"image_only_continuations": 1}
            self.assertFalse(suite.check_books([a, b])["passed"])
            report["formats"]["epub"]["image_only"]["matched"] = 1
            self.assertTrue(suite.check_books([a, b])["passed"])
            self.assertTrue(suite.check_books([a, b], edition="trial")["passed"])
            self.assertEqual(suite.verify_cached_source.call_args.args[1], b / "final/trial/book.epub")
            self.assertFalse(suite.check_books([a, a])["passed"])
            result = suite.check_books([a, a/"missing", b])
            self.assertFalse(result["passed"])
            self.assertTrue(result["results"][-1]["passed"])
            self.assertNotIn(folder, str(result))
            for directory in [a, b]:
                (directory/"catalog.json").write_text(json.dumps(
                    {"book": {"formal_book_id": "same", "reader_id": directory.name}}))
            self.assertFalse(suite.check_books([a, b])["passed"])
