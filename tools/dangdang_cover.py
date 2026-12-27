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


def gallery(page, raw, info):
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
    sku = urlsplit(page).path.split("/")[-1].split(".")[0]
    urls = [urljoin(page, a["data-imghref"]) for a in dom.select("a[data-imghref]")]
    return list(dict.fromkeys(u for u in urls if re.fullmatch(
        r"https://img\w*\.ddimg\.cn/\d+/\d+/" + re.escape(sku) + r"-\d+_u_\d+\.jpg", u)))[:6]


def scan_gallery(search, raw, info, ref, get):
    import cv2
    report = dict(site="product.dangdang.com", status="NO_VERIFIED_GALLERY", images=[])
    for url in list(dict.fromkeys(products(raw, info["title"])))[:2]:
        try:
            page, content = get(url)
            links = gallery(page, content, info)
        except (OSError, ValueError) as exc:
            report["status"] = "PRODUCT_FETCH_FAILED"
            report["reason"] = type(exc).__name__
            continue
        if not links:
            continue
        report.update(status="NO_CLEAN_GAIN", product=page)
        best = None
        for image in links:
            try:
                _, data = get(image, page)
                metrics, crop = extract(ref, data)
            except (OSError, ValueError, SyntaxError, cv2.error):
                metrics, crop = {"status": "IMAGE_UNAVAILABLE"}, None
            report["images"].append(metrics)
            if crop and (not best or metrics["width"] > report["width"]):
                best = crop
                report.update(status="MATCH", width=metrics["width"], height=metrics["height"],
                              selected_index=len(report["images"])-1, method="perspective")
        return report, best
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
