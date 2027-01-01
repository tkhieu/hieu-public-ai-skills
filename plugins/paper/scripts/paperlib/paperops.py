"""Paper open/fetch orchestration: arXiv HTML -> LaTeX -> PDF chain, DOI and local PDF ingestion."""
import hashlib
import re
import time
from pathlib import Path

from . import net
from . import vault as vault_mod
from .content import html as content_html
from .content import latex as content_latex
from .content import pdf as content_pdf
from .core import PaperError, atomic_write, atomic_write_json, est_tokens, safe_name
from . import figures as figures_mod
from . import zotero as zotero_mod
from .figures import RASTER_EXTS, save_asset, save_table_markdown
from .refs import arxiv_paper_id
from .sources import arxiv as arxiv_src
from .sources import biorxiv as biorxiv_src
from .sources import crossref as crossref_src

SUMMARY_FIELDS = ('paper_id', 'paper_dir', 'title', 'authors', 'year', 'arxiv_id', 'version', 'doi',
                   'license', 'withdrawn', 'source_used', 'warnings', 'zotero')
ARXIV_IN_TEXT_RE = re.compile(r'arXiv:\s*(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?', re.IGNORECASE)


def _summary(manifest):
    out = {k: manifest.get(k) for k in SUMMARY_FIELDS}
    items = manifest.get('figures', [])
    out['sections'] = len(manifest.get('sections_index', []))
    out['figures'] = sum(1 for i in items if i['kind'] == 'figure')
    out['tables'] = sum(1 for i in items if i['kind'] == 'table')
    out['paper_id'] = manifest['paper_id']
    out['paper_dir'] = manifest['paper_dir']
    return out


def _find_by_paper_id(vault, paper_id):
    return next((m for m in vault_mod.manifests(vault) if m['paper_id'] == paper_id), None)


def _resync_cached_zotero(existing, *, pdf_bytes_fn=None, offline=False):
    """Re-runs the Zotero sync for an already-cached manifest returned without --force, so a
    paper opened before the user ran `zotero authorize` (or before Zotero was even running)
    still gets saved once they do. sync_open() is idempotent (it matches an already-created item
    rather than recreating it), and returns None when Zotero is offline/unreachable -- in which
    case the manifest's existing 'zotero' value (if any) is left untouched rather than erased."""
    result = zotero_mod.sync_open(existing, pdf_bytes_fn=pdf_bytes_fn, offline=offline)
    if result is not None:
        existing['zotero'] = result
        vault_mod.save_manifest(Path(existing['paper_dir']), existing)
    return _summary(existing)


def _cached_pdf_bytes_fn(path):
    """A pdf_bytes_fn for sync_open() that reads an already-on-disk PDF; filesystem errors are
    reported back to sync_open() as a best-effort attachment failure, never raised."""
    def fn():
        return Path(path).read_bytes(), Path(path).name
    return fn


def _arxiv_pdf_bytes_fn(cache_dir, arxiv_id, version, *, transport, email, offline):
    """A pdf_bytes_fn for sync_open(): reuses an already-cached PDF (from this open's own
    PDF-tier fallback, or a Zotero copy already written there), else fetches the arXiv PDF fresh
    -- independent of whether HTML/LaTeX extraction was what actually built this paper's
    content, so a Zotero item isn't silently left without a PDF just because HTML worked."""
    def fn():
        cached = Path(cache_dir) / 'raw' / 'paper.pdf'
        if cached.is_file():
            return cached.read_bytes(), 'paper.pdf'
        return arxiv_src.fetch_pdf(arxiv_id, version, transport=transport, email=email, offline=offline), 'paper.pdf'
    return fn


def paper_dir_for(vault, paper_id, year, title, existing_dir=None):
    if existing_dir:
        return Path(existing_dir)
    short = safe_name(title or 'Untitled')
    if len(short) > 60:
        cut = short.rfind(' ', 0, 60)
        short = (short[:cut] if cut > 20 else short[:60]).rstrip()
    base_name = f'{year} {short}'.strip() if year else short
    base_dir = Path(vault) / 'Papers' / base_name
    existing = vault_mod.read_json(base_dir / '.paper' / 'manifest.json')
    if existing is None or existing.get('paper_id') == paper_id:
        return base_dir
    return Path(vault) / 'Papers' / f'{base_name} ({paper_id})'


def _write_sections(cache_dir, sections):
    index = []
    for s in sections:
        path = Path(cache_dir) / 'sections' / f"{s['id'].replace('/', '_')}.md"
        atomic_write(path, s['markdown'])
        index.append({'id': s['id'], 'n': s['n'], 'title': s['title'], 'level': s['level'], 'kind': s['kind'],
                       'chars': s['chars'], 'est_tokens': est_tokens(s['markdown']), 'path': str(path)})
    return index


def _materialize_figures(vault, paper_dir, figures, tables, source_used, *, transport=None, email=None,
                          offline=False, latex_base_dir=None, latex_root=None, tmp_dir=None):
    warnings, items = [], []
    for f in figures:
        original_bytes, original_ext, png_bytes = None, None, None
        if source_used == 'pdf':
            original_bytes, original_ext = f.get('image_bytes'), 'png'
        elif source_used == 'html' and f.get('src'):
            try:
                resp = net.fetch(f['src'], transport=transport, email=email, offline=offline,
                                  max_bytes=net.MAX_ASSET_BYTES, allowed_hosts=net.ARXIV_HOST_RE)
                original_bytes = resp.body
                original_ext = Path(f['src'].split('?')[0]).suffix.lstrip('.').lower() or 'png'
                if original_ext not in RASTER_EXTS:
                    png_bytes, warn = figures_mod.rasterize(original_bytes, original_ext)
                    if warn:
                        warnings.append(f"Figure {f['number']}: {warn}")
            except PaperError as exc:
                warnings.append(f"Figure {f['number']} image fetch failed: {exc}")
        elif source_used == 'latex' and f.get('src'):
            src_path = (content_latex.resolve_asset_path(latex_base_dir, f['src'], root=latex_root)
                        if latex_base_dir else None)
            if src_path:
                original_bytes = src_path.read_bytes()
                original_ext = src_path.suffix.lstrip('.').lower()
                if original_ext not in RASTER_EXTS:
                    rendered, rendered_ext, warn = content_latex.render_image_asset(src_path, tmp_dir=tmp_dir)
                    png_bytes = rendered if rendered_ext == 'png' else None
                    if warn:
                        warnings.append(f"Figure {f['number']}: {warn}")
            else:
                warnings.append(f"Figure {f['number']}: asset not found ({f['src']}).")
        image_path = image_original_path = width = height = None
        if original_bytes:
            image_path, image_original_path, width, height = save_asset(
                vault, paper_dir, 'figure', f['number'], original_bytes, original_ext, png_bytes)
        items.append({'id': f"F{f['number']}", 'kind': 'figure', 'number': f['number'], 'caption': f.get('caption'),
                      'section': f.get('section'), 'page': f.get('page'), 'image': image_path,
                      'image_original': image_original_path, 'table_md': None,
                      'origin': f.get('origin') or source_used, 'width': width, 'height': height})
    for t in tables:
        markdown = t.get('markdown')
        table_md_path = save_table_markdown(vault, paper_dir, t['number'], markdown) if markdown else None
        data = t.get('image_bytes')
        image_path = image_original_path = None
        if data:
            image_path, image_original_path, _, _ = save_asset(vault, paper_dir, 'table', t['number'], data, 'png')
        items.append({'id': f"T{t['number']}", 'kind': 'table', 'number': t['number'], 'caption': t.get('caption'),
                      'section': t.get('section'), 'page': t.get('page'), 'image': image_path,
                      'image_original': image_original_path, 'table_md': table_md_path, 'origin': source_used,
                      'width': None, 'height': None})
    return items, warnings


def _metadata_details(metadata):
    """The available-metadata payload for a NO_CONTENT error's `details` field, so the skill
    can still show the user a title/authors/year/abstract even when no full text was fetched."""
    return {'title': metadata.get('title'), 'authors': metadata.get('authors'),
            'year': _year(metadata.get('published')), 'abstract': metadata.get('summary'),
            'withdrawn_reason': metadata.get('withdrawn_reason')}


def _resolve_withdrawn(arxiv_id, metadata, requested_version, transport, email, offline):
    if not metadata.get('withdrawn'):
        return metadata, []
    warnings = [f"{arxiv_id}v{metadata.get('version')} is withdrawn: {metadata.get('withdrawn_reason') or ''}".strip()]
    latest_version = metadata.get('version') or requested_version
    for v in range(max((latest_version or 1) - 1, 0), 0, -1):
        candidate = arxiv_src.fetch_metadata(arxiv_id, version=v, transport=transport, email=email, offline=offline)
        if not candidate.get('withdrawn'):
            warnings.append(f'Using the last non-withdrawn version: v{v}.')
            return candidate, warnings
    raise PaperError('NO_CONTENT', f'{arxiv_id} is withdrawn with no earlier content.', '; '.join(warnings),
                      details=_metadata_details(metadata))


def _fetch_arxiv_content(arxiv_id, version, cache_dir, *, transport, email, offline, long_edge=1500,
                          local_pdf_bytes=None):
    """Try HTML, then LaTeX source, then PDF.
    Returns (source_used, parsed, latex_base_dir, latex_root, backend, extra_warnings).
    When local_pdf_bytes is given (an attachment already downloaded into Zotero), the PDF tier
    uses it instead of fetching arxiv_src.pdf_url again."""
    warnings = []
    try:
        html_text = arxiv_src.fetch_html(arxiv_id, version, transport=transport, email=email, offline=offline)
        parsed = content_html.extract(html_text, base_url=arxiv_src.html_url(arxiv_id, version))
        if parsed['sections']:
            atomic_write(Path(cache_dir) / 'raw' / 'source.html', html_text)
            return 'html', parsed, None, None, None, warnings
        warnings.append('HTML had no extractable sections.')
    except PaperError as exc:
        warnings.append(f'HTML fetch failed: {exc}')

    try:
        data = arxiv_src.fetch_eprint(arxiv_id, version, transport=transport, email=email, offline=offline)
        extract_dir = Path(cache_dir) / 'raw' / 'source'
        files = content_latex.extract_archive(data, extract_dir)
        main = content_latex.find_main_tex(files)
        if main is not None:
            tex_text = content_latex.inline_inputs(main, root=extract_dir)
            parsed = content_latex.extract(tex_text)
            if parsed['sections']:
                return 'latex', parsed, main.parent, extract_dir, None, warnings
            warnings.append('LaTeX source had no recognizable sections.')
        else:
            warnings.append('LaTeX source had no main .tex file.')
    except PaperError as exc:
        warnings.append(f'LaTeX fetch failed: {exc}')

    try:
        pdf_bytes = local_pdf_bytes if local_pdf_bytes is not None else arxiv_src.fetch_pdf(
            arxiv_id, version, transport=transport, email=email, offline=offline)
        pdf_path = Path(cache_dir) / 'raw' / 'paper.pdf'
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        pdf_path.write_bytes(pdf_bytes)
        parsed = content_pdf.extract(pdf_path, long_edge)
        warnings.extend(parsed['warnings'])
        return 'pdf', parsed, None, None, parsed['backend'], warnings
    except PaperError as exc:
        warnings.append(f'PDF fetch failed: {exc}')

    raise PaperError('NO_CONTENT', f'Could not extract content for {arxiv_id} via HTML, LaTeX, or PDF.',
                      '; '.join(warnings)[-500:])


def open_arxiv(vault, ref, *, force=False, title_override=None, transport=None, email=None, offline=False):
    arxiv_id = ref['arxiv_id']
    paper_id = arxiv_paper_id(arxiv_id)
    existing = _find_by_paper_id(vault, paper_id)
    if existing and not force:
        cache_dir = Path(existing['paper_dir']) / '.paper'
        pdf_bytes_fn = _arxiv_pdf_bytes_fn(cache_dir, existing.get('arxiv_id') or arxiv_id, existing.get('version'),
                                           transport=transport, email=email, offline=offline)
        return _resync_cached_zotero(existing, pdf_bytes_fn=pdf_bytes_fn, offline=offline)

    metadata = arxiv_src.fetch_metadata(arxiv_id, version=ref['version'], transport=transport, email=email,
                                         offline=offline)
    metadata, withdrawn_warnings = _resolve_withdrawn(arxiv_id, metadata, ref['version'], transport, email, offline)
    title = title_override or metadata['title']
    paper_dir = paper_dir_for(vault, paper_id, _year(metadata.get('published')), title,
                               existing.get('paper_dir') if existing else None)
    cache_dir = paper_dir / '.paper'

    # Match on every identifier already known (DOI, arXiv id, title) -- not arXiv id alone --
    # so a paper the user already has in Zotero under its DOI/title is found instead of both
    # creating a duplicate item later and missing a local PDF to reuse now.
    zotero_match, zotero_match_status, local_pdf_bytes = None, zotero_mod.SCAN_COMPLETE, None
    if not offline:
        zotero_available, _ = zotero_mod.probe()
        if zotero_available:
            zotero_match, zotero_match_status = zotero_mod.find_match(
                None, zotero_mod.DEFAULT_BASE_URL, doi=metadata.get('doi'), arxiv_id=arxiv_id, title=title)
            if zotero_match:
                local_path = zotero_mod.local_pdf_path(None, zotero_mod.DEFAULT_BASE_URL, zotero_match['key'])
                if local_path:
                    try:
                        local_pdf_bytes = local_path.read_bytes()
                    except OSError:
                        local_pdf_bytes = None  # best-effort reuse only; fall back to a normal fetch

    try:
        source_used, parsed, latex_base_dir, latex_root, backend, fetch_warnings = _fetch_arxiv_content(
            arxiv_id, metadata.get('version'), cache_dir, transport=transport, email=email, offline=offline,
            local_pdf_bytes=local_pdf_bytes)
    except PaperError as exc:
        if exc.code == 'NO_CONTENT' and exc.details is None:
            raise PaperError(exc.code, str(exc), exc.hint, details=_metadata_details(metadata)) from exc
        raise

    sections_index = _write_sections(cache_dir, parsed['sections'])
    items, figure_warnings = _materialize_figures(vault, paper_dir, parsed['figures'], parsed['tables'],
                                                    source_used, transport=transport, email=email, offline=offline,
                                                    latex_base_dir=latex_base_dir, latex_root=latex_root)
    atomic_write_json(cache_dir / 'refs.json', parsed['bibliography'])

    license_warnings = []
    license_info = None
    if not offline:
        try:
            license_url, license_name = arxiv_src.fetch_license(arxiv_id, metadata.get('version'),
                                                                  transport=transport, email=email, offline=offline)
            if license_url:
                license_info = {'url': license_url, 'name': license_name}
        except PaperError as exc:
            license_warnings.append(f'Could not fetch the license: {exc}')

    manifest = {
        'paper_id': paper_id, 'paper_dir': str(paper_dir), 'title': title,
        'authors': metadata['authors'], 'year': _year(metadata.get('published')), 'arxiv_id': arxiv_id,
        'version': metadata.get('version'), 'doi': metadata.get('doi'), 'license': license_info,
        'withdrawn': bool(metadata.get('withdrawn')), 'withdrawn_reason': metadata.get('withdrawn_reason'),
        'source_used': source_used, 'backend': backend, 'fetched_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'quality': 'good' if source_used in ('html', 'latex') else 'ocr-text',
        'warnings': withdrawn_warnings + fetch_warnings + figure_warnings + license_warnings,
        'sections_index': sections_index, 'figures': items,
    }
    # Independent of source_used: a paper whose content came from HTML/LaTeX still gets its
    # arXiv PDF fetched for the Zotero attachment (lazily -- only once sync_open() actually
    # creates a new item), reusing the just-cached copy when the PDF tier already ran.
    pdf_bytes_fn = _arxiv_pdf_bytes_fn(cache_dir, arxiv_id, metadata.get('version'), transport=transport,
                                       email=email, offline=offline)
    # (zotero_match, zotero_match_status) defaults to (None, SCAN_COMPLETE) when the pre-check
    # above never ran (offline, or Zotero unreachable) -- harmless, since sync_open() re-checks
    # offline/probe() itself first and never looks at existing_match in either of those cases.
    manifest['zotero'] = zotero_mod.sync_open(manifest, pdf_bytes_fn=pdf_bytes_fn,
                                               existing_match=(zotero_match, zotero_match_status), offline=offline)
    vault_mod.save_manifest(paper_dir, manifest)
    manifest['paper_dir'] = str(paper_dir)
    return _summary(manifest)


def _year(date_str):
    return int(date_str[:4]) if date_str else None


def open_doi(vault, ref, *, force=False, title_override=None, transport=None, email=None, offline=False):
    doi = ref['doi']
    paper_id = f"doi-{re.sub(r'[^a-z0-9]+', '-', doi.casefold()).strip('-')[:60]}"
    existing = _find_by_paper_id(vault, paper_id)
    if existing and not force:
        return _resync_cached_zotero(existing, offline=offline)  # DOI opens never have a PDF to attach
    if '10.1101/' in doi.casefold():
        server = 'medrxiv' if 'medrxiv' in doi.casefold() else 'biorxiv'
        result = biorxiv_src.details(doi, server=server, transport=transport, email=email, offline=offline)
    else:
        result = crossref_src.metadata(doi, transport=transport, email=email, offline=offline)
    paper_dir = paper_dir_for(vault, paper_id, result.get('year'), title_override or result.get('title') or doi,
                               existing.get('paper_dir') if existing else None)
    cache_dir = paper_dir / '.paper'
    abstract = result.get('abstract') or ''
    markdown = f'⟦§ abstract Abstract⟧\n\n{abstract.strip()}\n' if abstract else '⟦§ abstract Abstract⟧\n\n(No abstract available.)\n'
    sections = [{'id': 'abstract', 'n': 'abstract', 'title': 'Abstract', 'level': 1, 'kind': 'abstract',
                 'markdown': markdown, 'chars': len(markdown)}]
    sections_index = _write_sections(cache_dir, sections)
    warnings = ['DOI papers fetch metadata and the abstract only; full text is not retrieved.']
    refs_items = []
    if result.get('source') == 'crossref':
        try:
            refs_items = crossref_src.references(doi, transport=transport, email=email, offline=offline)
        except PaperError as exc:
            warnings.append(f'Could not fetch references: {exc}')
    atomic_write_json(cache_dir / 'refs.json', refs_items)
    manifest = {
        'paper_id': paper_id, 'paper_dir': str(paper_dir), 'title': title_override or result.get('title') or doi,
        'authors': result.get('authors') or [], 'year': result.get('year'), 'arxiv_id': None,
        'version': result.get('version'), 'doi': result.get('doi') or doi, 'license': result.get('license'),
        'withdrawn': False, 'withdrawn_reason': None, 'source_used': 'metadata-only', 'backend': result.get('source'),
        'fetched_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'quality': 'metadata-only',
        'warnings': warnings, 'sections_index': sections_index, 'figures': [],
    }
    manifest['zotero'] = zotero_mod.sync_open(manifest, offline=offline)
    vault_mod.save_manifest(paper_dir, manifest)
    manifest['paper_dir'] = str(paper_dir)
    return _summary(manifest)


def open_local_pdf(vault, ref, *, force=False, title_override=None, transport=None, email=None, offline=False):
    path = Path(ref['path']).expanduser().resolve()
    if not path.is_file():
        raise PaperError('PAPER_NOT_FOUND', f'File not found: {path}', 'Choose an existing PDF file.')
    data = path.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    pages, _ = content_pdf.read_text(path)
    arxiv_match = ARXIV_IN_TEXT_RE.search(pages[0] if pages else '')
    arxiv_id = arxiv_match.group(1) if arxiv_match else None
    paper_id = arxiv_paper_id(arxiv_id) if arxiv_id else f'pdf-{sha256[:8]}'
    existing = _find_by_paper_id(vault, paper_id)
    if existing and not force:
        cached_pdf = Path(existing['paper_dir']) / '.paper' / 'raw' / 'paper.pdf'
        pdf_bytes_fn = _cached_pdf_bytes_fn(cached_pdf) if cached_pdf.is_file() else None
        return _resync_cached_zotero(existing, pdf_bytes_fn=pdf_bytes_fn, offline=offline)

    metadata = None
    if arxiv_id and not offline:
        try:
            metadata = arxiv_src.fetch_metadata(arxiv_id, transport=transport, email=email, offline=offline)
        except PaperError:
            metadata = None

    parsed = content_pdf.extract(path)
    title = title_override or (metadata['title'] if metadata else None) or path.stem
    year = _year(metadata.get('published')) if metadata else None
    paper_dir = paper_dir_for(vault, paper_id, year, title, existing.get('paper_dir') if existing else None)
    cache_dir = paper_dir / '.paper'
    (cache_dir / 'raw').mkdir(parents=True, exist_ok=True)
    (cache_dir / 'raw' / 'paper.pdf').write_bytes(data)
    sections_index = _write_sections(cache_dir, parsed['sections'])
    items, figure_warnings = _materialize_figures(vault, paper_dir, parsed['figures'], parsed['tables'], 'pdf')
    atomic_write_json(cache_dir / 'refs.json', parsed['bibliography'])
    manifest = {
        'paper_id': paper_id, 'paper_dir': str(paper_dir), 'title': title,
        'authors': (metadata['authors'] if metadata else []), 'year': year, 'arxiv_id': arxiv_id,
        'version': metadata.get('version') if metadata else None, 'doi': metadata.get('doi') if metadata else None,
        'license': None, 'withdrawn': bool(metadata.get('withdrawn')) if metadata else False,
        'withdrawn_reason': metadata.get('withdrawn_reason') if metadata else None,
        'source_used': 'pdf', 'backend': parsed['backend'],
        'fetched_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'quality': 'ocr-text',
        'warnings': parsed['warnings'] + figure_warnings, 'sections_index': sections_index, 'figures': items,
        'sha256': sha256, 'source': str(path),
    }
    pdf_bytes_fn = _cached_pdf_bytes_fn(cache_dir / 'raw' / 'paper.pdf')
    manifest['zotero'] = zotero_mod.sync_open(manifest, pdf_bytes_fn=pdf_bytes_fn, offline=offline)
    vault_mod.save_manifest(paper_dir, manifest)
    manifest['paper_dir'] = str(paper_dir)
    return _summary(manifest)
