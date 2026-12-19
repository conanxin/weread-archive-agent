"""Read-only optical check of visible WeRead screens. Single-chapter mode keeps recognition in memory."""
from datetime import datetime, timezone
from difflib import SequenceMatcher
from hashlib import sha256
import http.cookiejar
import re
import unicodedata
import xml.etree.ElementTree as ET

from tools.catalog_snapshot import load_provider
from tools.chapter_worker import _online_chapter_map
from tools.reader_audit import checked_book, title_gap
from tools.source_parity_audit import _chapter_xhtml, normalized_body


def tokens(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def compare_screens(lines, sources):
    """Align optical text independently with every source. Positions are token offsets."""
    optical = ""
    origin = []
    for screen, text, score in lines:
        word = tokens(text)
        optical += word
        origin.extend([(screen, score)] * len(word))
    reports, masks, matches = {}, [], {}
    for name, source in sources.items():
        target = tokens(source)
        mask = bytearray(len(optical))
        if target not in matches:
            matches[target] = SequenceMatcher(None, optical, target, autojunk=False).get_matching_blocks()
        blocks = matches[target]
        for i, j, size in blocks:
            if size >= 5 or size == len(optical) == len(target):
                mask[i:i+size] = b"1" * size
        masks.append(mask)
        matched = sum(size for _, _, size in blocks)
        reports[name] = {"tokens": len(target), "aligned": matched,
                         "screen_ratio": round(matched / max(1, len(optical)), 4),
                         "source_ratio": round(matched / max(1, len(target)), 4)}
    gaps = []
    common = "".join("0" if any(row) else "1" for row in zip(*masks))
    for m in re.finditer("1{8,}", common):
        a, b = m.span()
        score = sum(s for _, s in origin[a:b]) / (b - a)
        bounded = (a >= 5 and b + 5 <= len(optical) and all(
            all(mask[a-5:a]) and all(mask[b:b+5]) for mask in masks))
        gaps.append({"screens": [origin[a][0], origin[b-1][0]], "offset": a + 1,
                     "length": b - a, "confidence": round(score, 3),
                     "kind": "SHARED_GAP_CANDIDATE" if bounded and score >= .9
                     else "CHECK_OCR_OR_EDGE"})
    clear = bool(optical and sources and not gaps and all(
        min(x["screen_ratio"], x["source_ratio"]) >= .97 for x in reports.values()))
    return {"ocr_tokens": len(optical), "sources": reports, "common_gaps": gaps,
            "aligned": clear}


# Only read geometry and loading state. Text evidence must come from pixels.
_GEOMETRY = """y => {
 const root=document.querySelector('.readerChapterContent');
 const box=root.getBoundingClientRect();
 if(y!==null) window.scrollTo(0, Math.max(0, box.top+scrollY+y-98));
 const r=root.getBoundingClientRect();
 const top=Math.max(Math.ceil(r.top),96), end=Math.min(innerHeight-12,Math.floor(r.bottom));
 const images=Array.from(root.querySelectorAll('img')).filter(e=>{
   const b=e.getBoundingClientRect();
   return b.width>2 && b.height>2 && b.bottom>top && b.top<end;
 });
 return {start:Math.round(top-r.top), total:Math.floor(r.height),
   x:Math.ceil(r.left),y:top,width:Math.floor(r.width),height:end-top,
   loading:images.some(e=>!e.complete || e.naturalWidth<=1),
   pictures:images.length, regions:images.map(e=>{
     const b=e.getBoundingClientRect();
     return [b.left-Math.ceil(r.left), b.top-top, b.width, b.height];
   }), footer:!!document.querySelector('.readerFooter')};
}"""


def stable_frame(page, url, offset):
    page.evaluate(_GEOMETRY, offset)
    page.wait_for_timeout(650)
    previous = None
    for _ in range(12):
        if page.url != url:
            raise ValueError("CHAPTER_CHANGED")
        geom = page.evaluate(_GEOMETRY, None)
        if geom["height"] > 0 and geom["footer"] and not geom["loading"]:
            shot = page.screenshot(clip={k: geom[k] for k in ("x", "y", "width", "height")})
            if previous == (geom, shot) and page.url == url:
                return geom, shot
            previous = (geom, shot)
        else:
            previous = None
        page.wait_for_timeout(350)
    raise ValueError("RENDER_UNSTABLE")


def in_illustration(box, regions):
    x, y = (sum(p[k] for p in box) / len(box) for k in (0, 1))
    return any(w >= 48 and h >= 48 and left <= x <= left+w and top <= y <= top+h
               for left, top, w, h in regions)


def return_to_start(page, url, limit):
    """A reader can restore the previously visited subpage at the original URL."""
    previous = page.locator(".readerContentHeader").get_by_text("上一页", exact=True)
    for _ in range(limit):
        count = previous.count()
        if count == 0:
            return
        if count != 1:
            raise ValueError("UNKNOWN_START")
        if page.url != url or not previous.first.is_visible():
            raise ValueError("UNKNOWN_START")
        previous.first.click(timeout=10000)
        page.wait_for_timeout(1800)
        page.locator(".readerChapterContent canvas").first.wait_for(timeout=60000)
        if page.url != url:
            raise ValueError("CHAPTER_CHANGED")
    if previous.count():
        raise ValueError("UNKNOWN_START")


def walk(page, url, engine, limit, get_frame=stable_frame, *, saved=None, checkpoint=None, navigate=True, check_start=False):
    """Cut overlapping strips at a shared midpoint, never deduplicate by text."""
    if navigate:
        page.goto(url, wait_until="commit", timeout=60000)
    page.locator(".readerChapterContent canvas").first.wait_for(timeout=60000)
    page.wait_for_timeout(2000)
    if navigate and check_start:
        return_to_start(page, url, 120)
    frames, seen, lines = [], set(), []
    end = 0
    if saved:
        prior = saved["frames"]
        offset = max(0, prior[-2]["bottom"] - 160) if len(prior) > 1 else 0
        g, shot = get_frame(page, url, offset)
        if (sha256(shot).hexdigest() == saved["last"] and g["total"] == saved["total"]
                and g["start"] == prior[-1]["top"]):
            frames = prior
            lines = saved["lines"]
            end, total = frames[-1]["bottom"], saved["total"]
            seen = {bytes.fromhex(x) for x in saved["seen"]}
        else:
            page.evaluate("window.scrollTo(0,0)")
    reused = len(frames)
    for screen in range(1 + reused, limit + 1):
        if frames and end >= total - 1:
            break
        g, shot = get_frame(page, url, max(0, end - 160))
        start = g["start"]
        stop = start + g["height"]
        if ((not frames and start != 0) or (frames and (
                start > end - 80 or abs(total - g["total"]) > 1)) or stop <= end):
            raise ValueError("SCREEN_DISCONTINUITY")
        total = g["total"]
        digest = sha256(shot).digest()
        if digest in seen:
            raise ValueError("REPEATED_FRAME")
        seen.add(digest)
        cut = (start + end) / 2 if frames else 0
        lines = [row for row in lines if row[0] < cut]
        rows, _ = engine(shot)
        count = 0
        for box, text, confidence in rows or []:
            center = start + sum(pt[1] for pt in box) / len(box)
            if center >= cut and tokens(text):
                lines.append((center, screen, text, float(confidence),
                              in_illustration(box, g.get("regions", []))))
                count += len(tokens(text))
        frames.append({"screen": screen, "top": start, "bottom": stop,
                       "images": g["pictures"], "read_tokens": count})
        end = stop
        if checkpoint:
            checkpoint(dict(frames=frames, lines=lines, total=total, last=digest.hex(),
                            seen=[v.hex() for v in seen]))
        if end >= total - 1:
            break
    for frame in frames:
        frame["body_tokens"] = frame["picture_tokens"] = 0
    body = []
    for _, i, text, conf, picture in lines:
        frames[i-1]["picture_tokens" if picture else "body_tokens"] += len(tokens(text))
        if not picture:
            body.append((i, text, conf))
    return {"screens": frames, "resumed_screens": reused, "height": total, "reached_end": end >= total - 1}, body


def walk_chapter(page, url, engine, limit, get_frame=stable_frame, *, saved=None, checkpoint=None):
    """A chapter may have multiple independently scrolling reader pages at the same URL."""
    frames, lines, completed = [], [], []
    prior = saved.get("pages", []) if saved else []
    height = reused = 0
    done = False
    while len(frames) < limit:
        index = len(completed)
        restored = prior[index] if index < len(prior) else None
        active = restored

        def save(data):
            nonlocal active
            active = data
            if checkpoint:
                checkpoint({"pages": completed + [data]})

        info, rows = walk(page, url, engine, limit-len(frames), get_frame,
                          saved=restored, checkpoint=save, navigate=index == 0, check_start=True)
        if restored and not info["resumed_screens"]:
            prior = []
        if not active or any(active["last"] == p["last"] for p in completed):
            raise ValueError("REPEATED_FRAME")
        completed.append(active)
        base = len(frames)
        lines.extend((base+i, t, c) for i, t, c in rows)
        frames.extend(dict(s, screen=base+s["screen"], part=index+1,
                           top=height+s["top"], bottom=height+s["bottom"]) for s in info["screens"])
        height += info["height"]
        reused += info["resumed_screens"]
        if not info["reached_end"]:
            break
        footer = page.locator(".readerFooter")
        label = footer.inner_text(timeout=8000)
        if "下一页" not in label:
            if "下一章" not in label and not page.locator(".readerFooter_last_page").count():
                raise ValueError("UNKNOWN_FOOTER")
            done = True
            break
        if len(frames) >= limit:
            break
        footer.get_by_text("下一页", exact=True).first.click(timeout=10000)
        page.wait_for_timeout(1800)
        if page.url != url:
            raise ValueError("CHAPTER_CHANGED")
    return {"screens": frames, "height": height, "reached_end": done,
            "reader_pages": len(completed), "resumed_screens": reused}, lines


def audit(root, cookie, script, revision, ordinal, limit=60):
    report = {"status": "SCREEN_INCONCLUSIVE", "ordinal": ordinal,
              "timestamp_utc": datetime.now(timezone.utc).isoformat()}
    stage = "INPUT"
    try:
        catalog, selected, rows = checked_book(root, [ordinal])
        report["catalog_sha256"] = sha256((root / "catalog.json").read_bytes()).hexdigest()
        book = catalog["book"]
        if not 1 <= limit <= 120 or not revision or catalog["upstream_sha"] != revision:
            raise ValueError()
        entry = selected[ordinal - 1]
        provider = load_provider(script)
        reader = "https://weread.qq.com/web/reader/" + book["reader_id"]
        url = provider.reader_url_for(book["formal_book_id"], entry["chapter_uid"])
        if not url.startswith(reader + "k") or not re.fullmatch("[a-zA-Z0-9]+", book["reader_id"]):
            raise ValueError()
        stage = "SESSION"
        jar = http.cookiejar.MozillaCookieJar(str(cookie))
        jar.load(ignore_discard=True)
        auth = [dict(name=c.name, value=c.value, domain=c.domain, path=c.path or "/",
                     secure=bool(c.secure)) for c in jar
                if c.domain.lstrip(".") == "qq.com" or c.domain.endswith(".qq.com")]
        if not auth:
            raise ValueError()
        stage = "CHAPTER_IDENTITY"
        client = provider.WeReadClient(cookie_file=cookie, cookie_string=None, save_cookies=None)
        current = _online_chapter_map(provider, client, reader, catalog)
        chapter = current[str(entry["chapter_uid"])]
        if chapter["title"].strip() != entry["title"].strip():
            raise ValueError()
        stage = "OCR_DEPENDENCIES"
        from playwright.sync_api import sync_playwright
        from rapidocr_onnxruntime import RapidOCR
        engine = RapidOCR(intra_op_num_threads=3, inter_op_num_threads=1)
        stage = "READER_SCREENS"
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1000, "height": 1200},
                                          device_scale_factor=1)
                ctx.add_cookies(auth)
                geometry, lines = walk_chapter(ctx.new_page(), url, engine, limit)
                report.update(geometry)
            finally:
                browser.close()
        if not geometry["reached_end"]:
            report["stage"] = "SCREEN_LIMIT"
            return report
        stage = "SOURCES"
        raw = _chapter_xhtml(root / "chapters" / f"{ordinal:04}.partial.epub")
        raw = re.sub(r"(<body\b[^>]*>\s*)<h1>.*?</h1>", r"\1", raw, count=1, flags=re.I | re.S)
        saved = _chapter_xhtml(root / rows[ordinal - 1][1])
        def online(fmt):
            mode = [fmt]
            _, source, _, _ = provider.fetch_chapter(
                client, book_id=book["formal_book_id"], chapter=chapter,
                sleep_seconds=.5, content_format=mode)
            if mode != [fmt]:
                raise ValueError()
            return source
        plain = ET.fromstring(online("txt")).find("{*}body")
        sources = {"raw": normalized_body(raw), "local": normalized_body(saved, exported=True),
                   "txt": "".join(plain.itertext()), "rich": normalized_body(online("epub"))}
        stage = "ALIGNMENT"
        report.update(compare_screens(lines, sources))
        gap = title_gap(entry["title"], sources["txt"], sources["raw"], sources["local"], sources["rich"])
        if gap:
            report.update(title_difference=gap, aligned=False)
        weak = [s["screen"] for s in report["screens"] if s["body_tokens"] < 8]
        report["weak_screens"] = weak
        report["picture_tokens"] = sum(s["picture_tokens"] for s in report["screens"])
        report["status"] = ("SCREEN_TEXT_ALIGNED" if report["aligned"] and not weak
                            and report["picture_tokens"] < 8
                            else "SCREEN_REVIEW")
    except Exception as error:
        report.update(stage=stage, error_type=type(error).__name__)
        if isinstance(error, ValueError) and str(error) in (
                "RENDER_UNSTABLE", "CHAPTER_CHANGED", "SCREEN_DISCONTINUITY", "REPEATED_FRAME"):
            report["reason"] = str(error)
    return report
