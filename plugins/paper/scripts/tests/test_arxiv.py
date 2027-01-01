import os
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
FIXTURES = Path(__file__).resolve().parent / 'fixtures'

from paperlib import net  # noqa: E402
from paperlib.sources import arxiv as arxiv_src  # noqa: E402


class ArxivAtomTests(unittest.TestCase):
    def test_parse_normal_entry(self):
        text = (FIXTURES / 'atom_sample.xml').read_text(encoding='utf-8')
        entries = arxiv_src.parse_atom(text)
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertEqual(e['arxiv_id'], '2401.00001')
        self.assertEqual(e['version'], 2)
        self.assertEqual(e['title'], 'Synthetic Transformers for Testing')
        self.assertEqual(e['authors'], ['Ada Example', 'Bo Sample'])
        self.assertEqual(e['doi'], '10.9999/synthetic.0001')
        self.assertEqual(e['primary_category'], 'cs.LG')
        self.assertIn('cs.CL', e['categories'])
        self.assertEqual(e['pdf_url'], 'http://arxiv.org/pdf/2401.00001v2')
        self.assertFalse(e['withdrawn'])
        self.assertEqual(e['published'][:4], '2024')

    def test_withdrawn_entry_detected(self):
        text = (FIXTURES / 'atom_withdrawn.xml').read_text(encoding='utf-8')
        entries = arxiv_src.parse_atom(text)
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertTrue(e['withdrawn'])
        self.assertIn('withdrawn', e['withdrawn_reason'].casefold())
        self.assertEqual(e['arxiv_id'], '2401.00002')
        self.assertEqual(e['version'], 3)

    def test_empty_feed_returns_no_entries(self):
        empty = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
        self.assertEqual(arxiv_src.parse_atom(empty), [])


class LicenseLookupTests(unittest.TestCase):
    def setUp(self):
        os.environ['PAPER_NO_THROTTLE'] = '1'
        self.addCleanup(os.environ.pop, 'PAPER_NO_THROTTLE', None)

    def test_fetch_license_parses_abs_page(self):
        html = '<div class="abs-license"><a href="http://arxiv.org/licenses/nonexclusive-distrib/1.0/" ' \
               'title="Rights to this article">view license</a></div>'
        transport = net.FixtureTransport(mapping={arxiv_src.abs_url('1706.03762'): html.encode()})
        url, name = arxiv_src.fetch_license('1706.03762', transport=transport)
        self.assertEqual(url, 'http://arxiv.org/licenses/nonexclusive-distrib/1.0/')
        self.assertEqual(name, 'arXiv non-exclusive')

    def test_fetch_license_recognizes_creative_commons(self):
        html = '<div class="abs-license"><a href="http://creativecommons.org/licenses/by/4.0/" ' \
               'title="Rights to this article">view license</a></div>'
        transport = net.FixtureTransport(mapping={arxiv_src.abs_url('2401.00001', 2): html.encode()})
        url, name = arxiv_src.fetch_license('2401.00001', version=2, transport=transport)
        self.assertEqual(url, 'http://creativecommons.org/licenses/by/4.0/')
        self.assertEqual(name, 'CC BY 4.0')

    def test_fetch_license_missing_is_non_fatal(self):
        transport = net.FixtureTransport(mapping={arxiv_src.abs_url('1706.03762'): b'<html>no license here</html>'})
        url, name = arxiv_src.fetch_license('1706.03762', transport=transport)
        self.assertIsNone(url)
        self.assertIsNone(name)

    def test_fetch_license_network_failure_is_non_fatal(self):
        transport = net.FixtureTransport(mapping={})
        url, name = arxiv_src.fetch_license('1706.03762', transport=transport)
        self.assertIsNone(url)
        self.assertIsNone(name)


if __name__ == '__main__':
    unittest.main()
