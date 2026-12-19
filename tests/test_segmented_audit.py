"""Offline books built entirely from synthetic text and small generated fixtures."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import wereadlab
from test_chapter_worker import fixture_workspace, run
from test_reading_fidelity import MultiProvider
from tools.audit_coverage import reconcile, save_reader_batch
from tools.chapter_bodies import evidence
from tools.format_audit import audit, observe, xml_body
from tools.heading_rules import reading_heading
from tools.region_audit import RegionAudit
from tools.repair_epub_images import repair_epub_images


def result(n, match=True, rich=None):
    row = dict(ordinal=n, match=match, raw=dict(text_equal=match), chapter=dict(text_equal=match))
    if rich is not None:
        row["rich"] = dict(raw=rich, chapter=rich)
    return row


def screen():
    return dict(ordinal=1, reached_end=True, screens=[dict(screen=1, top=0, bottom=300)],
                height=300, reader_pages=1, status="SCREEN_REVIEW",
                sources={k: dict(tokens=2, aligned=2, screen_ratio=1, source_ratio=1)
                         for k in ("local", "raw", "txt", "rich")})


class Coverage(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.catalog, self.db, _ = fixture_workspace(Path(tmp.name))
        self.qa = self.root/"qa"
        self.qa.mkdir()
        self.signature = sha256(self.catalog.read_bytes()).hexdigest()
        (self.root/"chapters").mkdir(exist_ok=True)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE chapters SET state='COMPLETE'")
        db.close()
        for n in [1, 2]:
            (self.root/f"chapters/{n:04d}.bodies.json").write_text(json.dumps(
                evidence('<body>甲</body><body><img src="a"/></body>')))

    def batch(self, name, ids, rows, **extra):
        data = dict(requested=ids, results=rows, eligible=2, **extra)
        (self.qa/f"reader-{name}.json").write_text(json.dumps(data))

    def test_interrupted_then_resumed_keep_variants(self):
        self.batch("a", [1, 2], [result(1, False, True)], status="READER_INCONCLUSIVE", active=2)
        d = reconcile(self.root)
        self.assertEqual(d["reader"]["requested_missing"], [2])
        self.assertEqual(d["reader"]["next_batch"], [2])
        self.assertEqual(d["reader"]["percent"], 50)
        self.batch("b", [2], [result(2)], catalog_sha256=self.signature)
        d = reconcile(self.root)
        self.assertEqual(d["status"], "COVERAGE_RECONCILED")
        self.assertEqual(d["legacy_unbound_files"], {"reader": 1})
        self.assertEqual(d["reader"]["review"], [1])
        self.assertEqual(d["reader"]["duplicates"], [])
        self.assertEqual(d["rich"]["ordinals"], [1])
        self.assertEqual(d["segments"]["parts"], 4)
        self.assertTrue(d["segments"]["details"][1]["image_only"])
        self.assertFalse(d["full_book_confirmed"])

    def test_persist_interrupted_batches_and_split_review_groups(self):
        save_reader_batch(self.root, dict(results=[]))
        self.assertEqual(list(self.qa.iterdir()), [])
        row = result(1, False, True)
        row["title_difference"] = "TXT_OMITS_TITLE"
        save_reader_batch(self.root, dict(requested=[1, 2], results=[row], status="READER_INCONCLUSIVE"))
        row = result(2, False, True)
        row["rich"]["txt_omits_note_chars"] = 5
        save_reader_batch(self.root, dict(requested=[2], results=[row]))
        summary = reconcile(self.root)["reader"]
        self.assertTrue(summary["reconciled"])
        self.assertEqual(summary["review_groups"], dict(title=[1], note=[2], other=[]))

    def test_queue_gap_failed_and_missing_row(self):
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE chapters SET state='FAILED' WHERE ordinal=1")
            db.execute("DELETE FROM chapters WHERE ordinal=2")
        db.close()
        self.batch("a", [1, 2], [result(1), result(2)])
        d = reconcile(self.root)
        self.assertEqual(d["queue"]["failed"], [1])
        self.assertEqual(d["queue"]["absent"], [2])
        self.assertEqual(d["reader"]["covered"], 2)
        self.assertEqual(d["status"], "COVERAGE_INCOMPLETE")

    def test_pending_running_not_resumed_as_complete(self):
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE chapters SET state='RUNNING' WHERE ordinal=2")
            db.execute("UPDATE chapters SET state='PENDING' WHERE ordinal=1")
        db.close()
        d = reconcile(self.root)
        self.assertEqual(d["queue"]["running"], [2])
        self.assertEqual(d["queue"]["pending"], [1])
        self.assertEqual(d["reader"]["next_batch"], [])

    def test_duplicate_and_outside_results_do_not_fill_gap(self):
        self.batch("a", [1], [result(1)])
        self.batch("b", [1, 3], [result(1), result(3)])
        d = reconcile(self.root)
        self.assertEqual(d["reader"]["duplicates"], [1])
        self.assertEqual(d["reader"]["unexpected"], [3])
        self.assertEqual(d["reader"]["never_requested"], [2])
        self.assertEqual(d["reader"]["covered"], 1)
        self.assertEqual(d["status"], "COVERAGE_INCOMPLETE")

    def test_wrong_book_same_size_incomplete_json_and_non_results(self):
        self.batch("a", [1, 2], [result(1), result(2)], catalog_sha256="other")
        self.batch("b", [2], [result(1), dict(ordinal=2)])
        (self.qa/"reader-c.json").write_text("{")
        d = reconcile(self.root)
        self.assertEqual(d["reader"]["missing"], [1, 2])
        self.assertEqual(d["rejected"], dict(foreign_reader=1, invalid_row=2, invalid_reader=1))

    def test_screen_summary_partial_and_page_counts(self):
        checks = self.root/"screen-checks"
        checks.mkdir()
        (self.qa/"screen.json").write_text(json.dumps(dict(status="SCREEN_BOOK_REVIEW", results=[1, 2])))
        (checks/"0001.json").write_text(json.dumps(screen()))
        (checks/"0002.partial.json").write_text(json.dumps(dict(screen(), ordinal=2)))
        d = reconcile(self.root, pdf_pages=10, manual_pages=[1, 4, 4], sampled_pages=[1, 3, 5])
        self.assertEqual(d["rejected"], {})
        self.assertEqual(d["ocr"]["review"], [1])
        self.assertEqual(d["ocr"]["covered"], 1)
        self.assertEqual(d["reader"]["covered"], 0)
        self.assertEqual(d["manual_pdf"]["percent"], 20)
        self.assertEqual(d["sampled_pdf"]["percent"], 30)
        with self.assertRaisesRegex(ValueError, "PAGE_OUT_OF_RANGE"):
            reconcile(self.root, pdf_pages=2, manual_pages=[0])

    def test_discontinuous_optical_record_is_not_coverage(self):
        (self.qa/"screen1.json").write_text(json.dumps(dict(screen(), height=600)))
        d = reconcile(self.root)
        self.assertEqual(d["rejected"], dict(incomplete_ocr=1))
        self.assertEqual(d["ocr"]["covered"], 0)

    def test_missing_and_broken_segments_cli(self):
        (self.root/"chapters/0001.bodies.json").unlink()
        (self.root/"chapters/0002.bodies.json").write_text('{"bodies":[null]}')
        with redirect_stdout(StringIO()) as output:
            code = wereadlab.main(["audit-coverage", "--book-dir", str(self.root), "--json"])
        s = json.loads(output.getvalue())["segments"]
        self.assertEqual((code, s["missing"], s["invalid"]), (2, [1], [2]))
        self.assertNotIn(str(self.root), output.getvalue())


def observe_text(value, n=1):
    return observe(None, "c.xhtml", xml_body("<html><body>"+value+"</body></html>"), n)


class Regions(unittest.TestCase):
    source = ('A<div class="border">First</div>B<span class="weread-note-marker">〔注：note〕</span>'
              'C<div class="border">Second</div>D')

    def test_identical_text_lost_semantics(self):
        a = observe_text(self.source)
        for changed, key in [(self.source.replace("weread-note-marker", "plain"), "note"),
                             (self.source.replace("border", "plain", 1), "column")]:
            b = observe_text(changed)
            self.assertEqual(a.text, b.text)
            check = RegionAudit([a])
            check.epub(a, b)
            self.assertTrue(check.failed())
            self.assertTrue(check.results[key]["issues"])

    def test_two_disjoint_errors_and_no_cascade(self):
        a = observe_text(self.source)
        check = RegionAudit([a])
        check.flat([a], a.text.replace("First", "").replace("note", "wrong"), "text")
        self.assertEqual(check.results["column"]["matched"], 1)
        self.assertEqual(check.results["note"]["matched"], 0)
        self.assertNotIn("First", str(check.results))

    def test_same_label_on_two_chapters_and_pdf_page_span(self):
        a, b = [observe_text(self.source, n) for n in (1, 2)]
        check = RegionAudit([a, b])
        check.flat([a, b], a.text+b.text.replace("〔注：note〕", ""), "text",
                   page_lengths=[3, len(a.text)-3, len(b.text)-8])
        self.assertEqual(check.results["column"]["locations"][0]["pages"], [1, 2])
        self.assertEqual(check.results["note"]["matched"], 1)
        self.assertEqual(check.results["note"]["issues"][0]["ordinal"], 2)

    def test_moving_an_intact_note_to_another_character(self):
        a = observe_text('A<span class="weread-note-marker">〔注：longnote〕</span>B')
        check = RegionAudit([a])
        check.flat([a], 'AB〔注：longnote〕', "text")
        self.assertEqual(check.results["note"]["matched"], 0)

    def test_extra_duplicate_column(self):
        a = observe_text(self.source)
        check = RegionAudit([a])
        check.flat([a], a.txt+"Second", "txt")
        self.assertTrue(check.failed())
        self.assertIn("EXTRA_COPY", str(check.results["column"]))

    def test_extra_duplicate_note(self):
        a = observe_text(self.source)
        check = RegionAudit([a])
        check.flat([a], a.txt+"〔注：note〕", "txt")
        self.assertTrue(check.failed())
        self.assertIn("EXTRA_COPY", str(check.results["note"]))

    def test_two_illustrated_heading_styles_do_not_consume_columns(self):
        plate = ('<p class="bleed-pic"><img src="a"/></p><h2 class="secondTitle title-c">上</h2>'
                 '<p class="bleed-pic1"><img src="b"/></p><h2 class="title sigil_not_in_toc">下</h2>')
        group = ('<div class="textborder"><h3 class="fourthTitle title-l">上</h3>'
                 '<h3 class="thirdTitle sigil_not_in_toc">下</h3></div>')
        for fragment in (plate, group):
            raw = "<body><h1>上下</h1>"+fragment+"</body>"
            self.assertEqual(reading_heading(raw, catalog_title="上下"), ("<body>"+fragment+"</body>", "exact"))
            for bad in (raw.replace(">上<", ">另<"), raw.replace(">上<", ">上<b>内</b><"),
                        raw.replace("</p>", "正文</p>").replace("</div>", "<p>正文</p></div>")):
                self.assertEqual(reading_heading(bad, catalog_title="上下")[0], bad)


class RealPipeline(unittest.TestCase):
    def test_cross_book_region_counts_and_damage(self):
        with TemporaryDirectory() as tmp:
            for index in (1, 2):
                root, cat, db, cookie = fixture_workspace(Path(tmp)/str(index))
                provider = MultiProvider()
                provider.markup = ('<body><p>' + "引言"*80 + '</p></body><body>' +
                                   '<div class="border"><p>合成专栏</p></div>'*index +
                                   '<p>后文<img src="Images/note.png" alt="合成注释"/></p></body>')
                def repair(src, dst, **kw):
                    return repair_epub_images(src, dst, downloader=lambda _: self.fail("network"))
                self.assertEqual(run(provider, cat, db, cookie, limit=2, repairer=repair)["complete"], 2)
                with redirect_stdout(StringIO()) as output:
                    code = wereadlab.main(["book", "assemble", "--reading-edition", "--db", str(db),
                                          "--format", "md", "--format", "txt", "--json"])
                self.assertEqual(code, 0, output.getvalue())
                report = json.loads(output.getvalue())
                checks = report["format_audit"]
                for fmt in ("md", "txt", "epub"):
                    regions = checks["formats"][fmt]["regions"]
                    self.assertEqual(regions["column"]["matched"], 2*index)
                    self.assertEqual(regions["note"]["matched"], 2)
                self.assertEqual(checks["coverage"]["segments"]["details"][1]["notes"], 1)
                files = {k: Path(v) for k,v in report["artifacts"].items()}
                self.assertEqual(audit(root, **files, require_reader=True)["status"], "FORMAT_AUDIT_REVIEW")
                for fmt, term in (("txt", "合成注释"), ("md", "合成专栏")):
                    f = files[fmt]
                    f.write_text(f.read_text("utf8").replace(term, "", 1), encoding="utf8")
                damaged = audit(root, **files)
                self.assertTrue(damaged["formats"]["epub"]["ok"])
                self.assertEqual(damaged["formats"]["txt"]["regions"]["note"]["matched"], 1)
                self.assertEqual(damaged["formats"]["md"]["regions"]["column"]["matched"], 2*index-1)
                self.assertNotIn("合成注释", repr(damaged))
