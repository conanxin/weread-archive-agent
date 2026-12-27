"""Edition evidence from public catalogs. Only request images on known origins."""
import json
import re
from threading import Lock
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from tools.edition_cover import names, same_title

_lock = Lock()
_until = 0.0
_next = 0.0


def douban(get, url, folder):
    """Coordinate workers. A challenge stops subsequent probes, never follow it."""
    global _until, _next
    flag = folder.parent / ".douban-cover-pause"
    with _lock:
        if folder.parent.name == "library":
            try:
                _until = max(_until, min(time.time(), flag.stat().st_mtime) + 1800)
            except OSError:
                pass
        if time.time() < _until or time.monotonic() < _next:
            raise ValueError("DOUBAN_COOLDOWN")
        _next = time.monotonic() + 5
        try:
            page, raw = get(url)
            if any(x in raw for x in (b"sec.douban.com", b"captcha_image", "安全验证".encode())):
                raise ValueError("REDIRECT_OR_VERIFICATION")
            return page, raw
        except (ValueError, OSError) as exc:
            if (str(exc) == "REDIRECT_OR_VERIFICATION" or
                    getattr(getattr(exc, "response", None), "status_code", 0) in (403, 429)):
                _until = time.time() + 1800
                if folder.parent.name == "library":
                    try:
                        flag.touch()
                    except OSError:
                        pass
            raise


def reader_record(book, get):
    key = book["reader_id"]
    if not re.fullmatch("[a-zA-Z0-9]{16,128}", key):
        raise ValueError("INVALID_READER_ID")
    page, raw = get("https://weread.qq.com/web/bookDetail/" + key)
    dom = BeautifulSoup(raw.decode("utf8"), "html.parser")
    items = [json.loads(node.string or "{}") for node in dom.select('script[type="application/ld+json"]')]
    records = [m for m in items if isinstance(m, dict) and m.get("@type") == "Book"
               and str(m.get("@Id", "")) == str(book["formal_book_id"])
               and m.get("name") == book["title"] and m.get("author", {}).get("name") == book["author"]]
    if len(records) != 1:
        raise ValueError("READER_IDENTITY_CONFLICT")
    fields = {x.get_text(strip=True): x.find_next_sibling("span").get_text(strip=True)
              for x in dom.select('span[class*="content_pub_title"]') if x.find_next_sibling("span")}
    return records[0].get("isbn"), fields.get("出版社", ""), fields.get("出版时间", "")[:4]


def tsinghua(info, get):
    import requests
    url = "https://www.tup.tsinghua.edu.cn/booksCenter/booklist"
    with requests.Session() as session:
        resp = session.get(url, timeout=6, allow_redirects=False)
        form = BeautifulSoup(resp.content, "html.parser")
        token = form.select_one('input[name="__RequestVerificationToken"]')
        if not token:
            return False, None
        reply = session.post(url + "?handler=SearchData", data=dict(keyword=info["isbn"], pageIndex=0,
                             pageSize=5), headers={"RequestVerificationToken": token["value"]},
                             timeout=6, allow_redirects=False)
        reply.raise_for_status()
        dom = BeautifulSoup(reply.json()["tbody"], "html.parser")
    for a in dom.select("a.item[href]")[:5]:
        if (not re.fullmatch(r"book_\d+\.html", a["href"])
                or info["isbn"] not in list(a.stripped_strings)):
            continue
        page, raw = get(urljoin(url, a["href"]))
        detail = BeautifulSoup(raw.decode("utf8"), "html.parser")
        fields = set(detail.stripped_strings)
        if (detail.select_one("#shareTitle").get_text(strip=True) == info["title"]
                and "作者：" + info["author"] in fields and "ISBN：" + info["isbn"] in fields
                and any(x.startswith("出版日期：" + info["year"] + ".") for x in fields)):
            image = detail.select_one('img[src^="/upload/bigbookimg/"]')
            return True, urljoin(page, image["src"]) if image else None
    return False, None


def google(info, get):
    url = "https://books.google.com/books?vid=ISBN" + info["isbn"] + "&hl=en"
    dom = BeautifulSoup(get(url)[1].decode("utf8"), "html.parser")
    fields = {r[0].get_text(strip=True): r[1].get_text(" ", strip=True)
              for row in dom.select("tr.metadata_row") if len(r := row.select("td")) == 2}
    title = fields.get("Title", "").replace(": ", "：")
    author = fields.get("Author", fields.get("Authors", ""))
    if not (info["isbn"] in re.findall(r"\b97[89]\d{10}\b", fields.get("ISBN", ""))
            and (same_title(title, info["title"]) or title.split("：")[0] == info["title"])
            and names(author.replace(",", "")) == names(info["author"])
            and fields.get("Publisher") == info["publisher"] + ", " + info["year"]):
        return False, None
    image = dom.select_one('meta[property="og:image"]')
    if image and re.fullmatch(r"https://books\.google\.com/books/content\?id=[\w-]+&printsec=frontcover&img=1&zoom=1",
                              image.get("content", "")):
        return True, image["content"][:-1] + "3"
    return True, None


def libris(info, get):
    number = info["isbn"]
    uri = "https://libris.kb.se/xsearch?query=isbn%3A" + number + "&format=json&n=5"
    for row in json.loads(get(uri)[1])["xsearch"]["list"][:5]:
        if (number == row.get("isbn", "").replace("-", "")
                and same_title(row.get("title", "").split(" / ")[0], info["title"])
                and names(row.get("creator", "")) == names(info["author"])
                and row.get("publisher", "").split(" : ")[-1] == info["publisher"]
                and row.get("date") == info["year"]):
            return True, f"https://covers.openlibrary.org/b/isbn/{number}-L.jpg?default=false"
    return False, None


def serial(info, get):
    """Resolve the exact journal, year and issue on the public journal index."""
    from urllib.parse import quote
    hit = re.fullmatch(r"《([^《》]+)》(\d{4})年第?(\d{1,2})期(?:（期刊，[^）]+）)?", info["title"])
    if not hit or hit[2] != info["year"] or hit[1] not in info["author"]:
        return None
    title, year, number = hit.groups()
    issue = int(number)
    url = ("https://ncpssd.org/journal/index?p=1&t=0&e=" + quote("h=_PeriodName:" + title)
           + "&c=&s=-1&h=&langType=1")
    dom = BeautifulSoup(get(url)[1].decode("utf8"), "html.parser")
    codes = {li["data-val"] for li in dom.select("li.imgone[data-val]")
             if re.fullmatch("[A-Za-z0-9]+", li["data-val"]) and li.find("img", alt=title)}
    if len(codes) != 1:
        return None
    code = codes.pop()
    page = f"https://ncpssd.org/journal/details?gch={code}&langType=1&num={issue}&years={year}"
    details = BeautifulSoup(get(page)[1].decode("utf8"), "html.parser")
    url = f"https://ft.ncpssd.cn/image/get/qwcover/{year}/{issue}/{code}.jpg"
    if (details.find("h1") and details.h1.get_text(strip=True) == title
            and details.find("img", alt=title, src=url)):
        return url
    return None


def serial_match(ref, data):
    """Allow a small uniform scan brightness shift only for verified issues."""
    from io import BytesIO
    from PIL import Image
    import numpy as np
    from tools.reader_cover import dimensions
    w, h = dimensions(data)
    rw, rh = dimensions(ref)
    if w <= rw or h <= rh or abs(w*rh/(h*rw)-1) > .025:
        return False
    def sample(raw):
        with Image.open(BytesIO(raw)) as im:
            return np.asarray(im.convert("RGB").resize((144, 192)), dtype="float32")
    a, b = sample(ref), sample(data)
    bias = (a-b).mean((0, 1))
    delta = abs(a-b-bias)
    return bool(abs(bias).max() <= 14 and delta.mean() <= 4
                and delta.reshape(12, 16, 9, 16, 3).mean((1, 3, 4)).max() <= 13
                and min(a.std(), b.std()) > 5
                and np.corrcoef(a.flatten(), b.flatten())[0, 1] >= .97)


def reader_confirms(book, info, get):
    """Require an independent public record matching the local copyright ISBN."""
    try:
        number, press, year = reader_record(book, get)
        return (number == info["isbn"] and bool(number) and year == info["year"]
                and (not press or press == info["publisher"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def confirm_press(info, get):
    """A missing imprint needs agreement between the ISBN catalog and trade listing."""
    from urllib.parse import urljoin
    number = info["isbn"]
    google_url = "https://books.google.com/books?vid=ISBN" + number + "&hl=en"
    dom = BeautifulSoup(get(google_url)[1].decode("utf8"), "html.parser")
    fields = {r[0].get_text(strip=True): r[1].get_text(" ", strip=True)
              for row in dom.select("tr.metadata_row") if len(r := row.select("td")) == 2}
    press, _, year = fields.get("Publisher", "").rpartition(", ")
    if not (press and year == info["year"] and number in re.findall(
            r"\b97[89]\d{10}\b", fields.get("ISBN", ""))):
        return None
    url = "https://search.dangdang.com/?key=" + number
    page, raw = get(url)
    if page != url:
        return None
    hits = []
    for li in BeautifulSoup(raw.decode("gb18030", "replace"), "html.parser").select("#search_nature_rg li[id]"):
        link = li.select_one("a.pic[href]")
        sku = li["id"].removeprefix("p")
        if not (link and re.fullmatch(r"\d{7,9}", sku) and
                urljoin(url, link["href"]) == f"https://product.dangdang.com/{sku}.html"):
            continue
        line = li.select_one(".search_book_author")
        if (line and "/" + year + "-" in line.get_text(strip=True)
                and press in [a.get("title") for a in line.select('a[name="P_cbs"]')]):
            hits.append((link.get("title", "").strip(), [a.get("title") for a in line.select('a[dd_name="单品作者"]')]))
    if len(hits) != 1:
        return None
    author = info["author"].removesuffix("著")
    if not (author and author in hits[0][1] and author == fields.get("Author")
            and hits[0][0] == fields.get("Title") == info["title"]):
        return dict(info, source="catalog_disagreement", press_hint=press, hold="CONTRIBUTOR_OR_TITLE_CONFLICT")
    return dict(info, publisher=press, author=author, source="catalog_and_listing")
