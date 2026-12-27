"""Offline edition discovery, geometric rectification, and refusal cases."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw
from tools import dangdang_cover as dd
from tools.edition_cover import discover


def png(im):
    buffer = BytesIO()
    im.save(buffer, 'PNG')
    return buffer.getvalue()


class Search(TestCase):
    def test_link_forms_and_origin(self):
        text = """https://e.dangdang.com/products/1900000001.html?tracking=1
        //e.dangdang.com/touch/products/1900000001.html
        https://product.dangdang.com/1900000002.html
        https://invalid.example/products/1900000003.html
        https://e.dangdang.com/products/1900000004.html.evil
        https://e.dangdang.com.evil/products/1900000005.html"""
        self.assertEqual(list(dd.cloud_links(text)), [dd.CLOUD + f"190000000{i}.html" for i in (1, 2)])

    def test_wrong_edition_then_matching_result_cached(self):
        info = dict(title="Book", author="Ann", publisher="Press", isbn="9780306406157", year="2020")
        visited = []

        def get(url, referer=None):
            if url.startswith(dd.CLOUD):
                visited.append(url)
                isbn = "9783161484100" if url.endswith("1.html") else info["isbn"]
                return url, (f'<html><meta charset="utf-8"><li>ISBN：{isbn}</li><li>出版时间：2020</li>'
                             '<div class="book_info"><div class="left_autor_block"><em>Ann</em></div></div>'
                             '<span class="publish_value">Press</span>'
                             '<img class="book_wrappage_img" alt="Book" src="/art.png"></html>').encode()
            if url == "https://e.dangdang.com/art.png":
                return url, png(Image.new("RGB", (180, 270), "blue"))
            raise OSError

        with TemporaryDirectory() as tmp, patch("tools.edition_cover.edition", return_value=info):
            folder = Path(tmp)
            (folder / "catalog.json").write_bytes(b"catalog")
            ref = folder / "cover.png"
            ref.write_bytes(png(Image.new("RGB", (120, 180), "blue")))
            links = [dd.CLOUD + f"190000000{i}.html" for i in (1, 2)]
            feed = folder / "dangdang-search.txt"
            feed.write_text(" ".join(links), encoding="utf-8")
            result = discover(folder, {}, ref, get=get)
            feed.unlink()
            self.assertEqual(result["selected"]["detail"], links[1])
            self.assertEqual(dd.candidates(folder, info), [links[1]])
            self.assertFalse(dd.candidates(folder, dict(info, isbn="9783161484100")))
            visited.clear()
            discover(folder, {}, ref, get=get)
            self.assertEqual(visited, [links[1]])

    def test_gallery_bound_to_sku_and_isbn(self):
        info = dict(title="Book", author="Ann", publisher="Press", isbn="9780306406157", year="2020")
        url = "https://product.dangdang.com/12345678.html"
        raw = ('<div id="product_info"><div class="name_info"><h1>Book</h1></div>'
               '<div class="messbox_info"><span id="author">Ann</span>出版社:Press出版时间:2020</div></div>'
               '<div id="detail_describe">ISBN：9780306406157</div>'
               '<a data-imghref="//img3.ddimg.cn/1/2/12345678-1_u_99.jpg"></a>'
               '<a data-imghref="//img3.ddimg.cn/1/2/99999999-1_u_99.jpg"></a>').encode("gb18030")
        raw += b'<script>var product={"eBookId":"1900000002"}</script>'
        evidence = {}
        self.assertEqual(len(dd.gallery(url, raw, info, evidence=evidence)), 1)
        self.assertEqual(evidence["linked_ebook"], dd.CLOUD + "1900000002.html")
        wrong = {}
        dd.gallery(url, raw, dict(info, isbn="9783161484100"), evidence=wrong)
        self.assertFalse(wrong)
        self.assertFalse(dd.gallery(url, raw, dict(info, year="2019")))
        self.assertFalse(dd.gallery(url, raw, dict(info, isbn="9783161484100")))


class Crop(TestCase):
    def sample(self, overlay=False, missing=False):
        import random
        import cv2 as cv
        import numpy as np
        rng = random.Random(3)
        im = Image.new("RGB", (400, 600), "ivory")
        brush = ImageDraw.Draw(im)
        for _ in range(230):
            x, y = rng.randrange(370), rng.randrange(565)
            brush.ellipse((x, y, x+rng.randint(8, 30), y+rng.randint(9, 34)), fill=rng.choice(
                ["navy", "forestgreen", "coral", "pink", "black"]))
        ref = im.resize((200, 300))
        if overlay:
            brush.rectangle((40, 220, 180, 289), fill="red")
        src = np.float32([[0, 0], [399, 0], [399, 599], [0, 599]])
        dst = np.float32([[93, 20], [510, 44], [510, 640], [93, 660]])
        product = cv.warpPerspective(np.array(im), cv.getPerspectiveTransform(src, dst), (680, 680),
                                     borderValue=(254, 254, 254))
        return dd.extract(png(ref), png(Image.fromarray(product[110:] if missing else product)))

    def test_rectified(self):
        report, raw = self.sample()
        self.assertEqual(report["status"], "CLEAN_CANDIDATE", report)
        self.assertGreater(Image.open(BytesIO(raw)).width, 350)

    def test_never_fill_or_erase(self):
        self.assertIsNone(self.sample(overlay=True)[1])
        self.assertIsNone(self.sample(missing=True)[1])
        self.assertIsNone(dd.extract(png(Image.new("RGB", (200, 300))),
                                     png(Image.new("RGB", (800, 800))))[1])
