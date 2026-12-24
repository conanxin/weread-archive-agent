"""Sample finished chapters and look for body text or pictures lost at capture time.

Offline checks compare a book with what was downloaded, so they cannot see what
the download itself left out. This re-reads a few chapters and measures only the
loss direction: present at the source, absent locally. Nothing is written to the
book directory and no text or title is reported.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3
import unicodedata
import zipfile

from tools.chapter_bodies import BodyScan
from tools.extraction import load_provider, open_book, readable_chapters
from tools.health_check import MAX_CHAPTERS, classify, local_chapters
from tools.source_parity_audit import BodyText, normalized_body

MAX_BOOKS = 5
RATIO_WORDS = 300       # Short chapters have unreliable word estimates.
MISSING_CHARACTERS = 20  # Below this only a caption or a heading differs.
SHINGLE = 8
BLOCKS = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "body", "br",
          "section", "blockquote", "figure", "figcaption", "table", "ul", "ol", "dl", "dt", "dd"}
# These concern the whole run, not one book.
STOP = {"LOGIN_REQUIRED", "MANUAL_VERIFICATION_REQUIRED", "HEALTH_NETWORK_ERROR",
        "HEALTH_INTERFACE_CHANGED"}


class Pieces(BodyText):
    """Text split at block tags and note icons, normalized like the full comparison."""

    def handle_starttag(self, tag, attrs):
        note = tag == "img" and self.include_note_alt
        if tag in BLOCKS or note:
            self.parts.append("\n")
        super().handle_starttag(tag, attrs)
        if note:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        # Line breaks inside a paragraph are not block borders.
        super().handle_data(data.replace("\n", " "))

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag in BLOCKS:
            self.parts.append("\n")


def missing_characters(source: str, saved: str) -> int:
    """Count source text that does not occur anywhere in the saved chapter."""
    reader = Pieces(include_note_alt=True)
    reader.feed(source)
    text = unicodedata.normalize("NFC", "".join(reader.parts))
    local = normalized_body(saved, exported=True) + "\0" + normalized_body(saved)
    total = 0
    for piece in (re.sub(r"\s+", "", line) for line in text.split("\n")):
        if not piece or piece in local:
            continue
        # The plain-text channel may differ from the EPUB in a few characters.
        shingles = [piece[i:i + SHINGLE] for i in range(max(1, len(piece) - SHINGLE + 1))]
        if sum(s in local for s in shingles) < 0.5 * len(shingles):
            total += len(piece)
    return total


def pictures(markup: str) -> int:
    return sum(not url.lower().split("?")[0].endswith("note.png")
               for part in BodyScan(markup).parts for url in part["images"])


def choose_ordinals(root: Path, limit: int = MAX_CHAPTERS) -> list[int]:
    """Prefer chapters where a loss is most likely: plain-text ones, short ones, long ones."""
    with closing(sqlite3.connect((root / "chapters.sqlite").resolve().as_uri() + "?mode=ro",
                                 uri=True)) as db:
        rows = db.execute("SELECT ordinal,provider_words,artifact_path FROM chapters "
                          "WHERE state='COMPLETE' ORDER BY ordinal").fetchall()
    words, ratio, plain = {}, {}, []
    for ordinal, estimate, relative in rows:
        words[ordinal] = int(estimate or 0)
        if (root / "chapters" / f"{ordinal:04d}.txt-fallback.partial.epub").is_file():
            plain.append(ordinal)
        elif words[ordinal] >= RATIO_WORDS:
            with zipfile.ZipFile(root / relative) as book:
                markup = "".join(book.read(name).decode("utf-8-sig") for name in book.namelist()
                                 if re.search(r"/chapter_\d+\.xhtml$", name))
            ratio[ordinal] = len(normalized_body(markup, exported=True)) / words[ordinal]
    longest = sorted(words, key=lambda n: -words[n])
    order = [*sorted(plain, key=lambda n: -words[n])[:1], *sorted(ratio, key=ratio.get)[:1],
             *longest[:1], *sorted(ratio, key=ratio.get), *longest]
    return sorted(list(dict.fromkeys(order))[:limit])


def compare(source: str, saved: str, *, plain: bool) -> dict:
    bodies = len(BodyScan(source).parts)
    here = {"source_segments": bodies,
            "source_characters": len(normalized_body(source)),
            "local_characters": len(normalized_body(saved, exported=True)),
            "missing_characters": missing_characters(source, saved),
            "source_images": pictures(source), "local_images": pictures(saved)}
    findings = []
    if here["missing_characters"] >= MISSING_CHARACTERS:
        findings.append("TEXT_MISSING")
    if here["source_images"] > here["local_images"]:
        findings.append("IMAGES_MISSING")
    shorter = here["source_characters"] < 0.9 * here["local_characters"]
    if plain and not shorter:
        # The source offers the full styled chapter; only plain text was kept.
        findings.append("PLAIN_TEXT_ONLY")
    return {**here, "findings": findings, "source_shorter": shorter and not plain}


def check_book(root: Path, *, provider, client, ordinals=None, sleep: float = 0.5) -> dict:
    report = {"book_dir": root.name, "results": []}
    stage = "LOCAL"
    try:
        catalog, _, chapters = local_chapters(root, ordinals or choose_ordinals(root))
        stage = "CATALOG"
        reader_url = "https://weread.qq.com/web/reader/" + str(catalog["book"]["reader_id"])
        state, _, online = open_book(provider, client, reader_url)
        rows = {str(row["chapterUid"]): row for row in readable_chapters(online)}
        for chapter in chapters:
            result = {"ordinal": chapter["ordinal"]}
            report["results"].append(result)
            if chapter["uid"] not in rows:
                result["reason"] = "CHAPTER_REMOVED_FROM_CATALOG"
                continue
            stage = "CHAPTER"
            _, source, _, _ = provider.fetch_chapter(
                client, book_id=str(state.book_id), chapter=rows[chapter["uid"]],
                sleep_seconds=sleep, content_format=["auto"])
            stage = "COMPARE"
            if not BodyScan(source).parts:
                result["reason"] = "SOURCE_HAS_NO_MARKUP"
                continue
            result.update(compare(source, chapter["markup"], plain=chapter["mode"] == "txt"))
    except Exception as exc:
        # Messages can hold URLs, so only the category and type leave this function.
        report.update(reason=classify(exc, stage), stage=stage, error_type=type(exc).__name__)
    done = [row for row in report["results"] if "findings" in row]
    if any(row["findings"] for row in done):
        status = "SPOT_CHECK_LOSS_FOUND"
    elif report.get("reason") or len(done) < len(report["results"]) or any(
            row["source_shorter"] for row in done):
        status = "SPOT_CHECK_INCONCLUSIVE"
    else:
        status = "SPOT_CHECK_NO_LOSS_IN_SAMPLE"
    return {"status": status, **report}


def spot_check(*, book_dirs, cookie_file: Path, upstream_script: Path, ordinals=None,
               provider=None, sleep: float = 0.5) -> dict:
    books, stopped = [], None
    try:
        provider = provider or load_provider(upstream_script)
        if not cookie_file.is_file():
            raise RuntimeError("LOGIN_REQUIRED")
        client = provider.WeReadClient(cookie_file=cookie_file, cookie_string=None,
                                       save_cookies=cookie_file)
        if not client.renew():
            raise RuntimeError("LOGIN_REQUIRED")
    except Exception as exc:
        stopped = classify(exc, "SESSION")
    else:
        for folder in book_dirs:
            books.append(check_book(Path(folder).resolve(), provider=provider, client=client,
                                    ordinals=ordinals, sleep=sleep))
            if books[-1].get("reason") in STOP:
                stopped = books[-1]["reason"]
                break
    found = {row["status"] for row in books}
    status = stopped or next((name for name in (
        "SPOT_CHECK_LOSS_FOUND", "SPOT_CHECK_INCONCLUSIVE") if name in found),
        "SPOT_CHECK_NO_LOSS_IN_SAMPLE")
    return {"status": status, "books": books, "not_checked": len(book_dirs) - len(books),
            "note": "只对照抽到的章节。没有发现缺失不代表整本书完整。"}
