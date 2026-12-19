import unittest
from unittest.mock import MagicMock

from tools.screen_audit import compare_screens, tokens, walk


class OpticalTests(unittest.TestCase):
    def setUp(self):
        self.left = "溪水流过旧城墙"
        self.gap = "黑夜前有人把石桥画在纸上"
        self.right = "远方的灯亮起来"
        self.lines = [(1, self.left + self.gap[:6], .98),
                      (2, self.gap[6:] + self.right, .97)]
        self.refs = dict.fromkeys(("local", "raw", "rich", "txt"), self.left + self.right)

    def test_four_way_shared_gap(self):
        r = compare_screens(self.lines, self.refs)
        self.assertFalse(r["aligned"])
        gap, = r["common_gaps"]
        self.assertEqual(gap["screens"], [1, 2])
        self.assertEqual(gap["length"], len(self.gap))
        self.assertEqual(gap["kind"], "SHARED_GAP_CANDIDATE")
        self.assertNotIn(self.gap, str(r))

    def test_single_surviving_version(self):
        self.refs["rich"] = self.left + self.gap + self.right
        r = compare_screens(self.lines, self.refs)
        self.assertFalse(r["common_gaps"])
        self.assertFalse(r["aligned"])

    def test_noise(self):
        lines = [(i, t, .52) for i, t, _ in self.lines]
        self.assertEqual(compare_screens(lines, self.refs)["common_gaps"][0]["kind"],
                         "CHECK_OCR_OR_EDGE")

    def test_edge(self):
        r = compare_screens([(1, self.gap + self.left + self.right, .99)], self.refs)
        self.assertEqual(r["common_gaps"][0]["kind"], "CHECK_OCR_OR_EDGE")

    def test_empty(self):
        self.assertFalse(compare_screens([], self.refs)["aligned"])
        self.assertFalse(compare_screens(self.lines, {"local": ""})["aligned"])

    def test_normalize(self):
        self.assertEqual(tokens("城，\nＡ２。"), "城a2")
        self.assertTrue(compare_screens([(1, self.left + self.right, .99)], self.refs)["aligned"])


class ScreenTests(unittest.TestCase):
    def simulate(self, frames, limit=3):
        def capture(page, url, offset):
            start, height, image = next(rows)
            return {"start": start, "height": height, "total": 1800, "pictures": 0}, image

        def engine(image):
            positions = [60, 900] if image == b"a" else [60, 600]
            return [([(5, y)] * 4, "重复文字", .96) for y in positions], None

        rows = iter(frames)
        return walk(MagicMock(), "url", engine, limit, capture)

    def test_overlap_by_location_preserves_repeated_lines(self):
        info, lines = self.simulate([(0, 1000, b"a"), (840, 960, b"b")])
        self.assertTrue(info["reached_end"])
        self.assertEqual(len(lines), 3)

    def test_jump_or_wrong_start(self):
        for frames in ([(2, 1000, b"a")], [(0, 800, b"a"), (850, 950, b"b")]):
            with self.assertRaisesRegex(ValueError, "SCREEN_DISCONTINUITY"):
                self.simulate(frames)

    def test_repeated_shot(self):
        with self.assertRaisesRegex(ValueError, "REPEATED_FRAME"):
            self.simulate([(0, 1000, b"a"), (840, 960, b"a")])

    def test_truncated(self):
        info, _ = self.simulate([(0, 1000, b"a")], 1)
        self.assertFalse(info["reached_end"])

    def test_picture_excludes_text_but_preserves_small_glyph(self):
        from tools.screen_audit import in_illustration
        box = [(12, 12)] * 4
        self.assertTrue(in_illustration(box, [(0, 0, 100, 80)]))
        self.assertFalse(in_illustration(box, [(0, 0, 22, 22)]))
        self.assertFalse(in_illustration(box, [(25, 25, 100, 100)]))

    def test_picture_only(self):
        def capture(page, url, offset):
            return {"start": 0, "height": 300, "total": 300,
                    "pictures": 1, "regions": [(0, 0, 80, 80)]}, b"pix"

        info, lines = walk(MagicMock(), "url", lambda _: (
            [([(12, 12)] * 4, "图中文字", .98)], None), 2, capture)
        self.assertEqual(info["screens"][0]["picture_tokens"], 4)
        self.assertEqual(lines, [])

    def test_stale_url(self):
        from tools.screen_audit import stable_frame
        page = MagicMock()
        page.url = "other"
        with self.assertRaisesRegex(ValueError, "CHAPTER_CHANGED"):
            stable_frame(page, "book", 0)
