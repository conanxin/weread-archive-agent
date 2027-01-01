"""Synthetic chapter openings, repeated section numbers and zero-text continuations."""
from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile

from tools.format_audit import observe, xml_body
from tools.reading_toc import ReadingTOC
from tools.segment_audit import compare_segments, image_only_evidence


def opening(title="甲", tail='<div class="bodyPic"><img src="portrait"/></div>'):
    return ('<body><p class="bleed-pic"><img src="band"/></p>'
            f'<h1 class="firstTitle">{title}</h1><div data-wr-body="2">{tail}</div></body>')


def section(number):
    return (f'<body><div class="textborder"><h2 class="secondTitle">{number}</h2></div>'
            '<p>合成段落</p></body>')


def archive_check(plan, written, entries, *, damage=lambda a, b: (a, b)):
    nav, ncx = written.markup()
    nav, ncx = damage(nav, ncx)
    with ZipFile(BytesIO(), "w") as archive:
        archive.writestr("OEBPS/nav.xhtml", f"<nav><ol>{nav}</ol></nav>")
        archive.writestr("OEBPS/toc.ncx",
                         f'<ncx><head><meta name="dtb:depth" content="{written.depth}"/></head>'
                         f'<navMap>{ncx}</navMap></ncx>')
        plan.check_archive(archive, entries)


class PlateNavigation(TestCase):
    def pair(self):
        toc = ReadingTOC()
        entries = []
        for name in ("甲", "乙"):
            for label in (name, "1", "2", "3"):
                n = len(entries)+1
                text = opening(label) if label == name else section(label)
                compiled = toc.add(n, text, label, deduped=True)
                entries.append((f"OEBPS/text/chapter_{n:04d}.xhtml", compiled))
        return toc, entries

    def test_restarted_sequences_and_opening_images(self):
        toc, entries = self.pair()
        self.assertEqual([x[0] for x in toc.links], [1, 2, 2, 2]*2)
        self.assertEqual([x[2] for x in toc.links[::4]],
                         ["text/chapter_0001.xhtml", "text/chapter_0005.xhtml"])
        self.assertIn('id="wr-h-1-1"', entries[0][1])
        self.assertNotEqual(toc.links[1][2], toc.links[5][2])
        archive_check(toc, toc, entries)

    def test_mixed_continuation_and_unboxed_titles(self):
        toc = ReadingTOC()
        toc.add(1, opening(tail='<p>正文<img src="b"/></p>'), "甲")
        toc.add(2, '<body><h2 id="s">乙</h2><h3>丙</h3></body>', "乙")
        self.assertEqual([x[0] for x in toc.links], [1, 2, 3])
        self.assertEqual(toc.links[0][2], "text/chapter_0001.xhtml")
        self.assertFalse(toc.numbered_children)

    def test_no_parent_inference_from_css_or_number_alone(self):
        for first in (opening().replace("band", ""), opening().replace("</p>", "图注</p>"),
                      opening().replace(">甲<", ">乙<"), opening().replace('body="2"', 'body="4"'),
                      "<body><h1>甲</h1></body>"):
            toc = ReadingTOC()
            toc.add(1, first, "甲")
            toc.add(2, section("1"), "1")
            self.assertEqual([x[0] for x in toc.links], [1, 1])

    def test_unrelated_titles_or_gaps_close_the_sequence(self):
        for markup, label in ((section("3"), "3"), (section("附录"), "附录"),
                              ("<body><p>说明</p></body>", "说明"),
                              (section("2").replace("textborder", "border"), "2")):
            toc = ReadingTOC()
            toc.add(1, opening(), "甲")
            toc.add(2, section("1"), "1")
            toc.add(3, markup, label)
            toc.add(4, section("2"), "2")
            self.assertEqual([x[0] for x in toc.links], [1, 2, 1, 1])

    def test_matching_flat_trees_still_fail_against_source(self):
        plan, entries = self.pair()
        flat = ReadingTOC()
        for _, label, url in plan.links:
            flat._append(1, label, url)
        with self.assertRaisesRegex(ValueError, "READING_TOC_MISMATCH"):
            archive_check(plan, flat, entries)

    def test_changed_play_order_or_missing_heading_id(self):
        plan, entries = self.pair()
        with self.assertRaisesRegex(ValueError, "READING_TOC_ORDER"):
            archive_check(plan, plan, entries,
                          damage=lambda a, b: (a, b.replace('playOrder="2"', 'playOrder="1"')))
        name, markup = entries[1]
        entries[1] = name, markup.replace("wr-h-2-1", "wrong")
        with self.assertRaisesRegex(ValueError, "READING_TOC_TARGET"):
            archive_check(plan, plan, entries)


class ContinuationChecks(TestCase):
    receipt = dict(ordinal=6, part=2, characters=0, images=2, image_refs=2,
                   note_characters=0, image_only=True)
    image = '<img src="photo"/>'

    def chapter(self, before=0, inside=2):
        body = ('<html><body>合成段落' + self.image*before + '<div data-wr-body="2">' +
                self.image*inside + '</div></body></html>')
        with ZipFile(BytesIO(), "w") as z:
            z.writestr("photo", b"pixel")
            return observe(z, "ch.xhtml", xml_body(body), 6)

    def test_reused_picture_requires_both_occurrences_in_part_two(self):
        src = self.chapter()
        for before, inside in ((0, 2), (1, 1), (0, 1), (2, 0)):
            rows = compare_segments(src, self.chapter(before, inside))
            info = image_only_evidence([self.receipt], rows)
            self.assertEqual(info["expected"], 1)
            self.assertEqual(info["matched"], int(inside == 2))
            self.assertEqual(info["locations"][0]["actual"], inside)

    def test_no_comparison_is_not_a_match_and_no_icon_is_a_plate(self):
        self.assertEqual(image_only_evidence([self.receipt], [])["matched"], 0)
        self.assertTrue(image_only_evidence([self.receipt], [])["issues"])
        note = dict(self.receipt, image_only=False, note_characters=5, images=0)
        self.assertEqual(image_only_evidence([note], [])["expected"], 0)

    def test_conflicting_or_legacy_receipts(self):
        src = self.chapter()
        rows = compare_segments(src, src)
        self.assertTrue(image_only_evidence([dict(self.receipt, images=1)], rows)["issues"])
        legacy = dict(self.receipt, images=None, image_only=False)
        self.assertEqual(image_only_evidence([legacy], rows)["matched"], 1)
