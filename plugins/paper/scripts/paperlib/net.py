"""HTTP fetching with an injectable transport, per-host throttling and retries."""
import contextlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from .core import PaperError, atomic_write_json, read_json

ARXIV_HOST_RE = re.compile(r'^([a-z0-9-]+\.)*arxiv\.org$', re.IGNORECASE)


def host_allowed(url, allowed_hosts):
    if allowed_hosts is None:
        return True
    parsed = urlparse(url)
    return parsed.scheme == 'https' and bool(allowed_hosts.match(parsed.hostname or ''))


class _RestrictedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuses to follow a redirect to a host outside allowed_hosts."""

    def __init__(self, allowed_hosts):
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not host_allowed(newurl, self.allowed_hosts):
            raise urllib.error.URLError(f'refused redirect to disallowed host: {newurl}')
        return super().redirect_request(req, fp, code, msg, headers, newurl)

try:
    import fcntl
except ImportError:  # non-POSIX platforms: fall back to no cross-process locking
    fcntl = None

# arxiv.org and export.arxiv.org share one bucket: arXiv's ToS caps the pair at
# 1 request / 3s and 1 connection at a time, regardless of which subdomain is hit.
THROTTLE_KEYS = {
    'arxiv.org': 'arxiv', 'export.arxiv.org': 'arxiv',
    'api.semanticscholar.org': 'semanticscholar',
    'api.crossref.org': 'crossref',
    'api.biorxiv.org': 'biorxiv',
}
THROTTLE_SECONDS = {'arxiv': 3.1, 'semanticscholar': 1.1, 'crossref': 0.25, 'biorxiv': 0.25}


def throttle_path():
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'paper-plugin' / 'throttle.json'


def throttle_key(host):
    return THROTTLE_KEYS.get(host)


def wait_for_host(host, now=None):
    """Sleep until THROTTLE_SECONDS[key] has elapsed since the last request sharing host's
    throttle key, persisting the last-request timestamp across processes. Callers that also
    need the single-connection guarantee must hold throttle_lock(host) around this call."""
    if os.environ.get('PAPER_NO_THROTTLE'):
        return
    key = throttle_key(host)
    if not key:
        return
    delay = THROTTLE_SECONDS[key]
    path = throttle_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    state = read_json(path, {}) or {}
    last = state.get(key, 0)
    current = now if now is not None else time.time()
    wait = delay - (current - last)
    if wait > 0:
        time.sleep(wait)
        current = time.time()
    state[key] = current
    atomic_write_json(path, state)


@contextlib.contextmanager
def _file_lock():
    """A blocking, cross-process exclusive lock on a file next to throttle.json.
    No-ops when fcntl is unavailable (e.g. non-POSIX platforms)."""
    if fcntl is None:
        yield
        return
    path = throttle_path().with_suffix('.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextlib.contextmanager
def throttle_lock(host):
    """Hold the cross-process lock only for hosts with a throttle key, so concurrent
    processes serialize on wait+request and keep arXiv's 1-connection-at-a-time rule."""
    if not throttle_key(host) or os.environ.get('PAPER_NO_THROTTLE'):
        yield
        return
    with _file_lock():
        yield


class Response:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers or {}, body or b''

    def text(self):
        return self.body.decode('utf-8', errors='replace')

    def json(self):
        return json.loads(self.text())


MAX_DOCUMENT_BYTES = 50 * 1024 * 1024  # source archives and PDFs
MAX_ASSET_BYTES = 10 * 1024 * 1024  # HTML pages and individual images


def _read_capped(fileobj, max_bytes, url):
    if not max_bytes:
        return fileobj.read()
    chunks, total = [], 0
    while True:
        chunk = fileobj.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise PaperError('EXTRACTION_FAILED', f'Response for {url} exceeded {max_bytes} bytes.',
                              'The source is unusually large; try a different fetch path or a local file.')
        chunks.append(chunk)
    return b''.join(chunks)


class UrllibTransport:
    def request(self, url, headers=None, timeout=20, max_bytes=None, allowed_hosts=None):
        req = urllib.request.Request(url, headers=headers or {})
        opener = (urllib.request.build_opener(_RestrictedRedirectHandler(allowed_hosts))
                  if allowed_hosts is not None else urllib.request.urlopen)
        try:
            opened = opener.open(req, timeout=timeout) if allowed_hosts is not None else opener(req, timeout=timeout)
            with opened as resp:
                return Response(resp.status, dict(resp.headers), _read_capped(resp, max_bytes, url))
        except urllib.error.HTTPError as exc:
            return Response(exc.code, dict(exc.headers or {}), _read_capped(exc, max_bytes, url))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PaperError('NETWORK_ERROR', f'Could not reach {url}: {exc}',
                              'check connection / Cowork egress') from exc


class FixtureTransport:
    """Serves canned responses for tests. mapping[url] may be a single (status, data) tuple /
    bytes / str / Path, or a list of such entries consumed one per call (last one repeats)."""

    def __init__(self, mapping=None, directory=None):
        self.mapping = dict(mapping or {})
        self.directory = Path(directory) if directory else None
        self.calls = []

    def _lookup(self, url):
        if url in self.mapping:
            return self.mapping[url]
        for prefix, value in self.mapping.items():
            if url.startswith(prefix):
                return value
        if self.directory is not None:
            index = read_json(self.directory / 'index.json', {}) or {}
            for prefix, relpath in index.items():
                if url == prefix or url.startswith(prefix):
                    return self.directory / relpath
        return None

    def request(self, url, headers=None, timeout=20, max_bytes=None, allowed_hosts=None):
        self.calls.append(url)
        if not host_allowed(url, allowed_hosts):
            raise PaperError('NETWORK_ERROR', f'Refused to fetch disallowed host: {url}',
                              'Only allowed hosts are fetched for this request.')
        entry = self._lookup(url)
        if entry is None:
            raise PaperError('NETWORK_ERROR', f'No fixture for {url}', 'check connection / Cowork egress')
        if isinstance(entry, list):
            count = sum(1 for c in self.calls if c == url)
            chosen = entry[min(count - 1, len(entry) - 1)]
        else:
            chosen = entry
        status, data = chosen if isinstance(chosen, tuple) else (200, chosen)
        if isinstance(data, Path):
            data = data.read_bytes()
        elif isinstance(data, str):
            data = data.encode()
        if max_bytes and data and len(data) > max_bytes:
            raise PaperError('EXTRACTION_FAILED', f'Response for {url} exceeded {max_bytes} bytes.',
                              'The source is unusually large; try a different fetch path or a local file.')
        return Response(status, {}, data)


DEFAULT_TRANSPORT = None  # tests patch this to inject a FixtureTransport across the whole call graph


def env_fixture_transport():
    directory = os.environ.get('PAPER_TRANSPORT_FIXTURES')
    return FixtureTransport(directory=directory) if directory else None


def user_agent(email=None):
    base = 'paper-plugin/1.0'
    return f'{base} (+mailto:{email})' if email else base


def fetch(url, transport=None, email=None, headers=None, offline=False, retries=3, max_bytes=None,
          allowed_hosts=None):
    if offline:
        raise PaperError('NETWORK_ERROR', f'Offline: cannot fetch {url}', 'Remove --offline or use the cache.')
    if not host_allowed(url, allowed_hosts):
        raise PaperError('NETWORK_ERROR', f'Refused to fetch disallowed host: {url}',
                          'Only allowed hosts are fetched for this request.')
    transport = transport or DEFAULT_TRANSPORT or env_fixture_transport() or UrllibTransport()
    host = urlparse(url).netloc
    merged = {'User-Agent': user_agent(email)}
    merged.update(headers or {})
    attempt = 0
    while True:
        attempt += 1
        # Hold the lock around wait+request together, every attempt (including retries), so a
        # concurrent process never starts its own request while this one is mid-flight.
        with throttle_lock(host):
            wait_for_host(host)
            try:
                resp = transport.request(url, headers=merged, max_bytes=max_bytes, allowed_hosts=allowed_hosts)
            except PaperError:
                raise
            except (OSError, TimeoutError) as exc:
                raise PaperError('NETWORK_ERROR', f'Could not reach {url}: {exc}',
                                  'check connection / Cowork egress') from exc
        if resp.status in (429, 503) and attempt < retries:
            time.sleep(min(2 ** attempt, 8))
            continue
        if resp.status == 429:
            raise PaperError('RATE_LIMITED', f'Rate limited by {host}', 'Wait and retry later.')
        if resp.status >= 400:
            raise PaperError('NETWORK_ERROR', f'{host} returned HTTP {resp.status}', 'check connection / Cowork egress')
        return resp
