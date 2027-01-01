import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib.core import PaperError  # noqa: E402
from paperlib.refs import arxiv_paper_id, parse_ref  # noqa: E402


class RefParsingTests(unittest.TestCase):
    def test_new_style_id(self):
        self.assertEqual(parse_ref('1706.03762'), {'kind': 'arxiv', 'arxiv_id': '1706.03762', 'version': None,
                                                      'raw': '1706.03762'})

    def test_new_style_id_with_version(self):
        r = parse_ref('1706.03762v5')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', 5))

    def test_old_style_id(self):
        r = parse_ref('hep-th/9901001')
        self.assertEqual((r['kind'], r['arxiv_id'], r['version']), ('arxiv', 'hep-th/9901001', None))

    def test_old_style_id_with_version(self):
        r = parse_ref('math.GT/0309136v2')
        self.assertEqual((r['arxiv_id'], r['version']), ('math.GT/0309136', 2))

    def test_abs_url(self):
        r = parse_ref('https://arxiv.org/abs/1706.03762v3')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', 3))

    def test_pdf_url_with_suffix(self):
        r = parse_ref('https://arxiv.org/pdf/1706.03762v2.pdf')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', 2))

    def test_html_url(self):
        r = parse_ref('https://arxiv.org/html/1706.03762')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', None))

    def test_arxiv_prefix(self):
        r = parse_ref('arXiv:1706.03762v1')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', 1))

    def test_doi(self):
        r = parse_ref('10.1101/2020.01.01.123456')
        self.assertEqual(r, {'kind': 'doi', 'doi': '10.1101/2020.01.01.123456', 'raw': '10.1101/2020.01.01.123456'})

    def test_doi_url(self):
        r = parse_ref('https://doi.org/10.1101/2020.01.01.123456')
        self.assertEqual(r['kind'], 'doi')
        self.assertEqual(r['doi'], '10.1101/2020.01.01.123456')

    def test_scheme_less_abs_url(self):
        r = parse_ref('arxiv.org/abs/1706.03762v7')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', 7))

    def test_scheme_less_www_url(self):
        r = parse_ref('www.arxiv.org/abs/1706.03762')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', None))

    def test_scheme_less_pdf_url(self):
        r = parse_ref('arxiv.org/pdf/1706.03762v3.pdf')
        self.assertEqual((r['arxiv_id'], r['version']), ('1706.03762', 3))

    def test_scheme_less_doi_url(self):
        r = parse_ref('doi.org/10.1101/2020.01.01.123456')
        self.assertEqual(r['kind'], 'doi')
        self.assertEqual(r['doi'], '10.1101/2020.01.01.123456')

    def test_local_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'paper.pdf'
            path.write_bytes(b'%PDF-1.4\n')
            r = parse_ref(str(path))
            self.assertEqual((r['kind'], r['path']), ('path', str(path)))

    def test_nonexistent_non_pdf_path_is_bad_ref(self):
        with self.assertRaises(PaperError) as cm:
            parse_ref('not-a-ref-and-not-a-file')
        self.assertEqual(cm.exception.code, 'BAD_REF')

    def test_arxiv_paper_id_replaces_slash(self):
        self.assertEqual(arxiv_paper_id('hep-th/9901001'), 'hep-th_9901001')
        self.assertEqual(arxiv_paper_id('1706.03762'), '1706.03762')


if __name__ == '__main__':
    unittest.main()
