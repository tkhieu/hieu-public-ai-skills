"""arXiv Atom API, HTML, e-print and PDF fetching."""
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote

from .. import net
from ..core import PaperError, cc_license_name

ATOM_NS = {'a': 'http://www.w3.org/2005/Atom', 'arxiv': 'http://arxiv.org/schemas/atom'}


def _text(node, path):
    el = node.find(path, ATOM_NS)
    return ' '.join(el.text.split()) if el is not None and el.text else None


def _parse_entry(entry):
    raw_id = _text(entry, 'a:id') or ''
    ident = raw_id.rsplit('/', 1)[-1]
    m = re.match(r'^(.+?)v(\d+)$', ident)
    arxiv_id, version = (m.group(1), int(m.group(2))) if m else (ident, None)
    comment = _text(entry, 'arxiv:comment')
    journal_ref = _text(entry, 'arxiv:journal_ref')
    doi_el = entry.find('arxiv:doi', ATOM_NS)
    doi = doi_el.text.strip() if doi_el is not None and doi_el.text else None
    primary_el = entry.find('arxiv:primary_category', ATOM_NS)
    primary_category = primary_el.get('term') if primary_el is not None else None
    categories = [c.get('term') for c in entry.findall('a:category', ATOM_NS) if c.get('term')]
    authors = []
    for a in entry.findall('a:author', ATOM_NS):
        name_el = a.find('a:name', ATOM_NS)
        if name_el is not None and name_el.text:
            authors.append(name_el.text.strip())
    pdf_url = None
    for link in entry.findall('a:link', ATOM_NS):
        if link.get('title') == 'pdf' or link.get('type') == 'application/pdf':
            pdf_url = link.get('href')
    title = _text(entry, 'a:title')
    summary = _text(entry, 'a:summary')
    published = _text(entry, 'a:published')
    updated = _text(entry, 'a:updated')
    combined = f'{comment or ""} {summary or ""}'.casefold()
    withdrawn = 'withdrawn' in combined
    withdrawn_reason = comment if withdrawn else None
    if withdrawn and not withdrawn_reason:
        withdrawn_reason = (summary or '')[:200] or None
    return {'arxiv_id': arxiv_id, 'version': version, 'title': title, 'summary': summary,
            'authors': authors, 'published': published, 'updated': updated,
            'categories': categories, 'primary_category': primary_category,
            'comment': comment, 'journal_ref': journal_ref, 'doi': doi, 'pdf_url': pdf_url,
            'withdrawn': withdrawn, 'withdrawn_reason': withdrawn_reason}


def parse_atom(xml_text):
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise PaperError('EXTRACTION_FAILED', f'Could not parse arXiv Atom feed: {exc}') from exc
    return [_parse_entry(e) for e in root.findall('a:entry', ATOM_NS)]


def fetch_metadata(arxiv_id, version=None, transport=None, email=None, offline=False):
    ident = arxiv_id if version is None else f'{arxiv_id}v{version}'
    url = f'https://export.arxiv.org/api/query?id_list={quote(ident)}'
    resp = net.fetch(url, transport=transport, email=email, offline=offline)
    entries = parse_atom(resp.text())
    if not entries:
        raise PaperError('PAPER_NOT_FOUND', f'arXiv id not found: {arxiv_id}', 'Check the id and try again.')
    return entries[0]


LICENSE_RE = re.compile(r'<div class="abs-license"><a href="([^"]+)"')


def abs_url(arxiv_id, version=None):
    ident = arxiv_id if version is None else f'{arxiv_id}v{version}'
    return f'https://arxiv.org/abs/{ident}'


def license_short_name(url):
    if not url:
        return None
    cc_name = cc_license_name(url)
    if cc_name:
        return cc_name
    if 'nonexclusive-distrib' in url:
        return 'arXiv non-exclusive'
    return url


def fetch_license(arxiv_id, version=None, transport=None, email=None, offline=False):
    """Best-effort license lookup from the abs page; returns (url, short_name) or (None, None)."""
    try:
        resp = net.fetch(abs_url(arxiv_id, version), transport=transport, email=email, offline=offline)
    except PaperError:
        return None, None
    m = LICENSE_RE.search(resp.text())
    if not m:
        return None, None
    url = m.group(1)
    return url, license_short_name(url)


def html_url(arxiv_id, version=None):
    ident = arxiv_id if version is None else f'{arxiv_id}v{version}'
    return f'https://arxiv.org/html/{ident}'


def eprint_url(arxiv_id, version=None):
    ident = arxiv_id if version is None else f'{arxiv_id}v{version}'
    return f'https://arxiv.org/e-print/{ident}'


def pdf_url(arxiv_id, version=None):
    ident = arxiv_id if version is None else f'{arxiv_id}v{version}'
    return f'https://arxiv.org/pdf/{ident}'


def fetch_html(arxiv_id, version=None, transport=None, email=None, offline=False):
    resp = net.fetch(html_url(arxiv_id, version), transport=transport, email=email, offline=offline,
                      max_bytes=net.MAX_ASSET_BYTES)
    return resp.text()


def fetch_eprint(arxiv_id, version=None, transport=None, email=None, offline=False):
    resp = net.fetch(eprint_url(arxiv_id, version), transport=transport, email=email, offline=offline,
                      max_bytes=net.MAX_DOCUMENT_BYTES)
    return resp.body


def fetch_pdf(arxiv_id, version=None, transport=None, email=None, offline=False, url=None):
    resp = net.fetch(url or pdf_url(arxiv_id, version), transport=transport, email=email, offline=offline,
                      max_bytes=net.MAX_DOCUMENT_BYTES)
    return resp.body


def search(query, limit=10, since=None, transport=None, email=None, offline=False):
    params = f'search_query={quote("all:" + query)}&start=0&max_results={max(limit, 1)}&sortBy=relevance&sortOrder=descending'
    url = f'https://export.arxiv.org/api/query?{params}'
    resp = net.fetch(url, transport=transport, email=email, offline=offline)
    results = []
    for e in parse_atom(resp.text()):
        year = int(e['published'][:4]) if e.get('published') else None
        if since and year and year < since:
            continue
        results.append({'source': 'arxiv', 'title': e['title'], 'authors': e['authors'], 'year': year,
                         'abstract': e['summary'], 'arxiv_id': e['arxiv_id'], 'doi': e.get('doi'),
                         'url': f"https://arxiv.org/abs/{e['arxiv_id']}", 'citations': None})
    return results[:limit]
