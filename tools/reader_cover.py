"""Fetch only matching public cover variants advertised by the book reader."""
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
from http.client import HTTPException
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url):
    with build_opener(NoRedirect).open(url, timeout=12) as response:
        data = response.read(12 * 1024 * 1024 + 1)
        if len(data) > 12 * 1024 * 1024:
            raise ValueError("COVER_TOO_LARGE")
        return data


class CoverLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.primary = None
        self.links = []
        self.in_title = False
        self.title = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "img" and a.get("alt") == "书籍封面" and not self.primary:
            self.primary = a.get("src")
        if tag in ("image", "img"):
            self.links.append(a.get("src") or a.get("href") or a.get("xlink:href") or "")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, text):
        if self.in_title:
            self.title += text


def family(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc not in
            ("cdn.weread.qq.com", "wfqqreader-1252317822.image.myqcloud.com") or
            "/cover/" not in parts.path or ".." in parts.path or parts.query or parts.fragment):
        return None
    return re.sub(r"/t[0-9]+_", "/", parts.path)


def dimensions(data):
    from PIL import Image
    try:
        image = Image.open(BytesIO(data))
    except Image.DecompressionBombError as exc:
        raise ValueError("INVALID_COVER") from exc
    with image as im:
        if im.format not in ("JPEG", "PNG") or im.width * im.height > 32000000:
            raise ValueError("INVALID_COVER")
        im.load()
        return im.size


def refresh(folder, book, get=fetch):
    """Best effort. A failed lookup must not change any previous image."""
    try:
        key = book["reader_id"]
        if not re.fullmatch("[A-Za-z0-9]{16,128}", key):
            raise ValueError("INVALID_READER_ID")
        page = CoverLinks()
        page.feed(get("https://weread.qq.com/web/reader/" + key).decode("utf-8"))
        group = family(page.primary or "")
        if not group or not page.title.strip().startswith(book["title"] + " - "):
            raise ValueError("BOOK_MISMATCH")
        from concurrent.futures import ThreadPoolExecutor

        def variant(url):
            try:
                data = get(url)
                w, h = dimensions(data)
                if min(w, h) >= 64:
                    return w*h, data, w, h
            except (HTTPException, OSError, ValueError, SyntaxError):
                pass
            return None

        urls = [u for u in list(dict.fromkeys([page.primary] + page.links))[:32] if family(u) == group]
        # Use the same per-book limit as discovery. Preserve source order on ties.
        with ThreadPoolExecutor(max_workers=3 if get is fetch else 1) as pool:
            best = max(filter(None, pool.map(variant, urls)), key=lambda row: row[0], default=None)
        if not best:
            raise ValueError("NO_VALID_IMAGE")
        _, data, w, h = best
        digest = sha256(data).hexdigest()
        previous = cached(folder, book)
        if previous:
            old, record = previous
            try:
                ow, oh = dimensions(old.read_bytes())
                if ow * oh > w * h:
                    return dict(record, status="COVER_RETAINED")
            except (ValueError, SyntaxError, OSError):
                pass
        info = dict(reader_id=key, sha256=digest, width=w, height=h)
        path = folder / ("reader-cover-" + digest + ".img")
        temp = path.with_suffix(".part")
        temp.write_bytes(data)
        temp.replace(path)
        index = folder / "reader-cover.json"
        temp = index.with_suffix(".tmp")
        temp.write_text(json.dumps(info), encoding="utf-8")
        temp.replace(index)
        return dict(info, status="COVER_CACHED")
    except (HTTPException, OSError, ValueError, KeyError, TypeError, ImportError, SyntaxError) as exc:
        return dict(status="COVER_UNAVAILABLE", reason=type(exc).__name__)


def cached(folder, book):
    try:
        record = json.loads((folder / "reader-cover.json").read_bytes())
        digest = record["sha256"]
        if record["reader_id"] == book["reader_id"] and re.fullmatch("[0-9a-f]{64}", digest):
            candidate = folder / ("reader-cover-" + digest + ".img")
            if sha256(candidate.read_bytes()).hexdigest() == digest:
                return candidate, record
    except (KeyError, ValueError, TypeError, OSError):
        pass

def select(folder, book):
    from tools.edition_cover import cached_edition
    paths = [folder / n for n in ("cover.jpg", "cover.jpeg", "cover.png")]
    previous = cached(folder, book)
    if previous:
        paths.append(previous[0])
    external = cached_edition(folder)
    if external:
        paths.append(external)
    choices = [p for p in paths if p.is_file()]
    if len(choices) < 2:
        return next(iter(choices), None)

    def area(path):
        try:
            w, h = dimensions(path.read_bytes())
            return w*h
        except (ImportError, OSError, ValueError, SyntaxError):
            return 0
    return max(choices, key=area)
