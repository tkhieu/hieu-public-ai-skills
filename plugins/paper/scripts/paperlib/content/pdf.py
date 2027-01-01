"""PDF text, section, figure and table extraction (PyMuPDF preferred, pypdf fallback)."""
import re
from pathlib import Path

from ..core import ARXIV_ID_RE, DOI_RE, PaperError, dedupe_id, import_pymupdf
from ..deps import available

NUMBERED_HEADING_RE = re.compile(r'^(\d+(?:\.\d+){0,3})\.?\s+([A-Za-z].{1,100})$')
APPENDIX_RE = re.compile(r'^Appendix\s+([A-Z])\.?\s*(.*)$', re.IGNORECASE)
SPECIAL_RE = re.compile(r'^(Abstract|References|Bibliography|Acknowledge?ments?)$', re.IGNORECASE)
CAPTION_RE = re.compile(r'^(Fig(?:ure)?|Table)\.?\s*(\d+)\s*[:.]?\s*(.*)$', re.IGNORECASE | re.MULTILINE)
REF_ITEM_RE = re.compile(r'^\[(\d+)\]\s*(.+?)(?=^\[\d+\]|\Z)', re.MULTILINE | re.DOTALL)
PAGE_MARKER_RE = re.compile(r'⟦p\. (\d+)⟧')


def _read_fitz_pages(path):
    fitz = import_pymupdf()
    doc = fitz.open(str(path))
    pages = [page.get_text('text', sort=True) for page in doc]
    doc.close()
    return pages


def _read_pypdf_pages(path):
    from pypdf import PdfReader
    reader = PdfReader(str(path), strict=False)
    return [p.extract_text() or '' for p in reader.pages]


def read_text(path):
    if available('fitz'):
        return _read_fitz_pages(path), 'pymupdf'
    if available('pypdf'):
        return _read_pypdf_pages(path), 'pypdf'
    raise PaperError('NO_BACKEND', 'No PDF reader is available.', 'Install pypdf or PyMuPDF.')


def is_scanned(pages):
    if not pages:
        return True
    avg = sum(len(p.strip()) for p in pages) / len(pages)
    return avg < 40


def build_full_text(pages):
    parts = []
    for i, text in enumerate(pages):
        parts.append(f'⟦p. {i + 1}⟧\n')
        parts.append(text.strip('\n'))
        parts.append('\n')
    return ''.join(parts)


def _page_for_offset(full_text, offset):
    chunk = full_text[:offset]
    matches = list(PAGE_MARKER_RE.finditer(chunk))
    return int(matches[-1].group(1)) if matches else None


def detect_headings(full_text):
    headings = []
    offset = 0
    for line in full_text.split('\n'):
        stripped = line.strip()
        if stripped and len(stripped) <= 120:
            m = NUMBERED_HEADING_RE.match(stripped)
            am = APPENDIX_RE.match(stripped) if not m else None
            sm = SPECIAL_RE.match(stripped) if not m and not am else None
            if m:
                headings.append({'start': offset, 'number': m.group(1), 'title': m.group(2).strip(),
                                  'kind': 'numbered'})
            elif am:
                headings.append({'start': offset, 'number': am.group(1), 'title': (am.group(2) or '').strip() or 'Appendix',
                                  'kind': 'appendix'})
            elif sm:
                headings.append({'start': offset, 'number': None, 'title': stripped, 'kind': 'special'})
        offset += len(line) + 1
    return headings


def build_sections(full_text, headings):
    sections = []
    used_ids = set()
    for i, h in enumerate(headings):
        start = h['start']
        end = headings[i + 1]['start'] if i + 1 < len(headings) else len(full_text)
        chunk = full_text[start:end]
        body = chunk.split('\n', 1)[1] if '\n' in chunk else ''
        if h['kind'] == 'special':
            low = h['title'].casefold()
            if low == 'abstract':
                kind, sect_id, level = 'abstract', 'abstract', 1
            else:
                kind, sect_id, level = 'references', 'refs', 1
        elif h['kind'] == 'appendix':
            kind, sect_id, level = 'appendix', h['number'], 1
        else:
            kind, sect_id, level = 'section', h['number'], h['number'].count('.') + 1
        sect_id = dedupe_id(used_ids, sect_id)
        h['id'] = sect_id
        markdown = f"⟦§ {sect_id} {h['title']}⟧\n\n{body.strip()}\n"
        sections.append({'id': sect_id, 'n': sect_id, 'title': h['title'], 'level': level, 'kind': kind,
                          'markdown': markdown, 'chars': len(markdown)})
    return sections


def detect_captions(full_text, headings):
    captions = []
    for m in CAPTION_RE.finditer(full_text):
        kind = 'figure' if m.group(1).lower().startswith('fig') else 'table'
        section = None
        for h in headings:
            if h['start'] <= m.start():
                section = h.get('id')
            else:
                break
        captions.append({'kind': kind, 'number': int(m.group(2)), 'caption': m.group(3).strip(),
                          'start': m.start(), 'page': _page_for_offset(full_text, m.start()), 'section': section})
    return captions


def parse_bibliography(markdown_text):
    items = []
    for m in REF_ITEM_RE.finditer(markdown_text):
        text = re.sub(r'\s+', ' ', m.group(2)).strip()
        if not text:
            continue
        arxiv_match, doi_match = ARXIV_ID_RE.search(text), DOI_RE.search(text)
        items.append({'raw': text, 'arxiv_id': arxiv_match.group(1) if arxiv_match else None,
                       'doi': doi_match.group(0).rstrip('.,);') if doi_match else None})
    return items


def _nearest_image(page, cap_rect, images):
    fitz = import_pymupdf()
    if not images:
        return None
    if cap_rect is None:
        return images[0]

    def distance(info):
        bbox = fitz.Rect(info['bbox'])
        return (cap_rect.y0 - bbox.y1) if bbox.y1 <= cap_rect.y0 else (bbox.y0 - cap_rect.y1) + 10000
    candidates = [i for i in images if distance(i) >= -5]
    pool = candidates or images
    return min(pool, key=lambda i: abs(distance(i)))


def _clip_region(page, cap_rect, max_gap=260):
    fitz = import_pymupdf()
    union = None
    for d in page.get_drawings():
        r = fitz.Rect(d['rect'])
        if r.is_empty or r.is_infinite:
            continue
        above = r.y1 <= cap_rect.y0 and (cap_rect.y0 - r.y1) < max_gap
        below = r.y0 >= cap_rect.y1 and (r.y0 - cap_rect.y1) < max_gap
        if above or below:
            union = r if union is None else union | r
    return union


def extract_figures(path, captions, long_edge=1500):
    fitz = import_pymupdf()
    doc = fitz.open(str(path))
    figures = []
    try:
        for cap in [c for c in captions if c['kind'] == 'figure']:
            page_no = cap.get('page')
            entry = {'number': cap['number'], 'kind': 'figure', 'caption': cap['caption'], 'page': page_no,
                      'section': cap.get('section'), 'image_bytes': None, 'ext': None, 'origin': None, 'warning': None}
            if not page_no or page_no > len(doc):
                entry['warning'] = f"Could not locate Figure {cap['number']} (no page)."
                figures.append(entry)
                continue
            page = doc[page_no - 1]
            cap_rects = page.search_for(cap['caption'][:30]) if cap['caption'] else []
            cap_rect = cap_rects[0] if cap_rects else None
            images = page.get_image_info(xrefs=True)
            chosen = _nearest_image(page, cap_rect, images)
            if chosen is not None:
                base = doc.extract_image(chosen['xref'])
                entry.update(image_bytes=base['image'], ext=base['ext'], origin='embedded-raster')
                figures.append(entry)
                continue
            region = _clip_region(page, cap_rect) if cap_rect is not None else None
            if region is not None:
                zoom = long_edge / max(region.width, region.height, 1)
                zoom = min(zoom, 8)
                pix = page.get_pixmap(clip=region, matrix=fitz.Matrix(zoom, zoom))
                entry.update(image_bytes=pix.tobytes('png'), ext='png', origin='clip-render')
                figures.append(entry)
                continue
            entry['warning'] = f"Could not locate Figure {cap['number']} region."
            figures.append(entry)
    finally:
        doc.close()
    return figures


def extract_tables(path, captions, long_edge=1500):
    fitz = import_pymupdf()
    doc = fitz.open(str(path))
    tables = []
    try:
        for cap in [c for c in captions if c['kind'] == 'table']:
            page_no = cap.get('page')
            markdown, image_bytes = None, None
            if page_no and page_no <= len(doc):
                page = doc[page_no - 1]
                try:
                    found = page.find_tables()
                    if found.tables:
                        markdown = found.tables[0].to_markdown()
                except Exception:  # noqa: BLE001 - table detection is best-effort
                    markdown = None
                cap_rects = page.search_for(cap['caption'][:30]) if cap['caption'] else []
                cap_rect = cap_rects[0] if cap_rects else None
                region = _clip_region(page, cap_rect) if cap_rect is not None else None
                if region is not None:
                    zoom = min(long_edge / max(region.width, region.height, 1), 8)
                    image_bytes = page.get_pixmap(clip=region, matrix=fitz.Matrix(zoom, zoom)).tobytes('png')
            tables.append({'number': cap['number'], 'kind': 'table', 'caption': cap['caption'],
                            'page': page_no, 'section': cap.get('section'), 'markdown': markdown,
                            'image_bytes': image_bytes, 'ext': 'png' if image_bytes else None})
    finally:
        doc.close()
    return tables


def extract(path, long_edge=1500):
    pages, backend = read_text(path)
    if is_scanned(pages):
        raise PaperError('UNSUPPORTED_FORMAT', f'{Path(path).name} looks like a scanned/image-only PDF.',
                          'Provide a born-digital PDF with a text layer.')
    full_text = build_full_text(pages)
    headings = detect_headings(full_text)
    sections = build_sections(full_text, headings)
    if not sections:
        markdown = f'⟦§ 1 Full text⟧\n\n{full_text.strip()}\n'
        sections = [{'id': '1', 'n': '1', 'title': 'Full text', 'level': 1, 'kind': 'section',
                     'markdown': markdown, 'chars': len(markdown)}]
    captions = detect_captions(full_text, headings)
    warnings = []
    if available('fitz'):
        figures = extract_figures(path, captions, long_edge)
        for f in figures:
            if f.get('warning'):
                warnings.append(f.pop('warning'))
            else:
                f.pop('warning', None)
        tables = extract_tables(path, captions, long_edge)
    else:
        warnings.append('PyMuPDF unavailable; figures and tables are reported without rendered images.')
        figures = [{'number': c['number'], 'kind': 'figure', 'caption': c['caption'], 'page': c.get('page'),
                    'section': c.get('section'), 'image_bytes': None, 'ext': None, 'origin': None}
                   for c in captions if c['kind'] == 'figure']
        tables = [{'number': c['number'], 'kind': 'table', 'caption': c['caption'], 'page': c.get('page'),
                   'section': c.get('section'), 'markdown': None, 'image_bytes': None, 'ext': None}
                  for c in captions if c['kind'] == 'table']
    bib_section = next((s for s in sections if s['kind'] == 'references'), None)
    bibliography = parse_bibliography(bib_section['markdown']) if bib_section else []
    return {'sections': sections, 'figures': figures, 'tables': tables, 'bibliography': bibliography,
            'backend': backend, 'warnings': warnings}
