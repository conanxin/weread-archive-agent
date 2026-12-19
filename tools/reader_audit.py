"""Compare local chapter files with the authenticated browser reader, in memory."""
from contextlib import closing
from datetime import datetime, timezone
import http.cookiejar
from hashlib import sha256
import posixpath
import re
import sqlite3
import unicodedata
import zipfile
import xml.etree.ElementTree as ET

from tools.catalog_snapshot import load_provider
from tools.chapter_bodies import BodyScan
from tools.chapter_worker import _online_chapter_map, _validate_local_identity, file_sha256
from tools.source_parity_audit import _chapter_xhtml, normalized_body


def compact(value):
    return "".join(unicodedata.normalize("NFC", value).split())


def checked_book(root, requested):
    with closing(sqlite3.connect((root / "chapters.sqlite").resolve().as_uri() + "?mode=ro",
                                 uri=True)) as db:
        catalog, selected = _validate_local_identity(db, root / "catalog.json")
        rows = db.execute("SELECT state,artifact_path,artifact_sha256 FROM chapters ORDER BY ordinal").fetchall()
    if (not requested or len(requested) > 6 or len(set(requested)) != len(requested)
            or min(requested) < 1 or max(requested) > len(rows)):
        raise ValueError("INVALID_SELECTION")
    for n in requested:
        state, path, digest = rows[n - 1]
        if state != "COMPLETE" or not path or file_sha256(root / path) != digest:
            raise ValueError("LOCAL_INTEGRITY")
    return catalog, selected, rows


def align(titles, selected):
    """Only assign a subheading when the surrounding chapter anchors are unique."""
    labels = [compact(t) for t in titles]
    positions = []
    for row in selected:
        name = compact(row["title"])
        if not name or labels.count(name) != 1:
            raise ValueError("AMBIGUOUS_READER_CATALOG")
        positions.append(labels.index(name))
    if (not positions or positions != sorted(set(positions))
            or labels[:positions[0]] not in ([], ["封面"]) or "" in labels):
        raise ValueError("READER_ORDER")
    return [labels[a+1:b] for a, b in zip(positions, positions[1:] + [len(labels)])]


def ordered_missing(text, anchors):
    pos = 0
    missing = []
    for i, anchor in enumerate(anchors, 1):
        index = text.find(anchor, pos)
        if index == -1:
            missing.append(i)
        else:
            pos = index + len(anchor)
    return missing


def compare(online, cached):
    live, saved = map(compact, (online, cached))
    start = next((i for i, (a, b) in enumerate(zip(live, saved)) if a != b),
                 min(len(live), len(saved)))
    end = 0
    while end < min(len(live), len(saved)) - start and live[-1-end] == saved[-1-end]:
        end += 1
    return {"online_chars": len(live), "local_chars": len(saved),
            "first_difference": None if live == saved else start + 1,
            "online_span": len(live) - start - end,
            "local_span": len(saved) - start - end,
            "text_equal": live == saved}


def cached_images(path, markup):
    refs = [ref for part in BodyScan(markup).parts for ref in part["images"]]
    with zipfile.ZipFile(path) as archive:
        documents = [p for p in archive.namelist() if p.endswith(".xhtml")
                     and archive.read(p).decode("utf-8-sig") == markup]
        if len(documents) != 1:
            raise ValueError("AMBIGUOUS_SPINE")
        folder = posixpath.dirname(documents[0])
        return [sha256(archive.read(posixpath.normpath(posixpath.join(folder, ref)))).digest()
                for ref in refs]


def title_gap(title, plain, raw, local, rich):
    """Classify a TXT omission without making it an exact match or editing the source."""
    title, plain, raw, local, rich = map(compact, (title, plain, raw, local, rich))
    if title and raw == local == rich == title + plain:
        return "TXT_EMPTY_TITLE_PAGE" if not plain else "TXT_OMITS_TITLE"
    return None


def inspect_entry(source, raw, local, anchors, assets, linked):
    # Parse the online plain-text rendition separately from the EPUB pipeline.
    body = ET.fromstring(source).find("{*}body")
    live = compact("".join(body.itertext()))
    original = normalized_body(re.sub(r"(<body\b[^>]*>\s*)<h1>.*?</h1>", r"\1",
                                      raw, count=1, flags=re.I | re.S))
    saved = normalized_body(local, exported=True)
    first, last = compare(live, original), compare(live, saved)
    missing = ordered_missing(live, anchors)
    absent = ordered_missing(saved, anchors)
    expected = [ref for part in BodyScan(raw).parts for ref in part["images"]
                if not ref.lower().split("?")[0].endswith("note.png")]
    # Each repeated source URL must keep pointing to the same bytes.
    # Distinct URLs may legitimately resolve to identical bytes.
    seen = {}
    consistent = len(expected) == len(linked) and all(
        seen.setdefault(ref, digest) == digest for ref, digest in zip(expected, linked))
    available = set(assets)
    used = set(linked)
    ok = (bool(live) and first["text_equal"] and last["text_equal"]
          and not missing and not absent and available == used and consistent)
    return {"match": ok, "raw": first, "chapter": last, "anchors": len(anchors),
            "missing_online": missing, "missing_local": absent,
            "consistent_references": consistent,
            "raw_non_note_references": len(expected), "repeated_references": len(linked) - len(used),
            "online_unique_images": len(available), "linked_images": len(linked),
            "unused_online": len(available - used), "local_only": len(used - available)}


def rich_check(markup, raw_path, path, text_source):
    """Fresh same-channel corroboration only. Never override a TXT difference."""
    from tools.chapter_bodies import evidence, verify_written
    proof = evidence(markup)
    if not proof["bodies"]:
        raise ValueError("EMPTY_RICH_SOURCE")
    parts = BodyScan(markup).parts
    plain = compact("".join(ET.fromstring(text_source).find("{*}body").itertext()))
    segments = [normalized_body("<body>" + markup[p["start"]:p["end"]] + "</body>")
                for p in parts]
    result = {"body_lengths": [len(s) for s in segments],
              "txt_omits_first": len(segments) > 1 and bool(segments[0])
              and bool(plain) and plain == "".join(segments[1:])}
    if plain and plain != normalized_body(markup):
        if plain == compact("".join(
                "".join(part["text"]) for part in parts)) and any(
                    p["note_characters"] for p in parts):
            result["txt_omits_note_chars"] = sum(p["note_characters"] for p in parts)
    for label, target in (("raw", raw_path), ("chapter", path)):
        try:
            verify_written(target, proof, raw=label == "raw")
            result[label] = True
        except ValueError:
            result[label] = False
    return result


def audit_reader(root, cookie, requested, script, revision):
    report = {"status": "READER_INCONCLUSIVE", "requested": requested, "results": [],
              "timestamp_utc": datetime.now(timezone.utc).isoformat()}
    stage = "LOCAL_INTEGRITY"
    try:
        catalog, selected, rows = checked_book(root, requested)
        report["catalog_sha256"] = sha256((root / "catalog.json").read_bytes()).hexdigest()
        if not revision or revision != catalog.get("upstream_sha"):
            raise ValueError()
        report["eligible"] = len(selected)
        key = catalog["book"]["reader_id"]
        if not re.fullmatch("[a-zA-Z0-9]+", key):
            raise ValueError()
        stage = "SESSION_REQUIRED"
        jar = http.cookiejar.MozillaCookieJar(str(cookie))
        jar.load(ignore_discard=True)
        auth = [dict(name=c.name, value=c.value, domain=c.domain, path=c.path or "/",
                     secure=bool(c.secure)) for c in jar
                if c.domain.lstrip(".") == "qq.com" or c.domain.endswith(".qq.com")]
        if not auth:
            raise ValueError()
        stage = "BROWSER_UNAVAILABLE"
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context()
                ctx.add_cookies(auth)
                page = ctx.new_page()
                stage = "READER_UNAVAILABLE"
                url = "https://weread.qq.com/web/reader/" + key
                page.goto(url, wait_until="commit", timeout=45000)
                page.set_default_timeout(60000)
                page.locator("button.readerControls_item.catalog").evaluate("e => e.click()")
                items = page.locator(".readerCatalog_list_item_title_text")
                items.first.wait_for(state="attached")
                if not page.url.startswith(url):
                    raise ValueError()
                stage = "CATALOG_UNCERTAIN"
                titles = items.all_inner_texts()
                anchors = align(titles, selected)
                report["reader_items"] = len(titles)
            finally:
                browser.close()
        stage = "ONLINE_IDENTITY"
        provider = load_provider(script)
        client = provider.WeReadClient(cookie_file=cookie, cookie_string=None, save_cookies=None)
        current = _online_chapter_map(provider, client, url, catalog)
        for n in requested:
            stage = "LOCAL_CHAPTER"
            report["active"] = n
            entry = selected[n-1]
            path = root / rows[n-1][1]
            raw_path = root / "chapters" / f"{n:04}.partial.epub"
            raw = _chapter_xhtml(raw_path)
            local = _chapter_xhtml(path)
            linked = cached_images(path, local)
            stage = "ONLINE_IDENTITY"
            chapter = current[str(entry["chapter_uid"])]
            if (compact(chapter["title"]) != compact(entry["title"])
                    or int(chapter["wordCount"]) != entry["word_count"]):
                raise ValueError()
            stage = "ONLINE_TEXT"
            _, source, _, _ = provider.fetch_chapter(
                client, book_id=catalog["book"]["formal_book_id"], chapter=chapter,
                sleep_seconds=0.5, content_format=["txt"])
            stage = "ONLINE_IMAGES"
            detail = None
            plain = compact("".join(ET.fromstring(source).find("{*}body").itertext()))
            if (not plain or len(linked) != len(set(linked))
                    or plain != normalized_body(local, exported=True)
                    or "data-wr-body=" in raw or "data-wr-body=" in local):
                stage = "ONLINE_RICH"
                mode = ["epub"]
                _, rich, _, images = provider.fetch_chapter(
                    client, book_id=catalog["book"]["formal_book_id"], chapter=chapter,
                    sleep_seconds=0.5, content_format=mode)
                if mode != ["epub"]:
                    raise ValueError()
                detail = rich_check(rich, raw_path, path, source)
            else:
                images, _ = provider.download_chapter_assets(client, chapter=chapter, referer=url)
            stage = "COMPARE"
            check = inspect_entry(source, raw, local, anchors[n-1],
                                  [sha256(a.data).digest() for a in images], linked)
            if detail and detail["raw"] and detail["chapter"]:
                gap = title_gap(entry["title"], plain, normalized_body(raw, exported=True),
                                normalized_body(local, exported=True), normalized_body(rich))
                if gap:
                    check.update(txt_omits_title=True, title_difference=gap, match=False)
            if detail:
                check["rich"] = detail
                if detail.get("txt_omits_note_chars"):
                    check["unlinked_note_icons"] = len({
                        sha256(a.data).digest() for a in images
                        if a.href.lower().endswith("/note.png")
                    } - set(linked))
                check["match"] &= detail["raw"] and detail["chapter"]
            if path.with_suffix(".txt-fallback.partial.epub").exists():
                check.update(match=False, txt_fallback=True)
            report["results"].append({"ordinal": n, **check})
            del report["active"]
        report["status"] = ("READER_MATCH_FOR_CHECKED" if all(x["match"] for x in report["results"])
                            else "READER_REVIEW")
    except Exception as error:
        report.update(stage=stage, error_type=type(error).__name__)
    return report
