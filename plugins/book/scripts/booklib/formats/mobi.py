"""MOBI/AZW3 reader through PyMuPDF or conversion backends."""
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..core import BookError, assign_ids, choose_chapters, section_markers
from ..deps import available
from . import epub


def read(path):
    raw = Path(path).read_bytes()[:256]
    if len(raw) >= 0x80 and raw[0x3c:0x44] == b'BOOKMOBI':
        # MOBI encryptionType is a big-endian uint16 at MOBI header offset 0x0c.
        offset = 0x4e
        if len(raw) >= offset + 14 and int.from_bytes(raw[offset+12:offset+14], 'big') != 0:
            raise BookError('DRM_PROTECTED', 'MOBI/AZW3 content is encrypted.', 'Use an unprotected ebook.')
    if available('fitz'):
        try:
            import fitz
            doc = fitz.open(path)
            pages = [p.get_text(sort=True) for p in doc]
            toc = [{'level': level, 'title': title, 'start': max(page-1, 0)} for level, title, page in doc.get_toc() if page > 0]
            doc.close()
            chapters = choose_chapters(toc, len(pages), unit='section')
            if not chapters:
                chapters = [{'title': f'Section {n}', 'level': 1, 'kind': 'chapter', 'parent': None,
                             'loc_start': i+1, 'loc_end': min(i+20, len(pages)), 'pages': None}
                            for n, i in enumerate(range(0, len(pages), 20), 1)]
                assign_ids(chapters)
            content = {}
            for chapter in chapters:
                start, end = chapter['loc_start'], chapter['loc_end']
                if isinstance(start, int) and isinstance(end, int):
                    content[chapter['id']] = section_markers('\n\n'.join(pages[start-1:end]))[0]
            for chapter in chapters:
                start, end = chapter['loc_start'], chapter['loc_end']
                if isinstance(start, int) and isinstance(end, int):
                    chapter['loc_start'] = round((start-1)/max(len(pages), 1)*100)
                    chapter['loc_end'] = round(end/max(len(pages), 1)*100)
            return {'title': None, 'authors': [], 'backend': 'pymupdf', 'page_count': None,
                    'chapters': chapters, 'content': content, 'warnings': []}
        except Exception:  # noqa: BLE001, S110 - try conversion backends
            pass
    if shutil.which('ebook-convert'):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'converted.epub'
            proc = subprocess.run(['ebook-convert', str(path), str(target)], capture_output=True, text=True, timeout=300, check=False)
            if proc.returncode == 0 and target.exists():
                result = epub.read(target)
                result['backend'] = 'calibre'
                return result
    if available('mobi'):
        try:
            import mobi
            tempdir, filename = mobi.extract(str(path))
            try:
                if Path(filename).suffix.lower() == '.epub':
                    result = epub.read(filename)
                    result['backend'] = 'mobi'
                    return result
                from .epub import HTMLText
                parser = HTMLText()
                parser.feed(Path(filename).read_text(encoding='utf-8', errors='replace'))
                body, _ = section_markers(parser.text())
                chapter = {'id': '1', 'n': 1, 'title': Path(path).stem, 'level': 1, 'kind': 'chapter', 'parent': None,
                           'loc_start': 0, 'loc_end': 100, 'pages': None}
                return {'title': None, 'authors': [], 'backend': 'mobi', 'page_count': None,
                        'chapters': [chapter], 'content': {'1': body}, 'warnings': []}
            finally:
                shutil.rmtree(tempdir, ignore_errors=True)
        except Exception as exc:
            raise BookError('EXTRACTION_FAILED', 'Could not extract MOBI/AZW3.', str(exc)) from exc
    raise BookError('NO_BACKEND', 'No MOBI/AZW3 reader is available.', 'Install PyMuPDF, Calibre, or mobi.')
