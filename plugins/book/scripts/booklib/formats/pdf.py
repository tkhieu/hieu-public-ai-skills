"""PDF reading with layered optional backends."""
import re

from ..core import BookError, assign_ids, choose_chapters
from ..deps import available


def _headings(pages):
    found = []
    pattern = re.compile(r'^(?:Chapter|CHAPTER|Chương)\s+\w+.*$', re.IGNORECASE)
    for i, text in enumerate(pages):
        for line in text.splitlines()[:35]:
            title = line.strip()
            if pattern.match(title) and len(title) < 140:
                if not found or found[-1]['title'] != title:
                    found.append({'level': 1, 'title': title, 'start': i})
                break
    return found


def _read_fitz(path):
    import fitz
    doc = fitz.open(path)
    try:
        if doc.needs_pass and not doc.authenticate(''):
            raise BookError('DRM_PROTECTED', 'PDF requires a password.', 'Use an unprotected PDF.')
        toc = [{'level': level, 'title': title, 'start': max(0, page - 1)} for level, title, page in doc.get_toc() if page > 0]
        labels = [doc[i].get_label() or str(i+1) for i in range(len(doc))]
        pages = [page.get_text(sort=True) for page in doc]
        metadata = doc.metadata or {}
        return pages, toc, labels, metadata, 'pymupdf'
    finally:
        doc.close()


def _read_pypdf(path):
    from pypdf import PdfReader
    reader = PdfReader(str(path), strict=False)
    if reader.is_encrypted and not reader.decrypt(''):
        raise BookError('DRM_PROTECTED', 'PDF requires a password.', 'Use an unprotected PDF.')
    toc = []
    def walk(outline, level=1):
        for item in outline:
            if isinstance(item, list):
                walk(item, level+1)
            else:
                try:
                    toc.append({'level': level, 'title': str(item.title), 'start': reader.get_destination_page_number(item)})
                except (AttributeError, KeyError, ValueError):
                    pass
    try:
        walk(reader.outline)
    except (ValueError, TypeError):
        pass
    try:
        labels = reader.page_labels
    except (AttributeError, ValueError):
        labels = None
    labels = [str(label or i+1) for i, label in enumerate(labels or [])] if labels else [str(i+1) for i in range(len(reader.pages))]
    pages = [page.extract_text() or '' for page in reader.pages]
    metadata = reader.metadata or {}
    return pages, toc, labels, {'title': metadata.get('/Title'), 'author': metadata.get('/Author')}, 'pypdf'


def read(path):
    failures = []
    readers = []
    if available('fitz'):
        readers.append(lambda: _read_fitz(path))
    if available('pypdf'):
        readers.append(lambda: _read_pypdf(path))
    if not readers:
        raise BookError('NO_BACKEND', 'No PDF reader is available.', 'Install pypdf or PyMuPDF.')
    for reader in readers:
        try:
            pages, toc, labels, metadata, backend = reader()
            break
        except BookError:
            raise
        except Exception as exc:  # noqa: BLE001 - an optional backend may fail on a particular PDF
            failures.append(str(exc))
    else:
        raise BookError('EXTRACTION_FAILED', 'Could not read PDF.', '; '.join(failures)[-500:])
    chapters = choose_chapters(toc, len(pages))
    warnings = []
    if not chapters:
        chapters = choose_chapters(_headings(pages), len(pages))
        if chapters:
            warnings.append('TOC unavailable; chapters inferred from headings.')
    if not chapters:
        warnings.append('TOC and chapter headings unavailable; using 20-page chunks.')
        chapters = []
        for i, start in enumerate(range(0, len(pages), 20), 1):
            end = min(len(pages), start+20)
            chapters.append({'title': f'Pages {start+1}–{end}', 'level': 1, 'kind': 'chapter',
                             'parent': None, 'loc_start': start+1, 'loc_end': end, 'pages': [start+1, end]})
        assign_ids(chapters)
    content = {}
    for chapter in chapters:
        page_span = chapter['pages']
        if not isinstance(page_span, list):
            continue
        start, end = page_span
        content[chapter['id']] = '\n\n'.join(f'⟦p. {labels[i]}⟧\n\n{pages[i].strip()}' for i in range(start-1, end)) + '\n'
    return {'title': metadata.get('title'), 'authors': [metadata['author']] if metadata.get('author') else [],
            'backend': backend, 'page_count': len(pages), 'chapters': chapters, 'content': content,
            'warnings': warnings}


def markdown_chapter(source, chapter):
    """Render only one PDF chapter with pymupdf4llm, preserving printed page labels."""
    import fitz
    import pymupdf4llm

    start, end = chapter['pages']
    doc = fitz.open(source)
    try:
        indices = list(range(start - 1, end))
        chunks = pymupdf4llm.to_markdown(doc, pages=indices, page_chunks=True, show_progress=False)
        if len(chunks) != len(indices):
            raise BookError('EXTRACTION_FAILED', 'Markdown page count differs from PDF chapter page count.')
        return '\n\n'.join(f"⟦p. {doc[i].get_label() or i+1}⟧\n\n{chunk['text'].strip()}"
                           for i, chunk in zip(indices, chunks)) + '\n'
    finally:
        doc.close()
