"""Synthetic glyph decisions and rank tests. No font files, accounts or books."""
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_wereadlab import make_book
from tools.glyph_candidates import review, suggest
from tools.glyph_ranking import context_votes, rank, shape_context
from tools.inline_glyphs import read_preserve, read_map
import wereadlab


class RankingTests(unittest.TestCase):
    def test_only_a_visually_supported_character_can_win(self):
        hints = ["甲【□】丙"]
        fonts = [[("戊", .92), ("乙", .91)]]
        self.assertEqual(rank(fonts, [], hints, "甲乙丙")[0]["char"], "乙")
        self.assertEqual(rank(fonts, [], hints, "甲丁丙")[0]["char"], "戊")
        self.assertEqual(rank([[("戊", .92), ("乙", .61)]], [], hints, "甲乙丙")[0]["char"], "戊")

    def test_ambiguous_words_do_not_vote(self):
        self.assertFalse(context_votes(["甲【□】丙"], "甲乙丙 甲丁丙"))
        self.assertFalse(context_votes(["甲【□】丙", "戊【□】庚"], "甲乙丙 戊己庚"))

    def test_boundaries_and_gloss_do_not_supply_an_answer(self):
        for line in ("甲【□】（乙）", "甲【□】□丙", "甲□【□】丙", "【□】丁", "空白"):
            self.assertFalse(context_votes([line], "甲乙丙 乙丁"))

    def test_one_sided_term(self):
        self.assertIn("乙", context_votes(["【□】丙丁"], "甲乙丙丁"))

    def test_shape_quotation_and_ordinary_word(self):
        self.assertTrue(shape_context('状如“【□】”形'))
        self.assertFalse(shape_context('图中【□】形'))
        self.assertFalse(shape_context('名为“【□】”的字'))

    def test_font_agreement_and_extension_character(self):
        a = [("乙", .921), ("甲", .920)]
        b = [("甲", .919)]
        self.assertEqual(rank([a, b], [])[0]["char"], "甲")
        self.assertEqual(rank([a, b, [("𠀀", .96)]], [])[0]["char"], "𠀀")

    def test_weak_examples_cannot_outvote_font(self):
        winner = rank([[("甲", .942)]], [("丁", .924)])[0]
        self.assertEqual(winner["char"], "甲")
        self.assertFalse(rank([], [("乙", .72)]))

    def test_strong_confirmed_example(self):
        choices = rank([[("乙", .965)]], [("甲", .99)])
        self.assertEqual((choices[0]["char"], choices[0]["source"]), ("甲", "reference"))

    def test_top_three_are_distinct_even_for_many_fonts(self):
        output = rank([[("甲", .95), ("乙", .94), ("丙", .93), ("丁", .92)]]*4, [])
        self.assertEqual([o["char"] for o in output], list("甲乙丙"))


class ReviewFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = sha256(b"fake-jpg-for-offline-test").hexdigest()
        self.keep = self.root/"keep.json"
        self.report = self.root/"glyphs.json"
        self.book = self.root/"sample.epub"
        make_book(self.book, words='前<img class="s-pic" src="images/a.jpg" alt=""/>后')

    def run_keep(self, kind):
        self.keep.write_text(json.dumps({self.key: kind}), encoding="utf-8")
        return wereadlab.markdown_from_epub(self.book, self.root, include_text=True, glyph_preserve=self.keep)

    def test_preserved_diagram_and_variant_are_not_pending(self):
        for kind, label in [("diagram", "示意图"), ("variant", "异体原图")]:
            result = self.run_keep(kind)
            self.assertEqual(result["glyphs"]["resolved"], 0)
            self.assertEqual(result["glyphs"]["pending"], 0)
            self.assertIn(f"前[{label} 0001]后", Path(result["txt"]).read_text(encoding="utf8"))
            self.assertIn("](images/", Path(result["md"]).read_text(encoding="utf8"))
            self.assertEqual(review(self.report, [])["candidates"], {})
            self.assertIn("readonly", (self.root/"glyph-review.html").read_text(encoding="utf8"))

    def test_uncertain_stays_pending(self):
        result = self.run_keep("uncertain")
        self.assertEqual(result["glyphs"]["pending"], 1)
        self.assertIn("[待考字图 0001]", Path(result["txt"]).read_text(encoding="utf8"))
        self.assertEqual(read_map(self.root/"glyph-map.template.json"), {self.key: None})

    def test_conflicting_instructions(self):
        self.keep.write_text(json.dumps({self.key: "diagram"}), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "PRESERVE_CONFLICT"):
            read_preserve(self.keep, {self.key: "甲"})
        self.assertEqual(read_preserve(self.keep, {self.key: None}), {self.key: "diagram"})

    def test_invalid_directive(self):
        with self.assertRaisesRegex(ValueError, "INVALID_GLYPH_MAP_ENTRY"):
            self.run_keep("guess")

    def test_conflicting_references_and_duplicate_hashes(self):
        self.run_keep("uncertain")
        row = json.loads(self.report.read_bytes())["occurrences"][0]
        plain = dict(row, preserve=None, evidence="unknown")
        self.report.write_text(json.dumps({"occurrences": [plain]}), encoding="utf8")
        ref = self.root/"ref.json"
        ref.write_text(json.dumps({"occurrences": [dict(plain, character=c, evidence="map")
                                                   for c in "甲乙"]}), encoding="utf8")
        outcome = review(self.report, [], [ref])
        self.assertEqual(outcome["reference_conflicts"], 1)
        self.assertEqual(outcome["reference_images"], 0)
        self.assertEqual(outcome["blocked"][self.key], "conflict")

    def test_later_occurrence_can_be_a_shape_caption(self):
        self.run_keep("uncertain")
        row = json.loads(self.report.read_bytes())["occurrences"][0]
        records = [dict(row, id=n, preserve=None, evidence="unknown") for n in [1, 2]]
        self.report.write_text(json.dumps({"occurrences": records}), encoding="utf8")
        (self.root/"glyph-context.json").write_text(json.dumps({"2": "呈“【□】”形"}), encoding="utf8")
        out = review(self.report, [])
        self.assertEqual((out["skipped_diagrams"], out["unique_unresolved"]), (1, 1))

    @unittest.skipUnless(all(importlib.util.find_spec(n) for n in ("numpy", "PIL", "fontTools")), "optional dependencies")
    def test_copy_of_same_font_does_not_get_another_vote(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("L", (12, 12), 0).save(buf, format="PNG")
        copies = [self.root/name for name in ("a.ttf", "b.ttf")]
        for f in copies:
            f.write_bytes(b"same mocked font")
        with patch("fontTools.ttLib.TTFont") as tt, patch("PIL.ImageFont.truetype") as loader:
            tt.return_value.__enter__.return_value.getBestCmap.return_value = {ord("甲"): "a"}
            loader.return_value.getmask.return_value = Image.new("L", (12, 12), 255).im
            out = suggest({"x": buf.getvalue()}, copies)
        self.assertEqual(loader.call_count, 1)
        self.assertEqual(out["x"][0]["font_votes"], 1)
