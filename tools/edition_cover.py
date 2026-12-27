"""Public ISBN lookup. No reader credentials, no chapter uploads."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urlsplit, urljoin, quote

from tools.reader_cover import dimensions
from tools.source_parity_audit import _chapter_xhtml


def isbn13(value):
    value = re.sub(r"[-\s]", "", value)
    if not re.fullmatch(r"97[89][0-9]{10}", value) or sum(
            int(x) * (1 if i % 2 == 0 else 3) for i, x in enumerate(value)) % 10:
        raise ValueError("INVALID_ISBN")
    return value


def names(value):
    return re.sub(r"[\s、，/]+", "", value)


def same_title(display, title):
    # Only used in addition to independent exact ISBN and edition checks.
    def key(value):
        return re.sub(r"[\s：:（）()—]", "", value)
    return bool(display) and (key(display) == key(title)
                              or display.strip() == title.split("：")[0].strip())


def douban_matches(block, info):
    for br in block.select("br"):
        br.replace_with("|")
    fields = {}
    for line in block.get_text().split("|"):
        pair = re.split("[:：]", line.strip(), 1)
        if len(pair) == 2:
            fields[pair[0].strip()] = pair[1].strip()
    author = re.sub(r"[(（][A-Za-z .'-]+[)）]$", "", fields.get("作者", ""))
    return (names(author) == names(info["author"])
            and names(fields.get("出版社", "")) == names(info["publisher"])
            and fields.get("ISBN") == info["isbn"]
            and re.match(r"^" + info["year"] + r"(?!\d)", fields.get("出版时间", "")) is not None)


def edition(folder, book, public=None):
    from bs4 import BeautifulSoup
    catalog = json.loads((folder / "catalog.json").read_bytes())
    rows = [row for row in catalog["chapters"] if row["selected_for_export"]]
    for number, row in enumerate(rows[:6], 1):
        if row["title"] not in ("版权信息", "版权页"):
            continue
        html = _chapter_xhtml(folder / "chapters" / f"{number:04d}.epub")
        fields = {}
        for text in BeautifulSoup(html, "html.parser").body.stripped_strings:
            pair = re.split("[:：]", text, 1)
            if len(pair) == 2:
                fields[pair[0].strip()] = pair[1].strip()
        if public:
            identifier, publisher, year = public
            for key, value in (("ISBN", identifier), ("出版社", publisher)):
                if value and fields.get(key) and fields[key] != value:
                    raise ValueError("BIBLIOGRAPHY_CONFLICT")
                if value:
                    fields[key] = value
            if year and fields.get("出版时间") and not fields["出版时间"].startswith(year):
                raise ValueError("BIBLIOGRAPHY_CONFLICT")
        if not fields.get("ISBN") and not public:
            raise ValueError("ISBN_MISSING")
        if not fields.get("出版社"):
            # A corporate brand is only a hint when its name explicitly names a press.
            brand = re.fullmatch(r"(.+出版社)(?:有限责任公司|有限公司)?", fields.get("品牌方", ""))
            if not brand:
                raise ValueError("PUBLISHER_MISSING")
            fields["出版社"] = brand[1]
        if (fields.get("书名") == book["title"].strip()
                and names(fields.get("作者", "")) == names(book["author"])
                and re.match(r"^[12][0-9]{3}", fields.get("出版时间", ""))):
            if not fields.get("ISBN"):
                if not re.match(r"^\d{4}-(0[1-9]|1[0-2])", fields["出版时间"]):
                    raise ValueError("ISBN_MISSING")
                return dict(title=fields["书名"], author=fields["作者"], publisher=fields["出版社"],
                            isbn="", year=fields["出版时间"][:4], month=fields["出版时间"][:7])
            return dict(title=fields["书名"], author=fields["作者"], publisher=fields["出版社"],
                        isbn=isbn13(fields["ISBN"]), year=fields["出版时间"][:4])
        raise ValueError("BIBLIOGRAPHY_CONFLICT")
    if public and public[0] and public[1] and re.fullmatch(r"[12]\d{3}", public[2]):
        return dict(title=book["title"], author=book["author"], publisher=public[1],
                    isbn=isbn13(public[0]), year=public[2])
    raise ValueError("EDITION_NOT_IDENTIFIED")


def read(url, referer=None):
    import requests
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"}
    if referer:
        headers["Referer"] = referer
    for _ in range(3):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username:
            raise ValueError("INVALID_URL")
        with requests.get(url, stream=True, headers=headers, timeout=9, allow_redirects=False) as r:
            if r.is_redirect:
                nxt = urljoin(url, r.headers["Location"])
                if urlsplit(nxt).netloc != parts.netloc:
                    raise ValueError("REDIRECT_OR_VERIFICATION")
                url = nxt
                continue
            r.raise_for_status()
            raw = bytearray()
            for block in r.iter_content(65536):
                raw.extend(block)
                if len(raw) > 12 * 1024 * 1024:
                    raise ValueError("TOO_LARGE")
            return url, bytes(raw)
    raise ValueError("TOO_MANY_REDIRECTS")


def metadata(url, raw, info):
    from bs4 import BeautifulSoup
    page = BeautifulSoup(raw, "html.parser")
    host = urlsplit(url).hostname
    title, author, pub, number = (info[k] for k in ("title", "author", "publisher", "isbn"))
    image = None
    if host == "book.douban.com":
        block = page.select_one("#info")
        tag = page.select_one("#mainpic a")
        if (block and tag and same_title(tag.get("title"), title)
                and douban_matches(block, info)):
            image = tag["href"]
    elif host == "e.dangdang.com":
        fields = {"".join(x.stripped_strings).replace("：", ":") for x in page.select("li")}
        tag = page.select_one("img.book_wrappage_img")
        identity = (tag and same_title(tag.get("alt"), title) and "ISBN:"+number in fields
                    if number else tag and tag.get("alt") == title and info.get("month")
                    and any(re.fullmatch("出版时间:" + info["month"] + r"(?:-\d{2})?", f) for f in fields))
        if (identity
                and any(f.startswith("出版时间:"+info["year"]) for f in fields)
                and names(author) == names("".join(x.get_text(strip=True) for x in page.select(".book_info .left_autor_block em")))
                and pub in [x.get_text(strip=True) for x in page.select(".publish_value")]):
            image = tag["src"]
    elif host == "se.zhangyue.com":
        fields = set(page.stripped_strings)
        if (page.select_one(".book_name").get_text(strip=True).split("（")[0] == title
                and {"作者："+author, "出版社："+pub, "ISBN："+number} <= fields):
            image = page.select_one(".book_wraper img")["src"]
    elif host == "item.jd.com":
        fields = [x.get_text(strip=True) for x in page.select("#parameter2 li, .p-parameter li")]
        if (title in page.select_one(".sku-name").get_text(strip=True)
                and any(author in s for s in fields) and any(pub in s for s in fields)
                and any(re.sub(r"\s", "", s) in ("ISBN："+number, "ISBN:"+number) for s in fields)
                and any(info["year"] in s and "出版时间" in s for s in fields)):
            image = page.select_one("#spec-img")["src"]
    else:
        for tag in page.select('script[type="application/ld+json"]'):
            item = json.loads(tag.string or "{}")
            if not isinstance(item, dict) or item.get("@type") != "Book":
                continue
            def name(key):
                v = item.get(key)
                return v.get("name") if isinstance(v, dict) else v
            if (item.get("name") == title and name("author") == author and name("publisher") == pub
                    and isbn13(item["isbn"]) == number and str(item["datePublished"]).startswith(info["year"])):
                image = item["image"]
                break
    if not isinstance(image, str) or not image:
        raise ValueError("EDITION_UNVERIFIED")
    target = urljoin(url, image)
    cdn = urlsplit(target).hostname or ""
    if cdn != host and not cdn.endswith((".doubanio.com", ".ddimg.cn", ".zhangyue01.com", ".360buyimg.com")):
        raise ValueError("UNKNOWN_IMAGE_HOST")
    return target


def compare(reference, candidate):
    from PIL import Image, ImageChops, ImageStat
    w, h = dimensions(candidate)
    rw, rh = dimensions(reference)
    if w <= rw or h <= rh:
        return "NOT_LARGER"
    if abs((w / h) / (rw / rh) - 1) > .10:
        return "ASPECT_MISMATCH"

    def sample(raw):
        with Image.open(BytesIO(raw)) as im:
            return im.convert("RGB").resize((48, 72))

    error = ImageStat.Stat(ImageChops.difference(sample(reference), sample(candidate))).mean
    return "MATCH" if sum(error)/3 <= 10 else "ARTWORK_REVIEW"


def discover(folder, book, reference, pages=(), get=read, *, index="", render=False, search=None):
    from tools import dangdang_cover as dd
    from bs4 import BeautifulSoup
    from concurrent.futures import ThreadPoolExecutor
    from tools import cover_channels as channels
    identity = "copyright"
    try:
        info = edition(folder, book)
    except ValueError as exc:
        if str(exc) not in {"ISBN_MISSING", "PUBLISHER_MISSING", "EDITION_NOT_IDENTIFIED"} or not book.get("formal_book_id"):
            raise
        public = channels.reader_record(book, get)
        info = edition(folder, book, public)
        identity = "reader_record" if info["isbn"] else "title_author_press_month"
    number = info["isbn"]
    ref = reference.read_bytes()
    term = quote(info["title"].encode("gb18030"))
    queries = [f"https://book.douban.com/isbn/{number}/",
               f"https://search.jd.com/Search?keyword={number}",
               f"https://search.dangdang.com/?key={term}&category_path=98.00.00.00.00.00",
               *(p.replace("{isbn}", number) for p in pages)]
    if not number:
        queries = [queries[2]]
    results = []
    if not index:
        try:
            with (folder / "dangdang-search.txt").open(encoding="utf-8") as source:
                index = source.read(512000)
        except (OSError, UnicodeError):
            pass
    hints = dd.candidates(folder, info, index)
    if render and not hints:
        try:
            hints = dd.rendered_links(info["title"])
            results.append(dict(site="e.dangdang.com", status="RENDERED_SEARCH", links=len(hints)))
        except Exception as exc:
            # Optional browser installation or domain failure must not block offline output.
            results.append(dict(site="e.dangdang.com", status="RENDER_UNAVAILABLE", error=type(exc).__name__))
    queries.extend(hints)
    paper = f"https://search.dangdang.com/?key={number}"

    main_title = info["title"].split("：")[0].strip()
    short_query = ""
    if main_title != info["title"] and len(main_title) >= 3:
        short_query = ("https://search.dangdang.com/?key=" + quote(main_title.encode("gb18030"))
                       + "&category_path=98.00.00.00.00.00")

    def probe(url, pending=None):
        row = dict(site=urlsplit(url).hostname)
        try:
            if row["site"] == "book.douban.com" and get is read:
                page, raw = channels.douban(get, url, folder)
            else:
                page, raw = pending.result() if pending else get(url)
            if row["site"] == "search.dangdang.com" and url.endswith("?key=" + number):
                try:
                    provider = next((r["site"] for r in results if r.get("isbn_confirmed")), None)
                    if provider:
                        originals = dd.indexed_gallery(page, raw, info)
                        if originals:
                            record = dict(site="search.dangdang.com", via="isbn_gallery",
                                          verified_by=provider, images=[], status="NO_CLEAN_GAIN")
                            checked, crop = dd.inspect_images(record, originals, page, ref, get)
                            if crop:
                                return checked, crop
                    return dd.scan_gallery(page, raw, info, ref, get)
                except ImportError:
                    return dict(row, status="CROP_NEEDS_OPENCV"), None
            if row["site"] in ("search.jd.com", "search.dangdang.com"):
                if row["site"] == "search.dangdang.com":
                    raw = raw.decode("gb18030", "replace")
                dom = BeautifulSoup(raw, "html.parser")
                host, pattern = (("item.jd.com", r"/\d+\.html") if row["site"] == "search.jd.com"
                                 else ("e.dangdang.com", r"/touch/products/\d+\.html"))
                links = [urljoin(page, a["href"]) for a in dom.select("a[href]") if
                         (main_title if url == short_query else info["title"])
                         in a.get_text(strip=True) + a.get("title", "")]
                if host == "e.dangdang.com":
                    links = list(dd.cloud_links(" ".join(links)))
                    if not links:
                        return dict(row, status="NO_VERIFIED_RESULT"), None
                    checked = []
                    for link in links[:4]:
                        result, data = probe(link)
                        checked.append(result)
                        if data:
                            return result, data
                    return dict(row, status="EDITION_UNVERIFIED", checked=checked), None
                link = next((u for u in links if urlsplit(u).netloc == host
                             and re.fullmatch(pattern, urlsplit(u).path)), None)
                if not link:
                    return dict(row, status="NO_VERIFIED_RESULT"), None
                page, raw = get(link)
            image = metadata(page, raw, info)
            if row["site"] == urlsplit(page).hostname == "book.douban.com":
                row["isbn_confirmed"] = True
            if urlsplit(page).hostname == "e.dangdang.com":
                row["detail"] = page
            _, data = get(image, page)
            w, h = dimensions(data)
            return dict(row, width=w, height=h, status=compare(ref, data)), data
        except (OSError, ValueError, KeyError, TypeError, AttributeError, SyntaxError, OverflowError) as exc:
            return dict(row, status=str(exc) if isinstance(exc, ValueError)
                        and re.fullmatch("[A-Z_]+", str(exc)) else type(exc).__name__), None

    best = None

    def collect(responses):
        nonlocal best
        for row, data in responses:
            results.append(row)
            if number and row.get("detail") and data:
                dd.remember(folder, info, row["detail"])
            if row["status"] == "MATCH" and (not best or row["width"]*row["height"] > best[0]):
                best = row["width"]*row["height"], data, row

    def catalog_probe(task):
        host, lookup = task
        row = dict(site=host)
        try:
            verified, image = lookup(info, get)
            if not verified:
                return dict(row, status="EDITION_UNVERIFIED"), None
            row["isbn_confirmed"] = True
            if not image:
                return dict(row, status="NO_IMAGE"), None
            data = get(image)[1]
            width, height = dimensions(data)
            return dict(row, status=compare(ref, data), width=width, height=height), data
        except (OSError, ValueError, KeyError, TypeError, AttributeError, SyntaxError, IndexError) as exc:
            return dict(row, status="CATALOG_UNAVAILABLE", error=type(exc).__name__), None

    with ThreadPoolExecutor(3) as pool:
        collect(pool.map(probe, dict.fromkeys(queries)))
        if get is read and number and info["publisher"] == "清华大学出版社":
            collect([catalog_probe(("www.tup.tsinghua.edu.cn", channels.tsinghua))])
        if not number and not best:
            issue = dict(site="ncpssd.org", status="ISSUE_UNVERIFIED")
            try:
                url = channels.serial(info, get)
                if url:
                    data = get(url)[1]
                    w, h = dimensions(data)
                    match = channels.serial_match(ref, data)
                    issue.update(status="MATCH" if match else "ARTWORK_REVIEW",
                                 via="journal_issue", width=w, height=h, image=url)
                    collect([(issue, data)])
                else:
                    results.append(issue)
            except (ImportError, OSError, ValueError, TypeError, SyntaxError) as exc:
                results.append(dict(issue, status="ISSUE_UNAVAILABLE", error=type(exc).__name__))
        if not best and number and short_query and not any(r.get("detail") for r in results):
            candidate, data = probe(short_query)
            candidate["via"] = "main_title"
            collect([(candidate, data)])
        if not best and number:
            pending = None
            if get is read:
                pending = pool.submit(get, paper)
                collect(pool.map(catalog_probe, [("books.google.com", channels.google),
                                                 ("libris.kb.se", channels.libris)]))
            if not best:
                collect([probe(paper, pending)])
        if number and not best and not any(r.get("detail") and r.get("width") for r in results):
            # Keep network activity injectable in offline regression tests.
            if search is None and get is read:
                from tools.cover_search import external
                search = external
            pages_found = []
            if search:
                try:
                    pages_found = list(dd.cloud_links(" ".join(search(info))))[:4]
                    results.append(dict(site="mcp.exa.ai", status="SEARCH_COMPLETE", hits=len(pages_found)))
                except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                    results.append(dict(site="mcp.exa.ai", status="SEARCH_UNAVAILABLE", error=type(exc).__name__))
            sources = {url: "external_search" for url in pages_found}
            for row in results:
                if row.get("linked_ebook"):
                    sources.setdefault(row["linked_ebook"], "isbn_product")
            for url, method in sources.items():
                if url in queries:
                    continue
                row, data = probe(url)
                row["via"] = method
                collect([(row, data)])
                if data and row.get("detail"):
                    break
    report = dict(isbn=number, identity=identity, candidates=results, status="KEPT_CURRENT")
    if best and best[2].get("via") == "journal_issue":
        report["identity"] = "journal_year_issue"
    if not any(row.get("detail") and row.get("width") for row in results):
        report["cloud_search_query"] = f'site:e.dangdang.com/touch/products/ "{info["title"]}" {info["author"]}'
    if best:
        _, data, row = best
        digest = sha256(data).hexdigest()
        dest = folder / ("edition-" + digest + ".img")
        temp = dest.with_suffix(".tmp")
        temp.write_bytes(data)
        temp.replace(dest)
        manifest = folder / "edition-cover.json"
        record = dict(sha256=digest, catalog_sha256=sha256((folder/"catalog.json").read_bytes()).hexdigest(),
                      site=row["site"], isbn=number)
        temp = manifest.with_suffix(".tmp")
        temp.write_text(json.dumps(record), encoding="utf-8")
        temp.replace(manifest)
        report.update(status="EDITION_CACHED", selected=row, sha256=digest)
    return report


def cached_edition(folder):
    try:
        record = json.loads((folder/"edition-cover.json").read_bytes())
        digest = record["sha256"]
        if (re.fullmatch("[a-f0-9]{64}", digest) and
                sha256((folder/"catalog.json").read_bytes()).hexdigest() == record["catalog_sha256"]):
            image = folder / ("edition-" + digest + ".img")
            if sha256(image.read_bytes()).hexdigest() == digest:
                return image
    except (OSError, ValueError, TypeError, KeyError):
        pass


def main():
    import argparse
    from tools.reader_cover import select
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book-dir", required=True, type=Path)
    parser.add_argument("--page", action="append", default=[], help="Additional public HTTPS book detail page")
    parser.add_argument("--search-results", type=Path, help="Public search result URLs or HTML")
    parser.add_argument("--render-search", action="store_true", help="Use a fresh headless browser for public cloud search")
    args = parser.parse_args()
    folder = args.book_dir
    book = json.loads((folder/"catalog.json").read_bytes())["book"]
    ref = select(folder, book)
    if ref is None:
        parser.error("A verified reference cover is required. Run make-book --refresh-cover first.")
    try:
        result = discover(folder, book, ref, args.page, render=args.render_search,
                          index=args.search_results.read_text("utf-8") if args.search_results else "")
    except (ImportError, OSError, KeyError, ValueError) as exc:
        parser.error("Lookup unavailable: " + type(exc).__name__)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
