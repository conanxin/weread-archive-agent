"""The only place that knows the shape of the pinned upstream script.

Everything else asks this module for a provider, the online chapter list or an
exported EPUB. A second extraction source would have to offer the same names.
"""
from __future__ import annotations

from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any, Callable
import zipfile

CHAPTER_INFOS_ENDPOINT = "https://weread.qq.com/web/book/chapterInfos"
REQUIRED = ("WeReadClient", "read_reader_state", "normalize_chapter_infos", "fetch_chapter",
            "download_chapter_assets", "write_epub", "reader_url_for")
# Below this share of the catalog estimate, a long chapter is not accepted.
SUSPICIOUS_WORDS = 500
SUSPICIOUS_RATIO = 0.10


def load_provider(upstream_script: Path):
    if not upstream_script.is_file():
        raise RuntimeError("UPSTREAM_SCRIPT_NOT_FOUND")
    module_name = "_weread_epub_provider_catalog"
    spec = importlib.util.spec_from_file_location(module_name, upstream_script)
    if spec is None or spec.loader is None:
        raise RuntimeError("UPSTREAM_IMPORT_UNAVAILABLE")
    provider = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = provider
    spec.loader.exec_module(provider)
    missing = [name for name in REQUIRED if not hasattr(provider, name)]
    if missing:
        raise RuntimeError("UPSTREAM_INTERFACE_INCOMPLETE: " + ", ".join(missing))
    return provider


def open_book(provider, client, reader_url: str):
    """Return the reader state, the book record and every catalog entry."""
    state = provider.read_reader_state(client.get_text(reader_url, referer=reader_url))
    book_id = str(state.book_id)
    payload = client.post_json(CHAPTER_INFOS_ENDPOINT, {"bookIds": [book_id]}, referer=reader_url)
    record, chapters = provider.normalize_chapter_infos(payload, book_id)
    return state, record, chapters


def readable_chapters(chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use the same rule as the frozen catalog's selected_for_export."""
    return [row for row in chapters
            if int(row.get("wordCount") or 0) > 0 and str(row.get("title") or "") != "封面"]


def choose_chapters(chapters, *, limit=0, skip=0, min_words=0):
    rows = chapters[skip:]
    if min_words:
        # Books made only of short sections still yield their longest ones.
        long = [row for row in rows if int(row["wordCount"]) >= min_words]
        if not long:
            ranked = sorted(range(len(rows)), key=lambda i: -int(rows[i]["wordCount"]))
            long = [rows[i] for i in sorted(ranked[:limit or None])]
        rows = long
    return rows[:limit] if limit else rows


def distinct_assets(assets: list) -> list:
    """Give every delivered picture its own path.

    Very long names arrive as a bare extension, so two such pictures in one
    chapter would otherwise overwrite each other in the EPUB.
    """
    taken: dict[str, bytes] = {}
    result = []
    for index, asset in enumerate(assets, 1):
        folder, _, name = asset.href.rpartition("/")
        if name.startswith(".") or taken.get(asset.href, asset.data) != asset.data:
            suffix = name[name.rfind("."):]
            asset = replace(asset, href=f"{folder}/unnamed_{index:03d}{suffix}")
        taken[asset.href] = asset.data
        result.append(asset)
    return result


def _verify_document(markup: str, source: str, stats: list[dict]) -> None:
    """The upstream writer keeps the first body only, so check what was written."""
    from tools.chapter_bodies import evidence, image_evidence, verify_parts, _without_title
    from tools.source_parity_audit import normalized_body
    content = _without_title(markup)
    if normalized_body(content) != normalized_body(source):
        raise ValueError("BODY_TEXT_MISMATCH")
    if (image_evidence(content)["image_order_sha256"]
            != image_evidence(source)["image_order_sha256"]):
        raise ValueError("BODY_IMAGE_MISMATCH")
    if len(stats) > 1:
        verify_parts(markup, evidence(source), raw=True)


def fetch_export_epub(
    *, provider, reader_url: str, cookie_file: Path, output: Path,
    limit: int = 0, skip: int = 0, min_words: int = 0, sleep: float = 0.4,
    log: Callable[[str], None] = lambda line: None,
) -> dict:
    """Write the chosen chapters to one EPUB without losing any body segment."""
    from tools.chapter_bodies import merge_bodies
    from tools.source_parity_audit import normalized_body
    client = provider.WeReadClient(
        cookie_file=cookie_file, cookie_string=None, save_cookies=cookie_file)
    if not client.renew():
        raise RuntimeError("Cookie renewal failed")
    state, record, online = open_book(provider, client, reader_url)
    rows = choose_chapters(readable_chapters(online), limit=limit, skip=skip, min_words=min_words)
    if not rows:
        raise RuntimeError("No chapters selected")

    documents, sources, receipts, css = [], [], [], ""
    for index, row in enumerate(rows, 1):
        title, source, chapter_css, assets = provider.fetch_chapter(
            client, book_id=str(state.book_id), chapter=row,
            sleep_seconds=sleep, content_format=["auto"])
        merged, stats = merge_bodies(source)
        words = int(row["wordCount"])
        characters = len(normalized_body(source)) if stats else len("".join(source.split()))
        css = css or chapter_css
        documents.append((title, merged, distinct_assets(assets)))
        sources.append((source, stats))
        receipts.append({
            "index": index, "provider_words": words, "text_characters": characters,
            "bodies": len(stats), "images": sum(part["images"] for part in stats),
            "suspicious": words >= SUSPICIOUS_WORDS and characters < words * SUSPICIOUS_RATIO,
        })
        log(json.dumps({"chapter": index, "chapterUid": row["chapterUid"], "title": title,
                        "contentChars": len(source), "bodies": len(stats),
                        "textChars": characters, "assets": len(assets)}, ensure_ascii=False))

    meta = record.get("book") if isinstance(record.get("book"), dict) else {}
    provider.write_epub(
        output, chapters=documents, css=css,
        title=meta.get("title") or record.get("title") or state.book_title,
        author=meta.get("author") or record.get("author") or state.author or "")
    with zipfile.ZipFile(output) as book:
        for index, (source, stats) in enumerate(sources, 1):
            if stats:
                name = f"OEBPS/text/chapter_{index:04d}.xhtml"
                _verify_document(book.read(name).decode("utf-8-sig"), source, stats)
    client.persist_cookies()
    return {"chapters": receipts,
            "suspicious_chapters": [r["index"] for r in receipts if r["suspicious"]]}
