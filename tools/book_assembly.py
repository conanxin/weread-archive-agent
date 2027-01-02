"""P2-C: assemble individually verified chapter EPUBs in the frozen catalog order.

No WeRead network calls. Verifies per-chapter SHA256 from SQLite and EPUB
structure, refuses to produce a book when any selected chapter is incomplete.
Source chapter files are retained untouched. Missing CSS-only decorations are
recorded and omitted explicitly rather than leaving broken URLs silently.
"""
from __future__ import annotations

from contextlib import closing
from tools import epub_cover
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile

from tools.xhtml_entities import xml_entities
from tools.chapter_worker import file_sha256, GOOD_EPUB
from tools.reading_toc import ReadingTOC
from tools.catalog_toc import CatalogTOC, navigation
from tools.plate_layout import apply_plates
from tools.inline_glyphs import label_images, read_map
from tools.image_refs import IMAGE_TAG
from tools.repair_epub_images import missing_images

STYLE_LINK = re.compile(r"<link\b[^>]*>", re.I | re.S)
SOURCE_ATTRIBUTE = re.compile(r"(?<![\w:-])(?:src|(?:xlink:)?href)\s*=\s*(['\"])(.*?)\1", re.I | re.S)
STYLESHEET_URL = re.compile(r"url\s*\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)


class ChapterProblem(ValueError):
    """A saved chapter that cannot be used, with its queue number."""

    def __init__(self, code: str, ordinal: int):
        super().__init__(code)
        self.ordinal = ordinal


MIME_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
    ".avif": "image/avif", ".woff": "font/woff", ".woff2": "font/woff2",
    ".otf": "font/otf", ".ttf": "font/ttf",
}


def _xml(value: object) -> str:
    return html.escape(str(value), quote=True)


def _resolve_relative(source: str, reference: str) -> str | None:
    part = urllib.parse.urlsplit(reference)
    if part.scheme or reference.startswith("//") or reference.startswith("#"):
        return None
    return posixpath.normpath(posixpath.join(
        posixpath.dirname(source), urllib.parse.unquote(part.path)
    ))


def _find_package(z: zipfile.ZipFile) -> tuple[str, dict[str, dict], list[str]]:
    container = ET.fromstring(z.read("META-INF/container.xml"))
    rootfile = next(
        n.attrib["full-path"] for n in container.iter()
        if n.tag.endswith("rootfile")
    )
    package = ET.fromstring(z.read(rootfile))
    manifest = {
        el.attrib["id"]: el.attrib for el in package.iter()
        if el.tag.endswith("item") and "id" in el.attrib
    }
    spine = [el.attrib["idref"] for el in package.iter() if el.tag.endswith("itemref")]
    epub_cover.separate(z, package, manifest, spine)
    return rootfile, manifest, spine


def spine_documents(archive):
    from tools.cached_source_parity import local_member
    opf, manifest, spine = _find_package(archive)
    for ident in spine:
        name = local_member(opf, manifest[ident]["href"])
        yield name, archive.read(name).decode("utf-8-sig")


def _rewrite_src(tag: str, original_document: str, new_document: str,
                 resource_map: dict[str, str], *, kind: str) -> str:
    match = SOURCE_ATTRIBUTE.search(tag)
    if match is None:
        return tag
    ref = html.unescape(match.group(2))
    resolved = _resolve_relative(original_document, ref)
    if resolved is None or resolved not in resource_map:
        raise ValueError(f"{kind}_REFERENCE_NOT_RESOLVED")
    target = resource_map[resolved]
    rewritten = posixpath.relpath(target, posixpath.dirname(new_document))
    attr = match.group(0).split("=", 1)[0].rstrip()
    quote = match.group(1)
    replacement = attr + "=" + quote + _xml(rewritten) + quote
    return tag[:match.start()] + replacement + tag[match.end():]


def _rewrite_css(css: str, original_css: str, new_css: str,
                 resource_map: dict[str, str], warnings: list[dict], ordinal: int) -> str:
    def update(m: re.Match[str]) -> str:
        ref = html.unescape(m.group(2).strip())
        if not ref:
            return "none"
        if ref.startswith("data:"):
            return m.group(0)
        origin = _resolve_relative(original_css, ref)
        if origin is None or origin not in resource_map:
            warnings.append({"ordinal": ordinal, "kind": "CSS_DECORATION_UNAVAILABLE"})
            # Retain the underlying source EPUB unchanged, explicitly remove
            # a broken decorative reference from the assembled presentation.
            return "none"
        dest = posixpath.relpath(resource_map[origin], posixpath.dirname(new_css))
        return "url(" + _xml(dest) + ")"
    return STYLESHEET_URL.sub(update, css)


def _read_validated_sources(db_path: Path, catalog_path: Path, inspector) -> tuple[list[dict], dict]:
    if not db_path.is_file() or not catalog_path.is_file():
        raise FileNotFoundError("QUEUE_OR_CATALOG_NOT_FOUND")
    raw = catalog_path.read_bytes()
    cat = json.loads(raw.decode("utf-8"))
    if cat.get("schema_version") != 1:
        raise ValueError("CATALOG_SCHEMA_MISMATCH")
    conn = sqlite3.connect(db_path)
    try:
        recorded = conn.execute(
            "SELECT value FROM queue_info WHERE key='catalog_sha256'"
        ).fetchone()
        if not recorded or recorded[0] != hashlib.sha256(raw).hexdigest():
            raise ValueError("CATALOG_HASH_MISMATCH")
        rows = conn.execute(
            """SELECT ordinal, chapter_uid, chapter_title, state, artifact_path,
                      artifact_sha256 FROM chapters ORDER BY ordinal"""
        ).fetchall()
    finally:
        conn.close()
    selected = [r for r in cat["chapters"] if r["selected_for_export"]]
    if len(selected) != len(rows) or not selected:
        raise ValueError("QUEUE_CATALOG_COVERAGE_MISMATCH")
    items = []
    for i, (ordinal, uid, title, state, artifact, sha) in enumerate(rows):
        row = selected[i]
        if (ordinal != i + 1 or str(uid) != str(row["chapter_uid"])
                or int(row["order"]) != int(cat["chapters"].index(row)) + 1):
            raise ValueError("CHAPTER_ORDER_MISMATCH")
        if title != str(row["title"]):
            raise ValueError("CHAPTER_TITLE_MISMATCH")
        if state != "COMPLETE":
            raise ValueError("CHAPTERS_NOT_ALL_COMPLETE")
        if not artifact or not sha:
            raise ValueError("CHAPTER_MISSING_ARTIFACT_HASH")
        location = (db_path.parent / artifact).resolve()
        if not location.is_relative_to(db_path.parent.resolve()) or not location.is_file():
            raise ValueError("CHAPTER_ARTIFACT_PATH_INVALID")
        if file_sha256(location) != sha:
            raise ValueError("CHAPTER_ARTIFACT_SHA_MISMATCH")
        check = inspector(location, expected=1)
        if check["status"] != GOOD_EPUB:
            raise ValueError("CHAPTER_EPUB_STRUCTURE_INCOMPLETE")
        items.append({
            "ordinal": ordinal,
            "chapter_uid": uid,
            "chapter_title": title,
            "file": location,
            "text_characters": check["text_characters"],
            "image_references": check["image_references"],
        })
    return items, cat


def _extract_chapter(item: dict, warnings: list[dict]) -> tuple[str, str, list[tuple[str,str,Path,str]]]:
    ordinal = item["ordinal"]
    file = item["file"]
    with zipfile.ZipFile(file) as z:
        original_opf, manifest, spine = _find_package(z)
        if len(spine) != 1 or spine[0] not in manifest:
            raise ValueError("SOURCE_CHAPTER_SPINE_INVALID")
        old_document = posixpath.normpath(posixpath.join(
            posixpath.dirname(original_opf), manifest[spine[0]]["href"]
        ))
        names = set(z.namelist())
        if old_document not in names:
            raise ValueError("SOURCE_CHAPTER_XHTML_MISSING")
        new_document = f"OEBPS/text/chapter_{ordinal:04d}.xhtml"
        old_style = None
        new_style = f"OEBPS/styles/chapter_{ordinal:04d}.css"
        assets = []
        asset_map: dict[str,str] = {}
        for item_id, info in manifest.items():
            media_type = str(info.get("media-type", ""))
            old = posixpath.normpath(posixpath.join(
                posixpath.dirname(original_opf), info.get("href", "")
            ))
            if media_type == "text/css":
                if old in names and old_style is None:
                    old_style = old
                continue
            if old not in names or not (media_type.startswith("image/") or
                                         media_type.startswith("font/") or
                                         "font" in media_type):
                continue
            fingerprint = hashlib.sha256(old.encode("utf-8")).hexdigest()[:12]
            extension = Path(old).suffix
            target = f"OEBPS/assets/{ordinal:04d}/{fingerprint}{extension}"
            if old in asset_map:
                continue
            asset_map[old] = target
            assets.append((old, target, file, media_type))

        xhtml = z.read(old_document).decode("utf-8-sig")
        xhtml = IMAGE_TAG.sub(
            lambda m: _rewrite_src(
                m.group(0), old_document, new_document, asset_map, kind="IMAGE"
            ), xhtml
        )
        css_text = ""
        if old_style is None and any(
            "stylesheet" in tag.group(0).lower()
            for tag in STYLE_LINK.finditer(xhtml)
        ):
            raise ValueError("SOURCE_STYLESHEET_MISSING")
        if old_style:
            css_text = z.read(old_style).decode("utf-8-sig")
            css_text = _rewrite_css(
                css_text, old_style, new_style, asset_map, warnings, ordinal
            )
            style_mapping = {old_style: new_style}
            def change_style(m: re.Match[str]) -> str:
                if "stylesheet" not in m.group(0).lower():
                    return m.group(0)
                return _rewrite_src(m.group(0), old_document, new_document,
                                    style_mapping, kind="STYLESHEET")
            xhtml = STYLE_LINK.sub(change_style, xhtml)
        return xhtml, css_text, assets


def drop_spare_copies(media: list[tuple[str, str, Path, str]], chapters) -> tuple[list, dict]:
    """Leave out pictures nothing refers to when the same bytes are already in the book.

    Chapter packages carry every picture twice under different names. An unused
    picture without an identical used one is kept: it may be a lost illustration.
    """
    markup = {ordinal: xhtml + css for ordinal, xhtml, css in chapters}

    def used(name):
        ordinal = int(name.split("/")[2])
        return name.removeprefix("OEBPS/") in markup[ordinal]

    # Size and CRC only select candidates. Never omit on CRC alone.
    signatures, digests, by_source = {}, {}, {}
    for old, new, source, mime in media:
        if mime.startswith("image/"):
            by_source.setdefault(source, []).append((old, new))
    referenced = set()
    for source, names in by_source.items():
        with zipfile.ZipFile(source) as z:
            for old, new in names:
                info = z.getinfo(old)
                signatures[new] = (info.file_size, info.CRC)
                if used(new):
                    referenced.add(new)
    spare = signatures.keys() - referenced
    candidates = {signatures[n] for n in spare} & {signatures[n] for n in referenced}
    for source, names in by_source.items():
        pairs = [(old, new) for old, new in names if signatures[new] in candidates]
        if pairs:
            with zipfile.ZipFile(source) as z:
                for old, new in pairs:
                    digests[new] = hashlib.sha256(z.read(old)).digest()
    present = {digests[n] for n in referenced if n in digests}
    kept, omitted = [], []
    for row in media:
        new = row[1]
        if new in spare and digests.get(new) in present:
            omitted.append(signatures[new][0])
        else:
            kept.append(row)
    return kept, {"count": len(omitted), "bytes": sum(omitted)}


def _epub_markup(cat: dict, items: list[dict], assets: list[tuple[str,str,Path,str]],
                 toc: ReadingTOC | None = None, cover=None) -> tuple[str,str,str]:
    title = _xml(cat["book"]["title"])
    author = _xml(cat["book"].get("author", ""))
    private_id = uuid.uuid5(
        uuid.NAMESPACE_URL, "weread-personal:" + str(cat["book"]["formal_book_id"])
    )
    if toc:
        nav_rows, points = toc.markup()
    else:
        nav_rows = "\n".join(
            f'<li><a href="text/chapter_{row["ordinal"]:04d}.xhtml">{_xml(row["chapter_title"])}</a></li>'
            for row in items
        )
        points = "\n".join(
            f'<navPoint id="pt-{row["ordinal"]}" playOrder="{row["ordinal"]}">'
            f'<navLabel><text>{_xml(row["chapter_title"])}</text></navLabel>'
            f'<content src="text/chapter_{row["ordinal"]:04d}.xhtml"/></navPoint>'
            for row in items
        )
    nav = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" lang="zh-CN">'
        '<head><title>Table of Contents</title></head><body>'
        '<nav epub:type="toc" id="toc"><h1>目录</h1><ol>'
        + nav_rows + '</ol></nav></body></html>'
    )
    ncx = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        f'<head><meta name="dtb:uid" content="urn:uuid:{private_id}"/>'
        f'<meta name="dtb:depth" content="{toc.depth if toc else 1}"/></head>'
        f'<docTitle><text>{title}</text></docTitle><navMap>{points}</navMap></ncx>'
    )
    manifest_rows = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
    ]
    for row in items:
        n = row["ordinal"]
        manifest_rows.append(
            f'<item id="ch{n}" href="text/chapter_{n:04d}.xhtml" '
            'media-type="application/xhtml+xml"/>'
        )
        manifest_rows.append(
            f'<item id="css{n}" href="styles/chapter_{n:04d}.css" media-type="text/css"/>'
        )
    for seq, (_old, name, _file, mime) in enumerate(assets, 1):
        manifest_rows.append(
            f'<item id="asset{seq}" href="{_xml(name.removeprefix("OEBPS/"))}" media-type="{_xml(mime)}"/>'
        )
    spine = "\n".join(f'<itemref idref="ch{x["ordinal"]}"/>' for x in items)
    extra = epub_cover.metadata(cover, manifest_rows)
    if cover:
        spine = f'<itemref idref="{epub_cover.PAGE}"/>' + spine
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    package = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="bookid">urn:uuid:{private_id}</dc:identifier>'
        f'<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator>'
        f'<dc:language>zh-CN</dc:language><meta property="dcterms:modified">{modified}</meta>'
        + extra + '</metadata><manifest>'+"".join(manifest_rows)+'</manifest><spine toc="ncx">'
        + spine + '</spine></package>'
    )
    return package, nav, ncx


def assemble_book(
    *, db_path: Path, catalog_path: Path, output: Path,
    inspector, max_total_assets: int = 4000, reading_edition: bool = False,
    glyph_map: Path | None = None, cover_path=None, toc_reference: Path | None = None,
) -> dict:
    import sqlite3
    if max_total_assets < 1:
        raise ValueError("ASSET_LIMIT_INVALID")
    if not db_path.is_file():
        raise FileNotFoundError("QUEUE_MISSING")
    with closing(sqlite3.connect(db_path)) as connection:
        statuses = dict(connection.execute(
            "SELECT state, count(*) FROM chapters GROUP BY state"
        ).fetchall())
    if any(statuses.get(s, 0) for s in ("PENDING", "RUNNING", "FAILED")):
        return {
            "status": "ASSEMBLY_NOT_READY",
            "pending": statuses.get("PENDING", 0),
            "running": statuses.get("RUNNING", 0),
            "failed": statuses.get("FAILED", 0),
            "complete": statuses.get("COMPLETE", 0),
        }
    items, cat = _read_validated_sources(db_path, catalog_path, inspector)
    output.parent.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "status": "ASSEMBLY_RUNNING",
        "chapter_count": len(items),
        "book_title": cat["book"]["title"],
        "css_unavailable": [],
        "total_chapter_text_chars": sum(i["text_characters"] for i in items),
    }
    if reading_edition:
        from tools.heading_rules import reading_heading, heading_glyphs
        labels = read_map(glyph_map)
        report["plate_layout"] = []
        report["scroll_layout"] = []
        report["headings"] = {"policy": "reading", "exact": [], "annotated": [], "kept": []}
    toc = navigation(cat, infer=reading_edition)
    coverage = {"unrecorded": [], "multi_body": [], "image_only_parts": []}
    report["source_bodies"] = coverage
    # Pictures the source no longer offers; the book shows a notice in their place.
    report["missing_source_images"] = [
        {"ordinal": item["ordinal"], "images": count}
        for item in items if (count := missing_images(item["file"]))]
    checked_images = 0
    chapter_data = []
    media: list[tuple[str,str,Path,str]] = []
    for item in items:
        ordinal = item["ordinal"]
        receipt = item["file"].with_name(f"{ordinal:04d}.bodies.json")
        record = json.loads(receipt.read_bytes()) if receipt.is_file() else {}
        if record.get("markup_repairs"):
            coverage.setdefault("markup_repairs", []).append(
                dict(ordinal=ordinal, counts=record["markup_repairs"]))
        if len(record.get("bodies", [])) < 2:
            from tools.chapter_bodies import require_receipt
            require_receipt(item["file"].with_suffix(".partial.epub"), record)
        if not record.get("bodies"):
            coverage["unrecorded"].append(ordinal)
        elif len(record["bodies"]) > 1:
            from tools.chapter_bodies import verify_checkpoint
            try:
                verify_checkpoint(item["file"], record)
            except ET.ParseError as exc:
                raise ChapterProblem("CHAPTER_MARKUP_INVALID", ordinal) from exc
            coverage["multi_body"].append({"ordinal": ordinal, "parts": record["bodies"]})
            for number, part in enumerate(record["bodies"], 1):
                if not part.get("text") and part.get("images") and not part.get("note_characters"):
                    coverage["image_only_parts"].append({"ordinal": ordinal, "part": number})
        else:
            from tools.chapter_bodies import verify_single_images
            verify_single_images(item["file"], record)
        if record.get("bodies"):
            # Repair can turn note.png into a span. Only use exact counts when
            # non-note images are known or no note expansion has occurred.
            expected = record.get("non_note_images")
            parts = record["bodies"]
            if expected is None and all("images" in p and not p.get("note_characters") for p in parts):
                expected = sum(p["images"] for p in parts)
            if expected is not None:
                if item["image_references"] < expected:
                    raise ValueError("SOURCE_IMAGE_COUNT_SHORTFALL")
                checked_images += 1
        text, css, assets = _extract_chapter(item, report["css_unavailable"])
        # Old checkpoints stay byte-identical. Normalize only the working XHTML.
        changes = {}
        text = xml_entities(text, changes)
        from tools.chapter_bodies import legacy_image_markup
        text, removed = legacy_image_markup(text)
        if removed:
            coverage.setdefault("markup_repairs", []).append(
                dict(ordinal=ordinal, counts={"image_attributes": removed}))
        if changes:
            coverage.setdefault("entity_repairs", []).append(dict(ordinal=ordinal, **changes))
        try:
            ET.fromstring(text)
        except ET.ParseError as exc:
            raise ChapterProblem("CHAPTER_XML_INVALID", ordinal) from exc
        if re.search(r'\sdata-wr-body\s*=', text, re.I) and len(record.get("bodies", [])) < 2:
            raise ValueError("MISSING_MULTI_BODY_RECEIPT")
        if reading_edition:
            glyphs = {}
            if labels and "s-pic" in text:
                with zipfile.ZipFile(item["file"]) as archive:
                    # Resolve rewritten paths back to the original image bytes.
                    paths = {new: old for old, new, _, _ in assets}
                    glyphs = heading_glyphs(text, archive, "OEBPS/text/chapter.xhtml", labels, paths)
            text, reason = reading_heading(text, catalog_title=item["chapter_title"], glyphs=glyphs)
            if reason in ("exact", "annotated"):
                report["headings"][reason].append(item["ordinal"])
            else:
                report["headings"]["kept"].append({"ordinal": item["ordinal"], "reason": reason})
            text = toc.add(item["ordinal"], text, item["chapter_title"], glyphs=glyphs,
                           deduped=reason in ("exact", "annotated"))
            with zipfile.ZipFile(item["file"]) as z:
                paths = {new: old for old, new, _, _ in assets}
                def header(src):
                    key = _resolve_relative("OEBPS/text/chapter.xhtml", src)
                    with z.open(paths[key]) as fh:
                        return fh.read(262144)
                groups = []
                text, plates = apply_plates(text, item["chapter_title"], header, scrolls=groups)
                for group in groups:
                    report["scroll_layout"].append(dict(ordinal=ordinal, images=[j+1 for j in group]))
            if plates:
                report["plate_layout"].append({"ordinal": ordinal, "images": plates})
        elif toc:
            toc.add(ordinal, text, item["chapter_title"])
        chapter_data.append((item["ordinal"], text, css))
        media.extend(assets)
    media, report["duplicate_images_omitted"] = drop_spare_copies(media, chapter_data)
    if len(media) > max_total_assets:
        raise ValueError("ASSET_LIMIT_EXCEEDED")
    cover = epub_cover.load_cover(cover_path)
    if toc:
        if cover:
            toc.include_front(cat["chapters"][0])
        report["toc"] = toc.summary()
        if reading_edition:
            report["glyph_alt_added"] = label_images(chapter_data, media, labels)
    package, nav, ncx = _epub_markup(cat, items, media, toc, cover)
    if toc:
        toc.check(nav, ncx)
        from tools.protected_toc import protect_existing
        if toc_reference is not None:
            if not toc_reference.is_file():
                raise ValueError("TOC_REFERENCE_MISSING")
            protect_existing(toc_reference, toc.links)
            report["toc_reference_verified"] = True
        protect_existing(output, toc.links)
    container = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    staged = output.with_name(output.name + ".partial")
    with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as dest:
        dest.writestr("mimetype", "application/epub+zip",
                      compress_type=zipfile.ZIP_STORED)
        dest.writestr("META-INF/container.xml", container)
        dest.writestr("OEBPS/content.opf", package)
        if cover:
            ext, raw = cover
            dest.writestr("OEBPS/wr-front.xhtml", epub_cover.page(ext))
            dest.writestr("OEBPS/wr-front." + ext, raw, compress_type=zipfile.ZIP_STORED)
        dest.writestr("OEBPS/nav.xhtml", nav)
        dest.writestr("OEBPS/toc.ncx", ncx)
        for ordinal, xhtml, css in chapter_data:
            dest.writestr(f"OEBPS/text/chapter_{ordinal:04d}.xhtml", xhtml)
            dest.writestr(f"OEBPS/styles/chapter_{ordinal:04d}.css", css)
        # Chapter assets are contiguous. Keep just one input archive open.
        from itertools import groupby
        for source, group in groupby(media, key=lambda row: row[2]):
            with zipfile.ZipFile(source) as z:
                for old, new, _, mime in group:
                    data = z.read(old)
                    mode = zipfile.ZIP_DEFLATED
                    if mime == "image/jpeg" and data.startswith(b"\xff\xd8"):
                        mode = zipfile.ZIP_STORED
                    dest.writestr(new, data, compress_type=mode)
    if isinstance(toc, CatalogTOC):
        with zipfile.ZipFile(staged) as saved:
            toc.check_archive(saved, spine_documents(saved))
    verification = inspector(staged, expected=len(items))
    if verification["status"] != GOOD_EPUB:
        raise ValueError("ASSEMBLED_EPUB_STRUCTURE_INCOMPLETE")
    if verification["image_references"] != sum(item["image_references"] for item in items):
        raise ValueError("ASSEMBLED_IMAGE_COUNT_MISMATCH")
    if cover:
        with zipfile.ZipFile(staged) as book:
            if book.read("OEBPS/wr-front." + ext) != raw:
                raise ValueError("COVER_MISMATCH")
        report["cover_sha256"] = hashlib.sha256(raw).hexdigest()
    report["image_receipts_checked"] = checked_images
    os.replace(staged, output)
    report.update(
        status="BOOK_EPUB_READY_COMPLETENESS_UNVERIFIED",
        epub=str(output),
        sha256=file_sha256(output),
        epub_bytes=output.stat().st_size,
        images_packed=len(media),
        css_warning_count=len(report["css_unavailable"]),
        validation=verification,
        note="全部被选章节与队列一一对应且结构通过；未完成与原网页逐字/逐图视觉比对。",
    )
    return report
