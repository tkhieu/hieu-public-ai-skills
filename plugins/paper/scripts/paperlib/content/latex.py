"""LaTeX source handling: archive extraction, \\input inlining, section/figure/table parsing."""
import gzip
import io
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

from ..core import ARXIV_ID_RE, DOI_RE, PaperError, dedupe_id, import_pymupdf

MAX_ARCHIVE_MEMBERS = 2000
MAX_MEMBER_BYTES = 20 * 1024 * 1024  # skip an individual oversized member, don't fail the archive
MAX_TOTAL_EXTRACTED_BYTES = 200 * 1024 * 1024
MAX_GZIP_DECOMPRESSED_BYTES = 200 * 1024 * 1024

SECTION_RE = re.compile(r'\\(section|subsection|subsubsection)\*?\{((?:[^{}]|\{[^{}]*\})*)\}')
FIGURE_ENV_RE = re.compile(r'\\begin\{figure\*?\}(.*?)\\end\{figure\*?\}', re.DOTALL)
TABLE_ENV_RE = re.compile(r'\\begin\{table\*?\}(.*?)\\end\{table\*?\}', re.DOTALL)
INCLUDEGRAPHICS_RE = re.compile(r'\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}')
CAPTION_RE = re.compile(r'\\caption\{((?:[^{}]|\{[^{}]*\})*)\}')
LABEL_RE = re.compile(r'\\label\{([^}]+)\}')
BIBITEM_RE = re.compile(r'\\bibitem(?:\[[^\]]*\])?\{[^}]*\}(.*?)(?=\\bibitem|\Z)', re.DOTALL)
INPUT_RE = re.compile(r'\\(?:input|include)\{([^}]+)\}')
APPENDIX_LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
LEVELS = {'section': 1, 'subsection': 2, 'subsubsection': 3}


def is_gzip(data):
    return data[:2] == b'\x1f\x8b'


def extract_archive(data, dest_dir):
    """Extract a tar.gz or single-gzip e-print archive into dest_dir; returns extracted file paths."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not is_gzip(data):
        if data[:5] == b'%PDF-':
            path = dest_dir / 'main.pdf'
            path.write_bytes(data)
            return [path]
        path = dest_dir / 'main.tex'
        path.write_bytes(data)
        return [path]
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            members, total, count = [], 0, 0
            for member in tar:  # lazy: stop reading the archive as soon as a cap is hit
                count += 1
                if count > MAX_ARCHIVE_MEMBERS:
                    raise PaperError('EXTRACTION_FAILED',
                                      f'LaTeX source has too many files (over {MAX_ARCHIVE_MEMBERS}).',
                                      'The archive looks unusually large; try the PDF instead.')
                if not _is_safe_member(member, dest_dir):
                    continue
                total += member.size
                if total > MAX_TOTAL_EXTRACTED_BYTES:
                    raise PaperError('EXTRACTION_FAILED',
                                      f'LaTeX source would extract to more than {MAX_TOTAL_EXTRACTED_BYTES} bytes.',
                                      'The archive looks unusually large; try the PDF instead.')
                members.append(member)
            try:
                tar.extractall(dest_dir, members=members, filter='data')
            except TypeError:  # Python < 3.12: no extraction filter support
                tar.extractall(dest_dir, members=members)
            return [dest_dir / m.name for m in members if m.isfile()]
    except tarfile.ReadError:
        text = _decompress_gzip_capped(data, MAX_GZIP_DECOMPRESSED_BYTES)
        path = dest_dir / 'main.tex'
        path.write_bytes(text)
        return [path]


def _decompress_gzip_capped(data, max_bytes):
    chunks, total = [], 0
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
        while True:
            chunk = gz.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise PaperError('EXTRACTION_FAILED', f'Decompressed source exceeded {max_bytes} bytes.',
                                  'The LaTeX source is unusually large; try the PDF instead.')
            chunks.append(chunk)
    return b''.join(chunks)


def _is_safe_member(member, dest_dir):
    if member.isdev() or member.issym() or member.islnk():
        return False
    if member.size > MAX_MEMBER_BYTES:
        return False
    name = member.name
    if name.startswith('/') or '..' in Path(name).parts:
        return False
    target = (dest_dir / name).resolve()
    try:
        target.relative_to(dest_dir.resolve())
    except ValueError:
        return False
    return True


def find_main_tex(files):
    tex_files = [f for f in files if f.suffix.lower() == '.tex' and f.is_file()]
    with_class = []
    for f in tex_files:
        try:
            if '\\documentclass' in f.read_text(encoding='utf-8', errors='replace'):
                with_class.append(f)
        except OSError:
            continue
    pool = with_class or tex_files
    pool.sort(key=lambda p: (len(p.parts), str(p)))
    return pool[0] if pool else None


def _safe_resolve(root, candidate):
    """candidate.resolve() if it stays under root (also resolved); None if it would escape."""
    try:
        resolved = candidate.resolve()
        resolved.relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return None
    return resolved


def inline_inputs(main_path, root=None, _seen=None):
    """Inline \\input/\\include targets, refusing to read outside `root` (the archive's
    extraction directory; defaults to main_path's own directory for a bare single-file source)."""
    root = root if root is not None else main_path.parent
    _seen = set() if _seen is None else _seen
    main_resolved = _safe_resolve(root, main_path)
    if main_resolved is None:
        return ''
    _seen.add(main_resolved)
    base_dir = main_path.parent
    text = main_path.read_text(encoding='utf-8', errors='replace')

    def repl(m):
        name = m.group(1)
        if name.startswith('/') or name.startswith('~'):
            return ''  # reject absolute/home-relative targets outright
        for candidate in (base_dir / name, base_dir / f'{name}.tex'):
            resolved = _safe_resolve(root, candidate)
            if resolved is not None and resolved.is_file() and resolved not in _seen:
                return inline_inputs(resolved, root, _seen)
        return ''
    return INPUT_RE.sub(repl, text)


def _strip_comments(text):
    return re.sub(r'(?<!\\)%.*', '', text)


def _clean_inline(text):
    text = LABEL_RE.sub('', text)
    text = re.sub(r'\\(textbf|textit|emph|texttt|textsc)\{([^{}]*)\}', r'\2', text)
    text = re.sub(r'\\(cite|citep|citet)(?:\[[^\]]*\])?\{([^{}]*)\}', lambda m: f'[{m.group(2)}]', text)
    return re.sub(r'\s+', ' ', text).strip()


def _clean_body(text):
    text = LABEL_RE.sub('', text)
    text = re.sub(r'\\(textbf|textit|emph|texttt|textsc)\{([^{}]*)\}', r'\2', text)
    text = re.sub(r'\\(cite|citep|citet)(?:\[[^\]]*\])?\{([^{}]*)\}', lambda m: f'[{m.group(2)}]', text)
    text = re.sub(r'[ \t]+', ' ', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def _normalize_math(text):
    text = re.sub(r'\\begin\{equation\*?\}(.*?)\\end\{equation\*?\}',
                   lambda m: f'$${LABEL_RE.sub("", m.group(1)).strip()}$$', text, flags=re.DOTALL)
    text = re.sub(r'\\\[(.*?)\\\]', lambda m: f'$${m.group(1).strip()}$$', text, flags=re.DOTALL)
    text = re.sub(r'\\\((.*?)\\\)', lambda m: f'${m.group(1).strip()}$', text, flags=re.DOTALL)
    return text


class _Counter:
    def __init__(self):
        self.fig, self.table = 0, 0


def _process_figures_tables(chunk, counter, section_id=None):
    figures, tables = [], []

    def fig_repl(m):
        block = m.group(1)
        img, cap = INCLUDEGRAPHICS_RE.search(block), CAPTION_RE.search(block)
        counter.fig += 1
        figures.append({'number': counter.fig, 'kind': 'figure',
                         'src': img.group(1) if img else None,
                         'caption': _clean_inline(cap.group(1)) if cap else None, 'section': section_id})
        return f'\n⟦Fig {counter.fig}⟧\n'

    def table_repl(m):
        block = m.group(1)
        cap = CAPTION_RE.search(block)
        counter.table += 1
        tables.append({'number': counter.table, 'kind': 'table', 'markdown': None,
                        'caption': _clean_inline(cap.group(1)) if cap else None, 'section': section_id})
        return f'\n⟦Table {counter.table}⟧\n'
    chunk = FIGURE_ENV_RE.sub(fig_repl, chunk)
    chunk = TABLE_ENV_RE.sub(table_repl, chunk)
    return chunk, figures, tables


def parse_bibliography(bib_block):
    if not bib_block:
        return []
    items = []
    for m in BIBITEM_RE.finditer(bib_block):
        text = re.sub(r'\s+', ' ', _clean_body(_strip_comments(m.group(1)))).strip()
        if not text:
            continue
        arxiv_match, doi_match = ARXIV_ID_RE.search(text), DOI_RE.search(text)
        items.append({'raw': text, 'arxiv_id': arxiv_match.group(1) if arxiv_match else None,
                       'doi': doi_match.group(0).rstrip('.,);') if doi_match else None})
    return items


def extract(tex_text):
    text = _strip_comments(tex_text)
    doc_match = re.search(r'\\begin\{document\}(.*?)\\end\{document\}', text, re.DOTALL)
    body = doc_match.group(1) if doc_match else text
    body = _normalize_math(body)
    bib_match = re.search(r'\\begin\{thebibliography\}.*?\\end\{thebibliography\}', body, re.DOTALL)
    bibliography = parse_bibliography(bib_match.group(0)) if bib_match else []
    if bib_match:
        body = body[:bib_match.start()] + body[bib_match.end():]
    appendix_at = body.find('\\appendix')

    matches = list(SECTION_RE.finditer(body))
    sections, figures_all, tables_all = [], [], []
    counter = _Counter()
    counters, appendix_counters = [0, 0, 0], [0, 0, 0]
    used_ids = set()
    for i, m in enumerate(matches):
        level = LEVELS[m.group(1)]
        title = _clean_inline(m.group(2))
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        chunk = body[start:end]
        is_appendix = appendix_at != -1 and m.start() >= appendix_at
        counts = appendix_counters if is_appendix else counters
        counts[level - 1] += 1
        for j in range(level, 3):
            counts[j] = 0
        low = title.casefold()
        if 'reference' in low or 'bibliograph' in low:
            kind, sect_id = 'references', 'refs'
        elif is_appendix:
            number = APPENDIX_LETTERS[min(counts[0], 26) - 1] if counts[0] else 'A'
            if level >= 2:
                number += '.' + '.'.join(str(c) for c in counts[1:level])
            kind, sect_id = 'appendix', number
        else:
            number = '.'.join(str(c) for c in counts[:level])
            kind, sect_id = 'section', number
        sect_id = dedupe_id(used_ids, sect_id)
        chunk, figs, tbls = _process_figures_tables(chunk, counter, sect_id)
        figures_all.extend(figs)
        tables_all.extend(tbls)
        markdown = f'⟦§ {sect_id} {title}⟧\n\n{_clean_body(chunk)}\n'
        sections.append({'id': sect_id, 'n': sect_id, 'title': title, 'level': level,
                          'kind': kind, 'markdown': markdown, 'chars': len(markdown)})
    if not sections and body.strip():
        chunk, figs, tbls = _process_figures_tables(body, counter, '1')
        figures_all.extend(figs)
        tables_all.extend(tbls)
        markdown = f'⟦§ 1 Full text⟧\n\n{_clean_body(chunk)}\n'
        sections.append({'id': '1', 'n': '1', 'title': 'Full text', 'level': 1, 'kind': 'section',
                          'markdown': markdown, 'chars': len(markdown)})
    return {'sections': sections, 'figures': figures_all, 'tables': tables_all, 'bibliography': bibliography}


def render_image_asset(src_path, long_edge=1500, tmp_dir=None):
    """Return (bytes_or_None, ext_or_None, warning_or_None) for a figure/table asset.
    PNG/JPG bytes pass through; PDF renders with PyMuPDF; EPS shells out to gs."""
    suffix = src_path.suffix.lower()
    if suffix in ('.png', '.jpg', '.jpeg', '.svg'):
        ext = 'svg' if suffix == '.svg' else suffix.lstrip('.')
        return src_path.read_bytes(), ext, None
    if suffix == '.pdf':
        try:
            fitz = import_pymupdf()
        except ImportError:
            return None, None, 'PyMuPDF unavailable; cannot render PDF figure asset.'
        doc = fitz.open(str(src_path))
        try:
            page = doc[0]
            zoom = long_edge / max(page.rect.width, page.rect.height, 1)
            return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).tobytes('png'), 'png', None
        finally:
            doc.close()
    if suffix == '.eps':
        gs = shutil.which('gs')
        if not gs:
            return None, None, f'Ghostscript not found; cannot render EPS asset {src_path.name}.'
        out_path = (tmp_dir or src_path.parent) / f'{src_path.stem}.eps.png'
        result = subprocess.run([gs, '-dSAFER', '-dBATCH', '-dNOPAUSE', '-sDEVICE=png16m', '-r150',
                                  f'-sOutputFile={out_path}', str(src_path)],
                                 capture_output=True, text=True, timeout=60, check=False)
        if result.returncode != 0 or not out_path.is_file():
            return None, None, f'gs failed on {src_path.name}: {result.stderr[-200:]}'
        try:
            return out_path.read_bytes(), 'png', None
        finally:
            out_path.unlink(missing_ok=True)
    return None, None, f'Unsupported figure asset type: {src_path.name}'


def resolve_asset_path(base_dir, src, root=None):
    """Resolve a \\includegraphics src (often without extension) against extracted files,
    refusing to leave `root` (the archive's extraction directory; defaults to base_dir)."""
    if not src or src.startswith('/') or src.startswith('~'):
        return None
    base_dir = Path(base_dir)
    root = Path(root) if root is not None else base_dir
    candidate = _safe_resolve(root, base_dir / src)
    if candidate is not None and candidate.is_file():
        return candidate
    for ext in ('.png', '.jpg', '.jpeg', '.pdf', '.eps', '.svg'):
        c = _safe_resolve(root, base_dir / f'{src}{ext}')
        if c is not None and c.is_file():
            return c
    stem = Path(src).name
    root_resolved = root.resolve()
    for path in root_resolved.rglob('*'):
        if path.is_file() and path.stem == stem:
            return path
    return None
