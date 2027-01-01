import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
FIXTURES = Path(__file__).resolve().parent / 'fixtures'

from paperlib import net  # noqa: E402
from paperlib import zotero as zotero_mod  # noqa: E402
from paperlib.cli import main  # noqa: E402
from paperlib.deps import available  # noqa: E402

HTML_SAMPLE = (FIXTURES / 'html_sample.html').read_text(encoding='utf-8')
TINY_PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108020000009077'
    '53de0000000c4944415408d763f8ffff3f0005fe02fea1e5a9ab0000000049454e44ae426082')

MAIN_TEX = br"""
\documentclass{article}
\begin{document}
\section{Introduction}
Synthetic LaTeX-path introduction.
\begin{figure}
\includegraphics{images/fig1}
\caption{A LaTeX-sourced figure.}
\end{figure}
\end{document}
"""


def atom_xml(arxiv_id, version, title, withdrawn=False, abstract=None):
    comment = '<arxiv:comment xmlns:arxiv="http://arxiv.org/schemas/atom">This paper has been withdrawn by the author.</arxiv:comment>' if withdrawn else ''
    summary = abstract or ('withdrawn' if withdrawn else 'A synthetic abstract.')
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/{arxiv_id}v{version}</id>
    <updated>2024-01-05T00:00:00Z</updated>
    <published>2024-01-02T00:00:00Z</published>
    <title>{title}</title>
    <summary>{summary}</summary>
    <author><name>Ada Example</name></author>
    {comment}
    <arxiv:primary_category xmlns:arxiv="http://arxiv.org/schemas/atom" term="cs.LG" scheme="http://arxiv.org/schemas/atom"/>
    <link title="pdf" href="http://arxiv.org/pdf/{arxiv_id}v{version}" rel="related" type="application/pdf"/>
  </entry>
</feed>'''.encode('utf-8')


def make_tar_gz(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_pdf_bytes(pages_text=('1 Introduction', 'Body text for a synthetic PDF.', 'More filler text so the page is not treated as scanned.')):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page = writer.add_blank_page(width=400, height=600)
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
    ops, y = [], 550
    for line in pages_text:
        ops.append(f'BT /F1 11 Tf 30 {y} Td ({line}) Tj ET')
        y -= 20
    stream = DecodedStreamObject()
    stream.set_data('\n'.join(ops).encode())
    page[NameObject('/Contents')] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def call(*args):
    import contextlib
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        code = main(list(args))
    return code, json.loads(stream.getvalue())


class OpenArxivTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        (self.vault / '.obsidian').mkdir()
        os.environ['PAPER_NO_THROTTLE'] = '1'
        self.addCleanup(os.environ.pop, 'PAPER_NO_THROTTLE', None)
        # Isolate every test from a real local Zotero instance; see test_cli.py's setUp.
        zotero_patcher = patch.object(zotero_mod, 'DEFAULT_TRANSPORT', zotero_mod.FixtureZoteroTransport())
        zotero_patcher.start()
        self.addCleanup(zotero_patcher.stop)

    def cli(self, *args):
        return call(*args, '--vault', str(self.vault))

    def use_transport(self, mapping):
        transport = net.FixtureTransport(mapping=mapping)
        patcher = patch.object(net, 'DEFAULT_TRANSPORT', transport)
        patcher.start()
        self.addCleanup(patcher.stop)
        return transport

    def test_open_via_html_is_idempotent_and_force_refetches(self):
        transport = self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00001': atom_xml('2401.00001', 2, 'Synthetic Transformers for Testing'),
            'https://arxiv.org/html/2401.00001v2': HTML_SAMPLE.encode('utf-8'),
        })
        code, opened = self.cli('open', '2401.00001')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['source_used'], 'html')
        self.assertEqual(opened['paper_id'], '2401.00001')
        self.assertTrue(Path(opened['paper_dir']).name.startswith('2024 '))
        first_calls = len(transport.calls)
        code, again = self.cli('open', '2401.00001')
        self.assertEqual(code, 0)
        self.assertEqual(len(transport.calls), first_calls)  # no new network calls: idempotent
        self.assertEqual(again['paper_dir'], opened['paper_dir'])
        code, forced = self.cli('open', '2401.00001', '--force')
        self.assertEqual(code, 0, forced)
        self.assertGreater(len(transport.calls), first_calls)
        self.assertEqual(forced['paper_dir'], opened['paper_dir'])

    def test_open_html_fetches_license_and_rasterizes_svg_figures(self):
        license_html = ('<div class="abs-license"><a href="http://creativecommons.org/licenses/by/4.0/" '
                         'title="Rights to this article">view license</a></div>').encode()
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00020': atom_xml('2401.00020', 1, 'License And SVG Paper'),
            'https://arxiv.org/html/2401.00020v1': HTML_SAMPLE.encode('utf-8'),
            'https://arxiv.org/abs/2401.00020v1': license_html,
            'https://arxiv.org/html/fig1.png': TINY_PNG,
            'https://arxiv.org/html/fig2.svg': b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
                                                b'<rect width="4" height="4"/></svg>',
        })
        code, opened = self.cli('open', '2401.00020')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['license'], {'url': 'http://creativecommons.org/licenses/by/4.0/', 'name': 'CC BY 4.0'})
        figures = self.cli('figures', '2401.00020')[1]['items']
        svg_fig = next(f for f in figures if f['id'] == 'F2')
        if available('fitz'):
            self.assertTrue(svg_fig['image'].endswith('.png'))
            self.assertTrue(svg_fig['image_original'].endswith('.svg'))
        else:
            self.assertIsNone(svg_fig['image'])
            self.assertTrue(svg_fig['image_original'].endswith('.svg'))
            self.assertTrue(any('Figure 2' in w for w in opened['warnings']))

    def test_open_falls_back_to_latex_when_html_missing(self):
        transport = self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00003': atom_xml('2401.00003', 1, 'LaTeX Path Paper'),
            'https://arxiv.org/html/2401.00003v1': (404, b'not found'),
            'https://arxiv.org/e-print/2401.00003v1': make_tar_gz({'main.tex': MAIN_TEX, 'images/fig1.png': TINY_PNG}),
        })
        code, opened = self.cli('open', '2401.00003')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['source_used'], 'latex')
        self.assertEqual(opened['figures'], 1)
        figures = self.cli('figures', '2401.00003')[1]['items']
        self.assertEqual(figures[0]['image'], 'Papers/2024 LaTeX Path Paper/Figures/Fig 01.png')

    def test_open_falls_back_to_pdf_when_html_and_latex_missing(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00004': atom_xml('2401.00004', 1, 'PDF Path Paper'),
            'https://arxiv.org/html/2401.00004v1': (404, b'not found'),
            'https://arxiv.org/e-print/2401.00004v1': (404, b'not found'),
            'https://arxiv.org/pdf/2401.00004v1': make_pdf_bytes(),
        })
        code, opened = self.cli('open', '2401.00004')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['source_used'], 'pdf')

    def test_open_raises_no_content_when_all_sources_fail(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00005': atom_xml('2401.00005', 1, 'Unreachable Paper'),
            'https://arxiv.org/html/2401.00005v1': (404, b'x'),
            'https://arxiv.org/e-print/2401.00005v1': (404, b'x'),
            'https://arxiv.org/pdf/2401.00005v1': (404, b'x'),
        })
        code, data = self.cli('open', '2401.00005')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NO_CONTENT')
        details = data['error']['details']
        self.assertEqual(details['title'], 'Unreachable Paper')
        self.assertEqual(details['year'], 2024)
        self.assertIn('abstract', details)
        self.assertIn('authors', details)
        self.assertIn('withdrawn_reason', details)

    def test_no_content_details_on_withdrawn_with_no_earlier_version(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00007': atom_xml('2401.00007', 1, 'Withdrawn No Fallback', withdrawn=True),
        })
        code, data = self.cli('open', '2401.00007')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NO_CONTENT')
        self.assertEqual(data['error']['details']['title'], 'Withdrawn No Fallback')
        self.assertIsNotNone(data['error']['details']['withdrawn_reason'])

    def test_withdrawn_paper_falls_back_to_last_good_version(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00002': atom_xml('2401.00002', 3, 'Withdrawn Paper', withdrawn=True),
            'https://export.arxiv.org/api/query?id_list=2401.00002v2': atom_xml('2401.00002', 2, 'Withdrawn Paper (v2)'),
            'https://arxiv.org/html/2401.00002v2': HTML_SAMPLE.encode('utf-8'),
        })
        code, opened = self.cli('open', '2401.00002')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['version'], 2)
        self.assertTrue(any('withdrawn' in w.casefold() for w in opened['warnings']))

    def test_withdrawn_paper_with_no_earlier_version_is_no_content(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00006': atom_xml('2401.00006', 1, 'Withdrawn At V1', withdrawn=True),
        })
        code, data = self.cli('open', '2401.00006')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NO_CONTENT')

    def test_offline_without_cache_raises_network_error(self):
        self.use_transport({})
        code, data = self.cli('open', '2401.00099', '--offline')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NETWORK_ERROR')

    def test_offline_uses_cache_for_already_opened_paper(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00001': atom_xml('2401.00001', 2, 'Synthetic Transformers for Testing'),
            'https://arxiv.org/html/2401.00001v2': HTML_SAMPLE.encode('utf-8'),
        })
        self.cli('open', '2401.00001')
        code, data = self.cli('open', '2401.00001', '--offline')
        self.assertEqual(code, 0, data)

    def test_folder_name_collision_appends_paper_id(self):
        transport = self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00010': atom_xml('2401.00010', 1, 'Shared Title'),
            'https://arxiv.org/html/2401.00010v1': (404, b'x'),
            'https://arxiv.org/e-print/2401.00010v1': (404, b'x'),
            'https://arxiv.org/pdf/2401.00010v1': make_pdf_bytes(('1 First', 'Body of the first synthetic paper, with enough text to avoid the scanned-PDF heuristic.')),
            'https://export.arxiv.org/api/query?id_list=2401.00011': atom_xml('2401.00011', 1, 'Shared Title'),
            'https://arxiv.org/html/2401.00011v1': (404, b'x'),
            'https://arxiv.org/e-print/2401.00011v1': (404, b'x'),
            'https://arxiv.org/pdf/2401.00011v1': make_pdf_bytes(('1 Second', 'Body of the second synthetic paper, with enough text to avoid the scanned-PDF heuristic.')),
        })
        self.assertIsNotNone(transport)
        code1, first = self.cli('open', '2401.00010')
        code2, second = self.cli('open', '2401.00011')
        self.assertEqual((code1, code2), (0, 0))
        self.assertNotEqual(first['paper_dir'], second['paper_dir'])
        self.assertTrue(second['paper_dir'].endswith('(2401.00011)'))

    def test_local_pdf_detects_arxiv_id_in_first_page(self):
        self.use_transport({})  # metadata enrichment will fail, but detection should still work
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'downloaded.pdf'
            path.write_bytes(make_pdf_bytes(('arXiv:1706.03762v5 [cs.CL]', '1 Introduction',
                                              'Body text long enough to avoid the scanned-PDF heuristic in tests.')))
            code, opened = self.cli('open', str(path))
            self.assertEqual(code, 0, opened)
            self.assertEqual(opened['arxiv_id'], '1706.03762')
            self.assertEqual(opened['paper_id'], '1706.03762')

    def test_local_pdf_without_arxiv_id_uses_hash_paper_id(self):
        self.use_transport({})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'plain.pdf'
            path.write_bytes(make_pdf_bytes(('1 Introduction',
                                              'Plain local PDF with no arXiv marker, long enough to avoid scanned detection.')))
            code, opened = self.cli('open', str(path))
            self.assertEqual(code, 0, opened)
            self.assertIsNone(opened['arxiv_id'])
            self.assertTrue(opened['paper_id'].startswith('pdf-'))


ZBASE = zotero_mod.DEFAULT_BASE_URL
ZITEMS_URL = ZBASE + '/api/users/0/items?limit=1'


def item(key, data):
    return {'key': key, 'version': 1, 'data': {'key': key, **data}}


def zsearch_url(query, qmode, start=0, limit=100):
    from urllib.parse import urlencode
    return ZBASE + '/api/users/0/items?' + urlencode({'q': query, 'qmode': qmode, 'start': start, 'limit': limit})


def zcollections_url(start=0, limit=100):
    from urllib.parse import urlencode
    return ZBASE + '/api/users/0/collections?' + urlencode({'start': start, 'limit': limit})


def zchildren_url(item_key, start=0, limit=200):
    from urllib.parse import urlencode
    return ZBASE + f'/api/users/0/items/{item_key}/children?' + urlencode({'start': start, 'limit': limit})


class OpenArxivZoteroIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        (self.vault / '.obsidian').mkdir()
        self.env = patch.dict(os.environ, {
            'PAPER_NO_THROTTLE': '1',
            'XDG_CONFIG_HOME': str(Path(self.temp.name) / 'config'),
            'XDG_CACHE_HOME': str(Path(self.temp.name) / 'cache'),
            'ZOTERO_DATA_DIR': str(Path(self.temp.name) / 'zoterodata'),
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def cli(self, *args):
        return call(*args, '--vault', str(self.vault))

    def use_transport(self, mapping):
        transport = net.FixtureTransport(mapping=mapping)
        patcher = patch.object(net, 'DEFAULT_TRANSPORT', transport)
        patcher.start()
        self.addCleanup(patcher.stop)
        return transport

    def use_zotero_transport(self, mapping):
        transport = zotero_mod.FixtureZoteroTransport(mapping=mapping)
        patcher = patch.object(zotero_mod, 'DEFAULT_TRANSPORT', transport)
        patcher.start()
        self.addCleanup(patcher.stop)
        return transport

    def test_open_creates_zotero_item_and_attaches_pdf(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00030': atom_xml('2401.00030', 1, 'Zotero New Paper'),
            'https://arxiv.org/html/2401.00030v1': (404, b'x'),
            'https://arxiv.org/e-print/2401.00030v1': (404, b'x'),
            'https://arxiv.org/pdf/2401.00030v1': make_pdf_bytes(),
        })
        zotero_mod.save_config({'key': 'wkey', 'server_id': 'srv'})
        q_url = zsearch_url('2401.00030', 'everything')
        title_url = zsearch_url('Zotero New Paper', 'titleCreatorYear')
        col_url = zcollections_url()
        create_col = ZBASE + '/api/users/0/collections'
        create_item_url = ZBASE + '/api/users/0/items'
        bbt_url = ZBASE + zotero_mod.BBT_PATH
        ztransport = self.use_zotero_transport({
            ('GET', ZITEMS_URL): (200, {'Zotero-Server-ID': 'srv'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),
            ('GET', col_url): (200, {}, []),
            ('POST', create_col): (200, {}, {'successful': {'0': {'data': {'key': 'COLL2345'}}}}),
            ('POST', create_item_url): (200, {}, {'successful': {'0': {'data': {'key': 'NEWI2345'}}}},),
            ('POST', bbt_url): (200, {}, {'jsonrpc': '2.0', 'result': {'1:NEWI2345': 'ada2024pdf'}, 'id': 1}),
        })
        # The attachment-item create call also hits create_item_url; serve it the same way, then
        # answer the upload-authorization step with {"exists": 1} to skip the binary upload.
        ztransport.mapping[('POST', create_item_url)] = [
            (200, {}, {'successful': {'0': {'data': {'key': 'NEWI2345'}}}}),
            (200, {}, {'successful': {'0': {'data': {'key': 'ATTA2345'}}}}),
        ]
        ztransport.mapping[('POST', ZBASE + '/api/users/0/items/ATTA2345/file')] = (200, {}, {'exists': 1})

        code, opened = self.cli('open', '2401.00030')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['source_used'], 'pdf')
        self.assertEqual(opened['zotero']['created'], True)
        self.assertEqual(opened['zotero']['key'], 'NEWI2345')
        self.assertEqual(opened['zotero']['citekey'], 'ada2024pdf')
        self.assertEqual(opened['zotero']['link'], 'zotero://select/library/items/NEWI2345')
        self.assertIsNone(opened['zotero']['notice'])
        create_item_calls = [c for c in ztransport.calls if c[1] == create_item_url]
        self.assertRegex(create_item_calls[0][3].get('Zotero-Write-Token', ''), r'^[0-9a-f]{32}$')

    def test_open_attaches_pdf_even_when_html_extraction_already_succeeded(self):
        # The paper's own content comes from HTML (quality 'good'); the Zotero item must still
        # get the arXiv PDF attached, fetched independently of that HTML success.
        net_transport = self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00033': atom_xml('2401.00033', 1, 'Html Plus Pdf Paper'),
            'https://arxiv.org/html/2401.00033v1': HTML_SAMPLE.encode('utf-8'),
            'https://arxiv.org/pdf/2401.00033v1': make_pdf_bytes(),
        })
        zotero_mod.save_config({'key': 'wkey', 'server_id': 'srv'})
        q_url = zsearch_url('2401.00033', 'everything')
        title_url = zsearch_url('Html Plus Pdf Paper', 'titleCreatorYear')
        col_url = zcollections_url()
        create_col = ZBASE + '/api/users/0/collections'
        create_item_url = ZBASE + '/api/users/0/items'
        ztransport = self.use_zotero_transport({
            ('GET', ZITEMS_URL): (200, {'Zotero-Server-ID': 'srv'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),
            ('GET', col_url): (200, {}, []),
            ('POST', create_col): (200, {}, {'successful': {'0': {'data': {'key': 'COLL2346'}}}}),
            ('POST', create_item_url): [
                (200, {}, {'successful': {'0': {'data': {'key': 'NEWI2346'}}}}),
                (200, {}, {'successful': {'0': {'data': {'key': 'ATTA2346'}}}}),
            ],
        })
        ztransport.mapping[('POST', ZBASE + '/api/users/0/items/ATTA2346/file')] = (200, {}, {'exists': 1})

        code, opened = self.cli('open', '2401.00033')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['source_used'], 'html')  # the paper's own content: HTML, not PDF
        self.assertEqual(opened['zotero']['created'], True)
        self.assertIsNone(opened['zotero']['notice'])  # the PDF attach must have succeeded
        # The PDF fetch actually happened (not skipped just because HTML already succeeded)...
        self.assertIn('https://arxiv.org/pdf/2401.00033v1', net_transport.calls)
        # ...and so did the attachment create + file-registration requests against Zotero.
        attachment_create_calls = [c for c in ztransport.calls if c[1] == create_item_url
                                    and json.loads(c[2])[0].get('itemType') == 'attachment']
        self.assertEqual(len(attachment_create_calls), 1)
        self.assertTrue(any(c[1] == ZBASE + '/api/users/0/items/ATTA2346/file' for c in ztransport.calls))

    def test_open_skips_write_with_notice_when_not_authorized(self):
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00031': atom_xml('2401.00031', 1, 'No Auth Paper'),
            'https://arxiv.org/html/2401.00031v1': HTML_SAMPLE.encode('utf-8'),
        })
        q_url = zsearch_url('2401.00031', 'everything')
        title_url = zsearch_url('No Auth Paper', 'titleCreatorYear')
        self.use_zotero_transport({
            ('GET', ZITEMS_URL): (200, {'Zotero-Server-ID': 'srv'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),
        })
        code, opened = self.cli('open', '2401.00031')
        self.assertEqual(code, 0, opened)
        self.assertFalse(opened['zotero']['in_library'])
        self.assertIn('zotero authorize', opened['zotero']['notice'])

    def test_open_reuses_local_zotero_pdf_instead_of_redownloading(self):
        storage = Path(os.environ['ZOTERO_DATA_DIR']) / 'storage' / 'ATTA2347'
        storage.mkdir(parents=True)
        storage_pdf = storage / 'paper.pdf'
        storage_pdf.write_bytes(make_pdf_bytes(('1 From Zotero', 'Body text sourced from the local Zotero copy, '
                                                  'long enough to avoid the scanned-PDF heuristic in tests.')))
        net_transport = self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00032': atom_xml('2401.00032', 1, 'Reuse Pdf Paper'),
            'https://arxiv.org/html/2401.00032v1': (404, b'x'),
            'https://arxiv.org/e-print/2401.00032v1': (404, b'x'),
        })
        q_url = zsearch_url('2401.00032', 'everything')
        self.use_zotero_transport({
            ('GET', ZITEMS_URL): (200, {'Zotero-Server-ID': 'srv'}, []),
            ('GET', q_url): (200, {}, [item('EXST2345', {'archiveID': 'arXiv:2401.00032'})]),
            ('GET', zchildren_url('EXST2345')): (200, {}, [
                item('ATTA2347', {'itemType': 'attachment', 'contentType': 'application/pdf',
                                  'linkMode': 'imported_file', 'filename': 'paper.pdf'})]),
        })
        code, opened = self.cli('open', '2401.00032')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['source_used'], 'pdf')
        self.assertEqual(opened['zotero']['in_library'], True)
        self.assertEqual(opened['zotero']['created'], False)
        self.assertNotIn('https://arxiv.org/pdf/2401.00032v1', net_transport.calls)

    def test_open_matches_by_doi_even_when_arxiv_id_search_would_miss(self):
        # The Zotero item has no archiveID at all, only a DOI -- open_arxiv must still find it
        # (via metadata's DOI) instead of creating a duplicate.
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00034':
                atom_xml('2401.00034', 1, 'Doi Matched Paper').replace(
                    b'</entry>', b'<arxiv:doi xmlns:arxiv="http://arxiv.org/schemas/atom">10.9999/doimatch'
                                 b'</arxiv:doi></entry>'),
            'https://arxiv.org/html/2401.00034v1': HTML_SAMPLE.encode('utf-8'),
        })
        doi_q_url = zsearch_url('10.9999/doimatch', 'everything')
        arxiv_q_url = zsearch_url('2401.00034', 'everything')
        self.use_zotero_transport({
            ('GET', ZITEMS_URL): (200, {'Zotero-Server-ID': 'srv'}, []),
            ('GET', doi_q_url): (200, {}, [item('DOIM2345', {'DOI': '10.9999/doimatch'})]),
            ('GET', arxiv_q_url): (200, {}, []),  # would miss if DOI weren't checked first
            ('GET', zchildren_url('DOIM2345')): (200, {}, []),
        })
        code, opened = self.cli('open', '2401.00034')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['zotero']['in_library'], True)
        self.assertEqual(opened['zotero']['created'], False)
        self.assertEqual(opened['zotero']['key'], 'DOIM2345')

    def test_reopen_without_force_syncs_to_zotero_once_authorized_later(self):
        # First open: Zotero isn't running at all, so the paper is cached with no 'zotero' info.
        self.use_transport({
            'https://export.arxiv.org/api/query?id_list=2401.00035': atom_xml('2401.00035', 1, 'Late Auth Paper'),
            'https://arxiv.org/html/2401.00035v1': HTML_SAMPLE.encode('utf-8'),
        })
        self.use_zotero_transport({})  # unreachable
        code, first = self.cli('open', '2401.00035')
        self.assertEqual(code, 0, first)
        self.assertIsNone(first['zotero'])

        # The user now authorizes Zotero. Re-opening the same paper, with no --force, must pick
        # that up and save it -- without re-fetching arXiv content (no HTML/PDF fixtures needed
        # for the second net transport; a stale manifest is served from cache).
        zotero_mod.save_config({'key': 'wkey', 'server_id': 'srv'})
        self.use_transport({})  # the second open must not need any arXiv fixture at all
        q_url = zsearch_url('2401.00035', 'everything')
        title_url = zsearch_url('Late Auth Paper', 'titleCreatorYear')
        col_url = zcollections_url()
        create_col = ZBASE + '/api/users/0/collections'
        create_item_url = ZBASE + '/api/users/0/items'
        self.use_zotero_transport({
            ('GET', ZITEMS_URL): (200, {'Zotero-Server-ID': 'srv'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),
            ('GET', col_url): (200, {}, []),
            ('POST', create_col): (200, {}, {'successful': {'0': {'data': {'key': 'COLL2347'}}}}),
            ('POST', create_item_url): (200, {}, {'successful': {'0': {'data': {'key': 'NEWI2347'}}}}),
        })
        code, second = self.cli('open', '2401.00035')
        self.assertEqual(code, 0, second)
        self.assertEqual(second['zotero']['created'], True)
        self.assertEqual(second['zotero']['key'], 'NEWI2347')

    def test_offline_open_never_calls_zotero(self):
        self.use_transport({})  # offline: fetch_metadata itself must refuse before this matters
        ztransport = self.use_zotero_transport({})  # any call would raise "no fixture"
        code, data = call('--offline', 'open', '2401.00036', '--vault', str(self.vault))
        self.assertEqual(code, 1)  # offline + nothing cached -> NETWORK_ERROR, as before Zotero
        self.assertEqual(ztransport.calls, [])


if __name__ == '__main__':
    unittest.main()
