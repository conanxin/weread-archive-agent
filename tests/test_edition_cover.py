"""Synthetic public metadata and immutable chapter receipts, offline."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_chapter_worker import fixture_workspace, run, FixtureProvider
from tools.edition_cover import compare, metadata, discover, cached_edition, isbn13
from tools.preassembly_risk_audit import audit_book
from tools.source_parity_audit import compare_xhtml


def image(w, h, color="blue"):
    from PIL import Image
    data = BytesIO()
    Image.new("RGB", (w, h), color).save(data, "PNG")
    return data.getvalue()


class EditionTests(TestCase):
    info = dict(title="Fixture", author="A", publisher="Press", isbn="9780306406157", year="2020")

    def page(self, **changes):
        obj = {"@type": "Book", "name": "Fixture", "author": {"name": "A"},
               "publisher": "Press", "isbn": "978-0-306-40615-7", "datePublished": "2020-01",
               "image": "/art.png"}
        obj.update(changes)
        return '<script type="application/ld+json">' + json.dumps(obj) + '</script>'

    def test_isbn_and_edition(self):
        with self.assertRaises(ValueError):
            isbn13("9780306406156")
        url = "https://press.example/item"
        self.assertEqual(metadata(url, self.page(), self.info), "https://press.example/art.png")
        for changes in [dict(author="Other"), dict(isbn="9783161484100"), dict(publisher="Other"),
                        dict(datePublished="2021"), dict(image="https://other.example/a")]:
            with self.assertRaises(ValueError):
                metadata(url, self.page(**changes), self.info)

    def test_reject_product_or_wrong_artwork(self):
        ref = image(100, 150)
        self.assertEqual(compare(ref, image(500, 500)), "ASPECT_MISMATCH")
        self.assertEqual(compare(ref, image(200, 300, "red")), "ARTWORK_REVIEW")
        self.assertEqual(compare(ref, image(101, 149)), "NOT_LARGER")

    def test_failure_fallback_and_cache_binding(self):
        def get(url, referer=None):
            if "press.example" not in url:
                raise OSError
            if referer:
                return url, image(200, 300)
            self.assertIn(self.info["isbn"], url)
            return url, self.page()

        with TemporaryDirectory() as tmp, patch("tools.edition_cover.edition", return_value=self.info):
            root = Path(tmp)
            ref = root / "cover.png"
            ref.write_bytes(image(100, 150))
            catalog = root / "catalog.json"
            catalog.write_bytes(b"first")
            report = discover(root, {}, ref, ["https://press.example/{isbn}"], get=get)
            self.assertEqual(report["status"], "EDITION_CACHED")
            self.assertEqual(cached_edition(root).read_bytes(), image(200, 300))
            self.assertEqual(discover(root, {}, ref, get=get)["status"], "KEPT_CURRENT")
            catalog.write_bytes(b"other")
            self.assertIsNone(cached_edition(root))

    def test_txt_heading_does_not_turn_difference_into_exact(self):
        check = compare_xhtml("<body>text</body>", "<body>版权信息text</body>")
        self.assertTrue(check["copyright_heading_only"])
        self.assertFalse(check["exact"])

    def test_copyright_evidence_requires_both_hashes(self):
        from tools.checkpoint_queue import init_queue
        with TemporaryDirectory() as tmp:
            root, catalog, db, cookie = fixture_workspace(Path(tmp))
            payload = json.loads(catalog.read_bytes())
            provider = FixtureProvider()
            provider.chapters[0]["title"] = payload["chapters"][0]["title"] = "版权信息"
            catalog.write_text(json.dumps(payload), encoding="utf-8")
            db.unlink()
            init_queue(catalog, db)
            run(provider, catalog, db, cookie, limit=1)
            self.assertEqual(audit_book(root)["risk_chapters_count"], 1)
            receipt = root / "final/copyright-parity.json"
            receipt.parent.mkdir(exist_ok=True)
            row = dict(ordinal=1, mode="epub", status="SOURCE_TEXT_EXACT_AFTER_DEFINED_NORMALIZATION",
                       exact=True, source_kind="live_authenticated_same_upstream",
                       source_characters=10, artifact_characters=10,
                       catalog_sha256=sha256(catalog.read_bytes()).hexdigest(),
                       artifact_sha256=sha256((root/"chapters/0001.epub").read_bytes()).hexdigest())
            for changes in [{}, {"catalog_sha256": "bad"}, {"artifact_sha256": "bad"}, {"mode": "txt"}]:
                receipt.write_text(json.dumps(dict(results=[dict(row, **changes)])), encoding="utf-8")
                self.assertEqual(audit_book(root)["risk_chapters_count"], int(bool(changes)))

    def test_douban_separate_fields_and_subtitle(self):
        info = dict(self.info, title="Fixture：Volume", author="Ann Bob")
        data = ('<div id="mainpic"><a title="Fixture" href="/art"></a></div>'
                '<div id="info">作者:\nAnn / Bob<br>译者:Other<br>出版社:\nPress<br>'
                '出品方:Label<br>出版时间:2020-01<br>ISBN:9780306406157</div>')
        url = "https://book.douban.com/"
        self.assertEqual(metadata(url, data, info), url+"art")
        for part in ["Bob", "Press", "2020", info["isbn"], "Fixture"]:
            with self.subTest(part=part), self.assertRaises(ValueError):
                metadata(url, data.replace(part, part+"9"), info)

    def test_legacy_image_repetitions(self):
        from tools.chapter_bodies import legacy_image_markup, split_written
        good = '<html><body><p><img data-w="72" src="a" data-w="72"/></p></body></html>'
        clean, count = legacy_image_markup(good)
        self.assertEqual(count, 1)
        self.assertEqual(clean, good.replace(' data-w="72"/>', '/>'))
        self.assertEqual(split_written(clean), split_written(good))
        with self.assertRaises(ValueError):
            legacy_image_markup(good.replace('72', '73', 1))

    def test_copyright_spacing_and_missing_number(self):
        from tools.edition_cover import edition
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"catalog.json").write_text(json.dumps(dict(chapters=[
                dict(title="版权页", selected_for_export=True)])))
            h = "<body><p>作者：Ann，Bob</p><p>书名：Fixture</p><p>出版社：Press</p><p>出版时间：2020</p>"
            with patch("tools.edition_cover._chapter_xhtml", return_value=h+"</body>"):
                with self.assertRaisesRegex(ValueError, "ISBN_MISSING"):
                    edition(root, self.info)
            with patch("tools.edition_cover._chapter_xhtml", return_value=h+"<p>ISBN：9780306406157</p></body>"):
                result = edition(root, dict(self.info, author="Ann Bob "))
                self.assertEqual(result["isbn"], self.info["isbn"])
