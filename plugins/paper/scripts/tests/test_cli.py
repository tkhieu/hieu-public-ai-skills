import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib import net  # noqa: E402
from paperlib import vault as vault_mod  # noqa: E402
from paperlib import zotero as zotero_mod  # noqa: E402
from paperlib.cli import main  # noqa: E402
from paperlib.core import PaperError, safe_name  # noqa: E402


def call(*args):
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        code = main(list(args))
    return code, json.loads(stream.getvalue())


class PaperCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        (self.vault / '.obsidian').mkdir()
        self.config = self.root / 'config'
        self.env = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.config),
                                            'XDG_CACHE_HOME': str(self.root / 'cache'),
                                            'PAPER_NO_THROTTLE': '1'}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop('PAPER_VAULT', None)
        # No fixture mapping -> every Zotero call raises NETWORK_ERROR internally, which probe()
        # turns into "not available". This keeps every existing test isolated from both a real
        # local Zotero instance and the network, exactly like `net.DEFAULT_TRANSPORT` above.
        zotero_patcher = patch.object(zotero_mod, 'DEFAULT_TRANSPORT', zotero_mod.FixtureZoteroTransport())
        zotero_patcher.start()
        self.addCleanup(zotero_patcher.stop)

    def cli(self, *args):
        return call(*args, '--vault', str(self.vault))

    def seed_paper(self, paper_id='1706.03762', title='Attention Is All You Need', year=2017):
        paper_dir = self.vault / 'Papers' / f'{year} {title}'
        sections = [
            {'id': 'abstract', 'n': 'abstract', 'title': 'Abstract', 'level': 1, 'kind': 'abstract',
             'markdown': '⟦§ abstract Abstract⟧\n\nWe propose the Transformer, based on attention mechanisms.\n',
             'chars': 10, 'est_tokens': 3, 'path': str(paper_dir / '.paper' / 'sections' / 'abstract.md')},
            {'id': '1', 'n': '1', 'title': 'Introduction', 'level': 1, 'kind': 'section',
             'markdown': '⟦§ 1 Introduction⟧\n\n⟦p. 1⟧\n\nAttention mechanisms let models focus on relevant tokens.\n',
             'chars': 10, 'est_tokens': 3, 'path': str(paper_dir / '.paper' / 'sections' / '1.md')},
        ]
        for s in sections:
            Path(s['path']).parent.mkdir(parents=True, exist_ok=True)
            Path(s['path']).write_text(s['markdown'], encoding='utf-8')
        figures = [{'id': 'F1', 'kind': 'figure', 'number': 1, 'caption': 'Model architecture', 'section': '1',
                    'page': None, 'image': None, 'table_md': None, 'origin': 'html', 'width': None, 'height': None}]
        manifest = {'paper_id': paper_id, 'paper_dir': str(paper_dir), 'title': title, 'authors': ['A. Vaswani'],
                    'year': year, 'arxiv_id': paper_id, 'version': 5, 'doi': None, 'license': None,
                    'withdrawn': False, 'withdrawn_reason': None, 'source_used': 'html', 'backend': None,
                    'fetched_at': '2024-01-01T00:00:00Z', 'quality': 'good', 'warnings': [],
                    'sections_index': sections, 'figures': figures}
        vault_mod.save_manifest(paper_dir, manifest)
        refs_path = paper_dir / '.paper' / 'refs.json'
        refs_path.parent.mkdir(parents=True, exist_ok=True)
        refs_path.write_text(json.dumps([{'raw': 'A cited paper, arXiv:1234.56789', 'arxiv_id': '1234.56789', 'doi': None}]), encoding='utf-8')
        return manifest

    # -- vault / config / deps / safe-name -----------------------------------

    def test_error_json_shape(self):
        code, data = self.cli('toc', 'missing')
        self.assertEqual(code, 1)
        self.assertEqual(set(data), {'ok', 'error'})
        self.assertEqual(set(data['error']), {'code', 'message', 'hint'})
        self.assertEqual(data['error']['code'], 'PAPER_NOT_FOUND')

    def test_bad_args(self):
        code, data = call('extract')
        self.assertEqual((code, data['error']['code']), (1, 'BAD_ARGS'))

    def test_safe_name(self):
        code, data = call('safe-name', ' A\\B / C:*?"<>|#^[]  ')
        self.assertEqual((code, data['name']), (0, 'AB C'))
        self.assertLessEqual(len(safe_name('x' * 200)), 120)

    def test_vault_resolution_order(self):
        other = self.root / 'other'
        other.mkdir()
        os.environ['PAPER_VAULT'] = str(other)
        self.assertEqual(vault_mod.resolve_vault(str(self.vault)), (self.vault, 'argument'))
        self.assertEqual(vault_mod.resolve_vault(), (other, 'environment'))
        os.environ.pop('PAPER_VAULT')
        call('config', '--set-vault', str(self.vault))
        self.assertEqual(vault_mod.resolve_vault(), (self.vault, 'config'))
        (self.config / 'paper-plugin/config.json').unlink()
        cwd = os.getcwd()
        try:
            os.chdir(self.vault)
            self.assertEqual(vault_mod.resolve_vault(), (self.vault, 'obsidian'))
        finally:
            os.chdir(cwd)

    def test_vault_not_found(self):
        with patch('pathlib.Path.cwd', return_value=self.root), self.assertRaises(PaperError) as cm:
            vault_mod.resolve_vault()
        self.assertEqual(cm.exception.code, 'VAULT_NOT_FOUND')

    def test_config_defaults_lang_vi_and_persists_email(self):
        code, data = self.cli('config', '--set-email', 'me@example.com', '--set-lang', 'en')
        self.assertEqual(code, 0, data)
        code, data = self.cli('config')
        self.assertEqual((data['lang'], data['email']), ('en', 'me@example.com'))

    def test_deps_cli_entry_json_shape(self):
        result = subprocess.run([sys.executable, str(SCRIPTS / 'paper.py'), 'deps'],
                                 capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertTrue(data['ok'])
        self.assertEqual(set(data['backends']), {'pdf_text', 'pdf_figures', 'eps'})
        self.assertIsInstance(data['installed'], list)
        self.assertIsInstance(data['missing'], list)

    def test_deps_install_refuses_while_offline(self):
        code, data = self.cli('--offline', 'deps', '--install')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NETWORK_ERROR')

    def test_deps_install_refuses_while_offline_flag_after_subcommand(self):
        code, data = self.cli('deps', '--install', '--offline')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NETWORK_ERROR')

    # -- toc / extract / search / notes / figures ----------------------------

    def test_toc_and_extract(self):
        self.seed_paper()
        code, toc = self.cli('toc', '1706.03762')
        self.assertEqual(code, 0, toc)
        self.assertEqual([s['id'] for s in toc['sections']], ['abstract', '1'])
        code, extracted = self.cli('extract', '1706.03762', '--section', 'all')
        self.assertEqual(code, 0, extracted)
        self.assertEqual(len(extracted['items']), 2)
        self.assertNotIn('markdown', extracted['items'][0])  # never prints the text
        code, extracted = self.cli('extract', '1706.03762', '--section', '1')
        self.assertEqual([i['id'] for i in extracted['items']], ['1'])
        code, bad = self.cli('extract', '1706.03762', '--section', '99')
        self.assertEqual(bad['error']['code'], 'SECTION_NOT_FOUND')

    def seed_paper_with_subsections(self, paper_id='2401.00001', title='Nested Sections Paper', year=2024):
        paper_dir = self.vault / 'Papers' / f'{year} {title}'
        specs = [('3', 'Model', 1, 'Intro to the model.'), ('3.1', 'Encoder', 2, 'Encoder body.'),
                 ('3.2', 'Decoder', 2, 'Decoder intro only.'), ('3.2.1', 'Masking', 3, 'Masking details.'),
                 ('3.2.2', 'Output', 3, 'Output details.'), ('3.3', 'Training', 2, 'Training body.')]
        sections = []
        for sid, title_, level, body in specs:
            markdown = f'⟦§ {sid} {title_}⟧\n\n{body}\n'
            path = paper_dir / '.paper' / 'sections' / f'{sid}.md'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(markdown, encoding='utf-8')
            sections.append({'id': sid, 'n': sid, 'title': title_, 'level': level, 'kind': 'section',
                              'markdown': markdown, 'chars': len(markdown), 'est_tokens': len(markdown) // 4,
                              'path': str(path)})
        manifest = {'paper_id': paper_id, 'paper_dir': str(paper_dir), 'title': title, 'authors': [],
                    'year': year, 'arxiv_id': paper_id, 'version': 1, 'doi': None, 'license': None,
                    'withdrawn': False, 'withdrawn_reason': None, 'source_used': 'html', 'backend': None,
                    'fetched_at': '2024-01-01T00:00:00Z', 'quality': 'good', 'warnings': [],
                    'sections_index': sections, 'figures': []}
        vault_mod.save_manifest(paper_dir, manifest)
        return manifest

    def test_extract_parent_section_includes_descendants_by_default(self):
        self.seed_paper_with_subsections()
        code, data = self.cli('extract', '2401.00001', '--section', '3.2')
        self.assertEqual(code, 0, data)
        self.assertEqual([i['id'] for i in data['items']], ['3.2', '3.2.1', '3.2.2'])
        self.assertTrue(all(i['est_tokens'] > 0 for i in data['items']))

    def test_extract_no_children_returns_only_the_requested_section(self):
        self.seed_paper_with_subsections()
        code, data = self.cli('extract', '2401.00001', '--section', '3.2', '--no-children')
        self.assertEqual(code, 0, data)
        self.assertEqual([i['id'] for i in data['items']], ['3.2'])

    def test_extract_range_expands_each_requested_sections_children(self):
        self.seed_paper_with_subsections()
        code, data = self.cli('extract', '2401.00001', '--section', '3.1,3.2')
        self.assertEqual(code, 0, data)
        self.assertEqual([i['id'] for i in data['items']], ['3.1', '3.2', '3.2.1', '3.2.2'])

    def test_search_case_and_diacritic_insensitive(self):
        self.seed_paper()
        code, hits = self.cli('search', '1706.03762', 'ATTENTION mechanisms', '--limit', '5')
        self.assertEqual(code, 0, hits)
        self.assertTrue(hits['hits'])
        self.assertEqual({h['section'] for h in hits['hits']}, {'abstract', '1'})
        self.assertGreaterEqual(hits['hits'][0]['score'], hits['hits'][-1]['score'])

    def test_figures_listing_and_filters(self):
        self.seed_paper()
        code, data = self.cli('figures', '1706.03762')
        self.assertEqual(code, 0, data)
        self.assertEqual(len(data['items']), 1)
        self.assertTrue(data['warnings'])  # image is None -> warning
        code, data = self.cli('figures', '1706.03762', '--id', 'F1')
        self.assertEqual(data['items'][0]['id'], 'F1')
        code, data = self.cli('figures', '1706.03762', '--id', 'F9')
        self.assertEqual(data['error']['code'], 'FIGURE_NOT_FOUND')
        code, data = self.cli('figures', '1706.03762', '--kind', 'table')
        self.assertEqual(data['items'], [])

    def test_figures_no_warning_for_table_with_table_md_but_no_image(self):
        manifest = self.seed_paper()
        manifest['figures'].append({'id': 'T1', 'kind': 'table', 'number': 1, 'caption': 'A table', 'section': '1',
                                     'page': None, 'image': None, 'image_original': None,
                                     'table_md': 'Papers/2017 Attention Is All You Need/.paper/tables/T01.md',
                                     'origin': 'html', 'width': None, 'height': None})
        vault_mod.save_manifest(manifest['paper_dir'], manifest)
        code, data = self.cli('figures', '1706.03762')
        self.assertEqual(code, 0, data)
        table_items = [i for i in data['items'] if i['kind'] == 'table']
        self.assertEqual(len(table_items), 1)
        self.assertFalse(any('T1' in w for w in data['warnings']))
        self.assertTrue(any('F1' in w for w in data['warnings']))  # the figure with no image still warns

    def test_notes_lists_frontmatter_type(self):
        manifest = self.seed_paper()
        note = Path(manifest['paper_dir']) / '00 Overview.md'
        note.write_text('---\ntype: paper-overview\n---\nText', encoding='utf-8')
        code, data = self.cli('notes', '1706.03762')
        self.assertEqual((code, data['notes']), (0, [{'path': '00 Overview.md', 'type': 'paper-overview'}]))

    def test_papers_list(self):
        self.seed_paper()
        code, data = self.cli('papers')
        self.assertEqual(code, 0)
        self.assertEqual(data['papers'][0]['paper_id'], '1706.03762')

    def test_ambiguous_paper_reference(self):
        self.seed_paper(paper_id='1706.03762', title='Attention Is All You Need', year=2017)
        self.seed_paper(paper_id='1706.99999', title='Attention Variant', year=2017)
        code, data = self.cli('toc', 'attention')
        self.assertEqual(data['error']['code'], 'PAPER_NOT_FOUND')
        self.assertIn('1706.03762', data['error']['hint'])
        self.assertIn('1706.99999', data['error']['hint'])

    def test_paper_lookup_accepts_versioned_id_and_url(self):
        self.seed_paper(paper_id='1706.03762', title='Attention Is All You Need', year=2017)
        code, data = self.cli('toc', '1706.03762v5')
        self.assertEqual(code, 0, data)
        code, data = self.cli('toc', 'https://arxiv.org/abs/1706.03762')
        self.assertEqual(code, 0, data)
        code, data = self.cli('toc', 'https://arxiv.org/pdf/1706.03762v3.pdf')
        self.assertEqual(code, 0, data)
        code, data = self.cli('toc', 'arxiv.org/abs/1706.03762v7')  # scheme-less
        self.assertEqual(code, 0, data)

    # -- related: parsed-bibliography fallback -------------------------------

    def test_related_falls_back_to_parsed_bibliography_when_apis_fail(self):
        self.seed_paper()
        transport = net.FixtureTransport(mapping={})  # everything 404s/missing -> API calls fail
        with patch.object(net, 'DEFAULT_TRANSPORT', transport):
            code, data = self.cli('related', '1706.03762', '--kind', 'references')
        self.assertEqual(code, 0, data)
        self.assertEqual(data['source'], 'parsed-bibliography')
        self.assertEqual(data['items'][0]['arxiv_id'], '1234.56789')
        self.assertTrue(any('parsed bibliography' in w for w in data['warnings']))

    # -- find --source all: dedupe + per-source warnings --------------------

    def test_find_all_dedupes_and_collects_warnings(self):
        from paperlib.core import PaperError as PE

        def fake_arxiv_search(query, limit=10, since=None, email=None, offline=False):
            return [{'source': 'arxiv', 'title': 'Shared Paper', 'authors': [], 'year': 2020,
                     'abstract': '', 'arxiv_id': '2001.00001', 'doi': None, 'url': None, 'citations': None}]

        def fake_s2_search(query, limit=10, email=None, offline=False):
            return [{'source': 's2', 'title': 'Shared Paper', 'authors': [], 'year': 2020,
                     'abstract': '', 'arxiv_id': '2001.00001', 'doi': None, 'url': None, 'citations': 5}]

        def fake_crossref_search(query, limit=10, email=None, offline=False):
            raise PE('NETWORK_ERROR', 'crossref is down')

        def fake_biorxiv_search(query, limit=10, email=None, offline=False):
            return []

        with patch('paperlib.cli.arxiv_src.search', side_effect=fake_arxiv_search), \
             patch('paperlib.cli.s2_src.search', side_effect=fake_s2_search), \
             patch('paperlib.cli.crossref_src.search', side_effect=fake_crossref_search), \
             patch('paperlib.cli.biorxiv_src.search', side_effect=fake_biorxiv_search):
            code, data = call('find', 'shared paper', '--source', 'all')
        self.assertEqual(code, 0, data)
        self.assertEqual(len(data['results']), 1)  # deduped by arxiv_id
        self.assertTrue(any('crossref' in w for w in data['warnings']))

    def test_find_all_dedupes_by_doi_across_sources(self):
        def fake_arxiv_search(query, limit=10, since=None, email=None, offline=False):
            return []

        def fake_s2_search(query, limit=10, email=None, offline=False):
            return [{'source': 's2', 'title': 'Doi Paper', 'authors': [], 'year': 2021, 'abstract': '',
                     'arxiv_id': None, 'doi': '10.1234/shared', 'url': None, 'citations': 1}]

        def fake_crossref_search(query, limit=10, email=None, offline=False):
            return [{'source': 'crossref', 'title': 'Doi Paper', 'authors': [], 'year': 2021, 'abstract': '',
                     'arxiv_id': None, 'doi': '10.1234/shared', 'url': None, 'citations': None}]

        def fake_biorxiv_search(query, limit=10, email=None, offline=False):
            return []

        with patch('paperlib.cli.arxiv_src.search', side_effect=fake_arxiv_search), \
             patch('paperlib.cli.s2_src.search', side_effect=fake_s2_search), \
             patch('paperlib.cli.crossref_src.search', side_effect=fake_crossref_search), \
             patch('paperlib.cli.biorxiv_src.search', side_effect=fake_biorxiv_search):
            code, data = call('find', 'doi paper', '--source', 'all')
        self.assertEqual(code, 0, data)
        self.assertEqual(len(data['results']), 1)  # deduped by DOI even though arxiv_id is None on both

    def test_find_all_dedupes_mixed_case_and_url_form_dois(self):
        def fake_arxiv_search(query, limit=10, since=None, email=None, offline=False):
            return []

        def fake_s2_search(query, limit=10, email=None, offline=False):
            return [{'source': 's2', 'title': 'Doi Paper', 'authors': [], 'year': 2021, 'abstract': '',
                     'arxiv_id': None, 'doi': '10.1234/Shared-DOI', 'url': None, 'citations': 1}]

        def fake_crossref_search(query, limit=10, email=None, offline=False):
            return [{'source': 'crossref', 'title': 'Doi Paper', 'authors': [], 'year': 2021, 'abstract': '',
                     'arxiv_id': None, 'doi': 'https://doi.org/10.1234/shared-doi', 'url': None, 'citations': None}]

        def fake_biorxiv_search(query, limit=10, email=None, offline=False):
            return []

        with patch('paperlib.cli.arxiv_src.search', side_effect=fake_arxiv_search), \
             patch('paperlib.cli.s2_src.search', side_effect=fake_s2_search), \
             patch('paperlib.cli.crossref_src.search', side_effect=fake_crossref_search), \
             patch('paperlib.cli.biorxiv_src.search', side_effect=fake_biorxiv_search):
            code, data = call('find', 'doi paper', '--source', 'all')
        self.assertEqual(code, 0, data)
        self.assertEqual(len(data['results']), 1)  # same DOI: different case and a doi.org URL prefix

    def test_find_all_raises_network_error_when_every_source_fails(self):
        from paperlib.core import PaperError as PE

        def fail(*a, **k):
            raise PE('NETWORK_ERROR', 'down')

        with patch('paperlib.cli.arxiv_src.search', side_effect=fail), \
             patch('paperlib.cli.s2_src.search', side_effect=fail), \
             patch('paperlib.cli.crossref_src.search', side_effect=fail), \
             patch('paperlib.cli.biorxiv_src.search', side_effect=fail):
            code, data = call('find', 'anything', '--source', 'all')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NETWORK_ERROR')

    def test_find_all_offline_non_doi_query_raises_network_error(self):
        # bioRxiv is "not applicable" (no free-text search) for a non-DOI query, and must not
        # count as a success that masks the other three sources all failing while offline.
        code, data = call('find', 'attention is all you need', '--source', 'all', '--offline')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'NETWORK_ERROR')

    # -- concepts / tree CLI wiring ------------------------------------------

    def test_concepts_register_lookup_list_reindex_via_cli(self):
        code, data = self.cli('concepts', 'register', 'Transformer', '--path', 'Concepts/Transformer.md',
                               '--alias', 'Transformers', '--paper', '1706.03762', '--topic', 'nlp')
        self.assertEqual(code, 0, data)
        self.assertTrue(data['created'])
        code, data = self.cli('concepts', 'lookup', 'transformers')
        self.assertEqual(code, 0, data)
        self.assertTrue(data['exists'])
        code, data = self.cli('concepts', 'list', '--topic', 'nlp')
        self.assertEqual(len(data['concepts']), 1)
        concepts_dir = self.vault / 'Papers' / 'Concepts'
        (concepts_dir / 'Transformer.md').write_text(
            '---\ntype: paper-concept\naliases: [Transformers]\nparent: null\nrelated: []\ntopics: [nlp]\n'
            'papers: [1706.03762]\n---\n# Transformer\n', encoding='utf-8')
        code, data = self.cli('concepts', 'reindex')
        self.assertEqual((code, data['count']), (0, 1))

    def test_tree_writes_canvas(self):
        self.cli('concepts', 'register', 'Attention', '--path', 'Concepts/Attention.md', '--paper', 'p1',
                  '--topic', 'nlp')
        code, data = self.cli('tree', '--topic', 'nlp')
        self.assertEqual(code, 0, data)
        canvas_path = Path(data['topics'][0]['canvas_path'])
        self.assertTrue(canvas_path.is_file())
        canvas_json = json.loads(canvas_path.read_text())
        self.assertIn('nodes', canvas_json)

    def test_tree_topic_path_traversal_is_contained(self):
        # Even if a concept were registered under a path-traversal-shaped topic (--topic now
        # resolves against registered topics, so an arbitrary unregistered string is rejected
        # before any path is built at all - see test_tree_unregistered_topic_is_rejected),
        # the resulting canvas path must still stay under _MOC as defense in depth.
        moc_dir = self.vault / 'Papers' / 'Concepts' / '_MOC'
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1',
                  '--topic', '../../../../etc/evil')
        code, data = self.cli('tree', '--topic', '../../../../etc/evil')
        self.assertEqual(code, 0, data)
        canvas_path = Path(data['topics'][0]['canvas_path'])
        self.assertEqual(canvas_path.resolve().parent, moc_dir.resolve())
        self.assertFalse((self.root / 'etc').exists())

    def test_tree_unregistered_topic_is_rejected(self):
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', 'nlp')
        moc_dir = self.vault / 'Papers' / 'Concepts' / '_MOC'
        code, data = self.cli('tree', '--topic', 'not-a-real-topic')
        self.assertEqual(code, 1, data)
        self.assertEqual(data['error']['code'], 'CONCEPT_NOT_FOUND')
        self.assertIn('nlp', data['error']['hint'])
        self.assertFalse(moc_dir.exists() and any(moc_dir.iterdir()))  # nothing was written

    def test_tree_topic_resolves_case_insensitively_to_registered_spelling(self):
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', 'Foo')
        code, full_run = self.cli('tree')
        self.assertEqual(code, 0, full_run)
        full_label = next(t['topic'] for t in full_run['topics'] if t['topic'] != 'All')
        self.assertEqual(full_label, 'Foo')  # unhashed: no other topic collides with it
        code, single = self.cli('tree', '--topic', 'foo')  # not the exact registered spelling
        self.assertEqual(code, 0, single)
        self.assertEqual(single['topics'][0]['topic'], 'Foo')
        self.assertEqual(single['topics'][0]['canvas_path'], next(
            t['canvas_path'] for t in full_run['topics'] if t['topic'] == 'Foo'))

    def test_colliding_topic_safe_names_produce_distinct_canvas_files(self):
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', 'foo/bar')
        self.cli('concepts', 'register', 'B', '--path', 'Concepts/B.md', '--paper', 'p1', '--topic', 'foobar')
        code, data = self.cli('tree')
        self.assertEqual(code, 0, data)
        canvas_paths = {t['canvas_path'] for t in data['topics']}
        # three scopes expected: the two colliding topics plus the synthetic 'All'
        self.assertEqual(len(data['topics']), 3)
        self.assertEqual(len(canvas_paths), 3)  # no two topics wrote to the same file
        for p in canvas_paths:
            self.assertTrue(Path(p).is_file())

    def test_colliding_hash_prefixes_still_produce_distinct_labels(self):
        # These two topics both sanitize to 'foobar' AND share the same 4-hex sha1 prefix
        # ('1724...'); the full 10-hex label still tells them apart.
        topic_a, topic_b = 'foo^]bar', 'foo:??bar'
        import hashlib
        self.assertEqual(hashlib.sha1(topic_a.encode()).hexdigest()[:4],
                          hashlib.sha1(topic_b.encode()).hexdigest()[:4])
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', topic_a)
        self.cli('concepts', 'register', 'B', '--path', 'Concepts/B.md', '--paper', 'p1', '--topic', topic_b)
        code, data = self.cli('tree')
        self.assertEqual(code, 0, data)
        canvas_paths = {t['canvas_path'] for t in data['topics']}
        self.assertEqual(len(data['topics']), 3)  # topic_a, topic_b, All
        self.assertEqual(len(canvas_paths), 3)  # no two scopes wrote to the same file
        for p in canvas_paths:
            self.assertTrue(Path(p).is_file())

    def test_topic_label_is_identical_across_separate_tree_invocations(self):
        # A label must be a pure function of the topic string: it cannot depend on which other
        # topics happen to share the run, or a later single-topic `tree --topic` call would
        # pick a different filename than the one `tree`'s full run already wrote.
        topic_a, topic_b = 'foo^]bar', 'unrelated topic'
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', topic_a)
        self.cli('concepts', 'register', 'B', '--path', 'Concepts/B.md', '--paper', 'p1', '--topic', topic_b)
        code, full_run = self.cli('tree')
        self.assertEqual(code, 0, full_run)
        label_a_full_run = next(t['topic'] for t in full_run['topics'] if t['topic'] != 'All' and '(' in t['topic'])
        code, single_a = self.cli('tree', '--topic', topic_a)
        self.assertEqual(code, 0, single_a)
        self.assertEqual(single_a['topics'][0]['topic'], label_a_full_run)
        self.assertEqual(single_a['topics'][0]['canvas_path'], next(
            t['canvas_path'] for t in full_run['topics'] if t['topic'] == label_a_full_run))

    def test_single_topic_query_ambiguous_under_fold_is_rejected(self):
        # 'foo^]bar' and 'foo:??bar' fold() to the same normalized key (punctuation collapses
        # to the same spacing), so --topic cannot pick one unambiguously, even though the full
        # run gives each its own distinct (hashed) label - see
        # test_colliding_hash_prefixes_still_produce_distinct_labels.
        topic_a, topic_b = 'foo^]bar', 'foo:??bar'
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', topic_a)
        self.cli('concepts', 'register', 'B', '--path', 'Concepts/B.md', '--paper', 'p1', '--topic', topic_b)
        code, data = self.cli('tree', '--topic', topic_a)
        self.assertEqual(code, 1, data)
        self.assertEqual(data['error']['code'], 'CONCEPT_NOT_FOUND')

    def test_topic_named_all_is_reserved_for_the_aggregate(self):
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', 'All')
        code, data = self.cli('tree')
        self.assertEqual(code, 0, data)
        by_topic = {t['topic']: t for t in data['topics']}
        self.assertIn('All', by_topic)
        # the aggregate scope (every concept) must own the plain "All" label
        self.assertEqual(by_topic['All']['nodes'], 1)
        # the user's "All"-named topic got pushed to a distinct, hashed label instead
        other_labels = [t for t in data['topics'] if t['topic'] != 'All']
        self.assertEqual(len(other_labels), 1)
        self.assertTrue(other_labels[0]['topic'].startswith('All ('))
        self.assertNotEqual(by_topic['All']['canvas_path'], other_labels[0]['canvas_path'])

    def test_topic_that_looks_like_the_hashed_all_label_is_itself_hashed(self):
        # sha1("all")[:10] == "d87c448044", so a topic literally named "all (d87c448044)"
        # would otherwise keep that as its plain label - identical to what topic "all" hashes
        # to - unless it is detected and hashed again.
        import hashlib
        self.assertEqual(hashlib.sha1(b'all').hexdigest()[:10], 'd87c448044')
        lookalike = 'all (d87c448044)'
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', 'all')
        self.cli('concepts', 'register', 'B', '--path', 'Concepts/B.md', '--paper', 'p1', '--topic', lookalike)
        code, data = self.cli('tree')
        self.assertEqual(code, 0, data)
        labels = [t['topic'] for t in data['topics']]
        self.assertEqual(len(labels), len(set(l.casefold() for l in labels)))  # all distinct
        self.assertIn('All', labels)  # the aggregate still owns the plain label
        lookalike_label = next(t['topic'] for t in data['topics']
                               if t['topic'] != 'All' and t['topic'].startswith('all ('))
        other_label = next(t['topic'] for t in data['topics']
                           if t['topic'] not in ('All', lookalike_label))
        self.assertNotEqual(lookalike_label, other_label)

    def test_full_run_detects_case_only_label_collision(self):
        # 'Foo' and 'foo' both keep their plain, unhashed label (safe_name leaves each
        # unchanged and neither looks like 'all' or a hashed suffix), but collide
        # case-insensitively as filenames. `tree` (every topic in one run) must refuse to
        # write anything rather than letting one overwrite the other.
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', 'Foo')
        self.cli('concepts', 'register', 'B', '--path', 'Concepts/B.md', '--paper', 'p1', '--topic', 'foo')
        moc_dir = self.vault / 'Papers' / 'Concepts' / '_MOC'
        code, data = self.cli('tree')
        self.assertEqual(code, 1, data)
        self.assertEqual(data['error']['code'], 'EXTRACTION_FAILED')
        self.assertIn('Foo', data['error']['message'])
        self.assertIn('foo', data['error']['message'])
        self.assertFalse(moc_dir.exists() and any(moc_dir.iterdir()))  # nothing was written

    def test_single_topic_query_ambiguous_with_case_variant_is_rejected(self):
        # 'Foo' and 'foo' also fold() to the same key, so --topic Foo can't disambiguate
        # between them either; this must fail with CONCEPT_NOT_FOUND (not silently pick one
        # and overwrite the other's canvas) and write nothing.
        self.cli('concepts', 'register', 'A', '--path', 'Concepts/A.md', '--paper', 'p1', '--topic', 'Foo')
        self.cli('concepts', 'register', 'B', '--path', 'Concepts/B.md', '--paper', 'p1', '--topic', 'foo')
        moc_dir = self.vault / 'Papers' / 'Concepts' / '_MOC'
        code, data = self.cli('tree', '--topic', 'Foo')
        self.assertEqual(code, 1, data)
        self.assertEqual(data['error']['code'], 'CONCEPT_NOT_FOUND')
        self.assertFalse(moc_dir.exists() and any(moc_dir.iterdir()))  # nothing was written


if __name__ == '__main__':
    unittest.main()
