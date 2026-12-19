"""Revisit optical differences on visible pages. Only return numeric evidence."""
from contextlib import closing
from difflib import SequenceMatcher
from hashlib import sha256
import http.cookiejar
import json
import re

from tools import screen_audit as optical
from tools.catalog_snapshot import load_provider
from tools.chapter_worker import _online_chapter_map, file_sha256
from tools.reader_audit import checked_book
from tools.screen_book import WindowsOCR, fast_frame, ordered_rows, valid, write
from tools.source_parity_audit import _chapter_xhtml, normalized_body


def select_spans(report, extras=()):
    detail = report.get("order_check", {})
    gaps, spans = detail.get("common_gaps", []), detail.get("spans", [])
    if len(gaps) != len(spans):
        raise ValueError("SPAN_COUNT")
    for gap, span in zip(gaps, spans):
        if gap["offset"] != span["offset"] or gap["length"] != span["length"]:
            raise ValueError("SPAN_POSITION")
        offset = span["local_offset"]
        if span["category"] == "RECOGNITION_VARIANT" or offset in extras:
            yield dict(screens=gap["screens"], offset=offset, length=span["local_length"])


def evidence(source, observed, offset, length):
    """Require an exact continuous match with unique surrounding text."""
    a = offset - 1
    b = a + length
    if a < 0 or b > len(source) or length <= 0:
        raise ValueError("OUT_OF_RANGE")
    hit = 0
    anchor = 0
    for i, j, k in SequenceMatcher(None, source, observed, autojunk=False).get_matching_blocks():
        hit += max(0, min(b, i+k) - max(a, i))
        if i <= a and i+k >= b and k >= length+8 and all(
                s.find(source[i:i+k]) == s.rfind(source[i:i+k]) for s in (source, observed)):
            anchor = k
    return {"exact": bool(anchor), "matched": hit, "anchor": anchor}


def focus(source, rows, offset, length, height):
    """Locate the target by neighboring optical matches, without looking up page text."""
    observed, ys = "", []
    for box, text, _ in rows:
        word = optical.tokens(text)
        observed += word
        ys.extend([sum(y for x, y in box)/len(box)] * len(word))
    points = []
    for i, j, k in SequenceMatcher(None, source, observed, autojunk=False).get_matching_blocks():
        if k < 5:
            continue
        for p in range(max(i, offset-40), min(i+k, offset+length+40)):
            points.append(ys[j+p-i])
    if len(points) < 6:
        return 0, height
    return max(0, int(min(points))-95), min(height, int(max(points))+96)


def evaluate(png, geom, target, source, windows, rapid):
    import cv2
    import numpy as np
    win = ordered_rows(windows(png)[0])
    win = [r for r in win if not optical.in_illustration(r[0], geom["regions"])]
    a, n = target["offset"], target["length"]
    def score(rows):
        return evidence(source, "".join(optical.tokens(r[1]) for r in rows), a, n)
    first = score(win)
    image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    top, bottom = focus(source, win, a, n, len(image))
    second = None
    attempts = 0
    for scale in (1, 2):
        crop = image[top:bottom]
        if scale > 1:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        rows = rapid(cv2.imencode(".png", crop)[1].tobytes())[0] or []
        hits = []
        for box, text, confidence in rows:
            original = [(x/scale, y/scale+top) for x, y in box]
            if not optical.in_illustration(original, geom["regions"]):
                hits.append((original, text, confidence))
        result = score(hits)
        attempts += 1
        if second is None or (result["anchor"], result["matched"]) > (second["anchor"], second["matched"]):
            second = result
        if second["exact"] or (bottom-top) > 1100:
            break
    return dict(target, windows=first, rapid=second, passes=attempts,
                decision=decide(first, second))


def decide(first, second):
    if first["exact"] and second["exact"]:
        return "BOTH_MATCH"
    if second["exact"]:
        return "RAPID_MATCH"
    if first["exact"]:
        return "WINDOWS_MATCH"
    return "VISUAL_REVIEW"


def check_page(page, url, report, targets, source, windows, rapid, evaluator=evaluate):
    page.goto(url, wait_until="commit", timeout=60000)
    page.locator(".readerChapterContent canvas").first.wait_for(timeout=60000)
    page.wait_for_timeout(2000)
    optical.return_to_start(page, url, 120)
    frames = report["screens"]
    part = 1
    for target in targets:
        lo, hi = target["screens"]
        if not 1 <= lo <= hi <= len(frames):
            raise ValueError("SCREEN_RANGE")
        frame = frames[lo-1]
        desired = frame.get("part", 1)
        if desired < part or frames[hi-1].get("part", 1) != desired:
            raise ValueError("PAGE_BOUNDARY")
        while part < desired:
            page.locator(".readerFooter").get_by_text("下一页", exact=True).first.click(timeout=20000)
            page.wait_for_timeout(2200)
            part += 1
        group = [f for f in frames if f.get("part", 1) == part]
        origin = group[0]["top"]
        y = frame["top"] if lo == hi else (frame["bottom"] + frames[hi-1]["top"])//2-1050
        geom, png = fast_frame(page, url, max(0, y-origin+2))
        if abs(geom["total"] - (group[-1]["bottom"]-origin)) > 2:
            raise ValueError("LAYOUT_CHANGED")
        yield evaluator(png, geom, target, source, windows, rapid)


def review(root, cookie, script, revision, ordinals, extras=(), glyph_check=False):
    from playwright.sync_api import sync_playwright
    from rapidocr_onnxruntime import RapidOCR
    if not ordinals or len(set(ordinals)) != len(ordinals):
        raise ValueError("SELECTION")
    if any(j not in ordinals for j, _ in extras):
        raise ValueError("EXTRA_ORDINAL")
    jar = http.cookiejar.MozillaCookieJar(str(cookie))
    jar.load(ignore_discard=True)
    auth = [dict(name=c.name, value=c.value, domain=c.domain, path=c.path or "/", secure=bool(c.secure))
            for c in jar if c.domain.lstrip(".") == "qq.com" or c.domain.endswith(".qq.com")]
    if not auth:
        raise ValueError("SESSION")
    directory = root / "screen-checks"
    provider = load_provider(script)
    client = provider.WeReadClient(cookie_file=cookie, cookie_string=None, save_cookies=None)
    rapid = RapidOCR(intra_op_num_threads=3, inter_op_num_threads=1)
    results = {}
    with closing(WindowsOCR()) as windows, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 2250})
        ctx.add_cookies(auth)
        page = ctx.new_page()
        high = None
        for i in range(0, len(ordinals), 6):
            batch = ordinals[i:i+6]
            catalog, selected, rows = checked_book(root, batch)
            book = catalog["book"]
            if not revision or catalog["upstream_sha"] != revision or not re.fullmatch(
                    "[a-zA-Z0-9]+", book["reader_id"]):
                raise ValueError("IDENTITY")
            reader = "https://weread.qq.com/web/reader/" + book["reader_id"]
            current = _online_chapter_map(provider, client, reader, catalog)
            for n in batch:
                entry = selected[n-1]
                chapter = current[str(entry["chapter_uid"])]
                if (chapter["title"].strip() != entry["title"].strip() or
                        int(chapter["wordCount"]) != entry["word_count"]):
                    raise ValueError("ONLINE_CHANGED")
                raw = root / "chapters" / f"{n:04}.partial.epub"
                key = sha256(json.dumps([1, book["reader_id"], revision, entry, rows[n-1][2],
                                         file_sha256(raw), chapter.get("updateTime"),
                                         chapter.get("wordCount")], sort_keys=True).encode()).hexdigest()
                report = json.loads((directory / f"{n:04}.json").read_text(encoding="utf8"))
                url = provider.reader_url_for(book["formal_book_id"], entry["chapter_uid"])
                if not valid(report, n) or report["key"] != key or not url.startswith(reader+"k"):
                    raise ValueError("STALE_SCREEN_REPORT")
                targets = list(select_spans(report, [p for j, p in extras if j == n]))
                if not targets or any(j == n and p not in {t["offset"] for t in targets}
                                      for j, p in extras):
                    raise ValueError("NO_MATCHING_SPANS")
                source = optical.tokens(normalized_body(_chapter_xhtml(root / rows[n-1][1]), exported=True))
                item = dict(key=key, expected=len(targets), checks=[])
                results[n] = item
                try:
                    for check in check_page(page, url, report, targets, source, windows, rapid):
                        item["checks"].append(check)
                    pending = [c for c in item["checks"] if c["decision"] == "VISUAL_REVIEW"]
                    if pending and glyph_check:
                        if high is None:
                            hd = browser.new_context(viewport={"width": 1440, "height": 2250},
                                                     device_scale_factor=2)
                            hd.add_cookies(auth)
                            high = hd.new_page()
                        for check, proof in zip(pending, check_page(
                                high, url, report, pending, source, windows, rapid, shape_evidence)):
                            check["shape"] = proof
                except Exception as error:
                    item["error"] = type(error).__name__
                write(directory / f"{n:04}.cross.json", item)
        browser.close()
    complete = all(len(r["checks"]) == r["expected"] and "error" not in r for r in results.values())
    checks = [c for r in results.values() for c in r["checks"]]
    status = ("CROSS_INCOMPLETE" if not complete else "CROSS_REVIEW" if any(
        c["decision"] == "VISUAL_REVIEW" for c in checks) else "CROSS_OPTICAL_MATCH")
    return dict(status=status, checked=len(checks), results=results)


def rank_glyphs(image, boxes, templates):
    """Score tight ink boxes against competing font masks, collapsing repeated fonts."""
    import cv2
    import numpy as np

    def normalize(mask):
        y, x = np.nonzero(mask)
        if not x.size:
            raise ValueError("NO_INK")
        crop = mask[y.min():y.max()+1, x.min():x.max()+1]
        return cv2.resize(crop.astype("float32"), (48, 48), interpolation=cv2.INTER_AREA)

    glyphs = []
    for x, y, width, height in boxes:
        if x < 0 or y < 0 or min(width, height) < 8 or x+width > image.shape[1] or y+height > image.shape[0]:
            raise ValueError("GLYPH_BOX")
        patch = image[y:y+height, x:x+width]
        if int(patch.max()) - int(patch.min()) < 40:
            raise ValueError("LOW_CONTRAST")
        background = np.median(np.concatenate([patch[0], patch[-1]]))
        mask = np.abs(patch.astype(float)-background) > .37*(int(patch.max())-int(patch.min()))
        glyphs.append(np.pad(normalize(mask), 3))
    scores = [{} for _ in glyphs]
    for label, raster in templates:
        if not raster.size or not raster.max():
            continue
        sample = normalize(raster > .37*float(raster.max()))
        for row, glyph in zip(scores, glyphs):
            score = float(cv2.matchTemplate(glyph, sample, cv2.TM_CCOEFF_NORMED).max())
            row[label] = max(score, row.get(label, -1.))
    return [sorted(row.items(), key=lambda item: -item[1]) for row in scores]


def glyph_decision(ranking, expected):
    if len(ranking) < 3 or ranking[0][0] != expected:
        return "VISUAL_REVIEW"
    first, second = ranking[0][1], ranking[1][1]
    return ("GLYPH_SUPPORTED" if first >= .85 and first-second >= .12
            else "VISUAL_REVIEW")


def line_proof(image, text, font, top, height=64):
    """Find an ordered set of distinct glyphs on a single baseline, allowing punctuation gaps."""
    import numpy as np
    import cv2
    patch = image[top:top+height]
    if not patch.size:
        return []
    ink = np.abs(patch.astype("float32") - float(np.median(patch)))
    states = [(1., -1, [])]
    for symbol in text:
        mask = font.getmask(symbol)
        glyph = np.asarray(mask, dtype="float32").reshape(mask.size[::-1])
        if any(a+2 > b for a, b in zip(glyph.shape, ink.shape)) or not glyph.size or not glyph.max():
            return []
        scores = cv2.matchTemplate(ink, np.pad(glyph, 1), cv2.TM_CCOEFF_NORMED)
        options = []
        for _ in range(20):
            _, peak, _, (x, y) = cv2.minMaxLoc(scores)
            if peak < .68:
                break
            options.append((x, y, peak))
            scores[:, max(x-6, 0):x+7] = -1
        new = []
        for x, y, score in options:
            previous = [(min(best, score), path) for best, end, path in states
                        if end < 0 or -4 <= x-end <= font.size*2.5]
            if previous:
                best, path = max(previous)
                new.append((best, x+glyph.shape[1], path+[(x, y+top, round(score, 4))]))
        if not new:
            return []
        states = new
    return max(states)[2] if text else []




def shape_evidence(png, geom, target, source, windows, rapid):
    """Collect supporting evidence only. A spaced sequence cannot exclude extra glyphs."""
    import cv2
    import numpy as np
    import os
    from pathlib import Path
    from PIL import ImageFont

    image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    if abs(image.shape[1] - 2*geom["width"]) > 2:
        raise ValueError("DPR")
    for x, y, w, h in geom["regions"]:
        if w >= 48 and h >= 48:
            image[max(0, int(2*y)):max(0, int(2*(y+h))),
                  max(0, int(2*x)):max(0, int(2*(x+w)))] = np.median(image)
    start = target["offset"] - 1
    text = source[start:start+target["length"]]
    font = ImageFont.truetype(str(Path(os.environ["SystemRoot"]) / "Fonts/msyh.ttc"), 42)
    mask = font.getmask(text[0])
    symbol = np.asarray(mask, dtype="float32").reshape(mask.size[::-1])
    if not symbol.size or not symbol.max() or min(image.shape) < 64:
        return {"status": "NO_TEMPLATE"}
    ink = np.abs(image.astype("float32") - float(np.median(image)))
    scores = cv2.matchTemplate(ink, np.pad(symbol, 1), cv2.TM_CCOEFF_NORMED)
    paths = {}
    for _ in range(24):
        _, peak, _, (_, y) = cv2.minMaxLoc(scores)
        if peak < .80:
            break
        scores[max(0, y-8):y+9] = -1
        path = line_proof(image, text, font, max(0, y-14))
        if path and min(p[2] for p in path) >= .80:
            paths[path[0][:2]] = path
    if len(paths) != 1:
        return {"status": "MULTIPLE_LINES" if paths else "NO_LINE"}
    path = next(iter(paths.values()))
    return {"status": "ORDERED_SHAPES", "count": len(path), "minimum": min(p[2] for p in path),
            "first_xy": path[0][:2], "last_xy": path[-1][:2]}
