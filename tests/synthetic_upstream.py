"""A stand-in for the pinned script, including its first-body-only EPUB writer."""
import json
import re
from types import SimpleNamespace
import zipfile

BOOK_ID = "SYNTHETIC"
TITLE = "合成测试书"
# uid -> (title, words, source)
CHAPTERS = {}
FAIL = {}
CALLS = []


class WeReadClient:
    def __init__(self, **kwargs):
        pass

    def renew(self):
        if "renew" in FAIL:
            raise FAIL["renew"]
        return not FAIL.get("login")

    def get_text(self, url, **kwargs):
        if "page" in FAIL:
            raise FAIL["page"]
        return "reader"

    def post_json(self, url, data, **kwargs):
        return {}

    def persist_cookies(self):
        pass


def read_reader_state(html):
    if "state" in FAIL:
        raise FAIL["state"]
    return SimpleNamespace(book_id=BOOK_ID, book_title=TITLE, author="作者")


def normalize_chapter_infos(payload, book_id):
    return {"title": TITLE}, [{"chapterUid": uid, "title": title, "wordCount": words}
                              for uid, (title, words, _) in CHAPTERS.items()]


def fetch_chapter(client, *, book_id, chapter, sleep_seconds, content_format):
    CALLS.append((chapter["chapterUid"], content_format[0]))
    if "chapter" in FAIL:
        raise FAIL["chapter"]
    title, _, source = CHAPTERS[chapter["chapterUid"]]
    return title, source, "", []


def download_chapter_assets(client, *, chapter, referer):
    return [], {}


def reader_url_for(book_id, chapter_uid=None):
    return "https://weread.qq.com/web/reader/synthetic"


def write_epub(output, *, title, author, chapters, css):
    package = ['<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><manifest>']
    package += [f'<item id="c{i}" href="text/chapter_{i:04d}.xhtml" media-type="application/xhtml+xml"/>'
                for i in range(1, len(chapters) + 1)]
    package += ["</manifest><spine>"]
    package += [f'<itemref idref="c{i}"/>' for i in range(1, len(chapters) + 1)]
    package += ["</spine></package>"]
    with zipfile.ZipFile(output, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", "".join(package))
        for i, (heading, source, _) in enumerate(chapters, 1):
            first = re.search(r"<body[^>]*>(.*?)</body>", source, re.I | re.S)
            z.writestr(f"OEBPS/text/chapter_{i:04d}.xhtml",
                       '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head><body>'
                       f"<h1>{heading}</h1>{first[1]}</body></html>")
