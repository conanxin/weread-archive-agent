import unittest

from tools.screen_cross import decide, evidence, focus, glyph_decision, select_spans


class CrossChecks(unittest.TestCase):
    def test_unique_match(self):
        text = "桥边青柳低垂江上行船经过日渐西斜"
        r = evidence(text, text, 6, 5)
        self.assertTrue(r["exact"])
        self.assertNotIn("青柳", str(r))

    def test_repeated_without_context(self):
        text = "春风又绿江南岸明月何时照我还"
        self.assertFalse(evidence(text * 2, text, 4, 4)["exact"])

    def test_duplicate_observation(self):
        text = "abcdefghijklmno"
        self.assertFalse(evidence(text, text * 2, 6, 4)["exact"])

    def test_overlapping_occurrences(self):
        self.assertFalse(evidence("a" * 15, "a" * 14, 5, 3)["exact"])

    def test_insertions_are_not_exact(self):
        r = evidence("abcde12345uvwxy", "abcde123X45uvwxy", 6, 5)
        self.assertEqual(r["matched"], 5)
        self.assertFalse(r["exact"])

    def test_short_and_out_of_bounds(self):
        self.assertFalse(evidence("12345678", "12345678", 1, 8)["exact"])
        for pos, length in [(0, 1), (1, 0), (3, 4)]:
            with self.assertRaises(ValueError):
                evidence("abc", "abc", pos, length)

    def test_decisions(self):
        yes, no = {"exact": True}, {"exact": False}
        self.assertEqual(decide(yes, yes), "BOTH_MATCH")
        self.assertEqual(decide(no, yes), "RAPID_MATCH")
        self.assertEqual(decide(yes, no), "WINDOWS_MATCH")
        self.assertEqual(decide(no, no), "VISUAL_REVIEW")

    def test_crop_requires_anchors(self):
        self.assertEqual(focus("abc", [], 2, 1, 500), (0, 500))
        rows = [([(4, 250)], "123456789", 0)]
        self.assertEqual(focus("123456789", rows, 4, 1, 500), (155, 346))

    def test_target_selection(self):
        g = dict(offset=20, length=10, screens=[2, 3])
        v = dict(offset=20, length=10, category="AMBIGUOUS", local_offset=19, local_length=8)
        r = dict(order_check=dict(common_gaps=[g], spans=[v]))
        self.assertEqual(list(select_spans(r)), [])
        self.assertEqual(list(select_spans(r, [19]))[0]["screens"], [2, 3])
        v["category"] = "RECOGNITION_VARIANT"
        self.assertEqual(len(list(select_spans(r, [19]))), 1)
        v["offset"] += 1
        with self.assertRaises(ValueError):
            list(select_spans(r))

    def test_no_majority_on_uncertain_shapes(self):
        for ranking in [[], [("A", .97)], [("A", .9), ("B", .88), ("C", .1)],
                        [("B", .98), ("A", .65), ("C", .3)]]:
            self.assertEqual(glyph_decision(ranking, "A"), "VISUAL_REVIEW")
        self.assertEqual(glyph_decision([("A", .95), ("B", .62), ("C", .37)], "A"),
                         "GLYPH_SUPPORTED")
