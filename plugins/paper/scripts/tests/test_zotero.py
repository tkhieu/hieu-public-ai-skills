import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib import zotero as zotero_mod  # noqa: E402
from paperlib.cli import main  # noqa: E402
from paperlib.core import PaperError  # noqa: E402

BASE = zotero_mod.DEFAULT_BASE_URL
ITEMS_URL = BASE + '/api/users/0/items?limit=1'
WRITE_TOKEN_RE = re.compile(r'^[0-9a-f]{32}$')


def call(*args):
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        code = main(list(args))
    return code, json.loads(stream.getvalue())


def item(key, data):
    return {'key': key, 'version': 1, 'data': {'key': key, **data}}


def search_url(query, qmode, start=0, limit=100):
    return BASE + '/api/users/0/items?' + urlencode({'q': query, 'qmode': qmode, 'start': start, 'limit': limit})


def collections_url(start=0, limit=100):
    return BASE + '/api/users/0/collections?' + urlencode({'start': start, 'limit': limit})


def children_url(item_key, start=0, limit=200):
    return BASE + f'/api/users/0/items/{item_key}/children?' + urlencode({'start': start, 'limit': limit})


class ZoteroTestCase(unittest.TestCase):
    """Base class: isolates config_path()/data_dir() into a temp dir for every test."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(Path(self.temp.name) / 'config'),
                                            'ZOTERO_DATA_DIR': str(Path(self.temp.name) / 'zoterodata')}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def use_transport(self, mapping):
        transport = zotero_mod.FixtureZoteroTransport(mapping=mapping)
        patcher = patch.object(zotero_mod, 'DEFAULT_TRANSPORT', transport)
        patcher.start()
        self.addCleanup(patcher.stop)
        return transport


class ProbeTests(ZoteroTestCase):
    def test_available_reports_server_id(self):
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, [])})
        available, server_id = zotero_mod.probe()
        self.assertTrue(available)
        self.assertEqual(server_id, 'srv1')

    def test_unreachable_is_not_available(self):
        self.use_transport({})  # no fixture -> transport raises NETWORK_ERROR
        available, server_id = zotero_mod.probe()
        self.assertFalse(available)
        self.assertIsNone(server_id)

    def test_403_local_api_disabled_is_not_available(self):
        # The HTTP server answers, but "Allow other applications..." is off: a non-2xx must
        # never be treated as a reachable local API.
        self.use_transport({('GET', ITEMS_URL): (403, {}, {})})
        available, server_id = zotero_mod.probe()
        self.assertFalse(available)
        self.assertIsNone(server_id)


class FindMatchTests(ZoteroTestCase):
    def test_matches_by_doi(self):
        url = search_url('10.1234/shared', 'everything')
        self.use_transport({('GET', url): (200, {}, [item('ABCD2345', {'DOI': '10.1234/Shared', 'title': 'X'})])})
        match, status = zotero_mod.find_match(None, BASE, doi='10.1234/shared')
        self.assertEqual(match['key'], 'ABCD2345')
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)

    def test_matches_by_arxiv_id_from_archive_id_field(self):
        url = search_url('2401.00001', 'everything')
        self.use_transport({('GET', url): (200, {}, [item('K2345678', {'archiveID': 'arXiv:2401.00001',
                                                                        'title': 'Y'})])})
        match, status = zotero_mod.find_match(None, BASE, arxiv_id='2401.00001')
        self.assertEqual(match['key'], 'K2345678')
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)

    def test_matches_by_arxiv_id_from_extra_field_fallback(self):
        url = search_url('2401.00002', 'everything')
        self.use_transport({('GET', url): (200, {}, [item('K2345679', {'extra': 'arXiv: 2401.00002',
                                                                        'title': 'Z'})])})
        match, status = zotero_mod.find_match(None, BASE, arxiv_id='2401.00002')
        self.assertEqual(match['key'], 'K2345679')
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)

    def test_matches_by_normalized_title_when_no_doi_or_arxiv(self):
        url = search_url('Attention Is All You Need', 'titleCreatorYear')
        self.use_transport({('GET', url): (200, {}, [item('K2345680', {'title': 'Attention is all you need!'})])})
        match, status = zotero_mod.find_match(None, BASE, title='Attention Is All You Need')
        self.assertEqual(match['key'], 'K2345680')
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)

    def test_no_match_after_a_complete_scan_of_every_identifier(self):
        self.use_transport({
            ('GET', search_url('10.1/none', 'everything')): (200, {}, []),
            ('GET', search_url('9999.00000', 'everything')): (200, {}, []),
            ('GET', search_url('Nope', 'titleCreatorYear')): (200, {}, []),
        })
        match, status = zotero_mod.find_match(None, BASE, doi='10.1/none', arxiv_id='9999.00000', title='Nope')
        self.assertIsNone(match)
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)

    def test_unmocked_search_is_interrupted_not_silently_absent(self):
        # No fixture at all for the doi query -> the transport raises "no fixture", which must
        # surface as SCAN_INTERRUPTED (unknown), never be conflated with a genuine empty result.
        self.use_transport({})
        match, status = zotero_mod.find_match(None, BASE, doi='10.1/none', arxiv_id='9999.00000', title='Nope')
        self.assertIsNone(match)
        self.assertEqual(status, zotero_mod.SCAN_INTERRUPTED)

    def test_found_match_reports_complete_even_if_a_later_identifier_would_be_unchecked(self):
        # The DOI search finds it immediately; find_match must not need to (and does not) touch
        # arXiv id/title at all, let alone treat the overall result as anything but complete.
        self.use_transport({('GET', search_url('10.1/found', 'everything')):
                             (200, {}, [item('FND2345', {'DOI': '10.1/found'})])})
        match, status = zotero_mod.find_match(None, BASE, doi='10.1/found', arxiv_id='9999.00001', title='Also Nope')
        self.assertEqual(match['key'], 'FND2345')
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)

    def test_search_paginates_across_pages(self):
        # Page 1 has 2 entries that don't match; the real hit is on page 2.
        page1 = search_url('2401.00003', 'everything', start=0, limit=2)
        page2 = search_url('2401.00003', 'everything', start=2, limit=2)
        self.use_transport({
            ('GET', page1): (200, {'Total-Results': '3'},
                              [item('N0000001', {'archiveID': 'arXiv:9999.00001'}),
                               item('N0000002', {'archiveID': 'arXiv:9999.00002'})]),
            ('GET', page2): (200, {'Total-Results': '3'}, [item('N0000003', {'archiveID': 'arXiv:2401.00003'})]),
        })
        # _quick_search's default page_size is 100, not 2 here -- call _paginated_get directly
        # (the primitive find_match/_quick_search are built on) to exercise pagination
        # deterministically with a small page size.
        results, status = zotero_mod._paginated_get(None, BASE, zotero_mod.USER_PREFIX + '/items',
                                                      {'q': '2401.00003', 'qmode': 'everything'}, page_size=2)
        self.assertEqual([r['key'] for r in results], ['N0000001', 'N0000002', 'N0000003'])
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)

    def test_malformed_total_results_header_is_interrupted_not_raised(self):
        url = search_url('2401.00003', 'everything', start=0, limit=2)
        self.use_transport({('GET', url): (200, {'Total-Results': 'not-a-number'},
                                            [item('N0000001', {}), item('N0000002', {})])})
        results, status = zotero_mod._paginated_get(None, BASE, zotero_mod.USER_PREFIX + '/items',
                                                      {'q': '2401.00003', 'qmode': 'everything'}, page_size=2)
        self.assertEqual(len(results), 2)  # the page already fetched is still returned
        self.assertEqual(status, zotero_mod.SCAN_INTERRUPTED)

    def test_deadline_stops_between_pages_not_claimed_complete(self):
        # Page 1 succeeds and indicates a second page is needed; by the time the loop checks the
        # deadline again (before issuing page 2), the clock has passed it -- so only one request
        # is ever made, and the partial result is never reported as complete.
        page1 = search_url('2401.00050', 'everything', start=0, limit=2)
        self.use_transport({('GET', page1): (200, {'Total-Results': '4'},
                                              [item('N0000005', {}), item('N0000006', {})])})
        with patch.object(zotero_mod.time, 'monotonic', side_effect=[0, 0, 100]):
            results, status = zotero_mod._paginated_get(
                None, BASE, zotero_mod.USER_PREFIX + '/items', {'q': '2401.00050', 'qmode': 'everything'},
                page_size=2, deadline=50)
        self.assertEqual(len(results), 2)  # the page already fetched is kept
        self.assertEqual(status, zotero_mod.SCAN_INTERRUPTED)

    def test_missing_total_results_with_endless_full_pages_terminates(self):
        # No Total-Results header at all, and every page is exactly page_size -- without
        # MAX_SCAN_PAGES this would paginate forever. A deadline far in the future rules out the
        # deadline (rather than the page cap) being what stops it.
        class _AlwaysFullPageTransport:
            def __init__(self):
                self.calls = 0

            def request(self, method, url, headers=None, body=None, timeout=None):
                self.calls += 1
                batch = [item(f'ITEM{self.calls:04d}', {}) for _ in range(2)]
                return zotero_mod.ZoteroResponse(200, {}, json.dumps(batch).encode())

        transport = _AlwaysFullPageTransport()
        results, status = zotero_mod._paginated_get(
            transport, BASE, zotero_mod.USER_PREFIX + '/items', {'q': 'x', 'qmode': 'everything'},
            page_size=2, deadline=time.monotonic() + 9999)
        self.assertEqual(transport.calls, zotero_mod.MAX_SCAN_PAGES)
        self.assertEqual(len(results), zotero_mod.MAX_SCAN_PAGES * 2)
        self.assertEqual(status, zotero_mod.SCAN_INTERRUPTED)


class AnnotateMatchesTests(ZoteroTestCase):
    def test_unavailable_leaves_results_untouched(self):
        self.use_transport({})
        results = [{'title': 'A', 'doi': None, 'arxiv_id': '2401.00004'}]
        zotero_mod.annotate_matches(results)
        self.assertNotIn('zotero', results[0])

    def test_available_tags_each_result(self):
        q_url = search_url('2401.00001', 'everything')
        bbt_url = BASE + zotero_mod.BBT_PATH
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('K2345681', {'archiveID': 'arXiv:2401.00001'})]),
            ('POST', bbt_url): (200, {}, {'jsonrpc': '2.0', 'result': {'1:K2345681': 'smith2024'}, 'id': 1}),
        })
        results = [{'title': 'A', 'doi': None, 'arxiv_id': '2401.00001'}]
        zotero_mod.annotate_matches(results)
        self.assertEqual(results[0]['zotero'], {'in_library': True, 'key': 'K2345681', 'citekey': 'smith2024'})

    def test_offline_never_makes_a_request(self):
        transport = self.use_transport({})  # any call would raise "no fixture"
        results = [{'title': 'A', 'doi': None, 'arxiv_id': '2401.00005'}]
        notice = zotero_mod.annotate_matches(results, offline=True)
        self.assertIsNone(notice)
        self.assertNotIn('zotero', results[0])
        self.assertEqual(transport.calls, [])

    def test_within_budget_returns_no_notice(self):
        q_url = search_url('2401.00001', 'everything')
        title_url = search_url('A', 'titleCreatorYear')
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),  # arXiv id search alone isn't a *complete* "no match"
        })
        results = [{'title': 'A', 'doi': None, 'arxiv_id': '2401.00001'}]
        self.assertIsNone(zotero_mod.annotate_matches(results))
        self.assertEqual(results[0]['zotero'], {'in_library': False})

    def test_budget_exhausted_stops_early_with_a_notice(self):
        # budget_seconds=0 means the very first check (before any work) is already past the
        # deadline, so no result is ever touched -- a deterministic way to exercise the cutoff
        # without depending on how fast the fixture transport actually responds.
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, [])})
        results = [{'title': 'A', 'doi': None, 'arxiv_id': '1'}, {'title': 'B', 'doi': None, 'arxiv_id': '2'}]
        notice = zotero_mod.annotate_matches(results, budget_seconds=0)
        self.assertIsNotNone(notice)
        # Status unknown, never a confident False: the budget ran out before either was checked.
        self.assertEqual(results[0]['zotero'], {'in_library': None})
        self.assertEqual(results[1]['zotero'], {'in_library': None})

    def test_last_result_interrupted_mid_search_still_gets_a_notice(self):
        # The only/last result's own search is interrupted (no fixture for either of its
        # queries) well within the overall budget -- the between-results deadline check never
        # trips, so this is the one case where only the per-result status branch can catch it.
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, [])})
        results = [{'title': 'A', 'doi': None, 'arxiv_id': '2401.00006'}]
        notice = zotero_mod.annotate_matches(results)
        self.assertIsNotNone(notice)
        self.assertEqual(results[0]['zotero'], {'in_library': None})


class AuthorizeTests(ZoteroTestCase):
    def test_always_allow_persists_key_outside_repo_chmod_600(self):
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, []),
            ('POST', BASE + '/api/local/authorize'): (200, {}, {'key': 'secretkey123', 'remember': True}),
        })
        result = zotero_mod.authorize()
        self.assertEqual(result, {'authorized': True, 'remembered': True})
        cfg_path = zotero_mod.config_path()
        self.assertTrue(str(cfg_path).startswith(os.environ['XDG_CONFIG_HOME']))
        saved = json.loads(cfg_path.read_text())
        self.assertEqual(saved, {'key': 'secretkey123', 'server_id': 'srv1'})
        mode = stat.S_IMODE(cfg_path.stat().st_mode)
        self.assertEqual(mode, stat.S_IRUSR | stat.S_IWUSR)

    def test_single_use_allow_is_never_persisted_or_returned(self):
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, []),
            ('POST', BASE + '/api/local/authorize'): (200, {}, {'key': 'onetimekey', 'remember': False}),
        })
        result = zotero_mod.authorize()
        self.assertTrue(result['authorized'])
        self.assertFalse(result['remembered'])
        self.assertNotIn('key', json.dumps(result))
        self.assertFalse(zotero_mod.config_path().exists())

    def test_unreachable_zotero_raises(self):
        self.use_transport({})
        with self.assertRaises(PaperError) as ctx:
            zotero_mod.authorize()
        self.assertEqual(ctx.exception.code, 'ZOTERO_UNAVAILABLE')

    def test_denied_raises(self):
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, []),
            ('POST', BASE + '/api/local/authorize'): (403, {}, {}),
        })
        with self.assertRaises(PaperError) as ctx:
            zotero_mod.authorize()
        self.assertEqual(ctx.exception.code, 'ZOTERO_AUTH_DENIED')

    def test_rate_limited_raises(self):
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, []),
            ('POST', BASE + '/api/local/authorize'): (429, {}, {}),
        })
        with self.assertRaises(PaperError) as ctx:
            zotero_mod.authorize()
        self.assertEqual(ctx.exception.code, 'RATE_LIMITED')

    def test_permissions_cannot_be_guaranteed_fails_authorization_cleanly(self):
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, []),
            ('POST', BASE + '/api/local/authorize'): (200, {}, {'key': 'secretkey123', 'remember': True}),
        })
        # Simulate a filesystem/ACL that won't actually honor 0600 (os.open's mode request is
        # best-effort too): the post-write verification must catch this and fail loudly instead
        # of leaving (or silently accepting) a looser file.
        fake_stat = os.stat_result((stat.S_IFREG | 0o644,) + (0,) * 9)
        with patch.object(zotero_mod.os, 'stat', return_value=fake_stat):
            with self.assertRaises(PaperError) as ctx:
                zotero_mod.authorize()
        self.assertEqual(ctx.exception.code, 'ZOTERO_AUTH_DENIED')
        self.assertFalse(zotero_mod.config_path().exists())


class WriteCredentialsTests(ZoteroTestCase):
    def test_no_config_returns_none(self):
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, [])})
        self.assertEqual(zotero_mod.write_credentials(), (None, None))

    def test_matching_server_id_returns_credentials(self):
        zotero_mod.save_config({'key': 'k', 'server_id': 'srv1'})
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv1'}, [])})
        self.assertEqual(zotero_mod.write_credentials(), ('k', 'srv1'))

    def test_mismatched_server_id_is_rejected(self):
        zotero_mod.save_config({'key': 'k', 'server_id': 'old-srv'})
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'new-srv'}, [])})
        self.assertEqual(zotero_mod.write_credentials(), (None, None))


class EnsureCollectionTests(ZoteroTestCase):
    def test_existing_collection_is_reused_without_a_write(self):
        url = collections_url()
        transport = self.use_transport({('GET', url): (200, {}, [{'data': {'key': 'COLL2345', 'name': 'Paper'}}])})
        key = zotero_mod.ensure_collection(None, BASE, 'k', 's', name='paper')
        self.assertEqual(key, 'COLL2345')
        self.assertFalse(any(c[0] == 'POST' for c in transport.calls))

    def test_existing_collection_past_the_first_page_is_found_not_duplicated(self):
        page1 = collections_url(start=0, limit=2)
        page2 = collections_url(start=2, limit=2)
        transport = self.use_transport({
            ('GET', page1): (200, {'Total-Results': '3'},
                              [{'data': {'key': 'OTHR2345', 'name': 'Other A'}},
                               {'data': {'key': 'OTHR2346', 'name': 'Other B'}}]),
            ('GET', page2): (200, {'Total-Results': '3'}, [{'data': {'key': 'COLL2345', 'name': 'paper'}}]),
        })
        found, status = zotero_mod._paginated_get(None, BASE, zotero_mod.USER_PREFIX + '/collections', {},
                                                   page_size=2)
        self.assertEqual([c['data']['key'] for c in found], ['OTHR2345', 'OTHR2346', 'COLL2345'])
        self.assertEqual(status, zotero_mod.SCAN_COMPLETE)
        self.assertFalse(any(c[0] == 'POST' for c in transport.calls))

    def test_missing_collection_is_created_with_a_write_token(self):
        url = collections_url()
        create_url = BASE + '/api/users/0/collections'
        transport = self.use_transport({
            ('GET', url): (200, {}, []),
            ('POST', create_url): (200, {}, {'successful': {'0': {'data': {'key': 'NEWC2345'}}}}),
        })
        key = zotero_mod.ensure_collection(None, BASE, 'wkey', 'srv', name='paper')
        self.assertEqual(key, 'NEWC2345')
        post_headers = next(c[3] for c in transport.calls if c[0] == 'POST' and c[1] == create_url)
        self.assertEqual(post_headers.get('Zotero-API-Key'), 'wkey')
        self.assertEqual(post_headers.get('Zotero-Server-ID'), 'srv')
        self.assertTrue(WRITE_TOKEN_RE.match(post_headers.get('Zotero-Write-Token', '')))

    def test_interrupted_later_page_never_creates_a_collection(self):
        # Page 1 succeeds (no match on it, and is full-size so a second page is expected); page
        # 2 has no fixture at all, simulating the local API going away mid-scan. Absence of
        # "paper" was never established, so creating now could duplicate a collection on the
        # missed page.
        page1 = collections_url(start=0, limit=2)
        transport = self.use_transport({
            ('GET', page1): (200, {'Total-Results': '3'},
                              [{'data': {'key': 'OTHR2347', 'name': 'Other A'}},
                               {'data': {'key': 'OTHR2348', 'name': 'Other B'}}]),
        })
        with self.assertRaises(PaperError) as ctx:
            zotero_mod.ensure_collection(transport, BASE, 'wkey', 'srv', name='paper', page_size=2)
        self.assertEqual(ctx.exception.code, 'ZOTERO_WRITE_FAILED')
        self.assertFalse(any(c[0] == 'POST' for c in transport.calls))

    def test_capped_item_search_never_justifies_creating_a_duplicate(self):
        # sync_open-level guarantee, exercised directly against find_match: a capped scan must
        # report a non-complete status so a caller refuses to create on "no match found".
        url = search_url('2401.00099', 'everything')
        self.use_transport({('GET', url): (200, {}, [item('N0000004', {'archiveID': 'arXiv:9999.00004'})])})
        results, status = zotero_mod._paginated_get(None, BASE, zotero_mod.USER_PREFIX + '/items',
                                                      {'q': '2401.00099', 'qmode': 'everything'}, page_size=100,
                                                      max_results=0)
        self.assertEqual(results, [])
        self.assertEqual(status, zotero_mod.SCAN_CAPPED)


class BuildItemFieldsTests(unittest.TestCase):
    def test_arxiv_manifest_builds_preprint(self):
        manifest = {'title': 'T', 'authors': ['Ada Example'], 'year': 2024, 'arxiv_id': '2401.00001', 'doi': None}
        fields = zotero_mod.build_item_fields(manifest, collection_key='COL')
        self.assertEqual(fields['itemType'], 'preprint')
        self.assertEqual(fields['archiveID'], 'arXiv:2401.00001')
        self.assertEqual(fields['creators'], [{'creatorType': 'author', 'firstName': 'Ada', 'lastName': 'Example'}])
        self.assertEqual(fields['collections'], ['COL'])

    def test_doi_manifest_builds_journal_article(self):
        manifest = {'title': 'T', 'authors': ['Solo'], 'year': 2021, 'arxiv_id': None, 'doi': '10.1/x'}
        fields = zotero_mod.build_item_fields(manifest, collection_key='COL')
        self.assertEqual(fields['itemType'], 'journalArticle')
        self.assertEqual(fields['creators'], [{'creatorType': 'author', 'name': 'Solo'}])

    def test_local_pdf_manifest_builds_document(self):
        manifest = {'title': 'T', 'authors': [], 'year': None, 'arxiv_id': None, 'doi': None}
        fields = zotero_mod.build_item_fields(manifest, collection_key='COL')
        self.assertEqual(fields['itemType'], 'document')


class CreateItemAndAttachPdfTests(ZoteroTestCase):
    def test_create_item_sends_a_write_token(self):
        url = BASE + '/api/users/0/items'
        transport = self.use_transport({('POST', url): (200, {}, {'successful': {'0': {'data': {'key': 'NEWI2345'}}}})})
        item_data = zotero_mod.create_item(None, BASE, 'wkey', 'srv', {'itemType': 'document', 'title': 'T'})
        self.assertEqual(item_data['key'], 'NEWI2345')
        headers = transport.calls[0][3]
        self.assertTrue(WRITE_TOKEN_RE.match(headers.get('Zotero-Write-Token', '')))

    def test_attach_pdf_full_binary_upload_flow(self):
        items_url = BASE + '/api/users/0/items'
        file_url = BASE + '/api/users/0/items/ATTA2345/file'
        upload_url = 'http://127.0.0.1:23119/upload/slot/1'
        transport = self.use_transport({
            ('POST', items_url): (200, {}, {'successful': {'0': {'data': {'key': 'ATTA2345'}}}}),
            ('POST', file_url): [
                (200, {}, {'url': upload_url, 'contentType': 'application/pdf', 'prefix': 'PRE', 'suffix': 'SUF',
                           'uploadKey': 'upkey123'}),
                (204, {}, b''),
            ],
            ('POST', upload_url): (201, {}, b''),
        })
        key, notice = zotero_mod.attach_pdf(None, BASE, 'wkey', 'srv', 'PARENT23', b'%PDF-bytes', filename='x.pdf')
        self.assertEqual(key, 'ATTA2345')
        self.assertIsNone(notice)
        upload_call = next(c for c in transport.calls if c[1] == upload_url)
        self.assertEqual(upload_call[2], b'PRE%PDF-bytesSUF')
        create_headers = transport.calls[0][3]
        self.assertTrue(WRITE_TOKEN_RE.match(create_headers.get('Zotero-Write-Token', '')))
        # The two /file calls use If-None-Match, not a write token (it's not an object create).
        file_call_headers = [c[3] for c in transport.calls if c[1] == file_url]
        for h in file_call_headers:
            self.assertEqual(h.get('If-None-Match'), '*')
            self.assertNotIn('Zotero-Write-Token', h)

    def test_attach_pdf_exists_short_circuits_binary_upload(self):
        items_url = BASE + '/api/users/0/items'
        file_url = BASE + '/api/users/0/items/ATTA2346/file'
        transport = self.use_transport({
            ('POST', items_url): (200, {}, {'successful': {'0': {'data': {'key': 'ATTA2346'}}}}),
            ('POST', file_url): (200, {}, {'exists': 1}),
        })
        key, notice = zotero_mod.attach_pdf(None, BASE, 'wkey', 'srv', 'PARENT23', b'bytes')
        self.assertEqual(key, 'ATTA2346')
        self.assertIsNone(notice)
        self.assertEqual(len(transport.calls), 2)  # item create + the one file call; no binary upload


class CitekeyTests(ZoteroTestCase):
    def test_returns_key_when_present(self):
        url = BASE + zotero_mod.BBT_PATH
        self.use_transport({('POST', url): (200, {}, {'jsonrpc': '2.0', 'result': {'1:K2345682': 'adaexample2024'},
                                                        'id': 1})})
        self.assertEqual(zotero_mod.citekey(None, 'K2345682', base_url=BASE), 'adaexample2024')

    def test_bbt_absent_returns_none(self):
        self.use_transport({})
        self.assertIsNone(zotero_mod.citekey(None, 'K2345682', base_url=BASE))

    def test_bbt_has_no_key_yet_returns_none(self):
        url = BASE + zotero_mod.BBT_PATH
        self.use_transport({('POST', url): (200, {}, {'jsonrpc': '2.0', 'result': {'1:K2345682': None}, 'id': 1})})
        self.assertIsNone(zotero_mod.citekey(None, 'K2345682', base_url=BASE))


class LocalPdfAndAnnotationsTests(ZoteroTestCase):
    def test_local_pdf_path_found_on_disk(self):
        storage = Path(os.environ['ZOTERO_DATA_DIR']) / 'storage' / 'ATTA2345'
        storage.mkdir(parents=True)
        (storage / 'paper.pdf').write_bytes(b'%PDF-1.4 fake')
        self.use_transport({(('GET', children_url('PARENT23'))): (200, {}, [
            item('ATTA2345', {'itemType': 'attachment', 'contentType': 'application/pdf',
                              'linkMode': 'imported_file', 'filename': 'paper.pdf'})])})
        path = zotero_mod.local_pdf_path(None, BASE, 'PARENT23')
        self.assertEqual(path, storage / 'paper.pdf')

    def test_local_pdf_path_none_when_file_missing_on_disk(self):
        self.use_transport({(('GET', children_url('PARENT23'))): (200, {}, [
            item('ATTA2345', {'itemType': 'attachment', 'contentType': 'application/pdf',
                              'linkMode': 'imported_file', 'filename': 'paper.pdf'})])})
        self.assertIsNone(zotero_mod.local_pdf_path(None, BASE, 'PARENT23'))

    def test_local_pdf_path_rejects_malformed_key(self):
        # A key that doesn't match Zotero's 8-char alphabet is never joined into a path, even if
        # a file happens to exist there (it shouldn't be trusted enough to even try).
        bad_dir = Path(os.environ['ZOTERO_DATA_DIR']) / 'storage' / '../../etc'
        bad_dir.mkdir(parents=True, exist_ok=True)
        (bad_dir / 'paper.pdf').write_bytes(b'nope')
        self.use_transport({(('GET', children_url('PARENT23'))): (200, {}, [
            item('short', {'itemType': 'attachment', 'contentType': 'application/pdf',
                           'linkMode': 'imported_file', 'filename': 'paper.pdf'})])})
        self.assertIsNone(zotero_mod.local_pdf_path(None, BASE, 'PARENT23'))

    def test_local_pdf_path_rejects_filename_path_traversal(self):
        self.use_transport({(('GET', children_url('PARENT23'))): (200, {}, [
            item('ATTA2347', {'itemType': 'attachment', 'contentType': 'application/pdf',
                              'linkMode': 'imported_file', 'filename': '../../../etc/passwd'})])})
        self.assertIsNone(zotero_mod.local_pdf_path(None, BASE, 'PARENT23'))

    def test_item_annotations_flattened_and_sorted(self):
        self.use_transport({
            ('GET', children_url('PARENT23')): (200, {}, [item('ATTA2345', {'itemType': 'attachment'})]),
            ('GET', children_url('ATTA2345')): (200, {}, [
                item('ANNO2345', {'itemType': 'annotation', 'annotationType': 'highlight', 'annotationText': 'old',
                                  'dateModified': '2024-01-01T00:00:00Z'}),
                item('ANNO2346', {'itemType': 'annotation', 'annotationType': 'highlight', 'annotationText': 'new',
                                  'dateModified': '2024-06-01T00:00:00Z'}),
            ]),
        })
        notes = zotero_mod.item_annotations(None, BASE, 'PARENT23')
        self.assertEqual([n['text'] for n in notes], ['new', 'old'])


class SyncOpenTests(ZoteroTestCase):
    MANIFEST = {'title': 'A New Paper', 'authors': ['Ada Example'], 'year': 2024,
                'arxiv_id': '2401.00009', 'doi': None}

    def test_unavailable_returns_none(self):
        self.use_transport({})
        self.assertIsNone(zotero_mod.sync_open(self.MANIFEST))

    def test_offline_never_makes_a_request(self):
        transport = self.use_transport({})  # any call would raise "no fixture"
        self.assertIsNone(zotero_mod.sync_open(self.MANIFEST, offline=True))
        self.assertEqual(transport.calls, [])

    def test_already_present_skips_writes(self):
        q_url = search_url('2401.00009', 'everything')
        transport = self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('EXST2345', {'archiveID': 'arXiv:2401.00009'})]),
            ('GET', children_url('EXST2345')): (200, {}, []),
        })
        result = zotero_mod.sync_open(self.MANIFEST)
        self.assertEqual(result['in_library'], True)
        self.assertEqual(result['created'], False)
        self.assertEqual(result['key'], 'EXST2345')
        self.assertEqual(result['link'], 'zotero://select/library/items/EXST2345')
        # citekey() still does a (read-only) JSON-RPC POST; what must never happen is a write to
        # the items/collections write endpoints.
        self.assertFalse(any(c[0] == 'POST' and '/api/users/0/' in c[1] for c in transport.calls))

    def test_not_matched_and_not_authorized_gives_notice(self):
        q_url = search_url('2401.00009', 'everything')
        title_url = search_url('A New Paper', 'titleCreatorYear')
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),
        })
        result = zotero_mod.sync_open(self.MANIFEST)
        self.assertFalse(result['in_library'])
        self.assertIn('zotero authorize', result['notice'])

    def test_capped_or_interrupted_item_search_never_creates(self):
        # The arXiv id search (search_url('2401.00009', 'everything')) is deliberately never
        # mocked, so it comes back SCAN_INTERRUPTED: "no match" was never actually established,
        # and creating would risk a duplicate.
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, [])})
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        result = zotero_mod.sync_open(self.MANIFEST)
        self.assertFalse(result['in_library'])
        self.assertFalse(result['created'])
        self.assertIn('interrupted', result['notice'])

    def test_authorized_and_not_matched_creates_item_and_collection(self):
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        title_url = search_url('A New Paper', 'titleCreatorYear')
        col_url = collections_url()
        create_col = BASE + '/api/users/0/collections'
        create_item_url = BASE + '/api/users/0/items'
        bbt_url = BASE + zotero_mod.BBT_PATH
        transport = self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),
            ('GET', col_url): (200, {}, []),
            ('POST', create_col): (200, {}, {'successful': {'0': {'data': {'key': 'COLL2345'}}}}),
            ('POST', create_item_url): (200, {}, {'successful': {'0': {'data': {'key': 'NEWI2345'}}}}),
            ('POST', bbt_url): (200, {}, {'jsonrpc': '2.0', 'result': {'1:NEWI2345': 'example2024a'}, 'id': 1}),
        })
        result = zotero_mod.sync_open(self.MANIFEST)
        self.assertTrue(result['created'])
        self.assertEqual(result['key'], 'NEWI2345')
        self.assertEqual(result['citekey'], 'example2024a')
        item_calls = [c for c in transport.calls if c[1] == create_item_url]
        fields = json.loads(item_calls[0][2])[0]
        self.assertEqual(fields['collections'], ['COLL2345'])
        self.assertEqual(fields['archiveID'], 'arXiv:2401.00009')
        self.assertTrue(WRITE_TOKEN_RE.match(item_calls[0][3].get('Zotero-Write-Token', '')))

    def test_pdf_bytes_fn_error_degrades_to_a_notice_instead_of_raising(self):
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        title_url = search_url('A New Paper', 'titleCreatorYear')
        col_url = collections_url()
        create_col = BASE + '/api/users/0/collections'
        create_item_url = BASE + '/api/users/0/items'
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, []),
            ('GET', title_url): (200, {}, []),
            ('GET', col_url): (200, {}, []),
            ('POST', create_col): (200, {}, {'successful': {'0': {'data': {'key': 'COLL2345'}}}}),
            ('POST', create_item_url): (200, {}, {'successful': {'0': {'data': {'key': 'NEWI2346'}}}}),
        })

        def boom():
            raise PaperError('NETWORK_ERROR', 'could not fetch the PDF')

        result = zotero_mod.sync_open(self.MANIFEST, pdf_bytes_fn=boom)
        self.assertTrue(result['created'])
        self.assertIn('could not fetch a pdf', result['notice'].lower())

    def test_matched_item_missing_a_pdf_gets_one_attached_without_a_new_parent(self):
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        create_item_url = BASE + '/api/users/0/items'
        file_url = BASE + '/api/users/0/items/ATTA2348/file'
        transport = self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('EXST2346', {'archiveID': 'arXiv:2401.00009'})]),
            ('GET', children_url('EXST2346')): (200, {}, []),  # no attachment yet: retry-worthy
            ('POST', create_item_url): (200, {}, {'successful': {'0': {'data': {'key': 'ATTA2348'}}}}),
            ('POST', file_url): (200, {}, {'exists': 1}),
        })
        result = zotero_mod.sync_open(self.MANIFEST, pdf_bytes_fn=lambda: (b'%PDF-bytes', 'paper.pdf'))
        self.assertEqual(result['created'], False)  # the existing parent, never a new one
        self.assertEqual(result['key'], 'EXST2346')
        self.assertIsNone(result['notice'])
        attach_calls = [c for c in transport.calls if c[1] == create_item_url]
        self.assertEqual(len(attach_calls), 1)
        self.assertEqual(json.loads(attach_calls[0][2])[0]['parentItem'], 'EXST2346')

    def test_matched_item_with_a_registered_pdf_is_never_attached_again(self):
        # md5 present: per Zotero's file-upload docs ("After the upload has been registered, the
        # attachment item will reflect the new metadata (filename, mtime, md5)"), this attachment
        # already has a real uploaded file, not just a stub record.
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        transport = self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('EXST2347', {'archiveID': 'arXiv:2401.00009'})]),
            ('GET', children_url('EXST2347')): (200, {}, [
                item('ATTA2349', {'itemType': 'attachment', 'contentType': 'application/pdf',
                                  'md5': 'd41d8cd98f00b204e9800998ecf8427e'})]),
        })
        pdf_bytes_fn = Mock(side_effect=AssertionError('must not be called'))
        result = zotero_mod.sync_open(self.MANIFEST, pdf_bytes_fn=pdf_bytes_fn)
        self.assertEqual(result['key'], 'EXST2347')
        self.assertIsNone(result['notice'])
        pdf_bytes_fn.assert_not_called()
        # citekey() still does a (read-only, unmocked-here, harmlessly-failing) JSON-RPC POST;
        # what must never happen is a write to the items/collections write endpoints.
        self.assertFalse(any(c[0] == 'POST' and '/api/users/0/' in c[1] for c in transport.calls))

    def test_unregistered_stub_listed_before_a_registered_pdf_is_left_alone(self):
        # An unregistered stub happens to come back from Zotero BEFORE a second, already-working
        # PDF attachment. Checking only the first child would "repair" the stub and leave two
        # usable PDFs; since at least one PDF attachment is already registered, nothing must
        # happen at all -- no upload step, no write of any kind.
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        transport = self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('EXST2351', {'archiveID': 'arXiv:2401.00009'})]),
            ('GET', children_url('EXST2351')): (200, {}, [
                item('ATTA2351', {'itemType': 'attachment', 'contentType': 'application/pdf',
                                  'filename': 'stub.pdf'}),  # unregistered: no md5, listed first
                item('ATTA2352', {'itemType': 'attachment', 'contentType': 'application/pdf',
                                  'md5': 'd41d8cd98f00b204e9800998ecf8427e'}),  # already registered
            ]),
        })
        pdf_bytes_fn = Mock(side_effect=AssertionError('must not be called'))
        result = zotero_mod.sync_open(self.MANIFEST, pdf_bytes_fn=pdf_bytes_fn)
        self.assertEqual(result['key'], 'EXST2351')
        self.assertIsNone(result['notice'])
        pdf_bytes_fn.assert_not_called()
        # No POST at all against Zotero's write/upload endpoints -- not a write, not even an
        # upload-authorization /file call (both live under /api/users/0/).
        self.assertFalse(any(c[0] == 'POST' and '/api/users/0/' in c[1] for c in transport.calls))

    def test_matched_item_with_an_unregistered_pdf_is_repaired_not_duplicated(self):
        # The attachment record exists (contentType pdf) but has no md5/mtime yet and no local
        # file on disk -- a stub left over from a previous attach attempt that never finished.
        # This must be *repaired* (upload steps re-run against its own key), never duplicated.
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        file_url = BASE + '/api/users/0/items/ATTA2350/file'
        create_item_url = BASE + '/api/users/0/items'
        transport = self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('EXST2348', {'archiveID': 'arXiv:2401.00009'})]),
            ('GET', children_url('EXST2348')): (200, {}, [
                item('ATTA2350', {'itemType': 'attachment', 'contentType': 'application/pdf',
                                  'filename': 'paper.pdf'})]),
            ('POST', file_url): (200, {}, {'exists': 1}),
        })
        result = zotero_mod.sync_open(self.MANIFEST, pdf_bytes_fn=lambda: (b'%PDF-bytes', 'paper.pdf'))
        self.assertEqual(result['created'], False)
        self.assertEqual(result['key'], 'EXST2348')
        self.assertIsNone(result['notice'])
        # No new attachment (or any other) item was created -- only the repair's /file call ran.
        self.assertFalse(any(c[1] == create_item_url for c in transport.calls))
        self.assertTrue(any(c[1] == file_url for c in transport.calls))

    def test_interrupted_children_listing_never_attaches(self):
        # The match succeeds, but its children listing has no fixture at all (simulating Zotero
        # going away mid-check) -- an attachment could be hiding on an unscanned page, so the
        # only safe move is to do nothing, not create or repair anything.
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('EXST2349', {'archiveID': 'arXiv:2401.00009'})]),
            # No fixture for children_url('EXST2349') -> _children() reports SCAN_INTERRUPTED.
        })
        pdf_bytes_fn = Mock(side_effect=AssertionError('must not be called'))
        result = zotero_mod.sync_open(self.MANIFEST, pdf_bytes_fn=pdf_bytes_fn)
        self.assertEqual(result['key'], 'EXST2349')
        self.assertIsNone(result['notice'])
        pdf_bytes_fn.assert_not_called()

    def test_attach_pdf_paper_error_on_matched_path_yields_notice_not_crash(self):
        # The attachment-create POST has no fixture at all, so attach_pdf() raises PaperError;
        # sync_open() must degrade that to a notice, never let it crash `/paper open`.
        zotero_mod.save_config({'key': 'wkey', 'server_id': 's'})
        q_url = search_url('2401.00009', 'everything')
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('EXST2350', {'archiveID': 'arXiv:2401.00009'})]),
            ('GET', children_url('EXST2350')): (200, {}, []),  # no attachment yet
            # No fixture for POST /api/users/0/items -> attach_pdf()'s create call raises.
        })
        result = zotero_mod.sync_open(self.MANIFEST, pdf_bytes_fn=lambda: (b'%PDF-bytes', 'paper.pdf'))
        self.assertEqual(result['in_library'], True)
        self.assertEqual(result['key'], 'EXST2350')
        self.assertIsNotNone(result['notice'])
        self.assertIn('attach', result['notice'].lower())


class ZoteroCliCommandTests(ZoteroTestCase):
    def test_status_reports_availability(self):
        self.use_transport({('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 'srv'}, [])})
        code, data = call('zotero', 'status')
        self.assertEqual(code, 0)
        self.assertEqual(data, {'ok': True, 'available': True, 'server_id': 'srv', 'authorized': False})

    def test_status_when_zotero_not_running(self):
        self.use_transport({})
        code, data = call('zotero', 'status')
        self.assertEqual(code, 0)
        self.assertEqual(data, {'ok': True, 'available': False, 'server_id': None, 'authorized': False})

    def test_authorize_unreachable_is_a_clean_error(self):
        self.use_transport({})
        code, data = call('zotero', 'authorize')
        self.assertEqual(code, 1)
        self.assertEqual(data['error']['code'], 'ZOTERO_UNAVAILABLE')


class FindCommandZoteroIntegrationTests(ZoteroTestCase):
    def test_find_tags_results_with_zotero_match(self):
        q_url = search_url('2401.00001', 'everything')
        self.use_transport({
            ('GET', ITEMS_URL): (200, {'Zotero-Server-ID': 's'}, []),
            ('GET', q_url): (200, {}, [item('K2345683', {'archiveID': 'arXiv:2401.00001'})]),
            ('POST', BASE + zotero_mod.BBT_PATH): (200, {}, {'jsonrpc': '2.0', 'result': {'1:K2345683': 'ada2024'},
                                                              'id': 1}),
        })

        def fake_arxiv_search(query, limit=10, since=None, email=None, offline=False):
            return [{'source': 'arxiv', 'title': 'Already Saved Paper', 'authors': [], 'year': 2024,
                     'abstract': '', 'arxiv_id': '2401.00001', 'doi': None, 'url': None, 'citations': None}]

        with patch('paperlib.cli.arxiv_src.search', side_effect=fake_arxiv_search):
            code, data = call('find', 'already saved paper')
        self.assertEqual(code, 0, data)
        self.assertEqual(data['results'][0]['zotero'], {'in_library': True, 'key': 'K2345683', 'citekey': 'ada2024'})

    def test_find_offline_never_calls_zotero(self):
        transport = self.use_transport({})  # any call would raise "no fixture"

        def fake_arxiv_search(query, limit=10, since=None, email=None, offline=False):
            if offline:
                raise PaperError('NETWORK_ERROR', 'offline')
            return []

        with patch('paperlib.cli.arxiv_src.search', side_effect=fake_arxiv_search):
            code, data = call('find', 'anything', '--offline')
        self.assertEqual(code, 1)  # offline find already fails before reaching Zotero
        self.assertEqual(transport.calls, [])


if __name__ == '__main__':
    unittest.main()
