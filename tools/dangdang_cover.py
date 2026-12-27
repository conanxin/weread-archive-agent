"""Discover public product links; validate the edition again on the detail page."""
import json
import re
from urllib.parse import urljoin, urlsplit

from tools.cover_crop import extract

CLOUD = "https://e.dangdang.com/touch/products/"


def cloud_links(text):
    """Read indexed URLs, rendered HTML or search results. Never follow arbitrary links."""
    seen = set()
    for match in re.finditer(
            r'(?<![\w./-])(?:https?:)?//(?:e\.dangdang\.com/(?:touch/)?products/|'
            r'product\.dangdang\.com/)(19\d{8})\.html(?=[?#\s)"\'<>]|$)', text):
        ident = match[1]
        if ident not in seen:
            seen.add(ident)
            yield CLOUD + ident + ".html"


def candidates(folder, info, index=""):
    hints = list(cloud_links(index))[:5]
    try:
        record = json.loads((folder / "dangdang-detail.json").read_bytes())
        if record["isbn"] == info["isbn"]:
            hints.extend(cloud_links(record["url"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return list(dict.fromkeys(hints))


def remember(folder, info, page):
    link = next(cloud_links(page), None)
    if link:
        target = folder / "dangdang-detail.json"
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(isbn=info["isbn"], url=link)), encoding="utf-8")
        temp.replace(target)


def products(raw, title):
    from bs4 import BeautifulSoup
    dom = BeautifulSoup(raw.decode("gb18030", "replace"), "html.parser")
    for a in dom.select("#search_nature_rg a.pic[href]"):
        url = urljoin("https://search.dangdang.com/", a["href"])
        if (title in a.get("title", "") and
                re.fullmatch(r"https://product\.dangdang\.com/\d{7,9}\.html", url)):
            yield url


def gallery(page, raw, info, *, evidence=None):
    from bs4 import BeautifulSoup
    dom = BeautifulSoup(raw.decode("gb18030", "replace"), "html.parser")
    def text(selector):
        tag = dom.select_one(selector)
        return re.sub(r"\s+", "", tag.get_text()) if tag else ""
    label = text("#product_info .messbox_info")
    if not (("ISBN：" + info["isbn"]) in text("#detail_describe")
            and text("#product_info .name_info h1").startswith(info["title"])
            and info["author"] in text("#author")
            and "出版社:"+info["publisher"]+"出版时间:"+info["year"] in label):
        return []
    # Only trust explicit sibling editions on the verified paper product itself.
    if evidence is not None:
        ids = set(re.findall(r'"eBookId"\s*:\s*"(19\d{8})"', raw.decode("gb18030", "replace")))
        if len(ids) == 1:
            evidence["linked_ebook"] = CLOUD + ids.pop() + ".html"
    sku = urlsplit(page).path.split("/")[-1].split(".")[0]
    urls = [urljoin(page, a["data-imghref"]) for a in dom.select("a[data-imghref]")]
    return list(dict.fromkeys(u for u in urls if re.fullmatch(
        r"https://img\w*\.ddimg\.cn/\d+/\d+/" + re.escape(sku) + r"-\d+_u_\d+\.jpg", u)))[:6]


def prepare_gallery(search, raw, info, get):
    """Resolve product metadata while the other workers check bibliographies."""
    report = dict(site="product.dangdang.com", status="NO_VERIFIED_GALLERY", images=[])
    for url in list(dict.fromkeys(products(raw, info["title"])))[:2]:
        try:
            page, content = product_page(url, search, get)
            links = gallery(page, content, info, evidence=report)
            if report.get("linked_ebook") and not links:
                return dict(report, product=page), None
        except (OSError, ValueError) as exc:
            if (getattr(getattr(exc, "response", None), "status_code", None) in (403, 405, 429)
                    or str(exc) == "PRODUCT_VERIFICATION_REQUIRED"):
                return dict(report, status="PRODUCT_VERIFICATION_REQUIRED"), None
            report["status"] = "PRODUCT_FETCH_FAILED"
            report["reason"] = type(exc).__name__
            continue
        if links:
            return dict(report, status="NO_CLEAN_GAIN", product=page), links
    return report, None


def scan_gallery(search, raw, info, ref, get, pool=None, prepared=None):
    report, links = prepared.result() if prepared else prepare_gallery(search, raw, info, get)
    if links:
        return inspect_images(report, links, report["product"], ref, get, pool)
    return report, None


def rendered_links(title):
    """Read only public rendered title links in a fresh, cookie-free context."""
    from urllib.parse import quote
    from playwright.sync_api import sync_playwright, Error
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Error:
            browser = p.chromium.launch(channel="msedge", headless=True)
        try:
            tab = browser.new_page()
            tab.goto("https://e.dangdang.com/newsearchresult_page.html?keyword=" + quote(title),
                     wait_until="commit", timeout=12000)
            tab.locator(".book_list_wrap .title a, #correlation em:text-is('0'), .no_result").first.wait_for(
                state="attached", timeout=16000)
            urls = tab.locator(".book_list_wrap .title a").evaluate_all(
                "(links, title) => links.filter(a=>a.textContent.includes(title)).map(a=>a.href)", title)
            return list(cloud_links(" ".join(urls)))[:4]
        finally:
            browser.close()


def product_page(url, search, get):
    """An explicitly configured, dedicated browser profile supports manual verification."""
    import os
    profile = os.environ.get("WEREAD_DANGDANG_PROFILE")
    if not profile:
        return get(url, search)
    from pathlib import Path
    from playwright.sync_api import sync_playwright, Error, TimeoutError as BrowserTimeout
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(Path(profile).resolve()), channel="msedge", headless=False, no_viewport=True)
            try:
                tab = ctx.pages[0] if ctx.pages else ctx.new_page()
                tab.goto(url, wait_until="commit", timeout=20000)
                tab.locator("#detail_describe").wait_for(state="attached", timeout=90000)
                if urlsplit(tab.url).netloc != "product.dangdang.com" or urlsplit(tab.url).path != urlsplit(url).path:
                    raise ValueError("PRODUCT_REDIRECTED")
                return url, tab.content().encode("gb18030")
            finally:
                ctx.close()
    except BrowserTimeout as exc:
        raise ValueError("PRODUCT_VERIFICATION_REQUIRED") from exc
    except Error as exc:
        raise ValueError("PRODUCT_BROWSER_UNAVAILABLE") from exc


def inspect_images(report, links, page, ref, get, pool=None):
    try:
        import cv2
    except ImportError:
        return dict(report, status="CROP_NEEDS_OPENCV"), None
    best = None
    # Only the coordinator passes its pool. Preserve gallery order and all checks.
    futures = [pool.submit(get, image, page) for image in links] if pool else []
    for i, image in enumerate(links):
        try:
            _, data = futures[i].result() if futures else get(image, page)
            metrics, crop = extract(ref, data)
        except (OSError, ValueError, SyntaxError, cv2.error):
            metrics, crop = {"status": "IMAGE_UNAVAILABLE"}, None
        report["images"].append(metrics)
        if crop and (not best or metrics["width"] > report["width"]):
            best = crop
            report.update(status="MATCH", width=metrics["width"], height=metrics["height"],
                          selected_index=len(report["images"])-1, method="perspective")
    return report, best


def indexed_gallery(search, raw, info):
    """Use only a unique first-party listing from the exact ISBN search."""
    from bs4 import BeautifulSoup
    if search != "https://search.dangdang.com/?key=" + info["isbn"]:
        return []
    dom = BeautifulSoup(raw.decode("gb18030", "replace"), "html.parser")
    roots = set()
    for item in dom.select("#search_nature_rg li[id]"):
        sku = item["id"].removeprefix("p")
        if not re.fullmatch(r"\d{7,9}", sku):
            continue
        link = item.select_one("a.pic[href]")
        img = item.select_one("a.pic img")
        fields = item.select_one(".search_book_author")
        if not (link and img and fields):
            continue
        title = link.get("title", "").strip()
        if (urljoin(search, link["href"]) != f"https://product.dangdang.com/{sku}.html"
                or not re.match(re.escape(info["title"]) + r"($|\s|（|\()", title)
                or any(i != info["isbn"] for i in re.findall(r"97[89]\d{10}", title))
                or not any(a.get("title", "").split(" ")[0] == info["author"]
                           for a in fields.select('a[dd_name="单品作者"]'))
                or info["publisher"] not in [a.get("title") for a in fields.select('a[name="P_cbs"]')]
                or "/" + info["year"] + "-" not in fields.get_text(strip=True)):
            continue
        url = urljoin(search, img.get("data-original") or img.get("src", ""))
        match = re.fullmatch(r"(https://img\w*\.ddimg\.cn/\d+/\d+/" + sku + r")-1_b_\d+\.jpg", url)
        if match:
            roots.add(match[1])
    if len(roots) != 1:
        return []
    root = roots.pop()
    return [f"{root}-{i}_o.jpg" for i in range(1, 7)]
