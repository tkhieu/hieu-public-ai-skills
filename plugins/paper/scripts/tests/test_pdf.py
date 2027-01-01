import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib.content import pdf as content_pdf  # noqa: E402
from paperlib.core import PaperError  # noqa: E402
from paperlib.deps import available  # noqa: E402


def make_paper_pdf(path):
    """Build a synthetic scientific-paper-like PDF with pypdf's low-level writer
    (works even when PyMuPDF is hidden), with a drawn rectangle near 'Figure 1'."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})

    def add_page(lines):
        page = writer.add_blank_page(width=400, height=700)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        ops = []
        y = 650
        for line in lines:
            escaped = line.replace('\\', r'\\').replace('(', r'\(').replace(')', r'\)')
            ops.append(f'BT /F1 11 Tf 30 {y} Td ({escaped}) Tj ET')
            y -= 20
        ops.append('0 0 0 rg 60 430 200 80 re f')  # a drawn rectangle "figure" near the caption
        stream = DecodedStreamObject()
        stream.set_data('\n'.join(ops).encode())
        page[NameObject('/Contents')] = writer._add_object(stream)
        return page

    add_page(['Synthetic Paper Title', '', 'Abstract', 'This is a synthetic abstract for testing purposes.',
             '1 Introduction', 'This is the introduction section body text.'])
    add_page(['2 Method', 'This section describes the method in detail.', '',
             'Figure 1: A synthetic clip-rendered figure caption.', '',
             '2.1 Details', 'More details about the method appear here.'])
    add_page(['3 Results', 'Results text goes here for testing.', '',
             'Table 1: A synthetic table caption.', '',
             'References', '[1] A. Vaswani et al. Attention is all you need. arXiv:1706.03762, 2017.'])
    with path.open('wb') as f:
        writer.write(f)


class PdfExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'paper.pdf'
        make_paper_pdf(self.path)

    def test_sections_detected_with_abstract_and_references(self):
        result = content_pdf.extract(self.path)
        ids = [s['id'] for s in result['sections']]
        self.assertIn('abstract', ids)
        self.assertIn('1', ids)
        self.assertIn('2', ids)
        self.assertIn('2.1', ids)
        self.assertIn('3', ids)
        self.assertIn('refs', ids)
        refs_section = next(s for s in result['sections'] if s['id'] == 'refs')
        self.assertIn('arXiv:1706.03762', refs_section['markdown'])

    def test_bibliography_parsed(self):
        result = content_pdf.extract(self.path)
        self.assertEqual(len(result['bibliography']), 1)
        self.assertEqual(result['bibliography'][0]['arxiv_id'], '1706.03762')

    def test_captions_detected_with_page_and_section(self):
        full_text = content_pdf.build_full_text(content_pdf.read_text(self.path)[0])
        headings = content_pdf.detect_headings(full_text)
        content_pdf.build_sections(full_text, headings)
        captions = content_pdf.detect_captions(full_text, headings)
        kinds = {(c['kind'], c['number']) for c in captions}
        self.assertIn(('figure', 1), kinds)
        self.assertIn(('table', 1), kinds)

    def test_caption_guided_figure_extraction_when_pymupdf_available(self):
        if not available('fitz'):
            self.skipTest('PyMuPDF unavailable')
        result = content_pdf.extract(self.path)
        figures = [f for f in result['figures'] if f['number'] == 1]
        self.assertEqual(len(figures), 1)
        self.assertIsNotNone(figures[0]['image_bytes'])
        self.assertEqual(figures[0]['origin'], 'clip-render')
        self.assertEqual(figures[0]['caption'], 'A synthetic clip-rendered figure caption.')

    def test_figures_reported_without_images_when_pymupdf_missing(self):
        with patch('paperlib.content.pdf.available', side_effect=lambda m: m == 'pypdf'):
            result = content_pdf.extract(self.path)
        self.assertEqual(result['backend'], 'pypdf')
        figures = [f for f in result['figures'] if f['number'] == 1]
        self.assertEqual(len(figures), 1)
        self.assertIsNone(figures[0]['image_bytes'])
        self.assertTrue(any('PyMuPDF unavailable' in w for w in result['warnings']))

    def test_pypdf_only_fallback_reads_text(self):
        with patch('paperlib.content.pdf.available', side_effect=lambda m: m == 'pypdf'):
            result = content_pdf.extract(self.path)
        self.assertEqual(result['backend'], 'pypdf')
        intro = next(s for s in result['sections'] if s['id'] == '1')
        self.assertIn('introduction section body text', intro['markdown'])

    def test_scanned_pdf_is_unsupported(self):
        from pypdf import PdfWriter
        path = Path(self.temp.name) / 'scanned.pdf'
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        with path.open('wb') as f:
            writer.write(f)
        with self.assertRaises(PaperError) as cm:
            content_pdf.extract(path)
        self.assertEqual(cm.exception.code, 'UNSUPPORTED_FORMAT')

    def test_no_backend_raises(self):
        with patch('paperlib.content.pdf.available', return_value=False):
            with self.assertRaises(PaperError) as cm:
                content_pdf.read_text(self.path)
        self.assertEqual(cm.exception.code, 'NO_BACKEND')


if __name__ == '__main__':
    unittest.main()
