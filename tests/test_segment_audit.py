"""No real book files. Exercise final DOM boundaries, not only the raw receipts."""
from io import BytesIO
from unittest import TestCase
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from tools.format_audit import observe
from tools.segment_audit import compare_segments


class Segments(TestCase):
    def read(self, markup):
        with ZipFile(BytesIO(), "w") as archive:
            for key in ("a", "b"):
                archive.writestr(key, key.encode())
            return observe(archive, "chapter.xhtml", ET.fromstring("<body>"+markup+"</body>"), 7)

    def compare(self, middle, tail="尾", marker="2"):
        def parts(images, end, marker):
            return self.read(f'首<div data-wr-body="{marker}">{images}</div>'
                             f'<div data-wr-body="3">{end}</div>')
        return compare_segments(parts(self.images, "尾", "2"), parts(middle, tail, marker))

    images = '<img src="a"/><img src="b"/><img src="a"/>'

    def test_reuse_and_implicit_first(self):
        rows = self.compare(self.images)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["expected"]["images"], 3)
        self.assertTrue(rows[1]["image_only"])
        self.assertFalse(any(r["issues"] for r in rows))

    def test_swap_and_same_count_substitution(self):
        for replacement in ('<img src="b"/><img src="a"/><img src="a"/>',
                            '<img src="b"/><img src="b"/><img src="a"/>'):
            row = self.compare(replacement)[1]
            self.assertEqual(row["first_image_difference"], 1)
            self.assertIn("image_content_or_order", row["issues"])

    def test_repeat_lost(self):
        row = self.compare(self.images.rsplit("<", 1)[0])[1]
        self.assertEqual(row["first_image_difference"], 3)
        self.assertIn("image_count", row["issues"])

    def test_equal_length_text_change_and_marker(self):
        rows = self.compare(self.images, "改", "4")
        self.assertIn("boundary", rows[1]["issues"])
        self.assertIn("text", rows[2]["issues"])
        self.assertNotIn("改", str(rows))

    def test_last_plate_lost(self):
        a = self.read('首<div data-wr-body="2">'+self.images+'</div>')
        rows = compare_segments(a, self.read("首"))
        self.assertEqual(rows[0]["issues"], [])
        self.assertEqual(rows[1]["issues"], ["missing"])

    def test_anchor_moves_inside_segment(self):
        rows = compare_segments(self.read('首<div data-wr-body="2">甲'+self.images+'</div>'),
                                self.read('首<div data-wr-body="2">'+self.images+'甲</div>'))
        self.assertEqual(rows[1]["issues"], ["image_position"])

    def test_cross_boundary(self):
        rows = self.compare("", self.images+"尾")
        self.assertEqual([row["part"] for row in rows if row["issues"]], [2, 3])
