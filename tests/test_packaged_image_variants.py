from dataclasses import dataclass
import io
from pathlib import Path
import struct
import tempfile
import unittest
import urllib.error
import zipfile
import zlib

import wereadlab as app
from tools.extraction import distinct_assets
from tools.repair_epub_images import repair_epub_images

HOST = "https://res.weread.qq.com/wrepub/"
LINKED = "CB_1234567_AAAAAAsyntheticPicture0Pl"
PACKED = "CB_1234567_BBBBBBsyntheticPicture0Pl"


def png(width, height, shade=0):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + bytes([shade]) * width) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class PackagedImageVariants(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def repair(self, assets, *, name=LINKED + "e4d27.jpg", width=300, ratio="0.673", code=404, extra=""):
        source, output = self.root / "in.epub", self.root / "out.epub"
        items = "".join(f'<item id="a{i}" href="images/{n}" media-type="image/png"/>'
                        for i, n in enumerate(assets))
        with zipfile.ZipFile(source, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
            z.writestr("META-INF/container.xml",
                       '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                       '<rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
            z.writestr("OEBPS/content.opf",
                       '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><manifest>'
                       '<item id="c" href="text/c.xhtml" media-type="application/xhtml+xml"/>'
                       f'{items}</manifest><spine><itemref idref="c"/></spine></package>')
            z.writestr("OEBPS/text/c.xhtml",
                       '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>正文</p>'
                       f'<img alt="" src="{HOST}{name}" data-w="{width}px" data-ratio="{ratio}"/>{extra}'
                       '</body></html>')
            for key, data in assets.items():
                z.writestr("OEBPS/images/" + key, data)

        def missing(url):
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO())
        report = repair_epub_images(source, output, downloader=missing)
        return report, app.inspect_epub(output), output

    def test_dead_link_uses_the_delivered_variant(self):
        good = png(300, 202)
        report, checked, output = self.repair({PACKED + "c5a6a.png": good, "CB_1234567_BBBBBBotherPicture000Plc5a6a.png": png(300, 202, 9)})
        self.assertEqual((report["packaged_images_used"], report["downloaded_unique_images"],
                          report["download_failure_count"]), (1, 0, 0))
        self.assertEqual(checked["status"], "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED")
        with zipfile.ZipFile(output) as z:
            name = next(n for n in z.namelist() if "/wr_" in n)
            self.assertEqual(z.read(name), good)
            self.assertIn(name.rsplit("/", 1)[1], z.read("OEBPS/text/c.xhtml").decode())

    def test_picture_delivered_without_a_name_is_paired_by_size(self):
        good = png(300, 202)
        named = {PACKED.replace("synthetic", "different") + "c5a6a.png": png(300, 202, 7)}
        for name in (".jpg", "unnamed_002.jpg"):
            report, _, output = self.repair({**named, name: good, ".png": png(90, 90)})
            self.assertEqual((report["packaged_images_used"], report["download_failure_count"]), (1, 0))
            with zipfile.ZipFile(output) as z:
                self.assertEqual(z.read(next(n for n in z.namelist() if "/wr_" in n)), good)
        rival = (f'<img src="{HOST}{LINKED}Rival0Plaaaaa.jpg" data-w="300px" data-ratio="0.673"/>')
        for options in (dict(assets={".jpg": good, "unnamed_002.jpg": png(300, 202, 5)}),
                        dict(assets={".jpg": good}, extra=rival),
                        dict(assets={".jpg": png(300, 180)})):
            self.assertEqual(self.repair(**options)[0]["packaged_images_used"], 0)

    def test_unnamed_pictures_do_not_overwrite_each_other(self):
        @dataclass
        class Asset:
            href: str
            data: bytes
        kept = distinct_assets([Asset("images/.jpg", b"1"), Asset("images/a.png", b"2"),
                                Asset("images/.jpg", b"3"), Asset("images/a.png", b"2")])
        self.assertEqual([(a.href, a.data) for a in kept],
                         [("images/unnamed_001.jpg", b"1"), ("images/a.png", b"2"),
                          ("images/unnamed_003.jpg", b"3"), ("images/a.png", b"2")])

    def test_uncertain_matches_stay_missing(self):
        good = png(300, 202)
        cases = {
            "size": dict(assets={PACKED + "c5a6a.png": png(300, 180)}),
            "width": dict(assets={PACKED + "c5a6a.png": png(200, 135)}),
            "name": dict(assets={"CB_1234567_BBBBBBotherPicture000Plc5a6a.png": good}),
            "other book": dict(assets={PACKED.replace("1234567", "7654321") + "c5a6a.png": good}),
            "ambiguous": dict(assets={PACKED + "c5a6a.png": good, PACKED + "aaaaa.png": png(300, 202, 5)}),
            "server error": dict(assets={PACKED + "c5a6a.png": good}, code=503),
            "unknown name form": dict(assets={"picturec5a6a.png": good}, name="picturee4d27.jpg"),
        }
        for label, options in cases.items():
            with self.subTest(label):
                report, checked, _ = self.repair(**options)
                self.assertEqual((report["packaged_images_used"], report["download_failure_count"]), (0, 1))
                self.assertNotEqual(checked["status"], "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED")


if __name__ == "__main__":
    unittest.main()
