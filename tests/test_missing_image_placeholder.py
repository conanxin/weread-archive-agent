from contextlib import redirect_stderr
import io
from pathlib import Path
import tempfile
import unittest
import urllib.error

import wereadlab as app
from test_chapter_worker import READER_URL, FixtureProvider, fixture_workspace
from tools.book_assembly import assemble_book
from tools.chapter_worker import run_chapter_worker
from tools.image_refs import image_dimensions
from tools.preassembly_risk_audit import audit_book
from tools.repair_epub_images import MISSING_IMAGE, missing_images, repair_epub_images


class MissingImageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book, self.catalog, self.db, self.cookie = fixture_workspace(Path(folder.name))
        self.provider = FixtureProvider(image=True)
        self.code = 404

    def run_queue(self, **options):
        def download(url):
            raise urllib.error.HTTPError(url, self.code, "x", {}, io.BytesIO())

        def repair(source, output, *, cookie_file, max_images, **extra):
            return repair_epub_images(source, output, downloader=download, **extra)
        return run_chapter_worker(
            db_path=self.db, catalog_path=self.catalog, reader_url=READER_URL,
            cookie_file=self.cookie, upstream_script=Path("/unused"), upstream_sha="pinned",
            inspector=app.inspect_epub, repairer=repair, provider=self.provider, limit=2, **options)

    def test_placeholder_needs_a_failed_attempt_and_is_reported(self):
        # The first attempt fails even with the option, so the user can look first.
        first = self.run_queue(accept_missing_images=True)
        self.assertEqual(first["failures"][0]["reason_code"], "IMAGE_ASSETS_INCOMPLETE")
        self.assertEqual(self.run_queue(retry_failed=True)["complete"], 0)
        for _ in range(3):
            report = self.run_queue(retry_failed=True, accept_missing_images=True)
        self.assertEqual(report["complete"], 2)
        self.assertEqual(self.provider.fetch_calls, [10, 20])
        expected = [{"ordinal": 1, "images": 1}, {"ordinal": 2, "images": 1}]
        self.assertEqual(audit_book(self.book)["missing_source_images"], expected)
        built = assemble_book(db_path=self.db, catalog_path=self.catalog,
                              output=self.book / "final/book.epub", inspector=app.inspect_epub)
        self.assertEqual(built["status"], "BOOK_EPUB_READY_COMPLETENESS_UNVERIFIED")
        self.assertEqual(built["missing_source_images"], expected)
        self.assertFalse(app.inspect_epub(self.book / "final/book.epub")["remote_images"])
        self.assertEqual(missing_images(self.book / "chapters/0001.epub"), 1)

    def test_other_errors_never_become_placeholders(self):
        for self.code in (403, 429, 503):
            for _ in range(2):
                report = self.run_queue(retry_failed=True, accept_missing_images=True)
            self.assertEqual((report["complete"], report["failed"]), (0, 1))

    def test_notice_is_a_readable_picture_and_option_needs_retry(self):
        self.assertEqual(image_dimensions(MISSING_IMAGE.read_bytes()), (1200, 800))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            app.main(["queue", "run", "--db", str(self.db), "--accept-missing-images"])


if __name__ == "__main__":
    unittest.main()
