"""bioRxiv/medRxiv details API (DOI::10.1101/... preprints). No free-text search exists."""
from urllib.parse import quote

from .. import net
from ..core import PaperError, cc_license_name

BIORXIV_LICENSE_URLS = {
    'cc_by': 'https://creativecommons.org/licenses/by/4.0/',
    'cc_by_nc': 'https://creativecommons.org/licenses/by-nc/4.0/',
    'cc_by_nd': 'https://creativecommons.org/licenses/by-nd/4.0/',
    'cc_by_sa': 'https://creativecommons.org/licenses/by-sa/4.0/',
    'cc_by_nc_nd': 'https://creativecommons.org/licenses/by-nc-nd/4.0/',
    'cc_by_nc_sa': 'https://creativecommons.org/licenses/by-nc-sa/4.0/',
    'cc0': 'https://creativecommons.org/publicdomain/zero/1.0/',
}


def normalize_license(code):
    """bioRxiv's API returns a short code ('cc_by', 'cc_no', ...), not a URL. Normalize to
    {url, name} like every other source; an unrecognized code keeps its string as `name`."""
    if not code:
        return None
    key = str(code).strip().lower().replace('-', '_')
    url = BIORXIV_LICENSE_URLS.get(key)
    if url:
        return {'url': url, 'name': cc_license_name(url)}
    return {'url': None, 'name': str(code)}


def details(doi, server='biorxiv', transport=None, email=None, offline=False):
    url = f'https://api.biorxiv.org/details/{server}/{quote(doi, safe="")}'
    resp = net.fetch(url, transport=transport, email=email, offline=offline)
    collection = resp.json().get('collection') or []
    if not collection:
        raise PaperError('PAPER_NOT_FOUND', f'bioRxiv/medRxiv DOI not found: {doi}', 'Check the DOI.')
    item = collection[-1]
    authors = [a.strip() for a in (item.get('authors') or '').split(';') if a.strip()]
    year = int(item['date'][:4]) if item.get('date') else None
    item_doi = item.get('doi') or doi
    return {'source': item.get('server') or server, 'title': item.get('title'), 'authors': authors, 'year': year,
            'abstract': item.get('abstract'), 'arxiv_id': None, 'doi': item_doi,
            'url': f'https://doi.org/{item_doi}', 'citations': None,
            'license': normalize_license(item.get('license')), 'version': item.get('version')}


def is_applicable(query):
    """bioRxiv has no free-text search API; only a DOI-shaped query can resolve to a result."""
    return '10.1101/' in query.lower()


def search(query, limit=10, transport=None, email=None, offline=False):
    if not is_applicable(query):
        return []
    return [details(query, transport=transport, email=email, offline=offline)][:limit]
