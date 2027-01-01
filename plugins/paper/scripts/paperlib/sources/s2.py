"""Semantic Scholar Graph API: lookup, references, citations, recommendations, search."""
import os
from urllib.parse import quote

from .. import net
from ..core import PaperError

FIELDS = 'title,authors,year,abstract,externalIds,citationCount,venue'


def _headers():
    key = os.environ.get('S2_API_KEY')
    return {'x-api-key': key} if key else {}


def _authors(data):
    return [a.get('name') for a in (data.get('authors') or []) if a.get('name')]


def _to_result(data):
    external = data.get('externalIds') or {}
    arxiv_id = external.get('ArXiv')
    doi = external.get('DOI')
    return {'source': 's2', 'title': data.get('title'), 'authors': _authors(data), 'year': data.get('year'),
            'abstract': data.get('abstract'), 'arxiv_id': arxiv_id, 'doi': doi,
            'url': data.get('url') or (f'https://arxiv.org/abs/{arxiv_id}' if arxiv_id else None),
            'citations': data.get('citationCount')}


def _request(url, transport=None, email=None, offline=False):
    try:
        resp = net.fetch(url, transport=transport, email=email, offline=offline, headers=_headers())
    except PaperError as exc:
        if exc.code == 'NETWORK_ERROR' and '404' in str(exc):
            return None
        raise
    return resp.json()


def lookup_by_arxiv(arxiv_id, transport=None, email=None, offline=False):
    url = f'https://api.semanticscholar.org/graph/v1/paper/arXiv:{quote(arxiv_id)}?fields={FIELDS}'
    data = _request(url, transport, email, offline)
    return _to_result(data) if data else None


def _paper_key(arxiv_id=None, doi=None):
    if arxiv_id:
        return f'arXiv:{arxiv_id}'
    if doi:
        return f'DOI:{doi}'
    raise PaperError('BAD_ARGS', 'Semantic Scholar lookup needs an arXiv id or DOI.')


def related(kind, arxiv_id=None, doi=None, limit=20, transport=None, email=None, offline=False):
    key = _paper_key(arxiv_id, doi)
    if kind == 'recommended':
        url = f'https://api.semanticscholar.org/recommendations/v1/papers/forpaper/{quote(key)}?fields={FIELDS}&limit={limit}'
        data = _request(url, transport, email, offline)
        items = (data or {}).get('recommendedPapers', [])
        return [_to_result(item) for item in items]
    endpoint = 'references' if kind == 'references' else 'citations'
    url = f'https://api.semanticscholar.org/graph/v1/paper/{quote(key)}/{endpoint}?fields={FIELDS}&limit={limit}'
    data = _request(url, transport, email, offline)
    items = (data or {}).get('data', [])
    node_key = 'citedPaper' if kind == 'references' else 'citingPaper'
    return [_to_result(item[node_key]) for item in items if item.get(node_key)]


def search(query, limit=10, transport=None, email=None, offline=False):
    url = f'https://api.semanticscholar.org/graph/v1/paper/search?query={quote(query)}&limit={limit}&fields={FIELDS}'
    data = _request(url, transport, email, offline)
    return [_to_result(item) for item in (data or {}).get('data', [])]
