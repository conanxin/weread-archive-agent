"""Offline end-to-end tests using only locally generated fixtures."""
from contextlib import closing, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

from test_chapter_worker import fixture_workspace, FixtureProvider, run
from test_wereadlab import make_book
import wereadlab
from tools import heading_fidelity
from tools.glyph_candidates import review
from tools.glyph_review import write_review
from tools.heading_rules import dedupe_with_policy, reading_heading
from tools.inline_glyphs import read_map
from tools.queue_batches import FETCHED, run_batches


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book, self.cat, self.db, self.cookie = fixture_workspace(Path(tmp.name))
        self.provider = FixtureProvider()

    def work(self, limit=1):
        return run(self.provider, self.cat, self.db, self.cookie, limit=limit)

    def sql(self, statement):
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute(statement)

    def test_boundary_and_restart(self):
        result = run_batches(self.db, self.work, until_done=True)
        self.assertEqual(result["status"], FETCHED)
        self.assertEqual(result["batches"], 2)
        self.assertEqual(result["completed_now"], 2)
        self.assertEqual(result["preassembly"]["chapters_checked"], 2)
        self.assertFalse(result["full_book_confirmed"])
        self.assertEqual(self.provider.fetch_calls, [10, 20])
        self.cookie.unlink()
        text = io.StringIO()
        with mock.patch.object(wereadlab, "ensure_upstream", side_effect=AssertionError), redirect_stdout(text):
            code = wereadlab.main(["queue", "run", "--db", str(self.db),
                                   "--limit", "4", "--until-done", "--json"])
        self.assertEqual(code, 0, text.getvalue())
        resumed = json.loads(text.getvalue())
        self.assertEqual(resumed["status"], FETCHED)
        self.assertEqual(resumed["attempted"], 0)
        self.assertEqual(resumed["batches"], 0)

    def test_tail_shorter_than_limit_and_legacy_status(self):
        self.assertEqual(run_batches(self.db, self.work)["status"], "WORKER_PROGRESS")

        def old_worker():
            return {**self.work(4), "status": "WORKER_PROGRESS", "complete": 1}

        result = run_batches(self.db, old_worker, until_done=True)
        self.assertEqual((result["status"], result["complete"], result["batches"]), (FETCHED, 2, 1))
        self.assertEqual(result["worker_status"], "WORKER_PROGRESS")

    def test_last_batch_at_exact_limit(self):
        result = run_batches(self.db, lambda: self.work(2))
        self.assertEqual(result["status"], FETCHED)
        self.assertEqual(result["completed_now"], 2)
        self.assertEqual(result["batches"], 1)

    def test_never_loop_on_stale_status(self):
        for status, expected in [(FETCHED, "QUEUE_STATUS_CONFLICT"), ("WORKER_COMPLETE", "QUEUE_STATUS_CONFLICT"),
                                 ("WORKER_IDLE", "QUEUE_STALLED"), ("WORKER_PROGRESS", "QUEUE_STALLED"),
                                 ("WORKER_BLOCKED", "WORKER_BLOCKED"), ("WORKER_PARTIAL", "WORKER_PARTIAL")]:
            with self.subTest(status=status):
                worker = mock.Mock(return_value={"status": status, "complete": 2})
                self.assertEqual(run_batches(self.db, worker, until_done=True)["status"], expected)
                worker.assert_called_once()

    def test_failed_queue_requires_explicit_retry(self):
        self.sql("UPDATE chapters SET state='FAILED' WHERE ordinal=2")
        self.assertEqual(run_batches(self.db, self.work, until_done=True)["status"], "QUEUE_RETRY_REQUIRED")
        self.assertFalse(self.provider.fetch_calls)
        result = run_batches(self.db, lambda: run(self.provider, self.cat, self.db,
                             self.cookie, retry_failed=True), until_done=True, retry_failed=True)
        self.assertEqual(result["status"], FETCHED)

    def test_exit_on_pinned_queue_change(self):
        def change():
            self.sql("DELETE FROM chapters WHERE ordinal=2")
            return {"status": "WORKER_PROGRESS"}
        self.assertEqual(run_batches(self.db, change, until_done=True)["status"], "QUEUE_CHANGED")

    def test_resume_rejects_tampering(self):
        self.work(2)
        (self.book / "chapters" / "0002.epub").write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "CHAPTER_ARTIFACT_SHA_MISMATCH"):
            run_batches(self.db, self.fail)

    def test_resume_rejects_wrong_title(self):
        self.work(2)
        self.sql("UPDATE chapters SET chapter_title='other' WHERE ordinal=1")
        with self.assertRaisesRegex(ValueError, "QUEUE_CHAPTER_ORDER_MISMATCH"):
            run_batches(self.db, self.fail)

    def test_heading_qa_missing_structured_output(self):
        self.work(2)
        (self.book / "final").mkdir()
        (self.book / "final/book.epub").touch()
        for expected in ("ORIGINAL_QA_REPORT_MISSING", "JSONDecodeError"):
            text = io.StringIO()
            with mock.patch.object(sys, "argv", ["audit", "--book-dir", str(self.book)]), redirect_stdout(text):
                self.assertEqual(heading_fidelity.main(), 2)
            self.assertEqual(json.loads(text.getvalue())["error_code"], expected)
            (self.book / "final/fullbook_QA_report.json").write_text("{", encoding="utf-8")


class ReadingTests(unittest.TestCase):
    def test_annotation_in_middle_of_title_kept_byte_for_byte(self):
        note = '<span class="weread-note-marker">〔注：甲&amp;乙〕</span>'
        for n, css in [(2, "secondTitle"), (3, "thirdTitle")]:
            body = f'<h{n} class="{css}">字{note}形{note}</h{n}><p>字形</p>'
            src = "<body><h1>字形</h1>" + body + "</body>"
            got, reason = reading_heading(src, catalog_title="字形")
            self.assertEqual(reason, "annotated")
            self.assertEqual(got, "<body>" + body + "</body>")
            self.assertEqual(dedupe_with_policy(src, catalog_title="字形", policy="reading"), (got, True))
            self.assertEqual(dedupe_with_policy(src, catalog_title="字形", policy="v13"), (src, False))

    def test_preserve_plate_subtitle_unknown_markup_and_nonadjacent(self):
        for source in ('<h1 title="甲"><img src="plate"/></h1>', '<h1>甲<img src="icon"/></h1>',
                       '<h2 class="secondTitle">甲乙</h2>', '<h2 class="secondTitle"></h2>',
                       '<h3 class="thirdTitle">甲<span>〔注：题〕</span></h3>',
                       '<p>甲</p><h1>甲</h1>', '<h2 class="unknown">甲</h2>'):
            src = "<body><h1>甲</h1>" + source + "</body>"
            self.assertEqual(reading_heading(src, catalog_title="甲")[0], src)
        for src in ("<body><h1>乙</h1><h1>乙</h1></body>",
                    '<body><h1 id="author">甲</h1><h1>甲</h1></body>'):
            self.assertEqual(reading_heading(src, catalog_title="甲")[0], src)


class GlyphTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.epub = self.root / "fixture.epub"
        self.key = hashlib.sha256(b"fake-jpg-for-offline-test").hexdigest()
        self.mapping = self.root / "glyph-map.json"
        self.tag = '<img class="x s-pic" alt="" src="images/a.jpg"/>'

    def render(self, words, char=None):
        make_book(self.epub, words=words)
        self.mapping.write_text(json.dumps({self.key: char}), encoding="utf-8")
        out = wereadlab.markdown_from_epub(self.epub, self.root, include_text=True, glyph_map=self.mapping)
        glyphs = json.loads(Path(out["glyphs"]["report"]).read_text(encoding="utf-8"))
        return (glyphs, Path(out["md"]).read_text(encoding="utf-8"),
                Path(out["txt"]).read_text(encoding="utf-8"))

    def test_supplementary_character_repeated_and_normal_image_untouched(self):
        report, md, txt = self.render("前" + self.tag + "中" + self.tag + "后", "𠀀")
        self.assertEqual((report["unique"], report["resolved"], report["pending"]), (1, 2, 0))
        self.assertIn("前𠀀中𠀀后", md)
        self.assertIn("前𠀀中𠀀后", txt)
        self.assertEqual(report["occurrences"][1]["codepoint"], "U+20000")
        self.assertEqual(md.count("![image]"), 1)
        self.assertEqual(review(self.root / "glyphs.json", [])["unique_unresolved"], 0)

    def test_unknown_preserves_positions_and_one_template_entry(self):
        report, md, txt = self.render("前" + self.tag + "中" + self.tag + "后")
        self.assertIn("前[待核字图 0001]中[待核字图 0002]后", txt)
        self.assertIn("前![待核字图 0001](images/0001.jpg)中", md)
        self.assertEqual([r["image_index"] for r in report["occurrences"]], [1, 2])
        self.assertEqual(read_map(self.root / "glyph-map.template.json"), {self.key: None})
        (self.root / "images/0001.jpg").write_bytes(b"drift")
        with self.assertRaisesRegex(ValueError, "GLYPH_HASH_MISMATCH"):
            review(self.root / "glyphs.json", [])

    def test_same_hash_conflicting_alt_and_map_never_silent(self):
        tag = self.tag.replace('alt=""', 'alt="甲"')
        for words, char in [(tag, "乙"), (tag + tag.replace("甲", "乙"), None)]:
            report, _, txt = self.render(words, char)
            self.assertEqual(report["occurrences"][0]["evidence"], "conflict")
            self.assertIn("[待核字图", txt)

    def test_line_sized_alt_and_ordinary_illustration(self):
        report, md, txt = self.render('前<img style="height:1.2em" alt="𠀀" src="images/a.jpg"/>后')
        self.assertEqual(report["total"], 1)
        self.assertIn("前𠀀后", txt)
        self.assertIn("![image]", md)

    def test_review_groups_repeated_images_and_never_prefills_suggestions(self):
        report, _, _ = self.render(self.tag * 2)
        choices = {self.key: [{"char": "𠀀", "codepoint": "U+20000"}]}
        page = write_review(self.root, report["occurrences"], choices).read_text(encoding="utf-8")
        self.assertEqual(page.count("<section>"), 1)
        self.assertIn("1.1、1.2", page)
        self.assertIn('title="U+20000">𠀀</button>', page)
        self.assertIn('value=""', page)
        self.assertFalse(read_map(self.mapping)[self.key])

    def test_no_candidates_no_font_dependency(self):
        self.render("无行内图")
        result = review(self.root / "glyphs.json", [])
        self.assertEqual(result["candidates"], {})

    def test_invalid_keys_duplicate_mapping_and_non_han(self):
        for raw in ['{"123":"甲"}', json.dumps({self.key: "甲乙"}), json.dumps({self.key: "A"}),
                    '{"%s":"甲","%s":"乙"}' % (self.key, self.key.upper())]:
            self.mapping.write_text(raw, encoding="utf-8")
            with self.assertRaises(ValueError):
                read_map(self.mapping)
