"""No network. Exercise catalog identity, challenge handling and ISBN-less editions."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import cover_channels as ch
from tools.edition_cover import edition, metadata


class Channels(TestCase):
    info = dict(title="Title", author="Author", publisher="Press", year="2020", isbn="9780306406157")

    def test_pause_survives_next_process_in_library(self):
        with TemporaryDirectory() as tmp, patch.object(ch, "_until", 0), patch.object(ch, "_next", 0):
            path = Path(tmp)/"library"/"book"
            path.mkdir(parents=True)
            get = Mock(side_effect=ValueError("REDIRECT_OR_VERIFICATION"))
            with self.assertRaisesRegex(ValueError, "REDIRECT_OR_VERIFICATION"):
                ch.douban(get, "url", path)
            ch._until = ch._next = 0
            with self.assertRaisesRegex(ValueError, "DOUBAN_COOLDOWN"):
                ch.douban(get, "url", path)
            self.assertEqual(get.call_count, 1)

    def test_reader_id_and_metadata_bound(self):
        book = dict(title="Title", author="Author", reader_id="a"*23, formal_book_id="123")
        record = {"@type":"Book", "@Id":"123", "name":"Title",
                  "author":{"name":"Author"}, "isbn":self.info["isbn"]}
        def get(url):
            return url, ('<script type="application/ld+json">'+json.dumps(record)+'</script>'
                         '<span class="content_pub_title">出版社</span><span>Press</span>'
                         '<span class="content_pub_title">出版时间</span><span>2020年3月</span>').encode()
        public = ch.reader_record(book, get)
        self.assertEqual(public, (self.info["isbn"], "Press", "2020"))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"catalog.json").write_text('{"chapters":[]}')
            self.assertEqual(edition(root, book, public), self.info)
        for key in ("formal_book_id", "author", "title"):
            with self.assertRaises(ValueError):
                ch.reader_record(dict(book, **{key:"other"}), get)

    def test_isbn_less_must_match_full_title_and_month(self):
        info = dict(self.info, title="Title：Full", isbn="", month="2020-07")
        page = "https://e.dangdang.com/touch/products/1900000001.html"
        html = ('<img class="book_wrappage_img" alt="Title：Full" src="/art.jpg">'
                '<li>出版时间：2020-07-10</li><div class="book_info">'
                '<div class="left_autor_block"><em>Author</em></div></div>'
                '<span class="publish_value">Press</span>')
        self.assertTrue(metadata(page, html, info).endswith("/art.jpg"))
        for wrong in ("：Full", "07", "Author", "Press"):
            with self.assertRaises(ValueError):
                metadata(page, html.replace(wrong, ""), info)

    def test_libris_exact_record(self):
        row = dict(title="Title", creator="Author", publisher="City : Press", date="2020",
                   isbn=self.info["isbn"])
        def get(url):
            return url, json.dumps({"xsearch":{"list":[row]}})
        self.assertIn(self.info["isbn"], ch.libris(self.info, get)[1])
        row["date"] = "2021"
        self.assertEqual(ch.libris(self.info, get), (False, None))

    def test_google_only_verified_cover_origin(self):
        fields = dict(Title="Title", Author="Author", Publisher="Press, 2020", ISBN=self.info["isbn"])
        def get(url):
            html = "".join(f'<tr class="metadata_row"><td>{k}</td><td>{v}</td></tr>'
                           for k, v in fields.items())
            return url, (html+'<meta property="og:image" content="https://invalid.example/x">').encode()
        self.assertEqual(ch.google(self.info, get), (True, None))
        fields["ISBN"] = "9783161484100"
        self.assertEqual(ch.google(self.info, get), (False, None))

    def test_issue_requires_unique_serial_and_correct_year_and_number(self):
        info = dict(title="《刊物》2024年第2期", author="《刊物》编辑部", year="2024")
        listing = '<li class="imgone" data-val="ABC"><img alt="刊物"></li>'
        target = 'https://ft.ncpssd.cn/image/get/qwcover/2024/2/ABC.jpg'
        detail = f'<h1>刊物</h1><img alt="刊物" src="{target}">'
        def get(url):
            return url, (listing if "index?" in url else detail).encode()
        self.assertEqual(ch.serial(info, get), target)
        self.assertIsNone(ch.serial(dict(info, year="2023"), get))
        self.assertIsNone(ch.serial(dict(info, title="《刊物》2024年第3期"), get))
        listing += listing.replace("ABC", "ABC2")
        self.assertIsNone(ch.serial(info, get))

    def test_scan_global_shift_but_not_local_change(self):
        from io import BytesIO
        from PIL import Image, ImageDraw
        try:
            import numpy
        except ImportError:
            self.skipTest("optional numpy")
        def sample(scale, offset, changed=False):
            im = Image.new("RGB", (144*scale, 192*scale), (200+offset,)*3)
            draw = ImageDraw.Draw(im)
            draw.rectangle((32*scale, 48*scale, 96*scale-1, 152*scale-1), fill=(20+offset,)*3)
            if changed:
                draw.rectangle((0,0,32*scale,32*scale), fill="black")
            buf = BytesIO()
            im.save(buf, "PNG")
            return buf.getvalue()
        self.assertTrue(ch.serial_match(sample(1, 0), sample(2, 10)))
        self.assertFalse(ch.serial_match(sample(1, 0), sample(2, 10, True)))
        self.assertFalse(ch.serial_match(sample(1, 0), sample(1, 0)))

    def test_tsinghua_requires_publication_year(self):
        home = Mock(content=b'<input name="__RequestVerificationToken" value="fixture">')
        search = Mock()
        search.json.return_value = {"tbody":'<a class="item" href="book_1234.html">9780306406157</a>'}
        html = ('<div id="shareTitle">Title</div><p>作者：Author</p><p>ISBN：9780306406157</p>'
                '<p>出版日期：2020.01.01</p><img src="/upload/bigbookimg/123.jpg">')
        with patch("requests.Session") as session:
            client = session.return_value.__enter__.return_value
            client.get.return_value = home
            client.post.return_value = search
            def get(url):
                return url, html.encode()
            self.assertTrue(ch.tsinghua(self.info, get)[0])
            self.assertFalse(ch.tsinghua(dict(self.info, year="2021"), get)[0])

    def test_quarter_requires_three_correct_issues(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = dict(title="月刊（2022年第2季度合集）", author="编辑部")
            for n in (6, 7):
                rows = [dict(title=f"《月刊》2022年{i}期", selected_for_export=True) for i in (4, 5, n)]
                (root/"catalog.json").write_text(json.dumps(dict(chapters=rows)))
                if n == 6:
                    self.assertEqual(edition(root, book, ("", "Press", "2022"))["hold"], "QUARTER_COLLECTION")
                else:
                    with self.assertRaises(ValueError):
                        edition(root, book, ("", "Press", "2022"))

    def test_series_needs_confirmed_isbn(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = dict(title="系列01：题名", author="作者")
            row = dict(title="版权信息", selected_for_export=True)
            (root/"catalog.json").write_text(json.dumps(dict(chapters=[row])))
            html = ("<body><p>书名：系列.题名</p><p>作者：作者</p><p>出版社：示例出版集团</p>"
                    "<p>出版时间：2020-03</p><p>ISBN：9780306406157</p></body>")
            with patch("tools.edition_cover._chapter_xhtml", return_value=html):
                self.assertEqual(edition(root, book, ("9780306406157", "示例出版社", "2020"))["title"], book["title"])
                with self.assertRaises(ValueError):
                    edition(root, book, ("9783161484100", "示例出版社", "2020"))

    def test_cloud_names_and_subtitles_keep_edition_checks(self):
        url = "https://e.dangdang.com/touch/products/1900000001.html"
        info = dict(self.info, author="[美]甲乙 丙丁")
        html = ('<meta charset="utf-8"><li>ISBN：9780306406157</li><li>出版时间：2020</li>'
                '<div class="book_info"><div class="left_autor_block"><em>(美)甲乙著,丙丁编</em></div></div>'
                '<span class="publish_value">Press</span>'
                '<img class="book_wrappage_img" alt="Title:subtitle" src="/art.png">')
        self.assertTrue(metadata(url, html.encode(), info).endswith("art.png"))
        for a, b in [("subtitle", "修订版"), ("2020", "2021"), ("甲乙", "乙甲"), ("6157", "6175")]:
            with self.assertRaises(ValueError):
                metadata(url, html.replace(a, b).encode(), info)
