"""No provider login or private data. Deliberately misleading local headings."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import wereadlab
from test_chapter_worker import FixtureProvider, fixture_workspace, run
from tools.book_assembly import assemble_book
from tools.catalog_snapshot import build_catalog, save_catalog
from tools.catalog_toc import CatalogTOC, navigation
from tools.checkpoint_queue import init_queue
from tools.protected_toc import read_trees
from tools.rebuild_toc import rebuild_toc


def sample():
    return build_catalog([
        dict(chapterUid=101, wordCount=1, title="封面", level=1),
        dict(chapterUid=200, wordCount=10, title="卷", level=1, anchors=[
            dict(anchor="v", title=" 卷 ", level=1, unrelated="ignore"),
            dict(anchor="甲 1", title="同名", level=2),
            dict(anchor="s", title="小节", level=3)]),
        dict(chapterUid=400, wordCount=10, title="下一节", level=3),
        dict(chapterUid=500, wordCount=10, title="同名", level=2),
    ], title="样书", author="", book_id="a", reader_id="r", upstream_sha=None)


class Outline(unittest.TestCase):
    def test_inline_parent_across_files_and_same_label_elsewhere(self):
        cat = sample()
        self.assertNotIn("unrelated", cat["chapters"][1]["anchors"][0])
        toc = navigation(cat)
        raw = ('<body><img/><h1 id="v">卷</h1><h2>正文标题</h2>'
               '<span id="甲 1"/><a name="s"/></body>')
        self.assertEqual(toc.add(1, raw, "卷"), raw)
        self.assertEqual(toc.summary()["aliases"], 1)
        self.assertEqual([d for d, _, _ in toc.links], [1, 2, 3, 3, 2])
        self.assertEqual(toc.links[0][2], "text/chapter_0001.xhtml")
        self.assertEqual(toc.links[1][2], "text/chapter_0001.xhtml#%E7%94%B2%201")
        self.assertEqual(toc.roots[0].children[0].children[1].label, "下一节")
        self.assertEqual(toc.roots[0].children[1].label, "同名")
        self.assertNotIn("正文标题", toc.markup()[0])

    def test_later_same_level_repeat_is_a_real_target(self):
        cat = sample()
        cat["chapters"][1]["anchors"].append(dict(title="卷", level=1, anchor="again"))
        cat["chapters"][2]["level"] = 2
        toc = navigation(cat)
        self.assertEqual(toc.aliases, 1)
        self.assertEqual(toc.links[3], (1, "卷", "text/chapter_0001.xhtml#again"))

    def test_invalid_or_partial_depth_is_not_silently_flattened(self):
        for value in (None, True, 0, -1, 5, "2"):
            cat = sample()
            cat["chapters"][2]["level"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "TOC_LEVEL"):
                navigation(cat)

    def test_excluded_parent_is_not_skipped(self):
        cat = sample()
        cat["chapters"][1]["selected_for_export"] = False
        with self.assertRaisesRegex(ValueError, "EXCLUDED_NODE"):
            navigation(cat)

    def test_anchor_failures_include_alias_and_wrong_order(self):
        for ids in (["甲 1", "s"], ["v", "s"], ["v", "s", "甲 1"], ["v", "甲 1", "s", "s"]):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, "TOC_TARGET"):
                CatalogTOC(sample()).add(
                    1, "<body>" + "".join(f'<p id="{k}"/>' for k in ids) + "</body>", "卷")

    def test_duplicate_anchor_in_metadata(self):
        cat = sample()
        cat["chapters"][1]["anchors"][1]["anchor"] = "v"
        with self.assertRaisesRegex(ValueError, "TOC_ANCHOR"):
            navigation(cat)


class Rebuild(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.book, self.catalog, self.db, self.cookie = fixture_workspace(self.root)
        run(FixtureProvider(), self.catalog, self.db, self.cookie, limit=2)
        self.src = self.root / "old.epub"
        assemble_book(db_path=self.db, catalog_path=self.catalog, output=self.src,
                      inspector=wereadlab.inspect_epub)
        self.ref = self.book / "reference.json"
        self.output = self.root / "new.epub"
        self.data = json.loads(self.catalog.read_bytes())
        for i, r in enumerate(self.data["chapters"], 1):
            r["level"] = i
        save_catalog(self.data, self.ref)

    def cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = wereadlab.main(["rebuild-toc", str(self.src), "--catalog", str(self.catalog),
                                   "--reference", str(self.ref), "--json", *args])
        return code, json.loads(buf.getvalue())

    def test_cli_dry_run_then_rebuild_readback_and_idempotence(self):
        old = self.src.read_bytes()
        code, report = self.cli()
        self.assertEqual(code, 0)
        self.assertTrue(report["changed"])
        self.assertFalse(report["written"])
        code, report = self.cli("--output", str(self.output))
        self.assertEqual((code, report["written"], report["entries"]), (0, True, 2))
        self.assertEqual(self.src.read_bytes(), old)
        with ZipFile(self.src) as src, ZipFile(self.output) as dst:
            self.assertEqual(dst.namelist(), src.namelist())
            self.assertEqual({n for n in src.namelist() if src.read(n) != dst.read(n)},
                             {"OEBPS/nav.xhtml", "OEBPS/toc.ncx"})
            self.assertEqual([d for d, *_ in read_trees(dst)[0][-1]], [1, 2])
        self.assertFalse(rebuild_toc(self.output, self.catalog, self.ref)["changed"])
        self.assertEqual(self.cli("--output", str(self.output))[0], 2)

    def test_custom_tree_is_not_replaced_even_at_equal_count(self):
        rebuild_toc(self.src, self.catalog, self.ref, self.output)
        self.data["chapters"][1]["level"] = 1
        save_catalog(self.data, self.ref)
        with self.assertRaisesRegex(ValueError, "EXISTING_TOC_PROTECTED"):
            rebuild_toc(self.output, self.catalog, self.ref)

    def test_catalog_uid_title_words_and_book_drift(self):
        for field in ("chapter_uid", "title", "word_count", "formal_book_id"):
            changed = deepcopy(self.data)
            row = changed["book"] if field == "formal_book_id" else changed["chapters"][1]
            row[field] = "different"
            save_catalog(changed, self.ref)
            code, d = self.cli("--output", str(self.output))
            self.assertEqual((code, d["error_code"]), (2, "TOC_CATALOG_DRIFT"))
            self.assertFalse(self.output.exists())

    def test_wrong_epub_id_and_no_overwrite(self):
        self.data["book"]["formal_book_id"] = "other"
        save_catalog(self.data, self.ref)
        with self.assertRaisesRegex(ValueError, "BOOK_MISMATCH"):
            rebuild_toc(self.src, self.ref)
        with self.assertRaisesRegex(ValueError, "CATALOG_TOC_LEVEL"):
            rebuild_toc(self.src, self.catalog)

    def test_new_snapshot_drives_assembly_and_format_check(self):
        from tools.format_audit import audit
        folder = self.root / "fresh"
        folder.mkdir()
        catalog = folder / "catalog.json"
        save_catalog(self.data, catalog)
        db = folder / "chapters.sqlite"
        init_queue(catalog, db)
        run(FixtureProvider(), catalog, db, self.cookie, limit=2)
        report = assemble_book(db_path=db, catalog_path=catalog, output=self.output,
                               reading_edition=True, inspector=wereadlab.inspect_epub)
        self.assertEqual(report["toc"]["source"], "catalog")
        self.assertEqual(report["toc"]["entries"], 2)
        self.assertEqual(report["toc"]["roots"], 1)
        with ZipFile(self.output) as z:
            self.assertEqual([r[0] for r in read_trees(z)[0][-1]], [1, 2])
        result = audit(folder, epub=self.output)
        self.assertTrue(result["formats"]["epub"]["navigation"]["verified"])

    def test_missing_target_stops_before_writing(self):
        self.data["chapters"][0]["anchors"] = [dict(title="子节", level=2, anchor="lost")]
        save_catalog(self.data, self.ref)
        code, data = self.cli("--output", str(self.output))
        self.assertEqual((code, data["error_code"]), (2, "CATALOG_TOC_TARGET"))
        self.assertFalse(self.output.exists())
