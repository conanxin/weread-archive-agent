"""Measure the displayed axes of each draw, including repeated image objects."""
from collections import Counter, defaultdict
from math import hypot, isfinite
import re

TOLERANCE = .03
_DRAW = re.compile(rb"(?m)^[ \t]*(/([A-Za-z0-9_.-]+)[ \t]+Do)[ \t]*\r?$")


def relative_ratio(info):
    a, b, c, d, _, _ = info["transform"]
    w, h = hypot(a, b), hypot(c, d)
    if not w or not h or not info["width"] or not info["height"] or not isfinite(w + h):
        return None
    if abs(a*c + b*d) > 1e-5 * w * h:
        return None  # shear is not an aspect-only issue
    return (w / h) / (info["width"] / info["height"])


def plan(doc, mismatches):
    """Only edit standalone direct draws in unshared page streams. Never edit a Form."""
    uses = Counter(ref for page in doc for ref in page.get_contents())
    edits = defaultdict(list)
    expected = {}
    for number, targets in mismatches.items():
        page = doc[number]
        if page.get_xobjects():
            return None
        info = page.get_image_info()
        names = {row[7]: row[0] for row in page.get_images(full=True)}
        draws = []
        for stream in page.get_contents():
            data = doc.xref_stream(stream)
            if re.search(rb"(?:^|\s)BI\s", data):
                return None
            draws.extend((stream, m) for m in _DRAW.finditer(data))
        if len(draws) != len(info):
            return None
        boxes = [row["bbox"] for row in info]
        for index, ref in targets:
            stream, match = draws[index]
            if uses[stream] != 1 or names.get(match[2].decode("ascii")) != ref:
                return None
            row = info[index]
            a, b, c, d, _, _ = row["transform"]
            ratio = relative_ratio(row)
            if not ratio or b or c or not a or not d:
                return None
            # A local unit-square transform confines the image to its old box.
            # q/Q preserves the outer CTM, clipping path, text and later draws.
            sx, sy = min(1., 1 / ratio), min(1., ratio)
            cm = f"q {sx:.10f} 0 0 {sy:.10f} {(1-sx)/2:.10f} {(1-sy)/2:.10f} cm "
            edits[stream].append((match.start(1), match.end(1), cm.encode() + match[1] + b" Q"))
            x0, y0, x1, y1 = row["bbox"]
            dx, dy = (1-sx)*(x1-x0)/2, (1-sy)*(y1-y0)/2
            boxes[index] = (x0+dx, y0+dy, x1-dx, y1-dy)
        expected[number] = boxes, page.get_text()
    return edits, expected


def apply(doc, edits):
    for stream, changes in edits.items():
        data = doc.xref_stream(stream)
        for start, end, replacement in reversed(changes):
            data = data[:start] + replacement + data[end:]
        doc.update_stream(stream, data)


def verified(doc, expected):
    for number, (boxes, text) in expected.items():
        page = doc[number]
        observed = page.get_image_info()
        if len(boxes) != len(observed) or page.get_text() != text:
            return False
        for box, row in zip(boxes, observed):
            if any(abs(a-b) > .01 for a, b in zip(box, row["bbox"])):
                return False
    return True
