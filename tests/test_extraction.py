from contextlib import redirect_stdout
import importlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
import urllib.error
import zipfile

import wereadlab as app
from tools.catalog_snapshot import build_catalog, save_catalog
from tools.checkpoint_queue import init_queue
from tools.chapter_worker import run_chapter_worker
from tools.extraction import choose_chapters, fetch_export_epub, load_provider
from tools.health_check import check_health
import synthetic_upstream as upstream

URL = "https://weread.qq.com/web/reader/synthetic"
LONG = "合成正文" * 400


def body(text):
    return f"<html><head><title>x</title></head><body>{text}</body></html>"


# Same shape as the real failure: a title page segment, then the body text.
SEGMENTED = body('<h1 class="firstTitle">3</h1>') + body(f"<p>{LONG}</p>") + body("<p>结尾。</p>")


class Base(unittest.TestCase):
    def setUp(self):
        importlib.reload(upstream)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cookie = self.root / "cookies.txt"
        self.cookie.write_text("synthetic", encoding="utf-8")
        upstream.CHAPTERS.update({
            1: ("封面", 1, body("<p>封面</p>")),
            2: ("版权信息", 120, body("<p>版权</p>")),
            3: ("献词", 20, body("<p>献词</p>")),
            4: ("3", 1600, SEGMENTED),
            5: ("4", 1600, body(f"<p>{LONG}</p>")),
        })


class ExportTests(Base):
    def export(self, *extra, provider=upstream):
        out = io.StringIO()
        with mock.patch.object(app, "COOKIE", self.cookie), \
             mock.patch.object(app, "LIBRARY", self.root / "library"), \
             mock.patch.object(app, "ensure_upstream", return_value=self.root / "x.py"), \
             mock.patch.object(app, "git_commit", return_value="sha"), \
             mock.patch.object(app, "load_provider", return_value=provider), redirect_stdout(out):
            code = app.main(["export", URL, *extra, "--sleep", "0", "--json"])
        return code, json.loads(out.getvalue())

    def text(self, report):
        with zipfile.ZipFile(report["artifacts"]["epub"]) as z:
            return "".join(re.sub(r"<[^>]+>", "", z.read(n).decode())
                           for n in z.namelist() if n.endswith(".xhtml"))

    def test_every_segment_reaches_the_sample(self):
        code, report = self.export("--sample", "2", "--skip", "2", "--format", "md")
        self.assertEqual((code, report["status"]), (0, "FILES_READY_COMPLETENESS_UNVERIFIED"))
        self.assertEqual([c["bodies"] for c in report["chapters_fetched"]], [3, 1])
        text = self.text(report)
        self.assertEqual(text.count(LONG), 2)
        self.assertIn("结尾。", text)
        markdown = Path(report["artifacts"]["md"]).read_text(encoding="utf-8")
        self.assertIn("结尾。", markdown)

    def test_min_words_skips_front_matter(self):
        code, report = self.export("--sample", "2", "--min-words", "1000")
        self.assertEqual(code, 0)
        self.assertEqual([uid for uid, _ in upstream.CALLS], [4, 5])
        self.assertTrue(report["artifacts"]["epub"].endswith("sample-2-min-1000.epub"))
        rows = [{"wordCount": n} for n in (5, 90, 40, 70)]
        self.assertEqual(choose_chapters(rows, limit=2, min_words=1000), [rows[1], rows[3]])

    def test_short_text_for_a_long_chapter_is_not_ready(self):
        upstream.CHAPTERS[4] = ("3", 1600, body('<h1 class="firstTitle">3</h1>'))
        code, report = self.export("--sample", "1", "--min-words", "1000")
        self.assertEqual((code, report["status"]), (2, "CONTENT_SUSPICIOUS"))
        self.assertEqual(report["suspicious_chapters"], [1])
        self.assertNotIn("artifacts", report)

    def test_files_without_receipts_are_not_reported_as_ready(self):
        folder = self.root / "library" / "synthetic"
        folder.mkdir(parents=True)
        for name in ("sample-1", "full"):
            (folder / f"{name}.epub").write_bytes(b"old truncated export")
            (folder / f"{name}.report.json").write_text('{"upstream_sha": "old"}', encoding="utf-8")
        code, report = self.export("--full")
        self.assertEqual((code, report["status"]), (2, "EXPORT_RECEIPT_MISSING"))
        self.assertEqual((folder / "full.epub").read_bytes(), b"old truncated export")
        self.assertEqual(upstream.CALLS, [])
        code, report = self.export("--sample", "1")
        self.assertEqual((code, report["status"]), (0, "FILES_READY_COMPLETENESS_UNVERIFIED"))
        self.assertEqual(len(upstream.CALLS), 1)
        self.export("--sample", "1")
        self.assertEqual(len(upstream.CALLS), 1)

    def test_writer_that_drops_content_is_rejected(self):
        class Lossy:
            def __getattr__(self, name):
                return getattr(upstream, name)

            def write_epub(self, output, *, chapters, **kwargs):
                upstream.write_epub(output, chapters=[
                    (t, s.replace("结尾。", ""), a) for t, s, a in chapters], **kwargs)
        with self.assertRaisesRegex(ValueError, "BODY_TEXT_MISMATCH"):
            fetch_export_epub(provider=Lossy(), reader_url=URL, cookie_file=self.cookie,
                              output=self.root / "x.epub", skip=2, limit=1)

    def test_login_failure_is_classified(self):
        upstream.FAIL["login"] = True
        self.assertEqual(self.export("--sample", "1")[1]["status"], "LOGIN_REQUIRED")

    def test_script_with_missing_entry_points_is_refused(self):
        script = self.root / "partial.py"
        script.write_text("class WeReadClient: pass\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "UPSTREAM_INTERFACE_INCOMPLETE"):
            load_provider(script)

    def test_start_script_uses_substantive_sample(self):
        start = (app.ROOT / "start.cmd").read_text(encoding="utf-8")
        self.assertIn("--sample 2 --min-words 1000", start)
        self.assertNotIn("--full", start)


class BookBase(Base):
    """A finished four-chapter book."""

    def setUp(self):
        super().setUp()
        del upstream.CHAPTERS[1]
        self.book = self.root / "book"
        self.book.mkdir()
        _, rows = upstream.normalize_chapter_infos({}, "")
        catalog = self.book / "catalog.json"
        save_catalog(build_catalog(rows, title="t", author="a", book_id=upstream.BOOK_ID,
                                   reader_id="synthetic", upstream_sha="sha"), catalog)
        init_queue(catalog, self.book / "chapters.sqlite")
        done = run_chapter_worker(
            db_path=self.book / "chapters.sqlite", catalog_path=catalog, reader_url=URL,
            cookie_file=self.cookie, upstream_script=self.root / "x.py", upstream_sha="sha",
            inspector=app.inspect_epub, repairer=lambda *a, **k: None, limit=4, provider=upstream)
        self.assertEqual(done["complete"], 4)
        upstream.CALLS.clear()


class HealthTests(BookBase):
    def check(self, **kwargs):
        return check_health(book_dir=self.book, cookie_file=self.cookie, sleep=0,
                            upstream_script=self.root / "x.py", provider=upstream, **kwargs)

    def test_unchanged_source_passes_and_book_is_untouched(self):
        before = {p: p.read_bytes() for p in self.book.rglob("*") if p.is_file()}
        report = self.check()
        self.assertEqual(report["status"], "HEALTH_OK")
        self.assertEqual([r["ordinal"] for r in report["results"]], [3, 4])
        self.assertEqual({p: p.read_bytes() for p in self.book.rglob("*") if p.is_file()}, before)
        self.assertNotIn("合成正文", json.dumps(report, ensure_ascii=False))

    def test_causes_are_told_apart(self):
        renewal = "https://weread.qq.com/web/login/renewal"
        cases = [
            ("login", True, "LOGIN_REQUIRED"),
            ("renew", RuntimeError(f"HTTP 401 for {renewal}: "), "LOGIN_REQUIRED"),
            ("renew", RuntimeError(f"HTTP 503 for {renewal}: "), "HEALTH_NETWORK_ERROR"),
            ("page", urllib.error.URLError("timed out"), "HEALTH_NETWORK_ERROR"),
            ("page", RuntimeError(f"HTTP 403 for {URL}: "), "ACCESS_RESTRICTED"),
            ("page", RuntimeError(f"HTTP 404 for {URL}: "), "HEALTH_INTERFACE_CHANGED"),
            ("state", ValueError("Could not find window.__INITIAL_STATE__"), "HEALTH_INTERFACE_CHANGED"),
            ("chapter", ValueError("Shard MD5 mismatch"), "HEALTH_INTERFACE_CHANGED"),
            ("chapter", RuntimeError('HTTP 400 for x: {"errcode":-2041}'), "MANUAL_VERIFICATION_REQUIRED"),
            ("chapter", ValueError("e_0 returned empty object"), "HEALTH_CHAPTER_UNAVAILABLE"),
        ]
        for step, failure, status in cases:
            with self.subTest(step=step, status=status):
                upstream.FAIL.clear()
                upstream.FAIL[step] = failure
                report = self.check()
                self.assertEqual(report["status"], status)
                self.assertNotIn("weread.qq.com", json.dumps(report))

    def test_changed_text_and_catalog(self):
        title, words, source = upstream.CHAPTERS[5]
        upstream.CHAPTERS[5] = (title, words, source.replace("</p>", "新增</p>"))
        report = self.check(ordinals=[4])
        self.assertEqual(report["status"], "HEALTH_CONTENT_CHANGED")
        self.assertTrue(report["catalog_unchanged"])
        del upstream.CHAPTERS[5]
        report = self.check()
        self.assertEqual(report["status"], "HEALTH_CONTENT_CHANGED")
        self.assertFalse(report["catalog_unchanged"])

    def test_damaged_local_chapter_stops_before_any_request(self):
        (self.book / "chapters" / "0004.epub").write_bytes(b"damaged")
        upstream.FAIL["renew"] = AssertionError("must stay offline")
        self.assertEqual(self.check()["status"], "HEALTH_LOCAL_EVIDENCE_INVALID")
        self.assertEqual(self.check(ordinals=[9])["status"], "HEALTH_LOCAL_EVIDENCE_INVALID")

    def test_cli_requires_live_and_returns_exit_code(self):
        args = ["health-check", "--book-dir", str(self.book), "--json"]
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            app.main(args)
        for failure, expected in ((None, 0), (ValueError("changed"), 2)):
            upstream.FAIL.clear()
            if failure:
                upstream.FAIL["state"] = failure
            with mock.patch.object(app, "COOKIE", self.cookie), \
                 mock.patch.object(app, "ensure_upstream", return_value=self.root / "x.py"), \
                 mock.patch.object(app, "git_commit", return_value="sha"), \
                 mock.patch("tools.health_check.load_provider", return_value=upstream), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(app.main([*args, "--live"]), expected)


if __name__ == "__main__":
    unittest.main()
