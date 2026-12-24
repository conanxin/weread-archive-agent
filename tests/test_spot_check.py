import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import wereadlab as app
from test_extraction import BookBase, body
import synthetic_upstream as upstream
from tools.spot_check import choose_ordinals, compare, missing_characters, spot_check

EXTRA = "".join(chr(0x4E00 + n * 7) for n in range(300))


class SpotCheckTests(BookBase):
    """The local book is complete; adding source content stands for an earlier loss."""

    def spot(self, folders=None, **kwargs):
        return spot_check(book_dirs=folders or [self.book], cookie_file=self.cookie, sleep=0,
                          upstream_script=self.root / "x.py", provider=upstream, **kwargs)

    def test_complete_book_passes_without_writing(self):
        before = {p: p.read_bytes() for p in self.book.rglob("*") if p.is_file()}
        report = self.spot()
        self.assertEqual(report["status"], "SPOT_CHECK_NO_LOSS_IN_SAMPLE")
        self.assertEqual({p: p.read_bytes() for p in self.book.rglob("*") if p.is_file()}, before)
        self.assertNotIn("合成", json.dumps(report, ensure_ascii=False))

    def test_lost_segment_and_picture_are_found(self):
        title, words, source = upstream.CHAPTERS[4]
        upstream.CHAPTERS[4] = (title, words, source + body(f'<p>{EXTRA}</p><img src="a.jpg"/>'))
        report = self.spot()
        self.assertEqual(report["status"], "SPOT_CHECK_LOSS_FOUND")
        row = next(r for r in report["books"][0]["results"] if r["ordinal"] == 3)
        self.assertEqual(row["findings"], ["TEXT_MISSING", "IMAGES_MISSING"])
        self.assertEqual((row["missing_characters"], row["source_segments"]), (300, 4))

    def test_plain_text_copy_is_reported_as_such(self):
        source = body(f"<h2>题</h2><p>{EXTRA}</p>")
        row = compare(source, body(f"<h1>题</h1><p>{EXTRA}</p>"), plain=True)
        self.assertEqual(row["findings"], ["PLAIN_TEXT_ONLY"])
        # The EPUB channel had no body text, so plain text was the right choice.
        self.assertEqual(compare(body("<h2>题</h2>"), body(f"<p>{EXTRA}</p>"), plain=True)["findings"], [])

    def test_only_real_text_loss_counts(self):
        noted = body(f'<p>{EXTRA[:50]}<img src="../Images/note.png" alt="注释内容"/>{EXTRA[50:]}</p>')
        kept = body(f'<h1>x</h1><p>{EXTRA[:50]}<span class="weread-note-marker">〔注：注释内容〕</span>{EXTRA[50:]}</p>')
        self.assertEqual(missing_characters(noted, kept), 0)
        self.assertEqual(missing_characters(body(f"<p>{EXTRA}</p>"), body(f"<p>{EXTRA[:150]}甲{EXTRA[151:]}</p>")), 0)
        self.assertEqual(missing_characters(noted, body(f"<p>{EXTRA[:50]}</p>")), 254)

    def test_shorter_source_and_removed_chapter_are_inconclusive(self):
        title, words, _ = upstream.CHAPTERS[5]
        upstream.CHAPTERS[5] = (title, words, body("<p>合成</p>"))
        self.assertEqual(self.spot(ordinals=[4])["status"], "SPOT_CHECK_INCONCLUSIVE")
        del upstream.CHAPTERS[5]
        self.assertEqual(self.spot(ordinals=[4])["status"], "SPOT_CHECK_INCONCLUSIVE")

    def test_reissued_chapter_ids_are_matched_by_unique_title(self):
        upstream.CHAPTERS[50] = upstream.CHAPTERS.pop(5)
        book = self.spot(ordinals=[4])["books"][0]
        self.assertEqual((book["status"], book["catalog_unchanged"]), ("SPOT_CHECK_NO_LOSS_IN_SAMPLE", False))
        self.assertTrue(book["results"][0]["matched_by_title"])
        upstream.CHAPTERS[51] = upstream.CHAPTERS[50]
        self.assertEqual(self.spot(ordinals=[4])["status"], "SPOT_CHECK_INCONCLUSIVE")

    def test_missing_layout_alone_is_a_separate_result(self):
        (self.book / "chapters" / "0004.txt-fallback.partial.epub").write_bytes(b"x")
        self.assertEqual(self.spot(ordinals=[4])["status"], "SPOT_CHECK_STYLE_LOSS")

    def test_plain_and_low_ratio_chapters_come_first(self):
        (self.book / "chapters" / "0001.txt-fallback.partial.epub").write_bytes(b"x")
        self.assertIn(1, choose_ordinals(self.book))
        self.assertEqual(len(choose_ordinals(self.book)), 3)

    def test_session_problem_stops_the_run_but_a_bad_book_does_not(self):
        bad = self.root / "bad"
        bad.mkdir()
        report = self.spot([bad, self.book])
        self.assertEqual([b["status"] for b in report["books"]],
                         ["SPOT_CHECK_INCONCLUSIVE", "SPOT_CHECK_NO_LOSS_IN_SAMPLE"])
        upstream.FAIL["page"] = RuntimeError('HTTP 400 for x: {"errcode":-2041}')
        report = self.spot([self.book, self.book])
        self.assertEqual((report["status"], report["not_checked"]), ("MANUAL_VERIFICATION_REQUIRED", 1))

    def test_cli(self):
        base = ["spot-check", "--book-dir", str(self.book), "--json"]
        for args in (base, [*base, "--live", "--book-dir", *["x"] * 6],
                     [*base, "--live", "--ordinals", "1", "--book-dir", "x", "y"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                app.main(args)
        out = io.StringIO()
        with mock.patch.object(app, "COOKIE", self.cookie), \
             mock.patch.object(app, "ensure_upstream", return_value=self.root / "x.py"), \
             mock.patch("tools.spot_check.load_provider", return_value=upstream), \
             mock.patch("time.sleep"), redirect_stdout(out):
            self.assertEqual(app.main([*base, "--live"]), 0)

