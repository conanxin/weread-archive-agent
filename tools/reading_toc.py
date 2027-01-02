"""Restore the reading edition TOC without changing chapter order or heading text."""
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
import re
import unicodedata
from urllib.parse import quote, unquote
import xml.etree.ElementTree as ET

NUMBER = r"第[零〇一二三四五六七八九十百千两0-9]+"


def key(value):
    return "".join(unicodedata.normalize("NFC", value).split())


def _body(text):
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    return root if root.tag.rsplit("}", 1)[-1] == "body" else root.find("{*}body")


def opening_heading(body):
    """Return the first heading after an image-only bleed paragraph, if any."""
    if body is None or len(body) < 2 or (body.text or "").strip():
        return None
    pic, heading = body[:2]
    if (pic.tag.rsplit("}", 1)[-1] == "p" and pic.get("class") == "bleed-pic"
            and len(pic) and not "".join(pic.itertext()).strip() and not (pic.tail or "").strip()
            and all(e.tag.rsplit("}", 1)[-1] == "img" and not len(e)
                    and e.get("src", "").strip() for e in pic)
            and heading.tag.rsplit("}", 1)[-1] in ("h1", "h2")):
        return heading
    return None


def _illustrated_opening(body, title):
    """An image before a single title, followed by a separate continuation."""
    heading = opening_heading(body)
    return (heading is not None and len(body) >= 3 and heading.tag.rsplit("}", 1)[-1] == "h1"
            and heading.get("class") == "firstTitle" and not len(heading)
            and not (heading.tail or "").strip() and key(heading.text or "") == key(title)
            and body[2].tag.rsplit("}", 1)[-1] == "div" and body[2].get("data-wr-body") == "2")


class Headings(HTMLParser):
    """Track tag offsets to keep source whitespace, namespaces and markup intact."""

    def __init__(self, text):
        super().__init__()
        self.lines = [0] + [m.end() for m in re.finditer("\n", text)]
        self.rows = []
        self.classes = {}
        self.ids = set()
        self.duplicates = set()
        self.body = False
        self.skip = []
        self.current = None
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        anchor = attrs.get("id")
        if anchor:
            if anchor in self.ids:
                self.duplicates.add(anchor)
            self.ids.add(anchor)
        if tag == "body":
            self.body = True
        if not self.body:
            return
        if (tag in self.skip or tag in ("script", "style", "nav", "aside", "noscript")
                or tag == "span" and "weread-note-marker" in (attrs.get("class") or "").split()):
            self.skip.append(tag)
        if self.skip:
            return
        if re.fullmatch("h[1-6]", tag):
            line, col = self.getpos()
            self.current = (int(tag[1]), self.lines[line - 1] + col + 3, anchor, [])
            self.classes[self.current[1]] = set((attrs.get("class") or "").split())
        elif tag == "br" and self.current:
            self.current[3].append(" ")

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip[-1] == tag:
                self.skip.pop()
            return
        if tag == "body":
            self.body = False
        if self.current and tag == f"h{self.current[0]}":
            rank, offset, anchor, pieces = self.current
            self.rows.append((rank, offset, anchor, " ".join("".join(pieces).split())))
            self.current = None

    def handle_data(self, text):
        if self.current and not self.skip:
            self.current[3].append(text)


@dataclass
class Node:
    number: int
    rank: int
    label: str
    href: str
    children: list = field(default_factory=list)


class ReadingTOC:
    def __init__(self):
        self.roots = []
        self.stack = []
        self.links = []
        self.generated = 0
        self.fallback = []
        self.depth = 0
        self.numbered_chapter = False
        self.volume = False
        self.has_volume_sections = False
        self.openings = []
        self.numbered_children = []
        self.next_child = None
        self.targets = {}

    def include_front(self, first):
        """Restore the separate front page once, outside the chapter numbering."""
        if (not self.has_volume_sections or first.get("selected_for_export")
                or first.get("title") not in ("封面", "扉页")
                or any(key(label) in ("封面", "扉页") for _, label, _ in self.links)):
            return
        pending = self.roots.copy()
        while pending:
            node = pending.pop()
            node.number += 1
            pending.extend(node.children)
        self.roots.insert(0, Node(1, 1, "扉页", "wr-front.xhtml"))
        self.links.insert(0, (1, "扉页", "wr-front.xhtml"))

    def _append(self, rank, label, href):
        while self.stack and self.stack[-1].rank >= rank:
            self.stack.pop()
        node = Node(len(self.links) + 1, rank, label, href)
        (self.stack[-1].children if self.stack else self.roots).append(node)
        self.stack.append(node)
        self.links.append((len(self.stack), label, href))
        self.depth = max(self.depth, len(self.stack))

    def add(self, ordinal, text, title, *, glyphs=None, deduped=False):
        doc = f"text/chapter_{ordinal:04d}.xhtml"
        scanner = Headings(text)
        positions = {row[1]: i for i, row in enumerate(scanner.rows)}
        edits = []
        rows = scanner.rows
        from tools.heading_rules import leading_group_size, leading_split_plate
        count = leading_group_size(text, title, glyphs)
        classes = scanner.classes[rows[0][1]] if rows else set()
        expected, self.next_child = self.next_child, None
        body = _body(text) if "bleed-pic" in text else None
        # Starting before a picture does not establish parenthood of later sections.
        parent = not scanner.duplicates and _illustrated_opening(body, title)
        opening = opening_heading(body) is not None
        child = False
        if (expected == (ordinal, key(title)) and count == 1 and rows and rows[0][0] == 2
                and classes == {"secondTitle"} and key(rows[0][3]) == key(title)
                and not scanner.duplicates):
            body = _body(text)
            child = body is not None and len(body) > 0 and body[0].get("class") == "textborder"
        plate = bool(not count and rows and rows[0][0] == 1 and leading_split_plate(text, title))
        if plate and key(rows[0][3]) != key(title) and len(rows) >= 2 and rows[1][0] == 1:
            count = 2
        if count and len(rows) >= count and not scanner.duplicates:
            # A standalone title in a border is a chapter, not the previous plate's last entry.
            rank = 1 if count == 1 and not child else rows[0][0]
            rows = [(rank, *rows[0][1:3], title), *rows[count:]]
        if (not rows or not rows[0][3] or key(rows[0][3]) != key(title)
                or any(row[2] in scanner.duplicates for row in rows)):
            self._append(1, title, doc)
            self.volume = self.numbered_chapter = False
            self.fallback.append(ordinal)
            return text
        # Keep unrelated bordered titles independent. The sequence is scoped
        # to adjacent chapters and ends on any gap, fallback or new H1.
        if opening:
            self.openings.append(ordinal)
        if child:
            self.numbered_children.append(ordinal)
        if (parent or child) and not any(row[0] == 1 for row in rows[1:]):
            self.next_child = (ordinal + 1, str(int(key(title)) + 1) if child else "1")
        # A numbered section in this template looks like a chapter (H1).
        # Shift its subheadings as well. Front matter can use the same CSS.
        section = (self.numbered_chapter and rows[0][0] == 1
                   and {"secondTitle", "titleUnderline"} <= classes
                   and bool(re.match(NUMBER + "节", key(title))))
        self.numbered_chapter = section or bool(plate and re.match(NUMBER + "章", key(title)))
        minor = self.volume and rows[0][0] == 1 and "kindle-cn-heading-2" in classes
        if rows[0][0] == 1 and not minor:
            self.volume = "kindle-cn-heading-1" in classes
        self.has_volume_sections |= minor
        copyright_label = (key(title) in {"版权页", "版权信息"} and
                           re.search(r'<body\b[^>]*>\s*<h1>[^<]+</h1>\s*'
                                     r'<div class="newCopyRightTitleWrapper">\s*'
                                     r'<h1 class="newCopyRightTitle">', text))
        for i, (rank, offset, anchor, heading) in enumerate(rows):
            if not heading:
                continue
            if i == 1 and copyright_label and key(heading) in {"版权页", "版权信息"}:
                continue
            if i == 1 and rank == rows[0][0] and key(heading) == key(title):
                # A retained, unproven duplicate must remain in the text.
                continue
            if section:
                rank += 1
            elif not i and minor:
                rank = 2
            elif not i and deduped and rank == 3 and not classes and not self.volume:
                # No evidence of a parent for this standalone source H3.
                rank = 1
            if not i and plate and self.numbered_chapter:
                self._append(rank, title, doc)  # include the illustration before the title
                continue
            if not anchor:
                if anchor is not None:
                    # An explicit empty ID must not be duplicated.
                    if i == 0:
                        self._append(rank, title, doc)
                    self.fallback.append(ordinal)
                    continue
                anchor = f"wr-h-{ordinal}-{i+1}"
                while anchor in scanner.ids:
                    anchor += "-x"
                edits.append((offset, f' id="{anchor}"'))
                self.generated += 1
            # Keep the heading ID for inbound links, but include the leading
            # image when the user opens the chapter from either TOC.
            href = doc if not i and opening else doc + "#" + quote(anchor, safe="-._~:")
            if href != doc:
                self.targets[href] = positions[offset]
            self._append(rank, heading if i else title, href)
        for pos, tag in reversed(edits):
            text = text[:pos] + tag + text[pos:]
        return text

    def markup(self):
        def render(rows, ncx):
            out = []
            for row in rows:
                url, title = escape(row.href), escape(row.label)
                children = render(row.children, ncx) if row.children else ""
                if ncx:
                    out.append(f'<navPoint id="pt-{row.number}" playOrder="{row.number}">'
                               f'<navLabel><text>{title}</text></navLabel>'
                               f'<content src="{url}"/>{children}</navPoint>')
                else:
                    nested = f"<ol>{children}</ol>" if children else ""
                    out.append(f'<li><a href="{url}">{title}</a>{nested}</li>')
            return "\n".join(out)
        return render(self.roots, False), render(self.roots, True)

    def summary(self):
        return {"entries": len(self.links), "roots": len(self.roots), "depth": self.depth,
                "illustrated_openings": self.openings, "numbered_children": self.numbered_children,
                "generated_ids": self.generated, "review_ordinals": sorted(set(self.fallback))}

    def _check_index(self, archive):
        nav = archive.read("OEBPS/nav.xhtml")
        ncx = archive.read("OEBPS/toc.ncx")
        self.check(nav, ncx)
        tree = ET.fromstring(ncx)
        depth = tree.find('.//{*}meta[@name="dtb:depth"]')
        order = [p.get("playOrder") for p in tree.iterfind(".//{*}navPoint")]
        if (depth is None or depth.get("content") != str(self.depth)
                or order != [str(i+1) for i in range(len(self.links))]):
            raise ValueError("READING_TOC_ORDER")

    def check_archive(self, archive, entries):
        """Check both saved trees against the source plan, including every destination."""
        self._check_index(archive)
        targets = {}
        for name, text in entries:
            scanner = Headings(text)
            targets[name] = {row[2]: i for i, row in enumerate(scanner.rows)
                             if row[2] and row[2] not in scanner.duplicates}
        for _, _, href in self.links:
            path, _, anchor = href.partition("#")
            if path == "wr-front.xhtml" and not anchor:
                archive.getinfo("OEBPS/" + path)
                continue
            doc = targets.get("OEBPS/" + path)
            if doc is None or (anchor and doc.get(unquote(anchor)) != self.targets[href]):
                raise ValueError("READING_TOC_TARGET")

    def check(self, nav, ncx):
        """Re-parse both serialized trees and verify nesting, order and links."""

        def walk(parent, item, level=1):
            for row in parent.findall("{*}" + item):
                if item == "li":
                    a = row.find("{*}a")
                    yield level, a.text or "", a.get("href")
                    children = row.find("{*}ol")
                else:
                    label = row.find("{*}navLabel/{*}text")
                    yield level, label.text or "", row.find("{*}content").get("src")
                    children = row
                if children is not None:
                    yield from walk(children, item, level + 1)
        modern = ET.fromstring(nav).find(".//{*}ol")
        legacy = ET.fromstring(ncx).find("{*}navMap")
        if (list(walk(modern, "li")) != self.links or
                list(walk(legacy, "navPoint")) != self.links):
            raise ValueError("READING_TOC_MISMATCH")
