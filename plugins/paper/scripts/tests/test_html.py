import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
FIXTURES = Path(__file__).resolve().parent / 'fixtures'

from paperlib.content import html as content_html  # noqa: E402


class HtmlExtractionTests(unittest.TestCase):
    def setUp(self):
        text = (FIXTURES / 'html_sample.html').read_text(encoding='utf-8')
        self.result = content_html.extract(text, base_url='https://arxiv.org/html/9999.00001')

    def test_sections_found_with_abstract_and_nested(self):
        ids = [s['id'] for s in self.result['sections']]
        self.assertIn('abstract', ids)
        self.assertIn('1', ids)
        self.assertIn('1.1', ids)
        self.assertIn('2', ids)
        self.assertIn('refs', ids)
        abstract = next(s for s in self.result['sections'] if s['id'] == 'abstract')
        self.assertEqual(abstract['kind'], 'abstract')
        self.assertIn('$E=mc^2$', abstract['markdown'])
        sub = next(s for s in self.result['sections'] if s['id'] == '1.1')
        self.assertEqual(sub['level'], 2)
        refs = next(s for s in self.result['sections'] if s['id'] == 'refs')
        self.assertEqual(refs['kind'], 'references')

    def test_two_figures_extracted_with_images_and_captions(self):
        figures = self.result['figures']
        self.assertEqual(len(figures), 2)
        self.assertTrue(all(f['caption'] for f in figures))
        self.assertEqual(figures[0]['src'], 'https://arxiv.org/html/fig1.png')
        self.assertTrue(figures[1]['src'].endswith('fig2.svg'))
        self.assertEqual(figures[0]['section'], '1')
        self.assertEqual(figures[1]['section'], '2')

    def test_table_extracted_as_table_not_figure(self):
        tables = self.result['tables']
        self.assertEqual(len(tables), 2)
        self.assertIn('Config', tables[0]['markdown'])
        self.assertIn('0.95', tables[0]['markdown'])
        self.assertEqual(tables[0]['section'], '2')

    def test_table_number_comes_from_caption_label_not_sequence(self):
        tables = {t['caption']: t['number'] for t in self.result['tables']}
        self.assertEqual(tables['Synthetic comparison of two configurations'], 1)
        self.assertEqual(tables['A later table whose own label should win over sequential counting'], 5)

    def test_uncaptioned_equation_table_is_not_a_tracked_table(self):
        self.assertTrue(all(t['caption'] for t in self.result['tables']))
        method = next(s for s in self.result['sections'] if s['id'] == '2')
        self.assertIn('$x=y$', method['markdown'])  # math inside the equation table is preserved inline

    def test_math_kept_as_latex(self):
        intro = next(s for s in self.result['sections'] if s['id'] == '1.1')
        self.assertIn('$a^2+b^2=c^2$', intro['markdown'])

    def test_bibliography_parsed_with_arxiv_id_and_doi(self):
        bib = self.result['bibliography']
        self.assertEqual(len(bib), 2)
        self.assertEqual(bib[0]['arxiv_id'], '1706.03762')
        self.assertEqual(bib[1]['doi'], '10.1234/example.doi')

    def test_figure_markers_inline_in_section_body(self):
        intro = next(s for s in self.result['sections'] if s['id'] == '1')
        self.assertIn('⟦Fig 1⟧', intro['markdown'])

    def test_section_ids_are_unique(self):
        ids = [s['id'] for s in self.result['sections']]
        self.assertEqual(len(ids), len(set(ids)))

    def test_paragraph_level_headings_are_folded_into_parent_not_indexed(self):
        ids = [s['id'] for s in self.result['sections']]
        titles = [s['title'] for s in self.result['sections']]
        self.assertNotIn('Encoder:', titles)
        self.assertNotIn('Decoder:', titles)
        self.assertNotIn('Acknowledgements', titles)
        background = next(s for s in self.result['sections'] if s['id'] == '1.1')
        self.assertIn('⟦§ Encoder:⟧', background['markdown'])
        self.assertIn('⟦§ Decoder:⟧', background['markdown'])
        method = next(s for s in self.result['sections'] if s['id'] == '2')
        self.assertIn('⟦§ Acknowledgements⟧', method['markdown'])
        # the two paragraph headings both folded under 1.1 must still be only one section entry
        self.assertEqual(ids.count('1.1'), 1)

    def test_appendix_section_gets_letter_id_from_sx_prefix(self):
        appendix = next(s for s in self.result['sections'] if s['title'] == 'Extra Material')
        self.assertEqual(appendix['id'], 'A')
        self.assertEqual(appendix['kind'], 'appendix')


if __name__ == '__main__':
    unittest.main()
