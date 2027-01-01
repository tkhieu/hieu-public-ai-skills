"""End-to-end CLI fixtures; no copyrighted books or committed binary fixtures."""
import builtins
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from booklib.cli import main
from booklib.core import BookError, choose_chapters, safe_name, section_markers
from booklib.vault import resolve_vault


def call(*args):
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        code = main(list(args))
    return code, json.loads(stream.getvalue())


def make_pdf(path, with_matter=False):
    from pypdf import PdfWriter
    from pypdf.constants import PageLabelStyle
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    for i in range(12 if with_matter else 6):
        page = writer.add_blank_page(width=400, height=600)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        stream = DecodedStreamObject()
        text = f'Chapter {i//2+1} binary search example' if i % 2 == 0 else 'Algorithm explanation binary search example'
        stream.set_data(f'BT /F1 12 Tf 30 550 Td ({text}) Tj ET'.encode())
        page[NameObject('/Contents')] = writer._add_object(stream)
    if with_matter:
        for title, page in [('Brief Contents', 0), ('Preface', 1), ('Part I', 2),
                            ('Chapter 1', 3), ('Chapter 2', 5), ('Chapter 3', 7),
                            ('Appendix', 9), ('Index', 10)]:
            writer.add_outline_item(title, page)
    else:
        for i in range(3):
            writer.add_outline_item(f'Chapter {i+1}', i*2)
    writer.set_page_label(0, 11 if with_matter else 5, style=PageLabelStyle.DECIMAL, prefix='P-', start=10)
    with path.open('wb') as f:
        writer.write(f)


def make_epub(path, ncx=False, encrypted=False):
    nav = '''<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Chương Một</a></li><li><a href="ch2.xhtml">Chapter 2</a></li></ol></nav></body></html>'''
    ncx_text = '''<ncx><navMap><navPoint><navLabel><text>Chương Một</text></navLabel><content src="ch1.xhtml"/></navPoint><navPoint><navLabel><text>Chapter 2</text></navLabel><content src="ch2.xhtml"/></navPoint></navMap></ncx>'''
    manifest = '''<item id="n" href="toc.ncx" media-type="application/x-dtbncx+xml"/>''' if ncx else '''<item id="n" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'''
    opf = f'''<package xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>Example EPUB</dc:title><dc:creator>Author</dc:creator></metadata><manifest>{manifest}<item id="a" href="ch1.xhtml" media-type="application/xhtml+xml"/><item id="b" href="ch2.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>'''
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>')
        z.writestr('OPS/book.opf', opf)
        z.writestr('OPS/toc.ncx' if ncx else 'OPS/nav.xhtml', ncx_text if ncx else nav)
        for i in (1, 2):
            z.writestr(f'OPS/ch{i}.xhtml', f'<html><body><h1>Chương {i}</h1><p>Binary search and thuật toán example {i}.</p></body></html>')
        if encrypted:
            z.writestr('META-INF/encryption.xml', '<encryption><EncryptedData><CipherData><CipherReference URI="OPS/ch1.xhtml"/></CipherData></EncryptedData></encryption>')


class BookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        (self.vault / '.obsidian').mkdir()
        self.config = self.root / 'config'
        self.env = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.config)}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop('BOOK_VAULT', None)

    def cli(self, *args):
        return call(*args, '--vault', str(self.vault))

    def test_error_json_shape(self):
        code, data = self.cli('toc', 'missing')
        self.assertEqual(code, 1)
        self.assertEqual(set(data), {'ok', 'error'})
        self.assertEqual(set(data['error']), {'code', 'message', 'hint'})
        self.assertEqual(data['error']['code'], 'BOOK_NOT_FOUND')

    def test_bad_args(self):
        code, data = call('extract')
        self.assertEqual((code, data['error']['code']), (1, 'BAD_ARGS'))

    def test_safe_name(self):
        code, data = call('safe-name', ' A\\B / C:*?"<>|#^[]  ')
        self.assertEqual((code, data['name']), (0, 'AB C'))
        self.assertLessEqual(len(safe_name('x'*200)), 120)

    def test_vault_resolution_order(self):
        other = self.root / 'other'
        other.mkdir()
        os.environ['BOOK_VAULT'] = str(other)
        self.assertEqual(resolve_vault(str(self.vault)), (self.vault, 'argument'))
        self.assertEqual(resolve_vault(), (other, 'environment'))
        os.environ.pop('BOOK_VAULT')
        call('config', '--set-vault', str(self.vault))
        self.assertEqual(resolve_vault(), (self.vault, 'config'))
        (self.config / 'book-plugin/config.json').unlink()
        cwd = os.getcwd()
        try:
            os.chdir(self.vault)
            self.assertEqual(resolve_vault(), (self.vault, 'obsidian'))
        finally:
            os.chdir(cwd)

    def test_vault_not_found(self):
        with patch('pathlib.Path.cwd', return_value=self.root), self.assertRaises(BookError) as cm:
            resolve_vault()
        self.assertEqual(cm.exception.code, 'VAULT_NOT_FOUND')

    def test_pdf_open_idempotency_and_extract(self):
        path = self.root / 'small.pdf'
        make_pdf(path)
        code, opened = self.cli('open', str(path), '--title', 'Tiny Book')
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['page_count'], 6)
        self.assertEqual([c['kind'] for c in opened['chapters']], ['chapter']*3)
        self.assertEqual([c['id'] for c in opened['chapters']], ['1', '2', '3'])
        self.assertEqual([c['quality'] for c in opened['chapters']], ['plain']*3)
        code, again = self.cli('open', str(path))
        self.assertEqual((code, opened['book_id']), (0, again['book_id']))
        code, extracted = self.cli('extract', opened['book_id'], '--chapter', '1-2,3')
        self.assertEqual(code, 0, extracted)
        self.assertEqual([x['n'] for x in extracted['items']], [1, 2, 3])
        self.assertEqual([x['id'] for x in extracted['items']], ['1', '2', '3'])
        text = Path(extracted['items'][0]['path']).read_text()
        self.assertIn('⟦p. P-10⟧', text)
        self.assertIn('binary search', text.casefold())
        code, listed = self.cli('books')
        self.assertEqual(listed['books'][0]['chapters_count'], 3)

    def test_open_same_title_keeps_distinct_books(self):
        first, second = self.root / 'first.pdf', self.root / 'second.pdf'
        make_pdf(first)
        make_pdf(second, with_matter=True)
        code, opened_first = self.cli('open', str(first), '--title', 'Shared Title')
        self.assertEqual(code, 0, opened_first)
        first_manifest = Path(opened_first['book_dir']) / '.book' / 'manifest.json'
        original_manifest = first_manifest.read_bytes()

        code, opened_second = self.cli('open', str(second), '--title', 'Shared Title')
        self.assertEqual(code, 0, opened_second)
        self.assertNotEqual(opened_first['book_dir'], opened_second['book_dir'])
        self.assertEqual(Path(opened_second['book_dir']).name,
                         f"Shared Title ({json.loads(Path(opened_second['book_dir'], '.book', 'manifest.json').read_text())['sha256'][:8]})")
        self.assertEqual(first_manifest.read_bytes(), original_manifest)

    def test_forced_reopen_with_new_title_reuses_book_entry(self):
        path = self.root / 'small.pdf'
        make_pdf(path)
        code, opened = self.cli('open', str(path), '--title', 'Old Title')
        self.assertEqual(code, 0, opened)
        original_manifest = json.loads((Path(opened['book_dir']) / '.book' / 'manifest.json').read_text())

        code, reopened = self.cli('open', str(path), '--title', 'New', '--force')
        self.assertEqual(code, 0, reopened)
        manifests = list((self.vault / 'Books').glob('*/.book/manifest.json'))
        matching = [json.loads(manifest.read_text()) for manifest in manifests
                    if json.loads(manifest.read_text()).get('sha256') == original_manifest['sha256']]
        self.assertEqual(len(matching), 1)
        self.assertEqual(reopened['book_dir'], opened['book_dir'])
        self.assertEqual(reopened['book_id'], opened['book_id'])
        self.assertEqual(matching[0]['title'], 'New')

    def test_deps_cli_entry_json_shape(self):
        result = subprocess.run([sys.executable, str(SCRIPTS / 'book.py'), 'deps'],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertTrue(data['ok'])
        self.assertEqual(set(data['backends']), {'pdf', 'epub', 'mobi'})
        self.assertTrue(all(isinstance(data['backends'][backend], list)
                            for backend in ('pdf', 'epub', 'mobi')))
        self.assertIsInstance(data['installed'], list)
        self.assertIsInstance(data['missing'], list)

    def test_search_ranking_and_diacritics(self):
        path = self.root / 'small.pdf'
        make_pdf(path)
        book = self.cli('open', str(path))[1]['book_id']
        code, hits = self.cli('search', book, 'binary search', '--limit', '2')
        self.assertEqual(code, 0, hits)
        self.assertLessEqual(len(hits['hits']), 2)
        self.assertTrue(hits['hits'])
        self.assertIsInstance(hits['hits'][0]['chapter'], str)
        self.assertGreaterEqual(hits['hits'][0]['score'], hits['hits'][-1]['score'])
        epub_path = self.root / 'book.epub'
        make_epub(epub_path)
        epub_book = self.cli('open', str(epub_path))[1]['book_id']
        code, hits = self.cli('search', epub_book, 'chuong')
        self.assertEqual(code, 0, hits)
        self.assertTrue(hits['hits'])

    def test_invalid_spec_and_missing_chapter(self):
        path = self.root / 'small.pdf'
        make_pdf(path)
        book = self.cli('open', str(path))[1]['book_id']
        self.assertEqual(self.cli('extract', book, '--chapter', '3-1')[1]['error']['code'], 'BAD_ARGS')
        self.assertEqual(self.cli('extract', book, '--chapter', '99')[1]['error']['code'], 'CHAPTER_NOT_FOUND')

    def test_front_back_part_ids_and_spec(self):
        path = self.root / 'matter.pdf'
        make_pdf(path, with_matter=True)
        opened = self.cli('open', str(path))[1]
        chapters = opened['chapters']
        self.assertEqual([(c['id'], c['n']) for c in chapters],
                         [('F1', None), ('F2', None), ('P1', None), ('1', 1), ('2', 2),
                          ('3', 3), ('B1', None), ('B2', None)])
        with patch('booklib.deps.available', return_value=False):
            code, extracted = self.cli('extract', opened['book_id'], '--chapter', 'F2,P1,2-3,B2')
        self.assertEqual(code, 0, extracted)
        self.assertEqual([x['id'] for x in extracted['items']], ['F2', 'P1', '2', '3', 'B2'])
        self.assertEqual([x['n'] for x in extracted['items']], [None, None, 2, 3, None])
        self.assertEqual([Path(x['path']).name for x in extracted['items']],
                         ['F2.md', 'P1.md', '02.md', '03.md', 'B2.md'])
        code, hits = self.cli('search', opened['book_id'], 'binary search', '--chapter', 'F2')
        self.assertEqual(code, 0, hits)
        self.assertTrue(hits['hits'])
        self.assertTrue(all(hit['chapter'] == 'F2' for hit in hits['hits']))

    def test_lazy_markdown_upgrade(self):
        from booklib.deps import available
        if not available('pymupdf4llm') or not available('fitz'):
            self.skipTest('pymupdf4llm unavailable')
        import pymupdf4llm
        path = self.root / 'small.pdf'
        make_pdf(path)
        with patch.object(pymupdf4llm, 'to_markdown', wraps=pymupdf4llm.to_markdown) as render:
            opened = self.cli('open', str(path))[1]
            render.assert_not_called()
            self.assertEqual(opened['backend'], 'pymupdf')
            self.assertTrue(all(c['quality'] == 'plain' for c in opened['chapters']))
            code, extracted = self.cli('extract', opened['book_id'], '--chapter', '2')
            self.assertEqual(render.call_count, 1)
            self.assertEqual(render.call_args.kwargs['pages'], [2, 3])
        self.assertEqual(code, 0, extracted)
        self.assertEqual(extracted['items'][0]['quality'], 'markdown')
        self.assertIn('⟦p. P-12⟧', Path(extracted['items'][0]['path']).read_text())
        toc = self.cli('toc', opened['book_id'])[1]['chapters']
        self.assertEqual([c['quality'] for c in toc], ['plain', 'markdown', 'plain'])
        with patch('booklib.formats.pdf.markdown_chapter', side_effect=AssertionError('rendered twice')):
            code, again = self.cli('extract', opened['book_id'], '--chapter', '2')
        self.assertEqual(code, 0, again)
        self.assertEqual(again['items'][0]['quality'], 'markdown')

    def test_epub3_nav_and_markers(self):
        path = self.root / 'book.epub'
        make_epub(path)
        code, opened = self.cli('open', str(path))
        self.assertEqual(code, 0, opened)
        self.assertEqual([c['title'] for c in opened['chapters']], ['Chương Một', 'Chapter 2'])
        item = self.cli('extract', opened['book_id'], '--chapter', '1')[1]['items'][0]
        self.assertIn('⟦§ Chương 1⟧', Path(item['path']).read_text())
        self.assertEqual(item['sections'][0]['title'], 'Chương 1')

    def test_epub2_ncx(self):
        path = self.root / 'book.epub'
        make_epub(path, ncx=True)
        code, opened = self.cli('open', str(path))
        self.assertEqual(code, 0, opened)
        self.assertEqual(opened['chapters'][0]['title'], 'Chương Một')

    def test_encrypted_epub(self):
        path = self.root / 'encrypted.epub'
        make_epub(path, encrypted=True)
        code, data = self.cli('open', str(path))
        self.assertEqual((code, data['error']['code']), (1, 'DRM_PROTECTED'))

    def test_fallback_without_optional_modules(self):
        original_import = builtins.__import__
        blocked = {'fitz', 'pymupdf', 'pymupdf4llm', 'ebooklib', 'markdownify', 'mobi'}
        def import_without_optional(name, *args, **kwargs):
            if name.split('.')[0] in blocked:
                raise ImportError(name)
            return original_import(name, *args, **kwargs)
        with patch('booklib.formats.pdf.available', side_effect=lambda module: module == 'pypdf'), \
             patch('booklib.formats.epub.available', return_value=False), \
             patch('builtins.__import__', side_effect=import_without_optional):
            path = self.root / 'small.pdf'
            make_pdf(path)
            code, opened = self.cli('open', str(path))
            self.assertEqual(code, 0, opened)
            self.assertEqual(opened['backend'], 'pypdf')
            epub_path = self.root / 'book.epub'
            make_epub(epub_path)
            code, opened = self.cli('open', str(epub_path))
            self.assertEqual(code, 0, opened)
            self.assertEqual(opened['backend'], 'stdlib')

    def test_notes(self):
        path = self.root / 'small.pdf'
        make_pdf(path)
        opened = self.cli('open', str(path))[1]
        note = Path(opened['book_dir']) / '00 Overview.md'
        note.write_text('---\ntype: overview\n---\nText')
        code, data = self.cli('notes', opened['book_id'])
        self.assertEqual((code, data['notes']), (0, [{'path': '00 Overview.md', 'type': 'overview'}]))

    def test_mobi_skip_without_backend(self):
        from booklib.formats import mobi
        path = self.root / 'fake.mobi'
        path.write_bytes(b'BOOKMOBI')
        with patch('booklib.formats.mobi.available', return_value=False), patch('shutil.which', return_value=None):
            with self.assertRaises(BookError) as cm:
                mobi.read(path)
            self.assertEqual(cm.exception.code, 'NO_BACKEND')

    def test_mobi_encryption_flag(self):
        from booklib.formats import mobi
        path = self.root / 'encrypted.mobi'
        data = bytearray(128)
        data[60:68] = b'BOOKMOBI'
        data[0x5a:0x5c] = (1).to_bytes(2, 'big')
        path.write_bytes(data)
        with self.assertRaises(BookError) as cm:
            mobi.read(path)
        self.assertEqual(cm.exception.code, 'DRM_PROTECTED')

    def test_chapter_level_kinds_and_progress_markers(self):
        entries = [{'level': 1, 'title': 'Preface', 'start': 0},
                   {'level': 1, 'title': 'Part I', 'start': 1}]
        for i in range(3):
            entries.append({'level': 1, 'title': f'{i+1} Chapter', 'start': 2+i*2})
            entries.append({'level': 2, 'title': f'{i+1}.1 Section', 'start': 2+i*2})
        entries.append({'level': 1, 'title': 'Appendix', 'start': 8})
        chapters = choose_chapters(entries, 10)
        self.assertEqual([c['kind'] for c in chapters], ['front', 'part', 'chapter', 'chapter', 'chapter', 'back'])
        self.assertEqual([c['n'] for c in chapters], [None, None, 1, 2, 3, None])
        self.assertEqual([c['id'] for c in chapters], ['F1', 'P1', '1', '2', '3', 'B1'])
        self.assertEqual(chapters[2]['parent'], 'Part I')
        short = choose_chapters([{'level': 1, 'title': 'Chapter 1', 'start': 0},
                                 {'level': 1, 'title': 'Chapter 2', 'start': 2}], 4)
        self.assertEqual([c['title'] for c in short], ['Chapter 1', 'Chapter 2'])
        marked, sections = section_markers('# Chương Một\n' + 'word '*1000)
        self.assertIn('⟦§ Chương Một⟧', marked)
        self.assertIn('⟦loc ', marked)
        self.assertEqual(sections[0]['title'], 'Chương Một')


if __name__ == '__main__':
    unittest.main()
