"""Synthetic XML regressions for incoming HTML and existing EPUB checkpoints."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import wereadlab
from test_chapter_worker import fixture_workspace, run, make_one_chapter, FixtureProvider
from test_reading_fidelity import MultiProvider
from tools.xhtml_entities import xml_entities
from tools.make_book import make_book


class Entities(TestCase):
    def test_numeric_xml_escaped_and_literal_regions(self):
        source = ('<?test &nbsp;?><p title="&nbsp;">&amp;nbsp;&#160;&#xA0;&lt;&gt;&apos;&quot;'
                  '<!--&copy;--><![CDATA[&nbsp;]]>&copy;&NotEqualTilde;</p>')
        counts = {}
        out = xml_entities(source, counts)
        self.assertEqual(counts, {"html_named_entities": 3})
        self.assertEqual(xml_entities(out), out)
        self.assertIn('<!--&copy;--><![CDATA[&nbsp;]]>', out)
        self.assertEqual(ET.fromstring(out).get('title'), '\xa0')
        self.assertEqual(ET.fromstring(out).text, "&nbsp;\xa0\xa0<>'\"&nbsp;©≂̸")

    def test_declared_and_unknown(self):
        doc = '<!DOCTYPE p [<!ENTITY nbsp "custom">]><p>&nbsp;&copy;</p>'
        self.assertEqual(ET.fromstring(xml_entities(doc)).text, 'custom©')
        with self.assertRaises(ET.ParseError):
            ET.fromstring(xml_entities('<p>&UnknownEntity;</p>'))

    def build(self, provider):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        book, cat, db, cookie = fixture_workspace(Path(tmp.name))
        done = run(provider, cat, db, cookie, limit=2)
        self.assertEqual(done['complete'], 2, done)
        path = book / 'chapters/0001.epub'
        before = path.read_bytes()
        result = make_book(str(book), library=book.parent, build=wereadlab.build_book)
        self.assertEqual(path.read_bytes(), before)
        return result

    def test_capture_multiple_bodies(self):
        provider = MultiProvider()
        provider.markup = '<body><p>' + '甲' * 130 + '&nbsp;乙</p></body><body><p>&copy;</p></body>'
        data = self.build(provider)
        self.assertEqual(data['html_named_entities'], dict(chapters=2, capture=4, assembly=0))
        self.assertEqual(data['problems'], [])

    def legacy(self, entity):
        class Legacy(FixtureProvider):
            def fetch_chapter(self, *args, **kwargs):
                return kwargs["chapter"]["title"], "<body><p>" + "甲" * 130 + entity + "乙</p></body>", "", []

            def write_epub(self, target, **kwargs):
                make_one_chapter(target, '甲' * 130 + entity + '乙', with_remote_image=False)
        # Simulate a pre-fix provider, then assemble the unmodified saved file.
        with patch("tools.chapter_bodies.xml_entities", side_effect=lambda text, *_: text):
            return self.build(Legacy())

    def test_old_checkpoint_and_output(self):
        data = self.legacy('&nbsp;')
        self.assertEqual(data['html_named_entities'], dict(chapters=2, capture=0, assembly=2))
        self.assertEqual(data['problems'], [])
        with ZipFile(data['files']['epub']['path']) as archive:
            root = ET.fromstring(archive.read('OEBPS/text/chapter_0001.xhtml'))
            self.assertIn('甲\xa0乙', ''.join(root.itertext()))

    def test_unknown_stops_with_chapter_and_position(self):
        data = self.legacy('&UnknownEntity;')
        self.assertEqual(data['error_code'], 'CHAPTER_XML_INVALID')
        self.assertEqual((data['ordinal'], data['line']), (1, 1))
        self.assertGreater(data['column'], 0)
