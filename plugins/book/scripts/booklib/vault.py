"""Vault and manifest persistence."""
import json
import os
from pathlib import Path

from .core import BookError, fold


def config_path():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'book-plugin' / 'config.json'


def resolve_vault(explicit=None):
    options = [(explicit, 'argument'), (os.environ.get('BOOK_VAULT'), 'environment')]
    path = config_path()
    if path.exists():
        try:
            options.append((json.loads(path.read_text(encoding='utf-8')).get('vault'), 'config'))
        except (OSError, ValueError):
            pass
    options.extend((str(p), 'obsidian') for p in [Path.cwd(), *Path.cwd().parents] if (p / '.obsidian').is_dir())
    for raw, source in options:
        if raw:
            vault = Path(raw).expanduser().resolve()
            if vault.is_dir():
                return vault, source
            raise BookError('VAULT_NOT_FOUND', f'Vault does not exist: {vault}', 'Choose an existing Obsidian vault folder.')
    raise BookError('VAULT_NOT_FOUND', 'No Obsidian vault found.', 'Pass --vault, set BOOK_VAULT, or run config --set-vault.')


def manifests(vault):
    for file in sorted((vault / 'Books').glob('*/.book/manifest.json')):
        try:
            data = json.loads(file.read_text(encoding='utf-8'))
            data['book_dir'] = str(file.parent.parent)
            yield data
        except (OSError, ValueError, KeyError):
            continue


def find_book(vault, query):
    found = list(manifests(vault))
    exact = [m for m in found if m['book_id'] == query]
    if not exact:
        candidate = Path(query).expanduser()
        if candidate.is_file():
            import hashlib
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
            exact = [m for m in found if m.get('sha256') == digest]
    if not exact:
        exact = [m for m in found if fold(query) in fold(m['title'])]
    if len(exact) != 1:
        hint = ', '.join(f"{m['book_id']}: {m['title']}" for m in exact) if exact else 'Run books or open the source file first.'
        raise BookError('BOOK_NOT_FOUND', 'Book reference is ambiguous.' if exact else f'Book not found: {query}', hint)
    return exact[0]
