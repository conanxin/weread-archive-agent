"""Narrow, source- and PDF-confirmed corrections for exported reading editions."""
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import urlsplit
import uuid
from xml.dom import Node, minidom
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from tools.book_assembly import _find_package
from tools.cached_source_parity import local_member
from tools.chapter_bodies import BodyScan
from tools.heading_rules import reading_heading
from tools.image_refs import xml_images
from tools.protected_toc import read_trees, write_checked_copy
from tools.source_parity_audit import audit_live, normalized_body, parse_checks


IMAGE = "\ufffc"
# A known clipped XML prolog from the legacy TXT join, never a general line filter.
SEAM = 'on="1.0"encoding="utf-8"standalone="no"?&gt;'


def compact(value):
    return "".join(value.split())


class Source(HTMLParser):
    """Project every body onto the same text/image axis, without counting note labels."""
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.base = ""
        self.notes = []
        self.captions = []
        self.edges = set()
        self.caption = None
        self.paragraph_start = None
        self.note_starts = []
        parts = BodyScan(markup).parts
        if not parts or IMAGE in markup:
            raise ValueError("UNSUPPORTED_SOURCE")
        for index, part in enumerate(parts):
            if index:
                self.edges.add(len(self.base))
            self.feed(markup[part["start"]:part["end"]])
        self.close()
        if self.caption or self.project(False) != normalized_body(markup):
            raise ValueError("UNSUPPORTED_SOURCE")

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "p":
            self.paragraph_start = len(self.base)
        if tag == "img":
            path = urlsplit(data.get("src") or "").path.lower()
            if path.rsplit("/", 1)[-1] == "note.png":
                label = (data.get("alt") or "").strip()
                if not label or label.lower() in {"note", "image", "icon"}:
                    raise ValueError("MISSING_NOTE_LABEL")
                if self.paragraph_start is None or len(self.base) == self.paragraph_start:
                    raise ValueError("AMBIGUOUS_NOTE_POSITION")
                self.note_starts.append(self.paragraph_start)
                self.notes.append((len(self.base), label))
            else:
                self.base += IMAGE
        elif tag == "p" and data.get("class") in {"imgtitle", "imgdescript"}:
            self.caption = (len(self.base), data["class"], [])

    def handle_endtag(self, tag):
        if tag == "p":
            self.paragraph_start = None
        if tag == "p" and self.caption:
            at, kind, chunks = self.caption
            self.captions.append((at, kind, "".join(chunks).strip()))
            self.caption = None

    def handle_data(self, data):
        self.base += compact(data)
        if self.caption:
            self.caption[-1].append(data)

    def project(self, wrapped=True):
        text = self.base
        for at, label in reversed(self.notes):
            s = "〔注：" + label + "〕" if wrapped else label
            text = text[:at] + compact(s) + text[at:]
        return text.replace(IMAGE, "")


def _elements(node):
    return [v for v in node.childNodes if v.nodeType == Node.ELEMENT_NODE]


def _measure(node, *, notes=False):
    if node.nodeType == Node.TEXT_NODE:
        return compact(node.data)
    if node.nodeType != Node.ELEMENT_NODE:
        return ""
    if node.tagName == "img":
        return IMAGE
    if not notes and node.getAttribute("class") == "weread-note-marker":
        return ""
    return "".join(_measure(v, notes=notes) for v in node.childNodes)


def _remove_seam(body, src):
    pos = 0
    for node in list(body.childNodes):
        text = _measure(node)
        if (text == SEAM and pos in src.edges and node.nodeName == "p"
                and not node.attributes.length and not _elements(node)
                and _measure(body) == src.base[:pos] + SEAM + src.base[pos:]):
            body.removeChild(node)
            return 1
        pos += len(text)
    return 0


def _restore_caption(doc, body, src):
    # Only the unambiguous trailing caption of the last standalone picture.
    base = _measure(body)
    if not base.endswith(IMAGE) or not src.base.startswith(base):
        return 0
    tail = [c for c in src.captions if c[0] >= len(base)]
    if [k for _, k, _ in tail] != ["imgtitle", "imgdescript"]:
        return 0
    block = _elements(body)[-1]
    if (block.nodeName != "div" or _measure(block) != IMAGE
            or [el.nodeName for el in _elements(block)] != ["img"]):
        return 0
    for at, kind, text in tail:
        if not text or at != len(_measure(body)):
            raise ValueError("CAPTION_POSITION_MISMATCH")
        para = doc.createElement("p")
        para.setAttribute("class", kind)
        para.appendChild(doc.createTextNode(text))
        block.appendChild(para)
    return len(tail)


def _place_notes(doc, body, src):
    # Offsets refer to the previous visible character, so a paragraph-final
    # note stays in that paragraph. An image occupies one slot on this axis.
    existing = [e for e in body.getElementsByTagName("span")
                if e.getAttribute("class") == "weread-note-marker"]
    if existing or not src.notes:
        return 0
    wanted = {at for at, _ in src.notes}
    slots = {}
    pos = 0

    def visit(node, paragraph=False):
        nonlocal pos
        if node.nodeType == Node.TEXT_NODE:
            for i, char in enumerate(node.data, 1):
                if not char.isspace():
                    pos += 1
                    if paragraph and pos in wanted:
                        slots[pos] = (node, i)
        elif node.nodeName == "img":
            pos += 1
        elif node.nodeType == Node.ELEMENT_NODE:
            for child in node.childNodes:
                visit(child, paragraph or node.nodeName == "p")

    visit(body)
    if slots.keys() != wanted:
        raise ValueError("AMBIGUOUS_NOTE_POSITION")
    for at, label in reversed(src.notes):
        node, i = slots[at]
        span = doc.createElement("span")
        span.setAttribute("class", "weread-note-marker")
        span.appendChild(doc.createTextNode("〔注：" + label + "〕"))
        node.parentNode.insertBefore(span, node.splitText(i))
    return len(src.notes)


def _verify(body, src):
    if _measure(body) != src.base:
        raise ValueError("TEXT_OR_IMAGE_POSITION_MISMATCH")
    # Compare note text and its exact position, including repeated occurrences.
    expected = src.base
    for at, label in reversed(src.notes):
        expected = expected[:at] + compact("〔注：" + label + "〕") + expected[at:]
    markers = []
    pos = 0

    def collect(node, start=None):
        nonlocal pos
        if node.nodeName == "p":
            start = pos
        if node.nodeType == Node.TEXT_NODE or node.nodeName == "img":
            pos += len(_measure(node))
        elif node.nodeType == Node.ELEMENT_NODE:
            if node.nodeName == "span" and node.getAttribute("class") == "weread-note-marker":
                markers.append((start, pos, _measure(node, notes=True)))
            else:
                for child in node.childNodes:
                    collect(child, start)

    collect(body)
    anchors = [(start, at, compact("〔注：" + label + "〕"))
               for start, (at, label) in zip(src.note_starts, src.notes, strict=True)]
    if markers != anchors or _measure(body, notes=True) != expected:
        raise ValueError("NOTE_POSITION_MISMATCH")


def correct(markup, title, src, pdf_text):
    if compact(pdf_text) != src.project():
        raise ValueError("PDF_SOURCE_DISAGREE")
    if "<![CDATA[" in markup or IMAGE in markup:
        raise ValueError("UNSUPPORTED_CHAPTER")
    before = markup
    doc = minidom.parseString(markup)
    body, = doc.getElementsByTagName("body")
    removed = 0
    h = _elements(body)[:2]
    if (len(h) == 2 and all(el.nodeName == "h1" and _measure(el) == compact(title) for el in h)
            and not h[0].attributes.length and not _elements(h[0])
            and not src.base.startswith(compact(title) * 2)):
        markup, reason = reading_heading(markup, catalog_title=title)
        if reason != "exact":
            raise ValueError("UNPROVEN_TITLE")
        doc = minidom.parseString(markup)
        body, = doc.getElementsByTagName("body")
        removed = 1
    seam = _remove_seam(body, src)
    captions = _restore_caption(doc, body, src)
    if _measure(body) != src.base:
        raise ValueError("TEXT_OR_IMAGE_POSITION_MISMATCH")
    inserted = _place_notes(doc, body, src)
    if seam or captions or inserted:
        part, = BodyScan(markup).parts
        inner = "".join(v.toxml() for v in body.childNodes)
        markup = markup[:part["start"]] + inner + markup[part["end"]:]
    _verify(minidom.parseString(markup).getElementsByTagName("body")[0], src)

    def ids(text):
        return [el.get("id") for el in ET.fromstring(text).iter() if "id" in el.attrib]

    if ids(before) != ids(markup) or xml_images(before) != xml_images(markup):
        raise ValueError("CHAPTER_STRUCTURE_CHANGED")
    return markup, dict(duplicate_titles=removed, xml_fragments=seam, caption_blocks=captions,
                        notes_added=inserted, notes=len(src.notes), images=src.base.count(IMAGE),
                        text_length=len(src.project()), changed=before != markup)


def _pdf_text(pages, start, stop):
    if not 0 <= start < stop <= len(pages):
        raise ValueError("INVALID_PAGE_RANGE")
    return "".join(pages[start:stop])


def repair(source: Path, pdf_path: Path, references, book_id, output: Path | None = None):
    import fitz
    from tools.pdf_layout import body_pages
    if not references or (output is not None and output.suffix.lower() != ".epub"):
        raise ValueError("INVALID_TEXT_REPAIR_REQUEST")
    changes, reports = {}, []
    with ZipFile(source) as book, fitz.open(pdf_path) as pdf:
        toc = read_trees(book)[0][-1]
        opf, items, spine = _find_package(book)
        ident = ET.fromstring(book.read(opf)).findtext('.//{*}identifier[@id="bookid"]')
        if ident != "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "weread-personal:" + str(book_id))):
            raise ValueError("BOOK_ID_MISMATCH")
        pages = {}
        bookmarks = pdf.get_toc()
        if len(toc) != len(bookmarks):
            raise ValueError("PDF_TOC_MISMATCH")
        for (level, title, path, anchor), (depth, label, page) in zip(toc, bookmarks, strict=True):
            if (level, title) != (depth, label):
                raise ValueError("PDF_TOC_MISMATCH")
            if not anchor:
                if path in pages:
                    raise ValueError("DUPLICATE_CHAPTER_TARGET")
                pages[path] = (page - 1, title)
        paths = [local_member(opf, items[k]["href"]) for k in spine]
        if list(pages) != paths:
            raise ValueError("SPINE_TOC_MISMATCH")
        pdf_pages, _ = body_pages(pdf)
        for number, (title, src) in references.items():
            name = f"OEBPS/text/chapter_{number:04d}.xhtml"
            start, label = pages[name]
            if paths[number - 1] != name or compact(label) != compact(title):
                raise ValueError("CHAPTER_TITLE_MISMATCH")
            stop = pages[paths[number]][0] if number < len(paths) else len(pdf)
            edited, stats = correct(book.read(name).decode("utf-8"), title, src, _pdf_text(pdf_pages, start, stop))
            if stats["changed"]:
                changes[name] = edited.encode("utf-8")
            reports.append(dict(ordinal=number, first_page=start + 1, last_page=stop, **stats))

        def verify(saved):
            for name, content in changes.items():
                if saved.read(name) != content:
                    raise ValueError("BACKFILL_READBACK_FAILED")

        written = bool(changes and output is not None)
        if written:
            write_checked_copy(book, output, changes, toc, verify)
    return dict(checked=len(reports), changed=len(changes), chapters=reports,
                written=written, output=str(output) if written else None)


def repair_live(source, pdf, book_dir, chapters, output, **provider):
    refs = {}
    checks = parse_checks(",".join(f"{int(n)}:epub" for n in chapters.split(",")))

    def record(ordinal, title, markup):
        refs[ordinal] = (title, Source(markup))

    audit_live(book_dir=book_dir, checks=checks, on_source=record, **provider)
    catalog = json.loads((book_dir / "catalog.json").read_bytes())
    return repair(source, pdf, refs, catalog["book"]["formal_book_id"], output)
