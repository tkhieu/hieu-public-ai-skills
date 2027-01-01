"""Crossref REST API: DOI metadata, references and search."""
from urllib.parse import quote

from .. import net
from ..core import PaperError, cc_license_name


def _license(item):
    entries = item.get('license') or []
    if not entries:
        return None
    url = entries[0].get('URL')
    if not url:
        return None
    return {'url': url, 'name': cc_license_name(url) or url}


def _authors(item):
    names = []
    for a in item.get('author') or []:
        name = ' '.join(x for x in (a.get('given'), a.get('family')) if x)
        if name:
            names.append(name)
    return names


def _year(item):
    for key in ('published-print', 'published-online', 'published', 'issued'):
        parts = (item.get(key) or {}).get('date-parts')
        if parts and parts[0]:
            return parts[0][0]
    return None


def _to_result(item):
    doi = item.get('DOI')
    return {'source': 'crossref', 'title': (item.get('title') or [None])[0], 'authors': _authors(item),
            'year': _year(item), 'abstract': item.get('abstract'), 'arxiv_id': None, 'doi': doi,
            'url': item.get('URL') or (f'https://doi.org/{doi}' if doi else None),
            'citations': item.get('is-referenced-by-count'), 'license': _license(item)}


def _mailto(email):
    return f'&mailto={quote(email)}' if email else ''


def metadata(doi, transport=None, email=None, offline=False):
    url = f'https://api.crossref.org/works/{quote(doi, safe="")}?{_mailto(email)[1:]}'
    try:
        resp = net.fetch(url, transport=transport, email=email, offline=offline)
    except PaperError as exc:
        if exc.code == 'NETWORK_ERROR' and '404' in str(exc):
            raise PaperError('PAPER_NOT_FOUND', f'DOI not found: {doi}', 'Check the DOI.') from exc
        raise
    return _to_result(resp.json()['message'])


def references(doi, limit=20, transport=None, email=None, offline=False):
    url = f'https://api.crossref.org/works/{quote(doi, safe="")}?{_mailto(email)[1:]}'
    resp = net.fetch(url, transport=transport, email=email, offline=offline)
    refs = resp.json()['message'].get('reference', [])[:limit]
    items = []
    for ref in refs:
        ref_doi = ref.get('DOI')
        items.append({'source': 'crossref', 'title': ref.get('article-title') or ref.get('volume-title'),
                       'authors': [ref['author']] if ref.get('author') else [], 'year': ref.get('year'),
                       'abstract': None, 'arxiv_id': None, 'doi': ref_doi,
                       'url': f'https://doi.org/{ref_doi}' if ref_doi else None, 'citations': None})
    return items


def search(query, limit=10, transport=None, email=None, offline=False):
    url = f'https://api.crossref.org/works?query={quote(query)}&rows={limit}{_mailto(email)}'
    resp = net.fetch(url, transport=transport, email=email, offline=offline)
    items = resp.json()['message'].get('items', [])
    return [_to_result(item) for item in items]
