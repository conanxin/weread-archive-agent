"""Use the reader's ordered chapters and inline targets as one outline."""
from collections import defaultdict
from urllib.parse import quote
from xml.etree import ElementTree as ET

from tools.reading_toc import ReadingTOC, key
from tools.xhtml_entities import xml_entities


def navigation(catalog, *, infer=True):
    """Only old snapshots with no source outline use heading inference."""
    if any("level" in r or "anchors" in r for r in catalog["chapters"]):
        return CatalogTOC(catalog)
    return ReadingTOC() if infer else None


def _level(row):
    value = row.get("level")
    if type(value) is not int or value < 1:
        raise ValueError("CATALOG_TOC_LEVEL")
    return value


class CatalogTOC(ReadingTOC):
    """Chapters link to file starts. An anchor can parent the next file."""

    def __init__(self, catalog):
        super().__init__()
        self.chapters = []
        self.aliases = 0
        for row in catalog["chapters"]:
            if not row["selected_for_export"]:
                # Ignoring an omitted structural node could silently reparent its children.
                if row.get("anchors") or (row.get("level") and row.get("title") != "封面"):
                    raise ValueError("CATALOG_TOC_EXCLUDED_NODE")
                continue
            ordinal = len(self.chapters) + 1
            path = f"text/chapter_{ordinal:04d}.xhtml"
            title = row["title"].strip()
            level = _level(row)
            self._entry(level, title, path)
            anchors = []
            for ref in row.get("anchors", []):
                anchor = ref.get("anchor")
                if not isinstance(anchor, str) or not anchor.strip() or anchor in anchors:
                    raise ValueError("CATALOG_TOC_ANCHOR")
                anchors.append(anchor)
                label = (ref.get("title") or "").strip()
                depth = _level(ref)
                # This is a second locator for the chapter, not a new sibling.
                if len(anchors) == 1 and depth == level and key(label) == key(title):
                    self.aliases += 1
                    continue
                self._entry(depth, label, path + "#" + quote(anchor, safe="-._~:"))
            self.chapters.append((title, path, anchors))
        if not self.chapters:
            raise ValueError("CATALOG_TOC_EMPTY")

    def _entry(self, depth, title, href):
        if not title or depth > len(self.stack) + 1:
            raise ValueError("CATALOG_TOC_LEVEL")
        self._append(depth, title, href)

    def add(self, ordinal, text, title, *, glyphs=None, deduped=False):
        expected, _, anchors = self.chapters[ordinal - 1]
        if key(title) != key(expected):
            raise ValueError("CATALOG_TOC_TITLE")
        if anchors:
            positions = defaultdict(list)
            root = ET.fromstring(xml_entities(text))
            for i, node in enumerate(root.iter()):
                names = {node.get("id")}
                if node.tag.split("}")[-1] == "a":
                    names.add(node.get("name"))
                for name in names:
                    if name:
                        positions[name].append(i)
            previous = -1
            for anchor in anchors:
                hits = positions[anchor]
                if len(hits) != 1 or hits[0] <= previous:
                    raise ValueError("CATALOG_TOC_TARGET")
                previous = hits[0]
        return text

    def summary(self):
        return dict(super().summary(), source="catalog", chapters=len(self.chapters),
                    anchors=len(self.links) - len(self.chapters), aliases=self.aliases)

    def check_archive(self, archive, entries):
        self._check_index(archive)
        self.check_documents(entries)

    def check_documents(self, entries):
        for i, ((title, doc, _), (name, text)) in enumerate(
                zip(self.chapters, entries, strict=True), 1):
            if name != "OEBPS/" + doc:
                raise ValueError("READING_TOC_TARGET")
            self.add(i, text, title)
