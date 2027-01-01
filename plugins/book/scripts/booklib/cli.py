"""JSON command interface for the book plugin."""
import argparse
import contextlib
import hashlib
import json
import math
import re
import sys
from pathlib import Path

from .core import BookError, fold, safe_name, slug, word_count
from .deps import report
from .vault import config_path, find_book, manifests, resolve_vault


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise BookError('BAD_ARGS', message, 'Run book.py --help for usage.')


def parser():
    p = Parser(prog='book.py')
    p.add_argument('--vault')
    sub = p.add_subparsers(dest='command', required=True, parser_class=Parser)
    def command(name):
        cmd = sub.add_parser(name)
        cmd.add_argument('--vault', dest='command_vault')
        return cmd
    deps = command('deps')
    deps.add_argument('--install', action='store_true')
    config = command('config')
    config.add_argument('--set-vault')
    op = command('open')
    op.add_argument('file')
    op.add_argument('--title')
    op.add_argument('--force', action='store_true')
    command('books')
    toc = command('toc')
    toc.add_argument('book')
    extract = command('extract')
    extract.add_argument('book')
    extract.add_argument('--chapter', required=True)
    search = command('search')
    search.add_argument('book')
    search.add_argument('query')
    search.add_argument('--chapter')
    search.add_argument('--limit', type=int, default=20)
    notes = command('notes')
    notes.add_argument('book')
    safe = command('safe-name')
    safe.add_argument('text')
    return p


def detect(path):
    with path.open('rb') as f:
        head = f.read(128)
    if head.startswith(b'%PDF-'):
        return 'pdf'
    if head.startswith(b'PK\x03\x04') and path.suffix.lower() == '.epub':
        return 'epub'
    if head[60:68] == b'BOOKMOBI' and path.suffix.lower() in ('.mobi', '.azw', '.azw3'):
        return 'mobi'
    raise BookError('UNSUPPORTED_FORMAT', f'Unsupported ebook format: {path.name}', 'Use a text PDF, EPUB, MOBI, or AZW3.')


def _manifest_summary(m):
    return {k: m.get(k) for k in ('book_id', 'book_dir', 'title', 'authors', 'format', 'backend', 'page_count', 'chapters', 'warnings')}


def open_book(args, vault):
    path = Path(args.file).expanduser().resolve()
    if not path.is_file():
        raise BookError('BOOK_NOT_FOUND', f'File not found: {path}', 'Choose an existing ebook file.')
    fmt = detect(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    existing = next((m for m in manifests(vault) if m.get('sha256') == sha), None)
    if existing and not args.force and all('id' in c and 'quality' in c for c in existing['chapters']):
        return _manifest_summary(existing)
    try:
        if fmt == 'pdf':
            from .formats.pdf import read
        elif fmt == 'epub':
            from .formats.epub import read
        else:
            from .formats.mobi import read
        with contextlib.redirect_stdout(sys.stderr):
            result = read(path)
    except BookError:
        raise
    except Exception as exc:
        raise BookError('EXTRACTION_FAILED', f'Could not extract {path.name}.', str(exc)) from exc
    title = args.title or result['title'] or path.stem
    title = safe_name(title)
    for chapter in result['chapters']:
        chapter['quality'] = 'plain'
    book_dir = Path(existing['book_dir']) if existing else vault / 'Books' / title
    existing_manifest = book_dir / '.book' / 'manifest.json'
    if not existing and existing_manifest.is_file():
        try:
            current = json.loads(existing_manifest.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            current = {}
        if current.get('sha256') != sha:
            book_dir = vault / 'Books' / f'{title} ({sha[:8]})'
    cache_dir = book_dir / '.book'
    cache_dir.mkdir(parents=True, exist_ok=True)
    width = max(2, len(str(max((c['n'] or 0 for c in result['chapters']), default=0))))
    for chapter_id, content in result['content'].items():
        target = cache_dir / 'chapters' / f'{int(chapter_id):0{width}d}.md' if chapter_id.isdigit() else cache_dir / 'chapters' / f'{chapter_id}.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
    manifest = {k: result[k] for k in ('title', 'authors', 'backend', 'page_count', 'chapters', 'warnings')}
    manifest.update({'title': title, 'book_id': existing.get('book_id') if existing else slug(title) + '-' + sha[:8], 'sha256': sha,
                     'source': str(path), 'format': fmt, 'book_dir': str(book_dir)})
    (cache_dir / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return _manifest_summary(manifest)


def parse_spec(spec, valid):
    ids = []
    for chunk in spec.split(','):
        chunk = chunk.strip().upper()
        match = re.fullmatch(r'(\d+)(?:-(\d+))?', chunk)
        if match:
            a, b = int(match[1]), int(match[2] or match[1])
            if a < 1 or b < a:
                raise BookError('BAD_ARGS', f'Invalid chapter specification: {spec}', 'Use ascending positive chapter numbers.')
            ids.extend(str(n) for n in range(a, b+1))
        elif re.fullmatch(r'[FBP][1-9]\d*', chunk):
            ids.append(chunk)
        else:
            raise BookError('BAD_ARGS', f'Invalid chapter specification: {spec}', 'Use N, N-M, or comma-separated IDs such as F1 and B2.')
    ids = list(dict.fromkeys(ids))
    invalid = [chapter_id for chapter_id in ids if chapter_id not in valid]
    if invalid:
        raise BookError('CHAPTER_NOT_FOUND', f'Chapter not found: {invalid[0]}', f'Available: {", ".join(valid)}')
    return ids


def cache_file(m, chapter_id):
    width = max(2, len(str(max((c['n'] or 0 for c in m['chapters']), default=0))))
    filename = f'{int(chapter_id):0{width}d}.md' if chapter_id.isdigit() else f'{chapter_id}.md'
    return Path(m['book_dir']) / '.book' / 'chapters' / filename


def extract(m, spec):
    chapters = {c['id']: c for c in m['chapters']}
    items = []
    for chapter_id in parse_spec(spec, chapters):
        chapter = chapters[chapter_id]
        path = cache_file(m, chapter_id)
        if not path.is_file():
            raise BookError('EXTRACTION_FAILED', f'Cached chapter {chapter_id} is missing.', 'Reopen the book with --force.')
        if m['format'] == 'pdf' and chapter['quality'] == 'plain':
            from .deps import available
            if available('fitz') and available('pymupdf4llm'):
                from .formats.pdf import markdown_chapter
                with contextlib.redirect_stdout(sys.stderr):
                    body = markdown_chapter(m['source'], chapter)
                path.write_text(body, encoding='utf-8')
                chapter['quality'] = 'markdown'
                manifest_path = Path(m['book_dir']) / '.book' / 'manifest.json'
                manifest_path.write_text(json.dumps({k: v for k, v in m.items() if k != 'book_dir'}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        body = path.read_text(encoding='utf-8')
        sections = [{'title': match.group(1), 'loc': f'⟦§ {match.group(1)}⟧'}
                    for match in re.finditer(r'^⟦§ (.+)⟧$', body, re.MULTILINE)]
        items.append({'id': chapter_id, 'n': chapter['n'], 'title': chapter['title'], 'quality': chapter['quality'],
                      'path': str(path), 'chars': len(body),
                      'words': word_count(body), 'est_tokens': math.ceil(len(body)/4),
                      'loc_start': chapter['loc_start'], 'loc_end': chapter['loc_end'],
                      'sections': sections})
    return {'items': items}


def search(m, query, chapter=None, limit=20):
    if not query.strip() or limit < 1:
        raise BookError('BAD_ARGS', 'Query must be nonempty and limit at least 1.')
    chapters = {c['id']: c for c in m['chapters']}
    if chapter is not None:
        selected = parse_spec(chapter, chapters)
        if len(selected) != 1:
            raise BookError('BAD_ARGS', 'Search accepts one chapter ID.')
        chapter = selected[0]
    terms = re.findall(r'\w+', fold(query))
    documents = []
    for chapter_id, c in chapters.items():
        if chapter is not None and chapter_id != chapter:
            continue
        path = cache_file(m, chapter_id)
        if not path.is_file():
            raise BookError('EXTRACTION_FAILED', f'Cached chapter {chapter_id} is missing.', 'Reopen the book with --force.')
        body = path.read_text(encoding='utf-8')
        paragraphs = re.split(r'\n\s*\n', body)
        loc = ''
        for paragraph in paragraphs:
            marker = re.search(r'⟦(?:p\. [^⟧]+|§ [^⟧]+|loc \d+%)⟧', paragraph)
            if marker:
                loc = marker.group()
            passage = re.sub(r'⟦(?:p\. [^⟧]+|§ [^⟧]+|loc \d+%)⟧', '', paragraph).strip()
            if passage:
                documents.append((chapter_id, c['title'], loc, passage))
    normalized = [re.findall(r'\w+', fold(d[3])) for d in documents]
    avglen = sum(map(len, normalized))/max(len(normalized), 1)
    df = {term: sum(term in words for words in normalized) for term in terms}
    hits = []
    for (chapter_id, title, loc, passage), words in zip(documents, normalized):
        if not all(term in words for term in terms):
            continue
        score = 0.0
        for term in terms:
            freq = words.count(term)
            idf = math.log(1 + (len(documents) - df[term] + 0.5)/(df[term] + 0.5))
            score += idf * freq * 2.2 / (freq + 1.2 * (0.25 + 0.75 * len(words)/max(avglen, 1)))
        pos = min((fold(passage).find(term) for term in terms if term in fold(passage)), default=0)
        snippet = passage[max(0, pos-100):pos+200].replace('\n', ' ').strip()
        hits.append({'chapter': chapter_id, 'title': title, 'loc': loc, 'snippet': snippet, 'score': round(score, 4)})
    hits.sort(key=lambda h: h['score'], reverse=True)
    return {'hits': hits[:limit]}


def notes(m):
    root = Path(m['book_dir'])
    results = []
    for path in sorted(root.rglob('*.md')):
        if '.book' in path.parts:
            continue
        body = path.read_text(encoding='utf-8', errors='replace')
        front = re.match(r'^---\s*\n(.*?)\n---', body, re.DOTALL)
        kind = re.search(r'^type:\s*(.+)$', front.group(1), re.MULTILINE) if front else None
        results.append({'path': str(path.relative_to(root)), 'type': kind.group(1).strip(' "\'') if kind else None})
    return {'notes': results}


def run(args):
    if args.command == 'deps':
        return report(args.install)
    if args.command == 'safe-name':
        return {'name': safe_name(args.text)}
    if args.command == 'config' and args.set_vault:
        vault = Path(args.set_vault).expanduser().resolve()
        if not vault.is_dir():
            raise BookError('VAULT_NOT_FOUND', f'Vault does not exist: {vault}', 'Choose an existing folder.')
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'vault': str(vault)}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return {'vault': str(vault), 'source': 'config', 'config_path': str(path)}
    vault, source = resolve_vault(args.command_vault or args.vault)
    if args.command == 'config':
        return {'vault': str(vault), 'source': source, 'config_path': str(config_path())}
    if args.command == 'open':
        return open_book(args, vault)
    if args.command == 'books':
        return {'books': [{k: m.get(k) for k in ('book_id', 'title', 'authors', 'book_dir')}
                          | {'chapters_count': sum(c['kind'] == 'chapter' for c in m['chapters'])}
                          for m in manifests(vault)]}
    m = find_book(vault, args.book)
    if args.command == 'toc':
        return {'chapters': m['chapters']}
    if args.command == 'extract':
        return extract(m, args.chapter)
    if args.command == 'search':
        return search(m, args.query, args.chapter, args.limit)
    if args.command == 'notes':
        return notes(m)
    raise BookError('BAD_ARGS', 'Unknown command.')


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        payload = {'ok': True, **run(args)}
        code = 0
    except BookError as exc:
        payload = {'ok': False, 'error': {'code': exc.code, 'message': str(exc), 'hint': exc.hint}}
        code = 1
    except Exception as exc:  # noqa: BLE001 - keep the JSON error contract for unexpected failures
        payload = {'ok': False, 'error': {'code': 'EXTRACTION_FAILED', 'message': str(exc), 'hint': 'Retry or check the ebook and vault.'}}
        code = 1
    print(json.dumps(payload, ensure_ascii=False))
    return code
