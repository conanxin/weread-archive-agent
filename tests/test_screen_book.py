import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from tools.screen_audit import walk
from tools.screen_book import (classify, diagnose, ordered_rows, read, summarize,
                               valid, verdict, write, audit_book)


class ResumeTests(unittest.TestCase):
    def simulate(self, mismatch=False):
        page = MagicMock()
        page.locator.return_value.get_by_text.return_value.count.return_value = 0
        calls = []
        saved = []

        def frame(page, url, offset):
            return dict(start=offset, height=1000, total=1840, pictures=0), str(offset).encode()

        def record(data):
            saved.append(json.loads(json.dumps(data)))
            raise InterruptedError()

        def engine(shot):
            calls.append(shot)
            return [([(10, 100)], "这是测试章节", .98)], None

        with self.assertRaises(InterruptedError):
            walk(page, "", engine, 4, frame, checkpoint=record)
        if mismatch:
            saved[0]["last"] = "changed"
        result, lines = walk(page, "", engine, 4, frame, saved=saved[0])
        self.assertTrue(result["reached_end"])
        self.assertEqual(len(lines), 2)
        return result["resumed_screens"], calls

    def test_resume_last_screen(self):
        self.assertEqual(self.simulate(), (1, [b"0", b"840"]))

    def test_restart_on_change(self):
        self.assertEqual(self.simulate(True), (0, [b"0", b"0", b"840"]))

    def test_bad_identity_or_broken_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "one.json"
            write(p, {"key": "first"})
            self.assertIsNone(read(p, "other"))
            p.write_text("{")
            self.assertIsNone(read(p, "first"))

    def test_windows_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "one.json"
            replace = Path.replace
            seen = []
            def busy(path, dest):
                if not seen:
                    seen.append(True)
                    raise PermissionError()
                return replace(path, dest)
            with patch.object(Path, "replace", busy):
                write(p, {"key": "valid"})
            self.assertIsNotNone(read(p, "valid"))

    def test_bad_coverage(self):
        r = dict(ordinal=2, reached_end=True, reader_pages=1, height=1700, screens=[
            dict(screen=1, top=0, bottom=1000), dict(screen=2, top=840, bottom=1700)],
            sources=dict.fromkeys(("local", "rich", "txt", "raw")))
        self.assertTrue(valid(r, 2))
        self.assertFalse(valid(r, 1))
        r["screens"][1]["top"] = 1010
        self.assertFalse(valid(r, 2))

    def test_skipped_chapters(self):
        self.assertEqual(summarize([1, 2], {1: {"error": "LIMIT"}})["missing"], [1, 2])

    def test_chunking(self):
        with tempfile.TemporaryDirectory() as tmp, patch("tools.screen_book.checked_book",
                return_value=({}, list(range(14)), [])), patch("tools.screen_book.run", return_value={}) as run:
            r = audit_book(Path(tmp), None, None, "revision")
            self.assertEqual([len(x.args[4]) for x in run.call_args_list], [6, 6, 2])
            self.assertEqual(r["status"], "SCREEN_BOOK_INCOMPLETE")


class CategoryTests(unittest.TestCase):
    def test_baseline(self):
        rows = [([(0, 45)], "三", 0), ([(20, 10)], "二", 0), ([(0, 12)], "一", 0)]
        self.assertEqual("".join(r[1] for r in ordered_rows(rows)), "一二三")

    def test_multiple_causes(self):
        report = {"screens": [dict(body_tokens=5, picture_tokens=20)],
                  "common_gaps": [], "aligned": False}
        sources = dict(raw="标题甲", local="标题甲", rich="标题甲", txt="甲")
        self.assertEqual(classify(report, sources), ["TXT_SHORTER", "WEAK_SCREEN", "PICTURE_TEXT"])

    def test_missing_segment(self):
        lines = [(1, "青山之外有一段新增的文字需要核验白云飘过来", 0)]
        gap, = diagnose(lines, "青山之外有白云飘过来")
        self.assertEqual(gap["category"], "POSSIBLE_EXTRA_TEXT")
        self.assertEqual(gap["local_length"], 0)
        self.assertNotIn("新增", str(gap))

    def test_conflict_first(self):
        r = dict(reached_end=True, reasons=["RICH_CHANGE"], common_gaps=[{}])
        self.assertEqual(verdict(r), "TEXT_CONFLICT")

    def test_order_review(self):
        r = dict(reached_end=True, reasons=["OPTICAL_ONLY"], common_gaps=[{}])
        self.assertEqual(verdict(r), "OCR_RECHECK")
        r["order_check"] = {"aligned": True}
        self.assertEqual(verdict(r), "ORDER_SENSITIVE")

class PagedChapterTests(unittest.TestCase):
    def capture(self, labels, limit=5, repeated=False, saved=None, checkpoint=None):
        from tools.screen_audit import walk_chapter
        page = MagicMock()
        page.locator.return_value.get_by_text.return_value.count.return_value = 0
        page.url = "book"
        page.locator.return_value.inner_text.side_effect = labels
        page.locator.return_value.count.return_value = 0
        pixels = iter([b"one", b"one" if repeated else b"two"])
        def frame(page, url, offset):
            return dict(start=0, total=500, height=500, pictures=0), next(pixels)
        def engine(shot):
            return [([(0, 10)], "同章下一页", .99)], None
        return walk_chapter(page, "book", engine, limit, frame,
                            saved=saved, checkpoint=checkpoint)

    def test_next_page_does_not_end_chapter(self):
        r, lines = self.capture(["下一页", "下一章"])
        self.assertEqual(r["reader_pages"], 2)
        self.assertEqual([i for i, _, _ in lines], [1, 2])
        self.assertEqual(r["height"], 1000)
        self.assertTrue(r["reached_end"])
        r.update(ordinal=1, sources=dict.fromkeys(("local", "rich", "txt", "raw")))
        self.assertTrue(valid(r, 1))

    def test_cap_on_page_boundary(self):
        r, _ = self.capture(["下一页"], limit=1)
        self.assertFalse(r["reached_end"])

    def test_stuck_or_unknown(self):
        with self.assertRaisesRegex(ValueError, "REPEATED_FRAME"):
            self.capture(["下一页", "下一章"], repeated=True)
        with self.assertRaisesRegex(ValueError, "UNKNOWN_FOOTER"):
            self.capture([""])

    def test_resume_later_page(self):
        journal = []
        def save(data):
            journal.append(json.loads(json.dumps(data)))
        self.capture(["下一页", "下一章"], checkpoint=save)
        r, _ = self.capture(["下一页", "下一章"], saved=journal[-1])
        self.assertEqual(r["resumed_screens"], 2)

class SummaryTests(unittest.TestCase):
    def test_cover_all_with_one_review(self):
        r = dict(ordinal=1, reached_end=True, reader_pages=1, height=500,
                 screens=[dict(screen=1, top=0, bottom=500)],
                 sources={k: dict(screen_ratio=1, source_ratio=1)
                          for k in ("raw", "local", "txt", "rich")},
                 common_gaps=[], reasons=["TXT_SHORTER"])
        result = summarize([1], {1: r})
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["reader_pages"], 1)
        self.assertEqual(result["status"], "SCREEN_BOOK_REVIEW")
        self.assertFalse(result["missing"])
        r["reader_pages"] = 2
        self.assertEqual(summarize([1], {1: r})["missing"], [1])

    def test_possible_gap_is_not_cleared_by_second_pass(self):
        r = dict(reached_end=True, reasons=["OPTICAL_ONLY"], common_gaps=[{}],
                 order_check={"spans": [{"category": "POSSIBLE_EXTRA_TEXT"}]})
        self.assertEqual(verdict(r), "POSSIBLE_EXTRA_TEXT")

    def test_same_sources_only_match_once(self):
        from tools.screen_audit import compare_screens, SequenceMatcher
        with patch("tools.screen_audit.SequenceMatcher", wraps=SequenceMatcher) as compare:
            sources = dict.fromkeys(("raw", "local", "txt", "rich"), "一二三四五六七")
            result = compare_screens([(1, "一二三四五六七", 0)], sources)
            self.assertTrue(result["aligned"])
            self.assertEqual(len(result["sources"]), 4)
            self.assertEqual(compare.call_count, 1)

class StartPositionTests(unittest.TestCase):
    def test_landing_on_subpage(self):
        from tools.screen_audit import return_to_start
        page = MagicMock()
        page.locator.return_value.get_by_text.return_value.count.return_value = 0
        page.url = "book"
        prev = page.locator.return_value.get_by_text.return_value
        prev.count.side_effect = [1, 0]
        return_to_start(page, "book", 4)
        prev.first.click.assert_called_once()

    def test_previous_stuck(self):
        from tools.screen_audit import return_to_start
        page = MagicMock()
        page.locator.return_value.get_by_text.return_value.count.return_value = 0
        page.url = "book"
        page.locator.return_value.get_by_text.return_value.count.return_value = 1
        with self.assertRaisesRegex(ValueError, "UNKNOWN_START"):
            return_to_start(page, "book", 2)
