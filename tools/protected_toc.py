"""Preserve existing reading editions. Only patch proven opening links on a new copy."""
from copy import copy
from pathlib import Path
import re
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile

from tools.cached_source_parity import local_member
from tools.reading_toc import opening_heading
from tools.xhtml_entities import xml_entities


def _one(values):
    if len(values) != 1:
        raise ValueError("AMBIGUOUS_TOC")
    return values[0]


def _tree(parent, ncx, depth=1):
    for item in parent.findall("{*}navPoint" if ncx else "{*}li"):
        link = _one(item.findall("{*}content" if ncx else "{*}a"))
        label = _one(item.findall("{*}navLabel")) if ncx else link
        yield depth, "".join(label.itertext()).strip(), link
        children = [item] if ncx else item.findall("{*}ol")
        if children:
            yield from _tree(_one(children), ncx, depth + 1)


def read_trees(book):
    """Compare ordered, resolved targets, including repeated labels and nesting."""
    names = set(book.namelist())
    if len(names) != len(book.infolist()):
        raise ValueError("DUPLICATE_EPUB_MEMBER")
    tables = []
    for ncx, tail, attr in [(False, "nav.xhtml", "href"), (True, "toc.ncx", "src")]:
        path = _one([n for n in names if n.rsplit("/", 1)[-1] == tail])
        root = ET.fromstring(book.read(path))
        if ncx:
            tree = _one(root.findall("{*}navMap"))
        else:
            toc = _one([n for n in root.iterfind(".//{*}nav")
                        if "toc" in n.get("{http://www.idpf.org/2007/ops}type", "").split()])
            tree = _one(toc.findall("{*}ol"))
        links, tags = [], []
        for depth, label, tag in _tree(tree, ncx):
            href = tag.get(attr, "")
            file, _, anchor = href.partition("#")
            target = local_member(path, file)
            if not label or target not in names:
                raise ValueError("INVALID_TOC_TARGET")
            links.append((depth, label, target, unquote(anchor)))
            tags.append(tag)
        tables.append((path, root, attr, tags, links))
    if not links or tables[0][-1] != links:
        raise ValueError("TOC_TREES_DISAGREE")
    return tables


def _opening(book, target, anchor):
    root = ET.fromstring(xml_entities(book.read(target).decode("utf-8-sig")))
    if sum(node.get("id") == anchor for node in root.iter()) != 1:
        raise ValueError("INVALID_OPENING_ANCHOR")
    heading = opening_heading(root.find("{*}body"))
    return heading is not None and heading.get("id") == anchor


def protect_existing(output, planned):
    """Permit identical trees or moving the first title back over a proven plate."""
    if not output.exists():
        return
    try:
        with ZipFile(output) as book:
            old = read_trees(book)[0][-1]
            if len(old) != len(planned):
                raise ValueError("TOC_LENGTH")
            seen = set()
            for prior, (depth, label, href) in zip(old, planned):
                file, _, anchor = href.partition("#")
                target = local_member("OEBPS/nav.xhtml", file)
                if prior[:3] != (depth, label.strip(), target):
                    raise ValueError("TOC_STRUCTURE")
                if prior[3] != unquote(anchor) and (
                        anchor or target in seen or not _opening(book, target, prior[3])):
                    raise ValueError("TOC_ANCHOR")
                seen.add(target)
    except (OSError, BadZipFile, ET.ParseError, ValueError, KeyError) as exc:
        raise ValueError("EXISTING_TOC_PROTECTED") from exc


def _patch(raw, root, attr, tags):
    # Get byte offsets from the parser. Preserve DOCTYPE, prefixes, landmarks,
    # quoting and every byte outside the selected href/src fragments.
    parser = expat.ParserCreate()
    starts = []
    parser.StartElementHandler = lambda name, attrs: starts.append(parser.CurrentByteIndex)
    parser.Parse(raw, True)
    pattern = re.compile(rb"""(?:[^\s=/>]+)\s*=\s*(?:"[^"]*"|'[^']*')""")
    edits = []
    for node, start in zip(root.iter(), starts, strict=True):
        if node not in tags:
            continue
        tag = re.compile(rb"<[^\s/>]+").match(raw, start)
        if tag is None:
            raise ValueError("UNSUPPORTED_TOC_MARKUP")
        pos = tag.end()
        while True:
            pos = re.compile(rb"\s*").match(raw, pos).end()
            match = pattern.match(raw, pos)
            if not match:
                raise ValueError("UNSUPPORTED_TOC_MARKUP")
            if match[0].split(b"=", 1)[0].strip() == attr.encode():
                hash_at = match[0].find(b"#")
                if hash_at < 0 or b"&#" in match[0]:
                    raise ValueError("UNSUPPORTED_TOC_FRAGMENT")
                edits.append((pos + hash_at, match.end() - 1))
                break
            pos = match.end()
    for start, end in reversed(edits):
        raw = raw[:start] + raw[end:]
    return raw


def repair_openings(source: Path, output: Path | None = None):
    """Dry-run without an output. A supplied destination must not exist."""
    with ZipFile(source) as book:
        tables = read_trees(book)
        expected = tables[0][-1].copy()
        seen, changed = set(), []
        for i, (depth, title, target, anchor) in enumerate(expected):
            if target not in seen and anchor and _opening(book, target, anchor):
                expected[i] = (depth, title, target, "")
                changed.append(i)
            seen.add(target)
        result = dict(entries=len(expected), roots=sum(d == 1 for d, *_ in expected),
                      depth=max(row[0] for row in expected), opening_links=[i+1 for i in changed],
                      written=False)
        if output is None or not changed:
            return result
        if output.suffix.lower() != ".epub":
            raise ValueError("OUTPUT_MUST_BE_EPUB")
        updates = {path: _patch(book.read(path), root, attr, {tags[i] for i in changed})
                   for path, root, attr, tags, _ in tables}
        write_checked_copy(book, output, updates, expected)
        result.update(written=True, output=str(output))
        return result


def write_checked_copy(book, output, updates, expected, verify=None, *, additions=None):
    """Write exclusively and remove only our incomplete output if readback fails."""
    with output.open("xb") as stream:
        try:
            with ZipFile(stream, "w") as dest:
                dest.comment = book.comment
                for entry in book.infolist():
                    name = entry.filename
                    dest.writestr(copy(entry), updates[name] if name in updates else book.read(entry))
                for name, data in (additions or {}).items():
                    if name in dest.NameToInfo:
                        raise ValueError("DUPLICATE_EPUB_MEMBER")
                    dest.writestr(name, data)
            stream.flush()
            with ZipFile(output) as saved:
                if read_trees(saved)[0][-1] != expected or saved.testzip():
                    raise ValueError("TOC_REPAIR_FAILED")
                if verify:
                    verify(saved)
        except BaseException:
            stream.close()
            output.unlink(missing_ok=True)
            raise
