"""Synthetic cold starts only. No network or saved search results."""
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
from tools.cover_search import parse_results
from tools.dangdang_cover import CLOUD
from tools.edition_cover import discover
from tools.make_book import make_book


def image(size):
    data = BytesIO()
    Image.new("RGB", size, "blue").save(data, format="PNG")
    return data.getvalue()


class ColdStart(TestCase):
    info = dict(title="Example", author="Author", publisher="Press", isbn="9780306406157", year="2023")

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "catalog.json").write_text(json.dumps({"book":{"reader_id":"a"*30}}))
        self.ref = self.root / "ref.png"
        self.ref.write_bytes(image((100, 150)))

    def test_public_search_only_returns_matching_official_urls(self):
        body = ("Title: Example - Author\nURL: https://e.dangdang.com/products/1900000001.html\n"
                "Text: https://e.dangdang.com/products/1900000002.html\n"
                "Title: Other\nURL: https://e.dangdang.com/products/1900000003.html\n"
                "Title: Example\nURL: https://unrelated.example/products/1900000004.html")
        msg = json.dumps({"result":{"content":[{"text":body}]}}).encode()
        for raw in (msg, b"event: message\r\ndata: "+msg+b"\r\n\r\n"):
            self.assertEqual(parse_results(raw, "Example"), [CLOUD+"1900000001.html"])
        with self.assertRaises(ValueError):
            parse_results(b'{"error":{}}', "Example")

    def get(self, url, referer=None):
        if url.startswith(CLOUD):
            isbn = self.info["isbn"] if url.endswith("2.html") else "9783161484100"
            return url, (f'<meta charset="utf-8"><li>ISBN：{isbn}</li><li>出版时间：2023</li>'
                         '<div class="book_info"><div class="left_autor_block"><em>Author</em></div></div>'
                         '<span class="publish_value">Press</span>'
                         '<img class="book_wrappage_img" alt="Example" src="/art.png">').encode()
        if url == "https://e.dangdang.com/art.png":
            return url, image((200,300))
        raise OSError

    def test_no_hints_external_lookup_then_cached(self):
        with patch("tools.edition_cover.edition", return_value=self.info):
            row = discover(self.root, {}, self.ref, get=self.get,
                           search=lambda i:[CLOUD+"1900000001.html", CLOUD+"1900000002.html"])
            self.assertEqual(row["selected"]["via"], "external_search")
            self.assertTrue(row["selected"]["detail"].endswith("2.html"))
            discover(self.root, {}, self.ref, get=self.get, search=lambda _: self.fail("warm lookup"))

    def test_paper_crosslink_still_needs_ebook_verification(self):
        for ident, status in [(1, "KEPT_CURRENT"), (2, "EDITION_CACHED")]:
            hint = dict(status="NO_CLEAN_GAIN", linked_ebook=CLOUD+f"190000000{ident}.html")
            def get(url, ref=None):
                if url.endswith(self.info["isbn"]) and "search.dangdang.com" in url:
                    return url, b""
                return self.get(url, ref)
            with patch("tools.edition_cover.edition", return_value=self.info), patch(
                    "tools.dangdang_cover.scan_gallery", return_value=(hint, None)):
                result = discover(self.root, {}, self.ref, get=get, search=lambda _: [])
                self.assertEqual(result["status"], status)
                if ident == 2:
                    self.assertEqual(result["selected"]["via"], "isbn_product")

    def test_first_build_no_hints_then_offline(self):
        (self.root/"chapters.sqlite").touch()
        with patch("tools.reader_cover.refresh"), patch("tools.reader_cover.select", return_value=self.ref), patch(
                "tools.edition_cover.discover", return_value=dict(status="EDITION_CACHED", candidates=[])) as call:
            for offline in (True, False, False):
                make_book(str(self.root), library=self.root, offline_cover=offline,
                          build=lambda *a, **kw: {"status":"STOP"})
            self.assertEqual(call.call_count, 1)

    def test_search_outage_keeps_fallback_and_does_not_cache_failure(self):
        def unavailable(_):
            raise TimeoutError
        with patch("tools.edition_cover.edition", return_value=self.info):
            result = discover(self.root, {}, self.ref, get=self.get, search=unavailable)
        self.assertEqual(result["status"], "KEPT_CURRENT")
        self.assertIn("SEARCH_UNAVAILABLE", [r["status"] for r in result["candidates"]])
        self.assertFalse((self.root/"dangdang-detail.json").exists())

    def test_blocked_product_page_never_matches(self):
        from tools.dangdang_cover import scan_gallery
        html = b'<div id="search_nature_rg"><a class="pic" href="//product.dangdang.com/12345678.html" title="Example"></a></div>'
        with patch("tools.dangdang_cover.product_page", side_effect=ValueError("PRODUCT_VERIFICATION_REQUIRED")):
            report, data = scan_gallery("https://search.dangdang.com/", html, self.info, b"", self.get)
        self.assertEqual(report["status"], "PRODUCT_VERIFICATION_REQUIRED")
        self.assertIsNone(data)
        self.assertNotIn("linked_ebook", report)

    def test_failed_auto_lookup_does_not_disable_retry(self):
        (self.root/"chapters.sqlite").touch()
        with patch("tools.reader_cover.select", return_value=self.ref), patch(
                "tools.edition_cover.discover", return_value=dict(status="KEPT_CURRENT",
                candidates=[dict(status="SEARCH_COMPLETE", hits=0)])) as call:
            for _ in range(2):
                make_book(str(self.root), library=self.root, build=lambda *a, **kw: {"status":"STOP"})
            self.assertEqual(call.call_count, 2)
