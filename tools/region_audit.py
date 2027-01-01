"""Check all projected columns and inline notes, independently of the first book mismatch."""
from bisect import bisect_right
from collections import Counter
from difflib import SequenceMatcher
from itertools import accumulate

from tools.cached_source_parity import visible_text as norm
from tools.note_fidelity import NoteBody
from tools.source_parity_audit import _chapter_xhtml


def raw_note_match(path, markup):
    """The reference is the raw icon label and its block anchor, not the final EPUB."""
    def parse(data):
        parser = NoteBody()
        parser.feed(data)
        parser.close()
        return parser

    local = parse(markup)
    if not path.is_file():
        return not local.notes
    original = parse(_chapter_xhtml(path))
    return (original.notes == local.notes and
            (not local.notes or original.anchor_text == local.anchor_text))


def _blocks(want, got):
    # Trim the common edges before aligning any remaining changes. Cap the
    # quadratic case on corrupt long chapters; ambiguous spans require review.
    a = 0
    while a < min(len(want), len(got)) and want[a] == got[a]:
        a += 1
    yield 0, 0, a
    i, j = len(want), len(got)
    while min(i, j) > a and want[i-1] == got[j-1]:
        i, j = i-1, j-1
    if i > a and j > a:
        diff = SequenceMatcher(None, want[a:i], got[a:j], autojunk=max(i, j)-a > 2000)
        for x, y, size in diff.get_matching_blocks():
            if size:
                yield a+x, a+y, size
    if i < len(want):
        yield i, j, len(want)-i


class RegionAudit:
    def __init__(self, chapters):
        expected = Counter(kind for c in chapters for kind, *_ in c.regions)
        self.results = {kind: dict(expected=expected[kind], checked=0, matched=0,
                                   issues=[], locations=[]) for kind in ("column", "note")}

    def _record(self, kind, chapter, number, size, ok, *, pages=None, reason="CONTENT_OR_POSITION"):
        info = self.results[kind]
        row = dict(ordinal=chapter.ordinal, index=number, characters=size)
        if pages:
            row["pages"] = pages
        info["checked"] += 1
        if ok:
            info["matched"] += 1
        else:
            info["issues"].append(dict(row, reason=reason))
        info["locations"].append(row)

    def epub(self, expected, actual):
        # Text can be identical after a span is unwrapped or a border moves.
        # Compare the two DOMs, including the embedded image identities.
        def regions(c):
            return {(k, n): (a, b) for k, n, a, b in c.regions if k in self.results}
        found = regions(actual)
        for (kind, n), (a, b) in regions(expected).items():
            pair = found.pop((kind, n), None)
            ok = (pair is not None and (pair[0][0], pair[0][3]) == (a[0], a[3])
                  and (pair[1][0], pair[1][3]) == (b[0], b[3])
                  and expected.text[a[0]:b[0]] == actual.text[a[0]:b[0]]
                  and expected.images[a[3]:b[3]] == actual.images[a[3]:b[3]])
            self._record(kind, expected, n, b[0]-a[0], ok, reason="DOM_OR_CONTENT")
        for kind, n in found:
            self.results[kind]["issues"].append(dict(ordinal=expected.ordinal, index=n, reason="EXTRA"))

    def flat(self, chapters, actual, field, *, page_lengths=None):
        # No regions to project. check_plain still compares the entire stream.
        if not any(self.results[k]["expected"] for k in self.results):
            return
        col = ("text", "md", "txt").index(field)
        want = "".join(getattr(c, field) for c in chapters)
        actual = norm(actual)
        blocks = [(0, 0, len(want))] if want == actual else list(_blocks(want, actual))
        starts = [i for i, _, _ in blocks]
        ends = list(accumulate(page_lengths or []))
        offset = 0
        labels = {}
        for c in chapters:
            for kind, n, a, b in c.regions:
                if kind not in self.results:
                    continue
                begin, end = offset+a[col], offset+b[col]
                left, right, length = blocks[bisect_right(starts, begin)-1]
                # One projected occurrence at this anchor, never a global substring search.
                ok = end <= left + length
                if len(actual) == len(want) and right != left:
                    # A moved note can form the longest common subsequence
                    # while its offset in an otherwise equal-length stream is wrong.
                    ok = actual[begin:end] == want[begin:end]
                    if ok:
                        right = left
                if begin == end and a[3] != b[3]:
                    # No textual evidence for an image-only region in this channel.
                    # The independent drawing/asset checks handle these occurrences.
                    self.results[kind].setdefault("image_only", []).append(dict(ordinal=c.ordinal, index=n))
                pages = None
                if ok and ends and end > begin:
                    pages = [bisect_right(ends, right+begin-left)+1, bisect_right(ends, right+end-left-1)+1]
                if actual != want and end > begin:
                    labels.setdefault((kind, want[begin:end]), (c.ordinal, n))
                self._record(kind, c, n, b[col]-a[col], ok, pages=pages)
            offset += len(getattr(c, field))
        # Count equal labels too. An extra copy must not pass just because all
        # expected anchors can still be found. Account for literal prose labels.
        for (kind, label), (ordinal, index) in labels.items():
            if actual.count(label) > want.count(label):
                self.results[kind]["issues"].append(
                    dict(ordinal=ordinal, index=index, reason="EXTRA_COPY"))

    def failed(self):
        return any(r["issues"] or r["matched"] != r["expected"] for r in self.results.values())
