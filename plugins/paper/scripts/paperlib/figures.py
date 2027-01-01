"""Persist extracted figure/table images and table Markdown into the vault."""
from pathlib import Path

from .core import atomic_write, import_pymupdf

RASTER_EXTS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}  # formats Claude's image reader can view directly


def image_dimensions(data):
    if not data:
        return None, None
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')
    if data[:2] == b'\xff\xd8':
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                return int.from_bytes(data[i + 7:i + 9], 'big'), int.from_bytes(data[i + 5:i + 7], 'big')
            length = int.from_bytes(data[i + 2:i + 4], 'big')
            i += 2 + length
    return None, None


def rasterize(data, source_ext, long_edge=1500):
    """Best-effort PNG render of a non-raster asset (SVG/PDF/EPS). Returns (png_bytes_or_None, warning_or_None)."""
    source_ext = (source_ext or '').lower()
    try:
        fitz = import_pymupdf()
    except ImportError:
        return None, 'PyMuPDF unavailable; the figure cannot be rendered as a viewable image until `deps --install`.'
    try:
        if source_ext == 'svg':
            doc = fitz.open(stream=data, filetype='svg')
        elif source_ext == 'pdf':
            doc = fitz.open(stream=data, filetype='pdf')
        else:
            return None, f'Cannot rasterize .{source_ext} assets without Ghostscript.'
        try:
            page = doc[0]
            zoom = min(long_edge / max(page.rect.width, page.rect.height, 1), 8)
            return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).tobytes('png'), None
        finally:
            doc.close()
    except Exception as exc:  # noqa: BLE001 - rasterization is best-effort
        return None, f'Could not rasterize the figure ({source_ext}): {exc}'


def save_asset(vault, paper_dir, kind, number, original_bytes, original_ext, png_bytes=None):
    """Write the original asset (if not already PNG) plus a viewable PNG render when available.
    Returns (image_path, image_original_path, width, height), paths vault-relative or None."""
    folder = Path(paper_dir) / 'Figures'
    folder.mkdir(parents=True, exist_ok=True)
    label = 'Fig' if kind == 'figure' else 'Table'
    original_ext = (original_ext or 'png').lower()
    base = folder / f'{label} {number:02d}'

    if original_ext in RASTER_EXTS:
        path = base.with_suffix('.' + original_ext)
        path.write_bytes(original_bytes)
        width, height = image_dimensions(original_bytes)
        return str(path.relative_to(vault)), None, width, height

    original_path = base.with_suffix(f'.{original_ext}')
    original_path.write_bytes(original_bytes)
    original_rel = str(original_path.relative_to(vault))
    if png_bytes:
        png_path = base.with_suffix('.png')
        png_path.write_bytes(png_bytes)
        width, height = image_dimensions(png_bytes)
        return str(png_path.relative_to(vault)), original_rel, width, height
    # Rasterization failed or PyMuPDF is missing: `image` must only ever be a viewable raster
    # format, so it stays null; the original (SVG/PDF/EPS) is kept under `image_original`.
    return None, original_rel, None, None


def save_table_markdown(vault, paper_dir, number, markdown):
    path = Path(paper_dir) / '.paper' / 'tables' / f'T{number:02d}.md'
    atomic_write(path, markdown if markdown.endswith('\n') else markdown + '\n')
    return str(path.relative_to(vault))
