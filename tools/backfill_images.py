"""Insert proven missing image occurrences into a pinned local reading edition."""
import hashlib
from html import escape
from io import BytesIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from xml.parsers import expat
from zipfile import ZipFile

from tools.book_assembly import _find_package
from tools.cached_source_parity import local_member
from tools.image_refs import xml_images
from tools.chapter_bodies import legacy_image_markup
from tools.protected_toc import read_trees, write_checked_copy


def _positions(raw, wanted):
    """Byte boundaries in the original UTF-8 file. Never serialize its XML tree."""
    parser = expat.ParserCreate("UTF-8")
    blocks, inline, stack = [], {}, []
    count = 0

    def start(tag, attrs):
        if stack == ["html", "body"]:
            blocks.append(parser.CurrentByteIndex)
        stack.append(tag)

    def end(tag):
        if stack == ["html", "body"]:
            blocks.append(parser.CurrentByteIndex)
        stack.pop()

    def chars(text):
        nonlocal count
        if stack[:2] != ["html", "body"]:
            return
        offset = parser.CurrentByteIndex
        # With buffering disabled, character references have separate callbacks.
        for c in text:
            if not c.isspace() and c not in "\u00ad\u200b\ufeff":
                if count in wanted and "p" in stack and not {"script", "style", "svg"}.intersection(stack):
                    inline[count] = offset
                count += 1
            offset += len(c.encode("utf-8"))

    def unsupported(*args):
        raise ValueError("UNSUPPORTED_CHAPTER_MARKUP")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    parser.StartCdataSectionHandler = unsupported
    parser.EntityDeclHandler = unsupported
    parser.Parse(raw, True)
    if not blocks or not raw[blocks[-1]:].startswith(b"</body"):
        raise ValueError("UNSUPPORTED_CHAPTER_MARKUP")
    return blocks, inline


def _raster(directory, digest):
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("IMAGE_BACKFILL_NEEDS_PILLOW") from exc

    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("INVALID_IMAGE_DIGEST")
    data = (directory / digest).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("IMAGE_DIGEST_MISMATCH")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in ("JPEG", "PNG"):
                raise ValueError("UNSUPPORTED_IMAGE_TYPE")
            kind = image.format.lower()
            image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("INVALID_IMAGE_DATA") from exc
    return data, kind


def _insert(raw, entries, assets):
    wanted = {row["text_offset"] for row in entries if "text_offset" in row}
    blocks, inline = _positions(raw, wanted)
    edits = []
    for row in entries:
        if set(row) - {"sha256", "after_blocks", "text_offset", "alt", "title"}:
            raise ValueError("UNKNOWN_INSERT_FIELD")
        if ("after_blocks" in row) == ("text_offset" in row):
            raise ValueError("AMBIGUOUS_INSERT_POSITION")
        glyph = "text_offset" in row
        index = row["text_offset" if glyph else "after_blocks"]
        if type(index) is not int or index < 0:
            raise ValueError("INVALID_INSERT_POSITION")
        if (glyph and index not in inline) or (not glyph and index >= len(blocks)):
            raise ValueError("INVALID_INSERT_POSITION")
        pos = inline[index] if glyph else blocks[index]
        if edits and pos < edits[-1][0]:
            raise ValueError("UNORDERED_INSERTS")
        href = assets[row["sha256"]]
        label = escape(row.get("alt", ""))
        title = ' title="' + escape(row["title"]) + '"' if row.get("title") else ""
        src = f'src="../{href}" alt="{label}"{title}'
        if glyph:
            fragment = f'<img {src} class="s-pic" style="height:1em;width:auto;vertical-align:middle"/>'
        else:
            fragment = (f'<div class="bodyPic" style="text-align:center;text-indent:0">'
                        f'<img {src} style="max-width:100%;height:auto"/></div>')
        edits.append((pos, fragment.encode("utf-8")))
    # Reversing also preserves the supplied order at a repeated boundary.
    for pos, fragment in reversed(edits):
        raw = raw[:pos] + fragment + raw[pos:]
    return raw


def _check_chapter(name, before, after, expected, digest):
    def contents(data):
        body = ET.fromstring(data).find("{*}body")
        return "".join(body.itertext()), [e.get("id") for e in body.iter() if "id" in e.attrib]

    if contents(before) != contents(after):
        raise ValueError("TEXT_OR_ANCHORS_CHANGED")
    refs = xml_images(after.decode("utf-8-sig"))
    if refs is None or [digest(local_member(name, ref)) for ref in refs] != expected:
        raise ValueError("IMAGE_SEQUENCE_MISMATCH")


def backfill_images(source: Path, plan: Path, output: Path | None = None):
    """Dry run unless output is given. Image files live in images/<sha256> beside plan."""
    spec = json.loads(plan.read_bytes())
    if spec["version"] != 1 or not isinstance(spec["chapters"], list) or not spec["chapters"]:
        raise ValueError("INVALID_BACKFILL_PLAN")
    if output is not None and output.suffix.lower() != ".epub":
        raise ValueError("OUTPUT_MUST_BE_EPUB")
    with source.open("rb") as stream:
        source_hash = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            source_hash.update(chunk)
        if source_hash.hexdigest() != spec["source_sha256"]:
            raise ValueError("SOURCE_DIGEST_MISMATCH")
        with ZipFile(stream) as book:
            return _apply(book, spec["chapters"], plan.parent / "images", output,
                          spec.get("deduplicate_attributes", []))


def _clean_spine(book, docs, requested):
    """Validate all chapter XML. Only remove explicitly listed, identical attributes."""
    if not isinstance(requested, list) or any(type(n) is not int or n < 1 for n in requested):
        raise ValueError("INVALID_CLEANUP_LIST")
    targets = {f"OEBPS/text/chapter_{n:04d}.xhtml" for n in requested}
    fixed = {}
    removed = 0
    for name in docs:
        raw = book.read(name)
        try:
            ET.fromstring(raw)
        except ET.ParseError as exc:
            if name not in targets:
                raise ValueError("INVALID_SPINE_XML") from exc
            clean, count = legacy_image_markup(raw.decode("utf-8"))
            if not count:
                raise ValueError("NO_DUPLICATE_IMAGE_ATTRIBUTE") from exc
            fixed[name] = clean.encode("utf-8")
            ET.fromstring(fixed[name])
            removed += count
    if set(fixed) != targets or len(fixed) != len(requested):
        raise ValueError("CLEANUP_LIST_MISMATCH")
    return fixed, removed


def _apply(book, chapters, directory, output, cleanup):
    tree = read_trees(book)[0][-1]
    opf, items, spine = _find_package(book)
    docs = [local_member(opf, items[k]["href"]) for k in spine]
    package = book.read(opf)
    if opf != "OEBPS/content.opf" or package.count(b"</manifest>") != 1:
        raise ValueError("UNSUPPORTED_OPF")
    cleaned, removed = _clean_spine(book, docs, cleanup)
    updates, additions, hrefs, sequences = dict(cleaned), {}, {}, {}
    manifest = []
    total = glyphs = 0

    def digest(path):
        if path in additions:
            return hashlib.sha256(additions[path]).hexdigest()
        if path not in book.NameToInfo:
            raise ValueError("UNRESOLVED_IMAGE")
        return hashlib.sha256(book.read(path)).hexdigest()

    for row in chapters:
        number = row["number"]
        if type(number) is not int or number <= 0:
            raise ValueError("INVALID_CHAPTER_NUMBER")
        name = f"OEBPS/text/chapter_{number:04d}.xhtml"
        if name in sequences or docs.count(name) != 1:
            raise ValueError("CHAPTER_NOT_UNIQUE_IN_PLAN_OR_SPINE")
        inserts = row["insert"]
        if not isinstance(inserts, list) or not inserts:
            raise ValueError("NO_INSERTS")
        if any(r.get("after_blocks") == 0 for r in inserts):
            first = next((anchor for _, _, path, anchor in tree if path == name), None)
            if first:
                raise ValueError("OPENING_WOULD_BE_SKIPPED")
        for insertion in inserts:
            total += 1
            glyphs += int("text_offset" in insertion)
            key = insertion["sha256"]
            if key in hrefs:
                continue
            data, kind = _raster(directory, key)
            ident = "restored-" + key
            href = f"assets/{ident}.{kind}"
            path = "OEBPS/" + href
            if path in book.NameToInfo or ident in items:
                raise ValueError("IMAGE_MEMBER_CONFLICT")
            additions[path] = data
            hrefs[key] = href
            manifest.append(f'<item id="{ident}" href="{href}" media-type="image/{kind}"/>')
        before = cleaned.get(name) or book.read(name)
        updates[name] = _insert(before, inserts, hrefs)
        sequences[name] = row["expected_sha256"]
        _check_chapter(name, before, updates[name], sequences[name], digest)
    updates[opf] = package.replace(b"</manifest>", "".join(manifest).encode() + b"</manifest>")
    ET.fromstring(updates[opf])

    def verify(saved):
        _, saved_items, saved_spine = _find_package(saved)
        if saved_spine != spine or any(saved_items.get(k) != v for k, v in items.items()):
            raise ValueError("PACKAGE_CHANGED")
        for key, href in hrefs.items():
            if saved_items["restored-" + key]["href"] != href:
                raise ValueError("MISSING_MANIFEST_IMAGE")
        for name in cleaned.keys() - sequences.keys():
            if saved.read(name) != cleaned[name]:
                raise ValueError("CLEANUP_READBACK_MISMATCH")
        for name, expected in sequences.items():
            _check_chapter(name, cleaned.get(name) or book.read(name), saved.read(name), expected,
                           lambda path: hashlib.sha256(saved.read(path)).hexdigest())

    if output is not None:
        write_checked_copy(book, output, updates, tree, verify, additions=additions)
    return dict(chapters=len(chapters), inserted=total, inline=glyphs, assets=len(additions),
                cleaned_chapters=len(cleaned), removed_attributes=removed,
                written=output is not None, output=str(output) if output else None)
