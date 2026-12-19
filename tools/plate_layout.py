"""Recognize sparse table/map chapters and check their physical PDF drawings."""
from __future__ import annotations

import html
from html.parser import HTMLParser
import re
import xml.etree.ElementTree as ET

from tools.image_refs import image_dimensions, is_image

_TITLE = re.compile(r"(?:注音释义|名录|附表|表格|一览表|年表|对照表|统计表|索引表|导视图|导览图|平面图)$")
_CONTINUED = re.compile(r"续表(?:[一二三四五六七八九十0-9]+)?$")
_BLOCK = ("display:block;margin:0 auto;padding:0;text-align:center;"
          "width:100%;max-width:100%;break-inside:avoid;page-break-inside:avoid")
_BREAK = "break-before:page;page-break-before:always"
_CAPTION = "margin:0 0 .3em;break-after:avoid;page-break-after:avoid;text-align:center"


def _tag(node):
    return node.tag.rsplit("}", 1)[-1].lower()


def _text(node):
    return "".join("".join(node.itertext()).split())


def _fit(width):
    return (f"display:block;width:{width}%;max-width:100%;height:auto;"
            "max-height:none;object-fit:contain;margin:0 auto")


def _table_plan(body, title, read):
    """Return element -> style changes only for a whole, unambiguous plate run.

    Captions can be in the wrapper or stand immediately before it. A hint in
    the title alone cannot make prose, a glyph or a strip into a table.
    """
    if body is None or (body.text or "").strip():
        return {}
    blocks = []
    for child in body:
        if (child.tail or "").strip():
            return {}
        if child.get("data-wr-body") and not (child.text or "").strip():
            blocks.extend(child)
        else:
            blocks.append(child)
    edits = {}
    pending = None
    count = 0
    continuation = False
    for number, node in enumerate(blocks):
        if (node.tail or "").strip():
            return {}
        text = _text(node)
        pictures = [e for e in node.iter() if is_image(_tag(e))]
        if not pictures:
            if not count and (not text or text == "".join(title.split())):
                continue
            if (count and pending is None and number == len(blocks) - 1
                    and _tag(node) == "p" and "img-note-c" in node.get("class", "").split()
                    and len(text) <= 80):
                continue
            if count and pending is None and _tag(node) == "p" and _CONTINUED.fullmatch(text):
                pending = node
                continue
            return {}
        if (len(pictures) != 1 or _tag(node) not in {"div", "figure", "p"}
                or _tag(pictures[0]) != "img" or (text and not _CONTINUED.fullmatch(text))
                or (not count and text) or (pending is not None and text)):
            return {}
        image = pictures[0]
        if (set(image.get("class", "").split()) & {"s-pic", "h-pic", "inline"}
                or not image.get("src")):
            return {}
        dimensions = image_dimensions(read(image.get("src")))
        if not dimensions:
            return {}
        w, h = dimensions
        if w < 600 or h < 500 or not .45 <= w / h <= 2.7:
            return {}
        if pending is not None:
            edits[pending] = _BREAK + ";" + _CAPTION
            continuation = True
        if text:
            continuation = True
            for caption in node.iter():
                if _tag(caption) in {"p", "figcaption"} and _text(caption) == text:
                    edits[caption] = _CAPTION
        edits[node] = _BLOCK + (";" + _BREAK if count and pending is None else "")
        # A4 reserves room for a heading on the first page. Keep aspect ratio.
        width = min(100, int((150 if count else 140) * w / h))
        edits[image] = _fit(width)
        pending = None
        count += 1
    if pending is not None or not (continuation or _TITLE.search("".join(title.split()))):
        return {}
    return edits


def plate_plan(body, title, read):
    edits = _table_plan(body, title, read)
    if edits or body is None:
        return edits
    # A forced page break followed by a tall inline image plus line-height
    # and paragraph margins can leave a blank page in front of the image.
    for part in body:
        if not part.get("data-wr-body") or len(part) != 1 or _text(part):
            continue
        box = part[0]
        if (_tag(box) != "div" or box.get("class") != "bodyPic" or len(box) != 1
                or not re.search(r"(?:^|;)\s*page-break-before\s*:\s*always\s*(?:;|$)",
                                 box.get("style", ""), re.I)):
            continue
        image = box[0]
        if _tag(image) != "img" or not image.get("src"):
            continue
        size = image_dimensions(read(image.get("src")))
        if size and size[0] >= 300 and size[1] >= 500 and .45 <= size[0] / size[1] < 2 / 3:
            edits[box] = _BLOCK
            edits[image] = _fit(int(150 * size[0] / size[1]))
    return edits


def scroll_groups(body, read):
    """Return adjacent panel nodes. Never bridge captions, breaks or source bodies."""
    if body is None:
        return []

    def panel(node):
        if (_tag(node) != "div" or node.get("class") != "qrbodyPic" or len(node) != 1
                or _tag(node[0]) != "img" or len(node[0]) or _text(node)
                or not node[0].get("src") or node[0].get("class")
                or any("break-" in n.get("style", "").lower() for n in (node, node[0]))):
            return None
        size = image_dimensions(read(node[0].get("src")))
        if size and size[0] >= 650 and .07 <= size[1] / size[0] < .31:
            return size

    groups = []
    run = []
    for node in body:
        size = panel(node)
        if run and (not size or size[0] != width or abs(size[1] - height) > .10 * height
                    or total + size[1] > 1.24 * width or (run[-1].tail or "").strip()):
            if len(run) > 1:
                groups.append(run)
            run = []
        if size:
            if not run:
                width, height = size
                total = 0
            run.append(node)
            total += size[1]
        elif node.get("data-wr-body"):
            groups.extend(scroll_groups(node, read))
    if len(run) > 1:
        groups.append(run)
    return groups


def scroll_indices(body, groups):
    positions = {node: i for i, node in enumerate(n for n in body.iter() if is_image(_tag(n)))}
    return [[positions[panel[0]] for panel in group] for group in groups]


class _InlineStyles(HTMLParser):
    """Patch only selected opening tags; preserve XML namespaces, ids and text."""
    def __init__(self, markup, nodes, edits, groups):
        super().__init__()
        self.lines = [0] + [m.end() for m in re.finditer("\n", markup)]
        self.nodes = iter(nodes)
        self.edits = edits
        self.changes = []
        self.markup = markup
        self.starts = {g[0] for g in groups}
        self.ends = {g[-1] for g in groups}
        self.closing = None
        self.feed(markup)
        self.close()
        if next(self.nodes, None) is not None or len(self.changes) != len(edits) + len(groups):
            raise ValueError("PLATE_STRUCTURE_MISMATCH")

    def handle_endtag(self, tag):
        if self.closing == tag:
            line, col = self.getpos()
            end = self.markup.index(">", self.lines[line - 1] + col) + 1
            self.changes.append((end, end, "</" + tag + ">"))
            self.closing = None

    def handle_starttag(self, tag, attrs):
        node = next(self.nodes, None)
        if node is None or _tag(node) != tag.rsplit(":", 1)[-1]:
            raise ValueError("PLATE_STRUCTURE_MISMATCH")
        if node not in self.edits:
            return
        line, col = self.getpos()
        pos = self.lines[line - 1] + col
        raw = self.get_starttag_text()
        css = node.get("style", "").rstrip("; ") + ";" + "".join(
            x + " !important;" for x in self.edits[node].split(";"))
        attr = ' style="' + html.escape(css.lstrip(";"), quote=True) + '"'
        # Match entire attributes so a quoted title containing 'style=' is untouched.
        pattern = re.compile(r"""(\s+)([\w.:-]+)\s*=\s*("[^"]*"|'[^']*')""")
        match = next((m for m in pattern.finditer(raw) if m[2] == "style"), None)
        if match:
            raw = raw[:match.start()] + attr + raw[match.end():]
        else:
            start = re.match(r"<[^\s/>]+", raw).end()
            raw = raw[:start] + attr + raw[start:]
        if node in self.starts:
            raw = (f'<{tag} class="wr-scroll" style="break-inside:avoid;page-break-inside:avoid;'
                   'margin:0.6em auto">' + raw)
        if node in self.ends:
            self.closing = tag
        self.changes.append((pos, pos + len(self.get_starttag_text()), raw))


def apply_plates(markup, title, read, *, scrolls=None):
    if (not _TITLE.search("".join(title.split())) and "续表" not in markup
            and "data-wr-body" not in markup and "qrbodyPic" not in markup):
        return markup, 0
    root = ET.fromstring(markup)
    body = root if _tag(root) == "body" else root.find("{*}body")
    edits = plate_plan(body, title, read)
    plates = sum(_tag(e) == "img" for e in edits)
    groups = scroll_groups(body, read)
    if groups and scrolls is not None:
        scrolls.extend(scroll_indices(body, groups))
    for group in groups:
        for box in group:
            edits[box] = _BLOCK + ";margin-bottom:0.25em;line-height:0"
            edits[box[0]] = _fit(100)
    if not edits:
        return markup, 0
    for start, end, replacement in reversed(_InlineStyles(markup, root.iter(), edits, groups).changes):
        markup = markup[:start] + replacement + markup[end:]
    return markup, plates


def audit_drawings(doc, expected):
    """Compare occurrence numbers, not unique resources. Check fitting, not just pixels."""
    if not expected:
        return [], []
    drawings = [(p.number + 1, p.rect, im["bbox"]) for p in doc for im in p.get_image_info()]
    issues, widths = [], []
    previous = None
    for index, ordinal, size in expected:
        if index >= len(drawings):
            issues.append(dict(ordinal=ordinal, kind="MISSING_DRAW"))
            continue
        page, rect, (x0, y0, x1, y1) = drawings[index]
        w, h = x1 - x0, y1 - y0
        ratio = size[0] / size[1]
        widths.append(round(w / rect.width, 4))
        if w < min(.68 * rect.width, .72 * rect.height * ratio):
            kind = "UNDERSIZED"
        elif h <= 0 or abs(w / h / ratio - 1) > .03:
            kind = "DISTORTED"
        elif x0 < -1 or y0 < -1 or x1 > rect.width + 1 or y1 > rect.height + 1:
            kind = "CLIPPED"
        elif page == previous:
            kind = "SHARED_PAGE"
        else:
            kind = None
        if kind:
            issues.append(dict(ordinal=ordinal, page=page, kind=kind))
        previous = page
    return issues, widths
