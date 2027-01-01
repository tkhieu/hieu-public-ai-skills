"""Zotero 10 local-API integration: library matching, local write authorization, item/attachment
creation, Better BibTeX citation keys, and reuse of already-downloaded PDFs/annotations.

Everything here is best-effort and must never turn a missing/unauthorized/unreachable Zotero
into a hard failure for `find` or `open`: every public entry point that participates in those
commands catches its own errors and returns a plain dict (or None) instead of raising, so the
rest of the plugin behaves exactly as it did before Zotero existed.

Write access uses Zotero 10's local API authorization flow (no zotero.org account or API key
required): a client bootstraps the instance's `Zotero-Server-ID` from any local API response,
then POSTs to `/api/local/authorize`, which raises an in-Zotero "Allow / Always Allow / Deny"
dialog. An "Always Allow" grant returns a reusable key that is stored outside the repo. See
references/zotero.md for the sources this design is based on.
"""
import contextlib
import hashlib
import json
import os
import re
import stat
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlencode

from .core import PaperError, doi_key, fold, read_json

DEFAULT_BASE_URL = 'http://127.0.0.1:23119'
USER_PREFIX = '/api/users/0'
BBT_PATH = '/better-bibtex/json-rpc'
APP_NAME = 'paper-plugin'
PROBE_TIMEOUT = 2
ARXIV_IN_FIELD_RE = re.compile(r'arxiv[:\s]*([a-z\-]+(?:\.[A-Z]{2})?/\d{7}|\d{4}\.\d{4,5})', re.IGNORECASE)
# Zotero's own key alphabet (see zotero.org/support/dev docs and client source): 8 chars,
# excluding 0/1/O/I to avoid visual ambiguity. Used to validate a key before it is ever joined
# into a filesystem path (local_pdf_path()).
ZOTERO_KEY_RE = re.compile(r'^[2-9A-HJ-NP-Z]{8}$')


def config_path():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'paper-plugin' / 'zotero.json'


def load_config():
    return read_json(config_path(), {}) or {}


_OWNER_RW = stat.S_IRUSR | stat.S_IWUSR


def _write_secret_json(path, data):
    """Atomically writes `data` as JSON to `path`, forced to 0600 and verified afterward -- not
    merely requested. This file holds a Zotero write key, so any filesystem failure along the
    way (including creating the config directory, or the final permissions check) must surface
    as a clean PaperError, never a raw OSError."""
    path = Path(path)
    tmp_path = path.parent / f'.tmp-zotero-{os.getpid()}-{uuid.uuid4().hex}'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(tmp_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
            os.chmod(tmp_path, _OWNER_RW)  # force exact bits regardless of umask
            os.replace(tmp_path, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
            raise
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError as exc:
        raise PaperError('ZOTERO_AUTH_DENIED', f'Could not write {path}: {exc}',
                          'Check that the config directory is writable, then retry `zotero authorize`.') from exc
    if mode != _OWNER_RW:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise PaperError('ZOTERO_AUTH_DENIED',
                          f'Could not restrict {path} to owner-only permissions (got {oct(mode)}).',
                          'Check the filesystem/umask for your config directory, then retry `zotero authorize`.')


def save_config(data):
    _write_secret_json(config_path(), data)


def data_dir():
    configured = load_config().get('data_dir')
    return Path(os.environ.get('ZOTERO_DATA_DIR') or configured or Path.home() / 'Zotero')


# -- transport (mirrors net.py's injectable-transport pattern, but with method/body support) ----

class ZoteroResponse:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers or {}, body or b''

    def json(self):
        return json.loads(self.body.decode('utf-8')) if self.body else None

    def header(self, name):
        for k, v in self.headers.items():
            if k.lower() == name.lower():
                return v
        return None


class UrllibZoteroTransport:
    def request(self, method, url, headers=None, body=None, timeout=PROBE_TIMEOUT):
        data = body.encode('utf-8') if isinstance(body, str) else body
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return ZoteroResponse(resp.status, dict(resp.headers), resp.read())
        except urllib.error.HTTPError as exc:
            return ZoteroResponse(exc.code, dict(exc.headers or {}), exc.read())
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PaperError('NETWORK_ERROR', f'Could not reach Zotero at {url}: {exc}') from exc


class FixtureZoteroTransport:
    """mapping[(method, url)] -> (status, headers, body) | a list of such, consumed one per call
    (the last entry repeats). `body` may be a dict/list (JSON-encoded), str, or bytes."""

    def __init__(self, mapping=None):
        self.mapping = dict(mapping or {})
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=PROBE_TIMEOUT):
        self.calls.append((method, url, body, dict(headers or {})))
        key = (method, url)
        entry = self.mapping.get(key)
        if entry is None:
            raise PaperError('NETWORK_ERROR', f'No Zotero fixture for {method} {url}')
        if isinstance(entry, list):
            count = sum(1 for c in self.calls if (c[0], c[1]) == key)
            chosen = entry[min(count - 1, len(entry) - 1)]
        else:
            chosen = entry
        status, headers, data = chosen
        if isinstance(data, (dict, list)):
            data = json.dumps(data).encode()
        elif isinstance(data, str):
            data = data.encode()
        return ZoteroResponse(status, headers or {}, data or b'')


DEFAULT_TRANSPORT = None  # tests patch this to inject a FixtureZoteroTransport


def _transport(transport):
    return transport or DEFAULT_TRANSPORT or UrllibZoteroTransport()


def _write_token():
    """A client-generated, per-request 32-char write token (Zotero-Write-Token), guarding an
    unversioned POST create against being processed twice on a retry. Matches pyzotero's own
    local-API implementation: uuid4().hex, which is exactly 32 lowercase hex characters."""
    return uuid.uuid4().hex


def _request(transport, method, path, *, base_url=DEFAULT_BASE_URL, headers=None, json_body=None,
             form_body=None, timeout=PROBE_TIMEOUT):
    url = path if path.startswith('http') else base_url.rstrip('/') + path
    hdrs = dict(headers or {})
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode()
        hdrs['Content-Type'] = 'application/json'
    elif form_body is not None:
        body = urlencode(form_body).encode()
        hdrs['Content-Type'] = 'application/x-www-form-urlencoded'
    return _transport(transport).request(method, url, headers=hdrs, body=body, timeout=timeout)


# -- availability and library matching (feature a) -----------------------------------------------

def probe(transport=None, base_url=DEFAULT_BASE_URL):
    """(available, server_id), never raising. A short timeout bounds the cost of Zotero not
    running: a closed loopback port refuses the connection immediately. Only a genuine 2xx
    counts as available -- a 403 (the "Allow other applications..." preference is off, so the
    HTTP server answers but refuses the request) is not a reachable local API."""
    try:
        resp = _request(transport, 'GET', f'{USER_PREFIX}/items?limit=1', base_url=base_url)
    except PaperError:
        return False, None
    if not (200 <= resp.status < 300):
        return False, None
    return True, resp.header('Zotero-Server-ID')


# _paginated_get()'s completeness verdict. A caller that is about to create something based on
# "nothing matched" must require SCAN_COMPLETE -- COMPLETE is the only status where absence was
# actually established; CAPPED and INTERRUPTED both mean "we don't know".
SCAN_COMPLETE = 'complete'
SCAN_CAPPED = 'capped'
SCAN_INTERRUPTED = 'interrupted'

# A scan that gets no explicit deadline still gets one -- every Zotero lookup, including a
# single `open`'s, must be able to terminate even against a server that never stops answering
# full pages with no Total-Results header. MAX_SCAN_PAGES is a second, clock-independent net
# against the same scenario.
DEFAULT_SCAN_DEADLINE_SECONDS = 10.0
MAX_SCAN_PAGES = 1000


def _paginated_get(transport, base_url, path, params, page_size=100, max_results=None, deadline=None):
    """Fetches every object across all pages of a Zotero local API list endpoint, following
    Total-Results/start. Returns (items, status):
      - SCAN_COMPLETE: every page was fetched; the listing (possibly empty) is exhaustive.
      - SCAN_CAPPED: stopped early because max_results was reached.
      - SCAN_INTERRUPTED: a transport error, non-200, an unparseable Total-Results header, the
        deadline, or MAX_SCAN_PAGES stopped the scan before it could be shown complete -- never
        raises for any of these, since every caller here is best-effort, but the caller must not
        treat the partial result as if it were exhaustive.
    A batch shorter than page_size (including empty) is itself proof there is nothing more,
    independent of the Total-Results header.

    `deadline` (a time.monotonic() cutoff) is checked *between* pages (never mid-request), and
    each page request's own timeout is capped at whatever of the budget remains, so one slow
    request can't blow through the deadline by itself. Omitting it does not mean "unbounded" --
    DEFAULT_SCAN_DEADLINE_SECONDS still applies, which is what bounds a single `open`'s lookups
    (not bound by `find`'s tighter per-batch budget)."""
    if deadline is None:
        deadline = time.monotonic() + DEFAULT_SCAN_DEADLINE_SECONDS
    results = []
    start = 0
    for _page in range(MAX_SCAN_PAGES):
        if time.monotonic() >= deadline:
            return results, SCAN_INTERRUPTED
        query = {**params, 'start': start, 'limit': page_size}
        request_timeout = max(0.001, min(PROBE_TIMEOUT, deadline - time.monotonic()))
        try:
            resp = _request(transport, 'GET', path + '?' + urlencode(query), base_url=base_url,
                             timeout=request_timeout)
        except PaperError:
            return results, SCAN_INTERRUPTED
        if resp.status != 200:
            return results, SCAN_INTERRUPTED
        batch = resp.json() or []
        results.extend(batch)
        if max_results is not None and len(results) >= max_results:
            return results[:max_results], SCAN_CAPPED
        if len(batch) < page_size:
            return results, SCAN_COMPLETE  # fewer than requested (incl. none): nothing more
        start += len(batch)
        total_header = resp.header('Total-Results')
        if total_header is not None:
            try:
                total = int(total_header)
            except (TypeError, ValueError):
                return results, SCAN_INTERRUPTED  # malformed/untrusted: never claim completeness
            if start >= total:
                return results, SCAN_COMPLETE
        # else: no Total-Results given; keep paginating until a short/empty batch, the deadline,
        # or MAX_SCAN_PAGES stops it.
    return results, SCAN_INTERRUPTED  # MAX_SCAN_PAGES exhausted: give up, never loop forever


def _quick_search(transport, base_url, query, qmode, page_size=100, deadline=None):
    # No itemType filter: attachments/notes/annotations simply never carry a 'title'/'DOI'/
    # 'archiveID' that would match, so excluding them is unnecessary and avoids depending on
    # unverified itemType query syntax. No result cap: a narrow, specific query (an exact DOI or
    # arXiv id, or Zotero's own titleCreatorYear mode) is cheap enough to scan fully, and a
    # dedup check must never treat a capped/interrupted scan as having established absence.
    return _paginated_get(transport, base_url, f'{USER_PREFIX}/items', {'q': query, 'qmode': qmode},
                           page_size=page_size, deadline=deadline)


def _item_doi(data):
    return data.get('DOI')


def _item_arxiv_id(data):
    for field in (data.get('archiveID'), data.get('extra')):
        m = ARXIV_IN_FIELD_RE.search(field or '')
        if m:
            return m.group(1)
    return None


_SCAN_SEVERITY = {SCAN_COMPLETE: 0, SCAN_CAPPED: 1, SCAN_INTERRUPTED: 2}


def find_match(transport, base_url, *, doi=None, arxiv_id=None, title=None, deadline=None):
    """Best-effort match against the local library: DOI, then arXiv id, then a normalized exact
    title. Returns (match, status): match is {'key', 'title', 'doi', 'arxiv_id'} for the first
    hit, or None; status is SCAN_COMPLETE only when every search actually run (up to and
    including the one that found a match, if any) was itself complete. A caller that would
    create something based on `match is None` must require status == SCAN_COMPLETE first --
    otherwise "no match" might just mean the library search was interrupted or capped.

    `deadline` (a time.monotonic() cutoff), when given, is shared across all three searches --
    e.g. `find`'s batch annotation passes the same deadline to every result's find_match() call,
    so one slow paper's DOI search can't eat into the time budget meant for the rest. Omitted,
    each search gets its own DEFAULT_SCAN_DEADLINE_SECONDS (see _paginated_get)."""
    worst = SCAN_COMPLETE
    if doi:
        items, status = _quick_search(transport, base_url, doi, qmode='everything', deadline=deadline)
        for item in items:
            data = item.get('data', {})
            if doi_key(_item_doi(data)) == doi_key(doi):
                return _match_summary(data), SCAN_COMPLETE
        if _SCAN_SEVERITY[status] > _SCAN_SEVERITY[worst]:
            worst = status
    if arxiv_id:
        items, status = _quick_search(transport, base_url, arxiv_id, qmode='everything', deadline=deadline)
        for item in items:
            data = item.get('data', {})
            if _item_arxiv_id(data) == arxiv_id:
                return _match_summary(data), SCAN_COMPLETE
        if _SCAN_SEVERITY[status] > _SCAN_SEVERITY[worst]:
            worst = status
    if title:
        folded_title = fold(title)
        items, status = _quick_search(transport, base_url, title, qmode='titleCreatorYear', deadline=deadline)
        for item in items:
            data = item.get('data', {})
            if fold(data.get('title') or '') == folded_title:
                return _match_summary(data), SCAN_COMPLETE
        if _SCAN_SEVERITY[status] > _SCAN_SEVERITY[worst]:
            worst = status
    return None, worst


def _match_summary(data):
    return {'key': data.get('key'), 'title': data.get('title'), 'doi': data.get('DOI'),
            'arxiv_id': _item_arxiv_id(data)}


ANNOTATE_BUDGET_SECONDS = 3.0


def annotate_matches(results, transport=None, base_url=DEFAULT_BASE_URL, offline=False,
                      budget_seconds=ANNOTATE_BUDGET_SECONDS):
    """Adds result['zotero'] = {'in_library': bool, ...} to each `find` result in place, only
    when a local Zotero library is reachable. Leaves results untouched (no 'zotero' key) when
    Zotero is not running, so `find` is unaffected when the user has no Zotero installed.
    `--offline` must never trigger any HTTP call, local or not, so it is checked before probe().

    Bounded by a single wall-clock deadline shared across the whole batch *and* threaded into
    each result's find_match()/pagination (not just checked between results), so a slow local
    API can't make a multi-result `find` hang on one result's search either. Every result that
    didn't come back with a confident match or a confident absence -- whether because the
    deadline passed before its search even started, or because the search it did start was
    itself interrupted/capped (which can happen even for the very last result, with no further
    between-result check left to catch it) -- gets `{'in_library': None}` (status unknown, never
    a confident False), and a one-line notice is returned whenever at least one result ended up
    that way (None when every result was confidently resolved)."""
    if offline:
        return None
    available, _ = probe(transport, base_url)
    if not available:
        return None
    deadline = time.monotonic() + budget_seconds
    unresolved = 0
    for i, r in enumerate(results):
        if time.monotonic() >= deadline:
            for skipped in results[i:]:
                skipped['zotero'] = {'in_library': None}
            unresolved += len(results) - i
            break
        match, status = find_match(transport, base_url, doi=r.get('doi'), arxiv_id=r.get('arxiv_id'),
                                    title=r.get('title'), deadline=deadline)
        if match:
            r['zotero'] = {'in_library': True, 'key': match['key'],
                            'citekey': citekey(transport, match['key'], base_url=base_url)}
        elif status == SCAN_COMPLETE:
            r['zotero'] = {'in_library': False}
        else:
            r['zotero'] = {'in_library': None}  # interrupted/capped: absence was never established
            unresolved += 1
    if unresolved:
        return (f'Zotero library lookup was slow; could not confirm {unresolved} result(s) '
                 f'within {budget_seconds:g}s.')
    return None


# -- write authorization (feature b) --------------------------------------------------------------

def authorize(transport=None, base_url=DEFAULT_BASE_URL, app_name=APP_NAME):
    """Requests a local write key. Raises Zotero on the desktop; this never clicks it for the
    user. On "Always Allow", the key is stored outside the repo at config_path(), chmod 600. A
    one-time "Allow" is reported but never persisted or returned, since callers must never
    print a Zotero key."""
    available, server_id = probe(transport, base_url)
    if not available:
        raise PaperError('ZOTERO_UNAVAILABLE', 'Could not reach the local Zotero HTTP server.',
                          'Start Zotero 10+ and enable "Allow other applications on this computer '
                          'to communicate with Zotero" in Settings > Advanced > General.')
    if not server_id:
        raise PaperError('ZOTERO_UNAVAILABLE', 'Zotero did not report a Zotero-Server-ID.',
                          'The local write API needs Zotero 10 or later.')
    resp = _request(transport, 'POST', '/api/local/authorize', base_url=base_url,
                     headers={'Zotero-Server-ID': server_id}, json_body={'appName': app_name}, timeout=120)
    if resp.status == 429:
        raise PaperError('RATE_LIMITED', 'Too many Zotero authorization requests.', 'Wait a minute and retry.')
    if resp.status != 200:
        raise PaperError('ZOTERO_AUTH_DENIED', f'Zotero authorization failed (HTTP {resp.status}).',
                          'Approve the dialog in Zotero, choosing "Always Allow", then retry.')
    payload = resp.json() or {}
    key, remember = payload.get('key'), bool(payload.get('remember'))
    if not key:
        raise PaperError('ZOTERO_AUTH_DENIED', 'Zotero did not return a key.', 'Retry and choose "Always Allow".')
    if not remember:
        return {'authorized': True, 'remembered': False,
                'notice': 'Zotero granted one-time access only. Choose "Always Allow" next time so '
                          'paper-plugin can save papers automatically.'}
    cfg = load_config()
    cfg['key'], cfg['server_id'] = key, server_id
    save_config(cfg)
    return {'authorized': True, 'remembered': True}


def write_credentials(transport=None, base_url=DEFAULT_BASE_URL):
    """(key, server_id) from a remembered grant that still matches the running instance, else
    (None, None). A server id mismatch (different machine, or a rebuilt library) invalidates a
    stale stored key rather than sending it somewhere it no longer belongs."""
    cfg = load_config()
    key, server_id = cfg.get('key'), cfg.get('server_id')
    if not key or not server_id:
        return None, None
    available, current_server_id = probe(transport, base_url)
    if not available or current_server_id != server_id:
        return None, None
    return key, server_id


def status(transport=None, base_url=DEFAULT_BASE_URL):
    available, server_id = probe(transport, base_url)
    key, _ = write_credentials(transport, base_url) if available else (None, None)
    return {'available': available, 'server_id': server_id, 'authorized': bool(key)}


# -- collections and items (feature b) -------------------------------------------------------------

def ensure_collection(transport, base_url, key, server_id, name='paper', page_size=100):
    # Paginated with no cap: an unpaginated/truncated listing could miss an existing "paper"
    # collection past the first page and create a duplicate. page_size is overridable for tests.
    collections, status = _paginated_get(transport, base_url, f'{USER_PREFIX}/collections', {},
                                          page_size=page_size)
    for col in collections:
        if fold(col.get('data', {}).get('name') or '') == fold(name):
            return col['data']['key']
    if status != SCAN_COMPLETE:
        # Absence was never established -- creating now could duplicate a collection on a page
        # the scan didn't reach.
        raise PaperError('ZOTERO_WRITE_FAILED',
                          f'Could not confirm whether a "{name}" collection already exists '
                          f'(the listing was {status}).', 'Retry once the local Zotero API responds reliably.')
    create = _request(transport, 'POST', f'{USER_PREFIX}/collections', base_url=base_url,
                       headers={'Zotero-API-Key': key, 'Zotero-Server-ID': server_id,
                                'Zotero-Write-Token': _write_token()}, json_body=[{'name': name}])
    payload = create.json() or {} if create.status in (200, 201) else {}
    successful = payload.get('successful') or {}
    if not successful:
        raise PaperError('ZOTERO_WRITE_FAILED', f'Could not create the "{name}" collection (HTTP {create.status}).')
    return next(iter(successful.values()))['data']['key']


def _split_name(full_name):
    parts = full_name.strip().rsplit(' ', 1)
    return (parts[0], parts[1]) if len(parts) == 2 else (None, full_name.strip())


def build_item_fields(manifest, *, collection_key):
    creators = []
    for name in manifest.get('authors') or []:
        first, last = _split_name(name)
        creators.append({'creatorType': 'author', 'firstName': first, 'lastName': last} if first
                         else {'creatorType': 'author', 'name': last})
    title, year = manifest.get('title') or '', str(manifest.get('year') or '')
    arxiv_id, doi = manifest.get('arxiv_id'), manifest.get('doi')
    if arxiv_id:
        return {'itemType': 'preprint', 'title': title, 'creators': creators, 'date': year,
                'repository': 'arXiv', 'archiveID': f'arXiv:{arxiv_id}',
                'url': f'https://arxiv.org/abs/{arxiv_id}', 'DOI': doi or '', 'collections': [collection_key]}
    if doi:
        return {'itemType': 'journalArticle', 'title': title, 'creators': creators, 'date': year,
                'DOI': doi, 'url': f'https://doi.org/{doi}', 'collections': [collection_key]}
    return {'itemType': 'document', 'title': title, 'creators': creators, 'date': year,
            'collections': [collection_key]}


def create_item(transport, base_url, key, server_id, fields):
    resp = _request(transport, 'POST', f'{USER_PREFIX}/items', base_url=base_url,
                     headers={'Zotero-API-Key': key, 'Zotero-Server-ID': server_id,
                              'Zotero-Write-Token': _write_token()}, json_body=[fields])
    payload = resp.json() or {} if resp.status in (200, 201) else {}
    successful = payload.get('successful') or {}
    if not successful:
        raise PaperError('ZOTERO_WRITE_FAILED', f'Zotero rejected the new item (HTTP {resp.status}).')
    return next(iter(successful.values()))['data']


def _upload_pdf_file(transport, base_url, key, server_id, attachment_key, pdf_bytes, filename):
    """Steps 1-3 of the Web-API-compatible upload protocol (authorize -> upload -> register)
    against an attachment item that already exists (freshly created, or being repaired). Returns
    a notice string on any failure, or None on success -- never raises PaperError past the
    initial authorization request's own transport exceptions, which callers are expected to wrap
    (both attach_pdf() and the repair path in _ensure_pdf_attached() do)."""
    md5, mtime = hashlib.md5(pdf_bytes).hexdigest(), int(time.time() * 1000)
    auth = _request(transport, 'POST', f'{USER_PREFIX}/items/{attachment_key}/file', base_url=base_url,
                     headers={'Zotero-API-Key': key, 'Zotero-Server-ID': server_id, 'If-None-Match': '*'},
                     form_body={'md5': md5, 'filename': filename, 'filesize': len(pdf_bytes), 'mtime': mtime})
    if auth.status != 200:
        return f'upload authorization failed (HTTP {auth.status}).'
    auth_payload = auth.json() or {}
    if auth_payload.get('exists'):
        return None
    upload_url, upload_key = auth_payload.get('url'), auth_payload.get('uploadKey')
    if not upload_url or not upload_key:
        return 'Zotero did not return upload parameters.'
    prefix = (auth_payload.get('prefix') or '').encode()
    suffix = (auth_payload.get('suffix') or '').encode()
    upload = _transport(transport).request(
        'POST', upload_url, headers={'Content-Type': auth_payload.get('contentType', 'application/pdf')},
        body=prefix + pdf_bytes + suffix, timeout=60)
    if upload.status not in (200, 201):
        return f'upload failed (HTTP {upload.status}).'
    register = _request(transport, 'POST', f'{USER_PREFIX}/items/{attachment_key}/file', base_url=base_url,
                         headers={'Zotero-API-Key': key, 'Zotero-Server-ID': server_id, 'If-None-Match': '*'},
                         form_body={'upload': upload_key})
    if register.status != 204:
        return f'upload registration failed (HTTP {register.status}).'
    return None


def attach_pdf(transport, base_url, key, server_id, parent_key, pdf_bytes, filename='paper.pdf'):
    """Creates a child PDF attachment and uploads its file via _upload_pdf_file(). Best-effort:
    returns (attachment_key_or_None, notice); a failure here never undoes the metadata item that
    was already saved. May raise PaperError from the attachment-create request itself; callers
    are expected to catch it (sync_open()'s _ensure_pdf_attached() does)."""
    attach_fields = {'itemType': 'attachment', 'parentItem': parent_key, 'linkMode': 'imported_file',
                      'title': filename, 'filename': filename, 'contentType': 'application/pdf'}
    resp = _request(transport, 'POST', f'{USER_PREFIX}/items', base_url=base_url,
                     headers={'Zotero-API-Key': key, 'Zotero-Server-ID': server_id,
                              'Zotero-Write-Token': _write_token()}, json_body=[attach_fields])
    payload = resp.json() or {} if resp.status in (200, 201) else {}
    successful = payload.get('successful') or {}
    if not successful:
        return None, f'Could not create the PDF attachment (HTTP {resp.status}).'
    attachment_key = next(iter(successful.values()))['data']['key']
    notice = _upload_pdf_file(transport, base_url, key, server_id, attachment_key, pdf_bytes, filename)
    return attachment_key, (f'PDF saved but {notice}' if notice else None)


def item_link(key):
    return f'zotero://select/library/items/{key}'


# -- Better BibTeX citation keys --------------------------------------------------------------------

def citekey(transport, item_key, base_url=DEFAULT_BASE_URL, library_id=1):
    """Best-effort Better BibTeX citation key for an item; None if BBT is absent or has not
    assigned one yet."""
    ref = f'{library_id}:{item_key}'
    payload = {'jsonrpc': '2.0', 'method': 'item.citationkey', 'params': [[ref]], 'id': 1}
    try:
        resp = _request(transport, 'POST', BBT_PATH, base_url=base_url, json_body=payload)
    except PaperError:
        return None
    if resp.status != 200:
        return None
    data = resp.json() or {}
    return (data.get('result') or {}).get(ref)


# -- local PDF reuse and annotations (feature c) -----------------------------------------------------

def _children(transport, base_url, item_key, deadline=None):
    """(children, status) -- see _paginated_get(). Paginated like any other listing, so an item
    with more than one page of children is never silently truncated."""
    return _paginated_get(transport, base_url, f'{USER_PREFIX}/items/{item_key}/children', {},
                           page_size=200, deadline=deadline)


def local_pdf_path(transport, base_url, item_key, root=None):
    """Path to an already-downloaded PDF attachment's file under <Zotero data dir>/storage, or
    None when no stored attachment exists on this machine (including: the attachment's key or
    filename looks malformed, or the resolved path would escape the storage directory -- both
    treated as "no usable local copy" rather than trusted blindly from the API response). This is
    a pure optimization (skip re-downloading from arXiv), so an interrupted children listing is
    simply treated like an empty one rather than requiring completeness."""
    base = (Path(root) if root else data_dir()).resolve()
    storage_root = base / 'storage'
    children, _status = _children(transport, base_url, item_key)
    for child in children:
        data = child.get('data', {})
        if not (data.get('itemType') == 'attachment' and data.get('contentType') == 'application/pdf'
                and data.get('linkMode') in ('imported_file', 'imported_url')):
            continue
        key, filename = data.get('key'), data.get('filename')
        if not key or not filename or not ZOTERO_KEY_RE.match(key) or os.path.basename(filename) != filename:
            continue
        try:
            candidate = (storage_root / key / filename).resolve()
            candidate.relative_to(storage_root)  # raises ValueError if it escapes storage_root
            if candidate.is_file():
                return candidate
        except (OSError, ValueError):
            continue
    return None


def _find_pdf_attachment(children):
    """The first PDF attachment object's `data` dict among an already-fetched children list, or
    None. This is the deterministic choice of *which* stub to repair when none of them are
    registered -- callers must check _find_registered_pdf_attachment() first, since an item can
    have more than one PDF child and only one of them needing repair must never cause a second,
    redundant attach."""
    for c in children:
        data = c.get('data', {})
        if data.get('itemType') == 'attachment' and data.get('contentType') == 'application/pdf':
            return data
    return None


def _find_registered_pdf_attachment(children):
    """The data dict of the first PDF attachment among `children` that already has a registered
    file (see _attachment_file_registered()), or None if none of them do. An item can have more
    than one PDF attachment (e.g. a leftover unregistered stub alongside a working one); as long
    as at least one is registered, there is nothing to create or repair."""
    for c in children:
        data = c.get('data', {})
        if (data.get('itemType') == 'attachment' and data.get('contentType') == 'application/pdf'
                and _attachment_file_registered(data)):
            return data
    return None


def _attachment_file_registered(data, root=None):
    """Whether a PDF attachment's own item `data` shows it actually has an uploaded file, not
    just that the attachment object exists. Per Zotero's file-upload docs: "After the upload has
    been registered, the attachment item will reflect the new metadata (filename, mtime, md5)"
    -- so a populated `md5` is the attachment itself confirming a file was registered; a stub
    attachment created but never successfully uploaded has no `md5`. Also true when the file is
    already on this machine's disk, via the same key/filename/containment checks as
    local_pdf_path() (a local-only item needs no remote confirmation to be usable)."""
    if data.get('md5'):
        return True
    key, filename = data.get('key'), data.get('filename')
    if not key or not filename or not ZOTERO_KEY_RE.match(key) or os.path.basename(filename) != filename:
        return False
    base = (Path(root) if root else data_dir()).resolve()
    storage_root = base / 'storage'
    try:
        candidate = (storage_root / key / filename).resolve()
        candidate.relative_to(storage_root)
        return candidate.is_file()
    except (OSError, ValueError):
        return False


def item_annotations(transport, base_url, item_key, children=None):
    """Flattened annotations (highlights/notes) from every attachment on item_key, newest
    first. Best-effort: [] when Zotero is unreachable or nothing is annotated. `children`, when
    given, is item_key's already-fetched children list (avoids a duplicate request when a caller
    already needed it, e.g. to look for a PDF attachment)."""
    if children is None:
        children, _status = _children(transport, base_url, item_key)
    notes = []
    for attachment in children:
        if attachment.get('data', {}).get('itemType') != 'attachment':
            continue
        ann_children, _status = _children(transport, base_url, attachment['data']['key'])
        for ann in ann_children:
            data = ann.get('data', {})
            if data.get('itemType') != 'annotation':
                continue
            notes.append({'type': data.get('annotationType'), 'text': data.get('annotationText'),
                          'comment': data.get('annotationComment'), 'color': data.get('annotationColor'),
                          'page_label': data.get('annotationPageLabel'), 'date_modified': data.get('dateModified')})
    notes.sort(key=lambda n: n.get('date_modified') or '', reverse=True)
    return notes


# -- orchestration used by `open` (features b, c, d) -------------------------------------------------

_UNCHECKED = object()


def _pdf_attachment_ready(children):
    """Whether `children` already includes AT LEAST ONE PDF attachment with an actual registered
    file -- i.e. there is nothing for _ensure_pdf_attached() to do, regardless of how many other
    unregistered PDF stubs might also be sitting among the same children."""
    return _find_registered_pdf_attachment(children) is not None


def _ensure_pdf_attached(transport, base_url, write_key, write_server_id, item_key, children, children_status,
                          pdf_bytes_fn):
    """Ensures item_key has a working PDF attachment: creates one if none exists, or repairs --
    re-running the upload steps against ONE existing stub key, never creating a second child --
    when none of its PDF attachments has a registered file yet (see _attachment_file_registered()
    and _find_registered_pdf_attachment()). If even one of several PDF children already has a
    real file, this does nothing: it never "repairs" an unrelated stub sitting alongside a
    perfectly good attachment, which would otherwise leave two usable PDFs behind. Returns a
    notice string, or None on success/nothing-to-do/skipped. Never raises: a PaperError from
    attach_pdf()/_upload_pdf_file() (e.g. Zotero going away mid-upload) is caught here and turned
    into a notice, since a Zotero hiccup must never crash `/paper open`.

    Requires write credentials (pass write_key=None to skip entirely, e.g. an already-matched
    paper with no write grant). Only acts when `children_status` is SCAN_COMPLETE -- an
    interrupted children listing might be hiding an attachment this would otherwise duplicate,
    so "do nothing" is the only safe move until a complete listing says otherwise."""
    if not write_key or pdf_bytes_fn is None or children_status != SCAN_COMPLETE:
        return None
    if _find_registered_pdf_attachment(children) is not None:
        return None
    existing = _find_pdf_attachment(children)  # deterministic: the first (unregistered) stub, if any
    try:
        pdf_bytes, filename = pdf_bytes_fn()
    except (PaperError, OSError) as exc:
        return f'Could not fetch a PDF to attach: {exc}'
    if not pdf_bytes:
        return None
    try:
        if existing is not None:
            notice = _upload_pdf_file(transport, base_url, write_key, write_server_id, existing['key'],
                                       pdf_bytes, filename or existing.get('filename') or 'paper.pdf')
            return f'Could not repair the existing PDF attachment: {notice}' if notice else None
        _, notice = attach_pdf(transport, base_url, write_key, write_server_id, item_key, pdf_bytes,
                                filename=filename or 'paper.pdf')
        return notice
    except PaperError as exc:
        return f'Could not attach a PDF: {exc}'


def sync_open(manifest, *, pdf_bytes_fn=None, transport=None, base_url=DEFAULT_BASE_URL, collection_name='paper',
              existing_match=_UNCHECKED, offline=False):
    """Runs after `open` saves a fresh/forced manifest, and again on every cache-hit open (so a
    paper opened before Zotero was authorized still gets saved once the user authorizes it
    later -- matching makes this idempotent instead of ever duplicating the item). Returns None
    when offline or Zotero is not reachable (so callers can omit the field entirely and leave
    any previously-cached 'zotero' value alone), or a dict describing what happened:
    {'in_library', 'key', 'citekey', 'link', 'created', 'annotations', 'notice'}. Never raises:
    any Zotero-side failure downgrades to a 'notice' string so `open` still succeeds.

    `pdf_bytes_fn`, if given, is a zero-arg callable returning (bytes, filename) for a PDF to
    attach -- called lazily, so a paper whose metadata source (HTML/LaTeX) already covers
    everything needed doesn't pay for a PDF fetch unless an attachment is actually missing. This
    covers both a *new* item (never had a chance to get one) and an already-matched item whose
    earlier attach attempt failed (retried here, against the same item, never duplicated). A
    PaperError/OSError it raises is treated as a best-effort attachment failure.

    `existing_match` lets a caller that already ran find_match() (open_arxiv, to decide whether
    to reuse a local PDF) pass its (match, status) result along, instead of this function
    searching the library again. Absent a match, creating a new item requires status ==
    SCAN_COMPLETE -- a capped/interrupted scan means "no match" was never actually established,
    so this degrades to a notice rather than risking a duplicate."""
    if offline:
        return None
    available, _ = probe(transport, base_url)
    if not available:
        return None
    if existing_match is not _UNCHECKED:
        match, match_status = existing_match
    else:
        match, match_status = find_match(transport, base_url, doi=manifest.get('doi'),
                                          arxiv_id=manifest.get('arxiv_id'), title=manifest.get('title'))
    if match:
        key = match['key']
        children, children_status = _children(transport, base_url, key)
        write_key = write_server_id = None
        if pdf_bytes_fn is not None and children_status == SCAN_COMPLETE and not _pdf_attachment_ready(children):
            # Only bother fetching credentials when an attach/repair attempt is actually on the
            # table (pure, already-fetched-children checks above are free; write_credentials()
            # isn't, and a non-complete listing means _ensure_pdf_attached() will skip anyway).
            write_key, write_server_id = write_credentials(transport, base_url)
        notice = _ensure_pdf_attached(transport, base_url, write_key, write_server_id, key, children,
                                       children_status, pdf_bytes_fn)
        return {'in_library': True, 'created': False, 'key': key, 'citekey': citekey(transport, key, base_url=base_url),
                'link': item_link(key), 'annotations': item_annotations(transport, base_url, key, children=children),
                'notice': notice}
    if match_status != SCAN_COMPLETE:
        return {'in_library': False, 'created': False,
                'notice': 'Could not confirm whether this paper is already in Zotero (the library '
                          f'search was {match_status}); not saving this time.'}
    write_key, write_server_id = write_credentials(transport, base_url)
    if not write_key:
        return {'in_library': False, 'created': False,
                'notice': 'Not authorized to write to Zotero. Run `paper.py zotero authorize` once to enable saving.'}
    try:
        collection_key = ensure_collection(transport, base_url, write_key, write_server_id, collection_name)
        item = create_item(transport, base_url, write_key, write_server_id,
                            build_item_fields(manifest, collection_key=collection_key))
        item_key = item['key']
        notice = _ensure_pdf_attached(transport, base_url, write_key, write_server_id, item_key, [],
                                       SCAN_COMPLETE, pdf_bytes_fn)
        return {'in_library': True, 'created': True, 'key': item_key,
                'citekey': citekey(transport, item_key, base_url=base_url), 'link': item_link(item_key),
                'annotations': [], 'notice': notice}
    except PaperError as exc:
        return {'in_library': False, 'created': False, 'notice': f'Could not save to Zotero: {exc}'}
