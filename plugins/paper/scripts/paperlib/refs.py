"""Parse the PAPER/REF argument: arXiv id/URL, DOI, or local PDF path."""
import re
from pathlib import Path

from .core import PaperError

ARXIV_NEW = re.compile(r'^(\d{4}\.\d{4,5})(?:v(\d+))?$')
ARXIV_OLD = re.compile(r'^([a-z][a-z\-]*(?:\.[A-Za-z]{2})?)/(\d{7})(?:v(\d+))?$', re.IGNORECASE)
DOI_RE = re.compile(r'^10\.\d{4,9}/\S+$')


def arxiv_paper_id(arxiv_id):
    return arxiv_id.replace('/', '_')


def _arxiv_result(ident, raw):
    ident = ident.strip().rstrip('/')
    m = ARXIV_NEW.match(ident)
    if m:
        return {'kind': 'arxiv', 'arxiv_id': m.group(1), 'version': int(m.group(2)) if m.group(2) else None, 'raw': raw}
    m = ARXIV_OLD.match(ident)
    if m:
        base = f'{m.group(1)}/{m.group(2)}'
        return {'kind': 'arxiv', 'arxiv_id': base, 'version': int(m.group(3)) if m.group(3) else None, 'raw': raw}
    raise PaperError('BAD_REF', f'Could not parse arXiv identifier: {ident}', 'Use a YYMM.NNNNN or archive/NNNNNNN id.')


def parse_ref(ref):
    ref = ref.strip()
    m = re.match(r'^(?:https?://)?(?:www\.)?arxiv\.org/(abs|pdf|html)/([^?#]+?)(\.pdf)?/?$', ref, re.IGNORECASE)
    if m:
        return _arxiv_result(m.group(2), ref)
    m = re.match(r'^(?:https?://)?(?:dx\.|www\.)?doi\.org/(10\..+)$', ref, re.IGNORECASE)
    if m:
        return {'kind': 'doi', 'doi': m.group(1), 'raw': ref}
    if ref.lower().startswith('arxiv:'):
        return _arxiv_result(ref[6:], ref)
    if ARXIV_NEW.match(ref) or ARXIV_OLD.match(ref):
        return _arxiv_result(ref, ref)
    if DOI_RE.match(ref):
        return {'kind': 'doi', 'doi': ref, 'raw': ref}
    path = Path(ref).expanduser()
    if path.is_file() or path.suffix.lower() == '.pdf':
        return {'kind': 'path', 'path': str(path), 'raw': ref}
    raise PaperError('BAD_REF', f'Could not parse paper reference: {ref}',
                      'Use an arXiv id/URL, a DOI, or a local PDF path.')
