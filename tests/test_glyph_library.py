"""Cross-book checks with programmatically drawn marks only."""
from contextlib import closing
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from zipfile import ZipFile

from tools.glyph_candidates import review, score_holdout
from tools.glyph_library import build, library, pixel_key


def mark(pad=0, offset=0, transparent=False):
    from PIL import Image, ImageDraw
    size = 24 + 2 * pad
    img = Image.new("RGBA", (size, size), (255, 255, 255, 0 if transparent else 255))
    draw = ImageDraw.Draw(img)
    x = 9 + offset + pad
    draw.line((x, pad+2, x, pad+21), fill="black", width=2)
    draw.line((pad+3, pad+8, pad+21, pad+8), fill="black", width=2)
    f = BytesIO()
    img.save(f, format="PNG")
    return f.getvalue()


def digest(raw):
    return sha256(raw).hexdigest()


@unittest.skipUnless(find_spec("PIL") and find_spec("numpy"), "optional matching dependencies")
class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "local #1.sqlite"
        self.raw = mark()
        self.a = self.source("one", "10", self.raw, "甲")
        self.b = self.source("two", "20", mark(3, transparent=True), "甲")

    def source(self, name, book, raw, label):
        root = self.root / name
        (root / "chapters").mkdir(parents=True)
        (root / "catalog.json").write_text(json.dumps({"book": {"formal_book_id": book}}))
        (root / "glyph-map.json").write_text(json.dumps({digest(raw): label}))
        with ZipFile(root / "chapters/0001.epub", "w") as z:
            z.writestr("body/nested/1.png", raw)
            z.writestr("body/2.png", mark(offset=1))
        return root

    def report(self, directory, raw, label=None, **kwargs):
        path = directory / "out" / "glyphs.json"
        path.parent.mkdir(exist_ok=True)
        (path.parent / "test.png").write_bytes(raw)
        row = dict(id=1, sha256=digest(raw), image="test.png", character=label,
                   evidence="map" if label else "unknown", **kwargs)
        path.write_text(json.dumps({"occurrences": [row]}))
        return path

    def test_exact_pixels_ignore_padding_not_stroke_changes(self):
        self.assertEqual(pixel_key(self.raw), pixel_key(mark(3, transparent=True)))
        self.assertNotEqual(pixel_key(self.raw), pixel_key(mark(offset=1)))

    def test_reimport_keeps_other_books_deduplicates_and_accepts_withdrawal(self):
        build(self.db, [self.a, self.b])
        status = build(self.db, [self.a])
        self.assertEqual((status["books"], status["rows"], status["images"]), (2, 2, 1))
        (self.a / "glyph-map.json").write_text("{}")
        self.assertEqual(build(self.db, [self.a])["rows"], 1)
        self.assertFalse(library(self.db, exclude="20")[0])

    def test_reject_duplicate_source_even_with_renamed_directory(self):
        alias = self.source("alias", 10, self.raw, "乙")
        with self.assertRaisesRegex(ValueError, "DUPLICATE_BOOK_ID"):
            build(self.db, [self.a, alias])

    def test_conflicting_pixels_quarantined_for_new_book(self):
        c = self.source("three", "30", self.raw, "乙")
        stats = build(self.db, [self.b, c])
        self.assertEqual((stats["images"], stats["conflicts"]), (0, 1))
        r = review(self.report(self.a, self.raw), [], library_db=self.db)
        self.assertEqual(r["blocked"][digest(self.raw)], "conflict")
        self.assertFalse(r["candidates"])

    def test_failed_refresh_leaves_previous_sources_in_place(self):
        build(self.db, [self.a])
        (self.a / "glyph-map.json").write_text("{}")
        (self.b / "glyph-map.json").write_text(json.dumps({digest(self.raw): "甲"}))
        with self.assertRaisesRegex(ValueError, "MISSING_GLYPH_IMAGES"):
            build(self.db, [self.a, self.b])
        self.assertEqual(library(self.db)[1]["rows"], 1)

    def test_reject_conflict_with_preserve(self):
        (self.a / "glyph-preserve.json").write_text(json.dumps({digest(self.raw): "uncertain"}))
        with self.assertRaisesRegex(ValueError, "GLYPH_PRESERVE_CONFLICT"):
            build(self.db, [self.a])

    def test_candidate_never_imported_without_review(self):
        (self.a / "glyph-map.json").write_text(json.dumps({digest(self.raw): None}))
        self.report(self.a, self.raw, "乙")
        self.assertEqual(build(self.db, [self.a])["rows"], 0)

    def test_reject_damaged_library_row(self):
        build(self.db, [self.a])
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("UPDATE verified SET raw=?", (mark(offset=2),))
        with self.assertRaisesRegex(ValueError, "INVALID_LIBRARY_ENTRY"):
            library(self.db)

    def test_excludes_same_book_and_checks_explicit_id(self):
        build(self.db, [self.a])
        report = self.report(self.a, self.raw)
        r = review(report, [], library_db=self.db)
        self.assertEqual(r["reference_images"], 0)
        with self.assertRaisesRegex(ValueError, "BOOK_ID_MISMATCH"):
            review(report, [], library_db=self.db, book_id="20")
        loose = self.report(self.root, self.raw)
        with self.assertRaisesRegex(ValueError, "MISSING_BOOK_ID"):
            review(loose, [], library_db=self.db)
        self.assertEqual(review(loose, [], library_db=self.db, book_id="20")["reference_images"], 1)

    def test_only_holdout_skips_differently_encoded_copy(self):
        build(self.db, [self.b])
        report = self.report(self.a, self.raw)
        before = report.read_bytes()
        r = review(report, [], library_db=self.db)
        self.assertEqual(r["candidates"][digest(self.raw)][0]["char"], "甲")
        self.assertEqual(report.read_bytes(), before)
        h = review(report, [], library_db=self.db, holdout=True)
        self.assertEqual(h["blocked"][digest(self.raw)], "known_image")
        self.assertFalse(h["candidates"])

    def test_holdout_refuses_in_book_labels_and_untracked_references(self):
        report = self.report(self.a, self.raw, "甲")
        with self.assertRaisesRegex(ValueError, "HOLDOUT_HAS_LABELS"):
            review(report, [], holdout=True)
        with self.assertRaisesRegex(ValueError, "UNTRACKED_HOLDOUT_REFERENCE"):
            review(report, [], references=[report], holdout=True)

    def test_preserve_has_priority_over_known_reference(self):
        build(self.db, [self.b])
        r = review(self.report(self.a, self.raw, preserve="uncertain"), [], library_db=self.db)
        self.assertEqual(r["blocked"][digest(self.raw)], "preserved")
        self.assertFalse(r["candidates"])

    def test_score_by_occurrence_and_by_image_counts_abstentions(self):
        gold = self.root / "answers.json"
        keys = [digest(bytes([i])) for i in range(4)]
        answers = dict(zip(keys, ["甲", "乙", None, "丁"]))
        gold.write_text(json.dumps(answers))
        report = self.root / "test.json"
        report.write_text(json.dumps({"occurrences": [{"sha256": k} for k in keys + keys[:1]]}))
        prediction = {"known_images": [keys[3]], "candidates": {
            keys[0]: [{"char": "乙"}, {"char": "甲"}]}}
        stats = score_holdout(report, prediction, gold)
        self.assertEqual(stats["occurrences"], dict(total=5, known=1, unlabelled=1,
                                                   scored=3, no_candidate=1, top1=0, top3=2))
        self.assertEqual(stats["unique_sha256"]["scored"], 2)
        self.assertEqual(stats["unique_sha256"]["top3"], 1)

    def test_wrong_score_map_rejected(self):
        report = self.report(self.b, mark(2))
        with self.assertRaisesRegex(ValueError, "UNKNOWN_HOLDOUT_IMAGE"):
            score_holdout(report, {"candidates": {}}, self.a / "glyph-map.json")
