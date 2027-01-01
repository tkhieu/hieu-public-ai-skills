"""Shared helpers: errors, text normalization, atomic writes."""
import json
import math
import os
import re
import tempfile
import unicodedata
from pathlib import Path


class PaperError(Exception):
    def __init__(self, code, message, hint="", details=None):
        super().__init__(message)
        self.code, self.hint, self.details = code, hint, details


ARXIV_ID_RE = re.compile(r'\b(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?\b')
DOI_RE = re.compile(r'\b10\.\d{4,9}/\S+\b')
DOI_URL_PREFIX_RE = re.compile(r'^https?://(?:dx\.|www\.)?doi\.org/', re.IGNORECASE)


def doi_key(doi):
    """Normalize a DOI (bare or as a doi.org URL) to a casefolded matching key, or None."""
    if not doi:
        return None
    return DOI_URL_PREFIX_RE.sub('', doi.strip()).strip('/').casefold() or None


def strip_diacritics(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', value).casefold() if not unicodedata.combining(c))


def fold(value):
    """Normalize a concept name/alias: diacritics stripped, casefolded, punctuation collapsed,
    trailing plural 's' removed when the stem is long enough to be safe."""
    text = strip_diacritics(value)
    text = re.sub(r'[^\w\s]', ' ', text, flags=re.UNICODE)
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) >= 5 and text.endswith('s') and not text.endswith('ss'):
        text = text[:-1]
    return text


def safe_name(value):
    value = re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', '', value)
    value = re.sub(r'\s+', ' ', value).strip(' .')
    return value[:120].rstrip(' .') or 'Untitled'


def slug(value):
    return re.sub(r'[^a-z0-9]+', '-', strip_diacritics(value).encode('ascii', 'ignore').decode()).strip('-') or 'paper'


def word_count(text):
    return len(re.findall(r'\b\w+\b', text, re.UNICODE))


def est_tokens(text):
    return math.ceil(len(text) / 4)


def cc_license_name(url):
    """A short display name ('CC BY 4.0', 'CC0 1.0') for a Creative Commons license URL."""
    if not url:
        return None
    m = re.search(r'creativecommons\.org/(licenses|publicdomain)/([a-z0-9-]+)/([\d.]+)', url, re.IGNORECASE)
    if not m:
        return None
    kind, code, version = m.groups()
    if kind == 'publicdomain' and code == 'zero':
        return f'CC0 {version}'
    return f'CC {code.upper()} {version}'


def import_pymupdf():
    """Import PyMuPDF under its current name, falling back to the deprecated `fitz` alias
    for older installs, so callers never trigger the `import fitz` deprecation warning."""
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        import fitz
        return fitz


def dedupe_id(used_ids, candidate):
    """Return candidate, or candidate-2/-3/... if it already appears in used_ids."""
    if candidate not in used_ids:
        used_ids.add(candidate)
        return candidate
    n = 2
    while f'{candidate}-{n}' in used_ids:
        n += 1
    result = f'{candidate}-{n}'
    used_ids.add(result)
    return result


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.tmp-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_write_json(path, data):
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def read_json(path, default=None):
    path = Path(path)
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default
