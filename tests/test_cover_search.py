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

    listing = """<ul id="search_nature_rg"><li id="p12345678">
    <a class="pic" title="Example（Set）" href="//product.dangdang.com/12345678.html">
    <img data-original="//img3m2.ddimg.cn/12/34/12345678-1_b_2.jpg"></a>
    <p class="search_book_author"><a dd_name="单品作者" title="Author 著"></a>
    /2023-01-01/<a name="P_cbs" title="Press"></a></p></li></ul>"""

    def test_index_requires_unique_aligned_sku_and_edition(self):
        from tools.dangdang_cover import indexed_gallery
        page = "https://search.dangdang.com/?key=" + self.info["isbn"]
        def urls(html, url=page):
            return indexed_gallery(url, html.encode("gb18030"), self.info)
        self.assertEqual(urls(self.listing)[4], "https://img3m2.ddimg.cn/12/34/12345678-5_o.jpg")
        self.assertFalse(urls(self.listing, page+"0"))
        self.assertFalse(urls(self.listing+self.listing.replace("12345678", "87654321")))
        for wrong in ("ExampleX", "Example 9783161484100"):
            self.assertFalse(urls(self.listing.replace("Example", wrong)))
        for part in ("Author", "Press", "2023", "ddimg.cn", "12345678-1"):
            with self.subTest(part=part):
                self.assertFalse(urls(self.listing.replace(part, "invalid")))

    def test_independent_isbn_proof_required_even_when_art_matches(self):
        def get(url, ref=None):
            if url.endswith(self.info["isbn"]):
                return url, self.listing.encode("gb18030")
            if "book.douban.com" in url:
                return url, b"metadata"
            raise OSError()
        for verified in (False, True):
            with patch("tools.edition_cover.edition", return_value=self.info), patch(
                    "tools.edition_cover.metadata", side_effect=None if verified else ValueError(),
                    return_value="https://example.invalid/cover"), patch(
                    "tools.dangdang_cover.inspect_images", return_value=(
                        dict(status="MATCH", site="search.dangdang.com", width=200, height=300),
                        image((200, 300)))) as inspect, patch(
                    "tools.dangdang_cover.product_page", side_effect=OSError()) as product:
                result = discover(self.root, {}, self.ref, get=get, search=lambda _: [])
                self.assertEqual(inspect.called, verified)
                self.assertEqual(product.called, not verified)
                self.assertEqual(result["status"] == "EDITION_CACHED", verified)

    def test_main_title_fallback_requires_full_edition_proof(self):
        def get(url, referer=None):
            if "search.dangdang.com/?key=Example&" in url:
                return url, (f'<a href="{CLOUD}1900000001.html">Example</a>'
                             f'<a href="{CLOUD}1900000002.html">Example</a>').encode()
            if url == "https://search.dangdang.com/?key=" + self.info["isbn"]:
                self.fail("paper lookup after confirmed artwork")
            return self.get(url, referer)
        info = dict(self.info, title="Example：A long subtitle")
        with patch("tools.edition_cover.edition", return_value=info):
            result = discover(self.root, {}, self.ref, get=get, search=lambda _: self.fail())
        self.assertEqual(result["selected"]["via"], "main_title")
        self.assertTrue(result["selected"]["detail"].endswith("2.html"))

    def test_fast_skips_external_deep_expands(self):
        with patch("tools.edition_cover.edition", return_value=self.info):
            row = discover(self.root, {}, self.ref, get=self.get, mode="fast",
                           search=lambda _: self.fail("unexpected external search"))
            self.assertFalse(row["routing"]["expanded"])
            row = discover(self.root, {}, self.ref, get=self.get, mode="deep",
                           search=lambda _: [CLOUD+"1900000002.html"])
            self.assertTrue(row["routing"]["expanded"])
            self.assertEqual(row["selected"]["via"], "external_search")

    def test_history_is_shared_by_press_or_category(self):
        from tools.cover_routing import Routing
        folder = self.root / "book"
        route = Routing(folder, self.info, True)
        self.assertGreater(route.score("cloud"), route.score("jd"))
        route.record([dict(channel="jd", status="MATCH", seconds=.1)] * 10)
        for changes in [dict(title="合集"), dict(publisher="Other")]:
            route = Routing(folder, dict(self.info, **changes), True)
            self.assertGreater(route.score("jd"), route.score("cloud"))
        self.assertFalse(Routing(folder, dict(self.info, title="合集", publisher="Other"), True).stats)

    def test_cooldown_recovery(self):
        from tools import cover_routing as r
        with patch.dict(r._failures, {}, clear=True), patch.object(r.time, "monotonic", return_value=10) as now:
            for status in ["ReadTimeout", "ReadTimeout", "NO_MATCH", "ReadTimeout", "ReadTimeout"]:
                r.observe("jd", status)
                self.assertFalse(r.paused("jd"))
            r.observe("jd", "SEARCH_UNAVAILABLE")
            self.assertTrue(r.paused("jd"))
            now.return_value = 311
            self.assertFalse(r.paused("jd"))

    def test_public_record_must_agree_for_indexed_gallery(self):
        from tools import cover_channels
        for number, press, year, ok in [
            (self.info["isbn"], "", "2023", True),
            ("9783161484100", "Press", "2023", False),
            (self.info["isbn"], "Other", "2023", False),
            (self.info["isbn"], "Press", "2024", False),
        ]:
            with patch.object(cover_channels, "reader_record", return_value=(number, press, year)):
                self.assertEqual(cover_channels.reader_confirms({}, self.info, self.get), ok)

    def test_verified_index_when_paper_requires_verification(self):
        def get(url, referer=None):
            if url.endswith("?key=" + self.info["isbn"]):
                return url, b""
            return self.get(url, referer)
        with patch("tools.edition_cover.edition", return_value=self.info), patch(
                "tools.dangdang_cover.scan_gallery", return_value=(
                    dict(status="PRODUCT_VERIFICATION_REQUIRED"), None)), patch(
                "tools.dangdang_cover.indexed_gallery", return_value=["a_o.jpg"]), patch(
                "tools.cover_channels.reader_confirms", return_value=True), patch(
                "tools.dangdang_cover.inspect_images", return_value=(
                    dict(status="MATCH", width=200, height=300, site="search.dangdang.com"),
                    image((200, 300)))) as inspect:
            result = discover(self.root, {"formal_book_id":"1"}, self.ref, get=get)
            self.assertEqual(result["status"], "EDITION_CACHED")
            self.assertEqual(inspect.call_args.args[1], ["a_u.jpg"])

    def test_retry_only_transient_search_errors_once(self):
        from tools.edition_cover import read
        from types import SimpleNamespace
        url = "https://search.dangdang.com/?key=example"
        for code, headers, retry in [(502, {}, True), (503, {"Retry-After":"60"}, False),
                                     (405, {}, False), (429, {}, False)]:
            error = OSError()
            error.response = SimpleNamespace(status_code=code, headers=headers)
            with patch("tools.edition_cover._request", side_effect=error) as request, patch(
                    "time.sleep") as delay:
                with self.assertRaises(OSError):
                    read(url)
                self.assertEqual(request.call_count, 2 if retry else 1)
                self.assertEqual(delay.called, retry)
