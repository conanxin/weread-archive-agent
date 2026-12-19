"""Batch optical checks with private, atomic chapter and screen checkpoints."""
import base64
from contextlib import ExitStack, closing
from hashlib import sha256
import http.cookiejar
import json
import os
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET

from tools import screen_audit as optical
from tools.catalog_snapshot import load_provider
from tools.chapter_worker import _online_chapter_map, file_sha256
from tools.reader_audit import checked_book, title_gap
from tools.source_parity_audit import _chapter_xhtml, normalized_body


class WindowsOCR:
    def __init__(self):
        self.proc = subprocess.Popen(
            [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive", "-File",
             str(Path(__file__).with_name("windows") / "screen_ocr.ps1")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def __call__(self, png):
        self.proc.stdin.write(base64.b64encode(png) + b"\n")
        self.proc.stdin.flush()
        data = json.loads(self.proc.stdout.readline().decode("utf-8-sig"))
        # WinRT supplies no per-line confidence. Never invent one.
        return [([(r["x"], r["y"])], r["t"], 0.0) for r in data], None

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=15)
        self.proc.stdout.close()


def fast_frame(page, url, offset):
    page.evaluate(optical._GEOMETRY, offset)
    page.wait_for_timeout(300)
    previous = None
    for _ in range(12):
        if page.url != url:
            raise ValueError("CHAPTER_CHANGED")
        geom = page.evaluate(optical._GEOMETRY, None)
        if geom["height"] > 0 and geom["footer"] and not geom["loading"]:
            shot = page.screenshot(clip={k: geom[k] for k in ("x", "y", "width", "height")})
            if previous == (geom, shot) and page.url == url:
                return geom, shot
            previous = (geom, shot)
        else:
            previous = None
        page.wait_for_timeout(200)
    raise ValueError("RENDER_UNSTABLE")


def ordered_rows(rows):
    """Join boxes on the same baseline before reading the next line."""
    def center(row):
        box = row[0]
        return tuple(sum(p[i] for p in box)/len(box) for i in (0, 1))
    ordered = []
    for row in sorted(rows, key=lambda r: center(r)[1]):
        x, y = center(row)
        if not ordered or y - ordered[-1][0] > 8:
            ordered.append((y, []))
        ordered[-1][1].append((x, row))
    return [row for _, group in ordered for _, row in sorted(group, key=lambda pair: pair[0])]


def order_metrics(lines, source):
    from collections import Counter
    text = "".join(optical.tokens(t) for _, t, _ in lines)
    expected = optical.tokens(source)
    overlap = sum((Counter(text) & Counter(expected)).values())
    return {"same_characters": overlap, "ocr_only_count": len(text)-overlap,
            "local_only_count": len(expected)-overlap}


def diagnose(lines, target):
    """Measure optical-only spans between reliable anchors in the local chapter."""
    from difflib import SequenceMatcher
    seen = "".join(optical.tokens(t) for _, t, _ in lines)
    expected = optical.tokens(target)
    blocks = SequenceMatcher(None, seen, expected, autojunk=False).get_matching_blocks()
    a = b = 0
    spans = []
    for i, j, size in blocks:
        if 0 < size < 5:
            continue
        if i - a >= 8:
            left, right = seen[a:i], expected[b:j]
            ratio = SequenceMatcher(None, left, right, autojunk=False).ratio()
            if not a or not size:
                kind = "EDGE"
            elif len(left) >= len(right) + 8:
                kind = "POSSIBLE_EXTRA_TEXT"
            elif len(right) >= len(left) + 8:
                kind = "OCR_UNDERREAD"
            elif ratio >= .55:
                kind = "RECOGNITION_VARIANT"
            else:
                kind = "AMBIGUOUS"
            spans.append(dict(offset=a+1, length=i-a, local_offset=b+1, local_length=j-b,
                              similarity=round(ratio, 3), category=kind))
        a, b = i + size, j + size
    return spans


def verdict(report):
    """Keep evidence and reading quality separate from chapter coverage."""
    flags = set(report["reasons"])
    if not report.get("reached_end"):
        return "INCOMPLETE"
    if flags & {"RICH_CHANGE", "LOCAL_REWRITE"}:
        return "TEXT_CONFLICT"
    if report["common_gaps"]:
        detail = report.get("order_check", {})
        if detail.get("aligned") and not detail.get("common_gaps"):
            return "ORDER_SENSITIVE"
        if any(s["category"] == "POSSIBLE_EXTRA_TEXT" for s in detail.get("spans", [])):
            return "POSSIBLE_EXTRA_TEXT"
        return "OCR_RECHECK"
    if min(min(v["source_ratio"], v["screen_ratio"]) for k, v in
           report["sources"].items() if k != "txt") < .97:
        return "LOW_ALIGNMENT"
    if flags & {"TXT_SHORTER", "TXT_DIFFERENCE", "TXT_OMITS_TITLE", "TXT_EMPTY_TITLE_PAGE"}:
        return "TXT_VARIANT"
    if flags:
        return "IMAGE_OR_SPARSE"
    return "ALIGNED"


def summarize(ordinals, reports):
    counts, results, missing = {}, [], []
    screens = pages = 0
    for n in ordinals:
        report = reports.get(n)
        if not report or not valid(report, n):
            missing.append(n)
            continue
        category = verdict(report)
        counts[category] = counts.get(category, 0) + 1
        screens += len(report["screens"])
        pages += report["reader_pages"]
        detail = report.get("order_check")
        results.append(dict(ordinal=n, category=category, reasons=report["reasons"],
                            pages=report["reader_pages"], screens=len(report["screens"]),
                            local_ratio=report["sources"]["local"]["source_ratio"],
                            gaps=len(report["common_gaps"]),
                            ordered_gaps=len(detail["common_gaps"]) if detail else None))
    status = ("SCREEN_BOOK_INCOMPLETE" if missing else
              "SCREEN_BOOK_REVIEW" if set(counts) - {"ALIGNED"} else "SCREEN_BOOK_ALIGNED")
    return dict(status=status, requested=len(ordinals), checked=len(results), screens=screens,
                reader_pages=pages, counts=counts, missing=missing, results=results)


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(delay)
    tmp.replace(path)


def read(path, key):
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        if isinstance(data, dict) and data.get("key") == key:
            return data
    return None


def classify(report, sources):
    reasons = []
    raw, local, txt, rich = [optical.tokens(sources[k]) for k in ("raw", "local", "txt", "rich")]
    if raw != local:
        reasons.append("LOCAL_REWRITE")
    if local != rich:
        reasons.append("RICH_CHANGE")
    if report.get("title_difference"):
        reasons.append(report["title_difference"])
    elif rich != txt:
        reasons.append("TXT_SHORTER" if txt and rich.endswith(txt) else "TXT_DIFFERENCE")
    if any(s["body_tokens"] < 8 for s in report["screens"]):
        reasons.append("WEAK_SCREEN")
    if sum(s["picture_tokens"] for s in report["screens"]) >= 8:
        reasons.append("PICTURE_TEXT")
    if report["common_gaps"]:
        reasons.append("OPTICAL_ONLY")
    if not report["aligned"] and not reasons:
        reasons.append("LOW_ALIGNMENT")
    return reasons


def run(root, cookie, script, revision, ordinals, folder, pause=0, refresh=False):
    from playwright.sync_api import sync_playwright
    completed = {}
    folder.mkdir(parents=True, exist_ok=True)
    catalog, selected, rows = checked_book(root, ordinals)
    catalog_sha = sha256((root / "catalog.json").read_bytes()).hexdigest()
    book = catalog["book"]
    if not revision or catalog["upstream_sha"] != revision:
        raise ValueError("REVISION")
    provider = load_provider(script)
    reader = "https://weread.qq.com/web/reader/" + book["reader_id"]
    if not re.fullmatch("[a-zA-Z0-9]+", book["reader_id"]):
        raise ValueError("IDENTITY")
    jar = http.cookiejar.MozillaCookieJar(str(cookie))
    jar.load(ignore_discard=True)
    auth = [dict(name=c.name, value=c.value, domain=c.domain, path=c.path or "/",
                 secure=bool(c.secure)) for c in jar
            if c.domain.lstrip(".") == "qq.com" or c.domain.endswith(".qq.com")]
    if not auth:
        raise ValueError("SESSION")
    client = provider.WeReadClient(cookie_file=cookie, cookie_string=None, save_cookies=None)
    current = _online_chapter_map(provider, client, reader, catalog)
    with ExitStack() as stack:
        page = engine = None

        def start_reader():
            nonlocal engine, page
            if page is None:
                engine = stack.enter_context(closing(WindowsOCR()))
                pw = stack.enter_context(sync_playwright())
                browser = pw.chromium.launch(headless=True)
                stack.callback(browser.close)
                ctx = browser.new_context(viewport={"width": 1440, "height": 2250})
                ctx.add_cookies(auth)
                page = ctx.new_page()

        for n in ordinals:
            start = time.monotonic()
            entry = selected[n-1]
            chapter = current[str(entry["chapter_uid"])]
            if (chapter["title"].strip() != entry["title"].strip() or
                    int(chapter["wordCount"]) != entry["word_count"]):
                raise ValueError("IDENTITY")
            url = provider.reader_url_for(book["formal_book_id"], entry["chapter_uid"])
            if not url.startswith(reader + "k"):
                raise ValueError("IDENTITY")
            raw_path = root / "chapters" / f"{n:04}.partial.epub"
            key = sha256(json.dumps([1, book["reader_id"], revision, entry, rows[n-1][2],
                                     file_sha256(raw_path), chapter.get("updateTime"),
                                     chapter.get("wordCount")], sort_keys=True).encode()).hexdigest()
            dest = folder / f"{n:04}.json"
            partial = folder / f"{n:04}.partial.json"
            def order_review(report):
                if not report["common_gaps"] or "order_check" in report:
                    return
                def by_position(shot):
                    result, _ = engine(shot)
                    return ordered_rows(result), None
                start_reader()
                # Start again at the chapter URL. Never append a second layout
                # to the first capture or assume the reader stayed on page one.
                review_page = page.context.new_page()
                try:
                    geometry, lines = optical.walk_chapter(review_page, url, by_position, 120, fast_frame)
                finally:
                    review_page.close()
                if not geometry["reached_end"] or geometry["reader_pages"] != report["reader_pages"]:
                    raise ValueError("SCREEN_DISCONTINUITY")
                source = normalized_body(_chapter_xhtml(root / rows[n-1][1]), exported=True)
                detail = optical.compare_screens(lines, {"local": source})
                for gap in detail["common_gaps"]:
                    gap["confidence"] = None
                detail["screens"] = len(geometry["screens"])
                detail["height"] = geometry["height"]
                detail.update(order_metrics(lines, source))
                detail["spans"] = diagnose(lines, source)
                report["order_check"] = detail
                report["category"] = verdict(report)
                write(dest, report)

            prior = None if refresh else read(dest, key)
            # Revisit only old TXT conflicts, keeping unrelated and partial checkpoints.
            if prior and not prior.get("title_checked") and set(prior.get("reasons", [])) & {"TXT_SHORTER", "TXT_DIFFERENCE"}:
                prior = None
            if prior and valid(prior, n):
                partial.unlink(missing_ok=True)
                try:
                    order_review(prior)
                except Exception as exc:
                    prior["order_error"] = type(exc).__name__
                completed[n] = dict(prior, reused=True)
                continue
            def checkpoint(data):
                write(partial, dict(key=key, **data))
                if pause and sum(len(p["frames"]) for p in data["pages"]) == pause:
                    raise InterruptedError("CHECKPOINT")
            try:
                start_reader()
                geometry, lines = optical.walk_chapter(page, url, engine, 120, fast_frame,
                                               saved=None if refresh else read(partial, key), checkpoint=checkpoint)
                if not geometry["reached_end"]:
                    raise ValueError("LIMIT")
                raw = _chapter_xhtml(raw_path)
                raw = re.sub(r"(<body\b[^>]*>\s*)<h1>.*?</h1>", r"\1", raw, count=1, flags=re.I | re.S)
                local = _chapter_xhtml(root / rows[n-1][1])
                def fetch(fmt):
                    mode = [fmt]
                    _, content, _, _ = provider.fetch_chapter(
                        client, book_id=book["formal_book_id"], chapter=chapter,
                        sleep_seconds=.5, content_format=mode)
                    if mode != [fmt]:
                        raise ValueError("FORMAT")
                    return content
                plain = ET.fromstring(fetch("txt")).find("{*}body")
                sources = dict(raw=normalized_body(raw), local=normalized_body(local, exported=True),
                               txt="".join(plain.itertext()), rich=normalized_body(fetch("epub")))
                report = dict(key=key, ordinal=n, catalog_sha256=catalog_sha, **geometry, **optical.compare_screens(lines, sources))
                for gap in report["common_gaps"]:
                    gap["confidence"] = None
                gap = title_gap(entry["title"], sources["txt"], sources["raw"], sources["local"], sources["rich"])
                if gap:
                    report.update(title_difference=gap, aligned=False)
                report["title_checked"] = True
                report["reasons"] = classify(report, sources)
                report["spans"] = diagnose(lines, sources["local"])
                report["category"] = verdict(report)
                report["captured_utc"] = optical.datetime.now(optical.timezone.utc).isoformat()
                report["seconds"] = round(time.monotonic() - start, 2)
                write(dest, report)
                partial.unlink(missing_ok=True)
                completed[n] = report
                try:
                    order_review(report)
                except Exception as exc:
                    report["order_error"] = type(exc).__name__
            except InterruptedError:
                raise
            except Exception as e:
                known = ("SCREEN_DISCONTINUITY", "REPEATED_FRAME", "RENDER_UNSTABLE",
                         "CHAPTER_CHANGED", "LIMIT", "FORMAT")
                completed[n] = {"error": str(e) if str(e) in known else type(e).__name__}
    return completed
def valid(report, ordinal):
    try:
        return coverage(report, ordinal)
    except (KeyError, TypeError, ValueError, IndexError):
        return False


def coverage(report, ordinal):
    """Do not count interrupted or non-contiguous receipts as covered."""
    if report.get("ordinal") != ordinal or not report.get("reached_end"):
        return False
    frames = report.get("screens", [])
    if (not frames or frames[0]["top"] != 0 or frames[0].get("part", 1) != 1
            or frames[-1].get("part", 1) != report.get("reader_pages")):
        return False
    end = 0
    for i, frame in enumerate(frames, 1):
        boundary = i > 1 and frame.get("part", 1) != frames[i-2].get("part", 1)
        if (frame["screen"] != i or frame["bottom"] <= end or
                (boundary and (abs(frame["top"]-end) > 1 or
                               frame["part"] != frames[i-2].get("part", 1)+1)) or
                (not boundary and i > 1 and frame["top"] > end - 80)):
            return False
        end = frame["bottom"]
    return (abs(end - report["height"]) <= 1 and
            set(report.get("sources", {})) == {"local", "raw", "txt", "rich"})


def audit_book(root, cookie, script, revision, requested=None, refresh=False):
    """Run serially, limiting each authenticated metadata batch to six chapters."""
    reports = {}
    try:
        catalog, selected, _ = checked_book(root, [1])
        ids = requested if requested is not None else list(range(1, len(selected) + 1))
        if (not ids or len(set(ids)) != len(ids) or min(ids) < 1 or max(ids) > len(selected)):
            raise ValueError("SELECTION")
        folder = root / "screen-checks"
        for start in range(0, len(ids), 6):
            reports.update(run(root, cookie, script, revision, ids[start:start+6],
                               folder, refresh=refresh))
        result = summarize(ids, reports)
        result["reused_chapters"] = sum(bool(r.get("reused")) for r in reports.values())
        result["errors"] = {n: r["error"] for n, r in reports.items() if "error" in r}
        result["order_errors"] = {n: r["order_error"] for n, r in reports.items() if "order_error" in r}
        write(folder / ("selected.json" if requested else "book.json"), result)
        return result
    except Exception as exc:
        return {"status": "SCREEN_BOOK_INCOMPLETE", "error": type(exc).__name__,
                "completed": [n for n, r in reports.items() if r.get("reached_end")]}
