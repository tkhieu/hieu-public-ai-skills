"""Vault resolution, config persistence and manifest lookup."""
import json
import os
from pathlib import Path

from .core import PaperError, atomic_write_json, doi_key, fold, read_json
from .refs import parse_ref


def config_path():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'paper-plugin' / 'config.json'


def load_config():
    return read_json(config_path(), {}) or {}


def resolve_vault(explicit=None):
    options = [(explicit, 'argument'), (os.environ.get('PAPER_VAULT'), 'environment')]
    cfg = load_config()
    options.append((cfg.get('vault'), 'config'))
    options.extend((str(p), 'obsidian') for p in [Path.cwd(), *Path.cwd().parents] if (p / '.obsidian').is_dir())
    for raw, source in options:
        if raw:
            vault = Path(raw).expanduser().resolve()
            if vault.is_dir():
                return vault, source
            raise PaperError('VAULT_NOT_FOUND', f'Vault does not exist: {vault}', 'Choose an existing Obsidian vault folder.')
    raise PaperError('VAULT_NOT_FOUND', 'No Obsidian vault found.', 'Pass --vault, set PAPER_VAULT, or run config --set-vault.')


def set_config(vault=None, lang=None, email=None):
    cfg = load_config()
    if vault is not None:
        resolved = Path(vault).expanduser().resolve()
        if not resolved.is_dir():
            raise PaperError('VAULT_NOT_FOUND', f'Vault does not exist: {resolved}', 'Choose an existing folder.')
        cfg['vault'] = str(resolved)
    if lang is not None:
        cfg['lang'] = lang
    if email is not None:
        cfg['email'] = email
    atomic_write_json(config_path(), cfg)
    return cfg


def config_summary(explicit_vault=None):
    cfg = load_config()
    try:
        vault, source = resolve_vault(explicit_vault)
        vault_str = str(vault)
    except PaperError:
        vault_str, source = cfg.get('vault'), 'config' if cfg.get('vault') else None
    return {'vault': vault_str, 'lang': cfg.get('lang', 'vi'), 'email': cfg.get('email'),
            'config_path': str(config_path()), 'source': source}


def manifests(vault):
    for file in sorted((vault / 'Papers').glob('*/.paper/manifest.json')):
        data = read_json(file)
        if data is None:
            continue
        data['paper_dir'] = str(file.parent.parent)
        yield data


def find_paper(vault, query):
    found = list(manifests(vault))
    exact = [m for m in found if m['paper_id'] == query]
    if not exact:
        # Parse the same way `open` would, so a versioned id or an arXiv/DOI URL also matches
        # an already-opened paper (whose stored arxiv_id/doi never carries a version).
        try:
            ref = parse_ref(query)
        except PaperError:
            ref = None
        if ref and ref['kind'] == 'arxiv':
            exact = [m for m in found if m.get('arxiv_id') == ref['arxiv_id']]
        elif ref and ref['kind'] == 'doi':
            exact = [m for m in found if doi_key(m.get('doi')) == doi_key(ref['doi'])]
    if not exact:
        exact = [m for m in found if m.get('arxiv_id') == query]
    if not exact:
        exact = [m for m in found if doi_key(m.get('doi')) == doi_key(query)]
    if not exact:
        candidate = Path(query).expanduser()
        if candidate.is_file():
            import hashlib
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
            exact = [m for m in found if m.get('sha256') == digest]
    if not exact:
        exact = [m for m in found if fold(query) in fold(m['title'])]
    if len(exact) != 1:
        hint = ', '.join(f"{m['paper_id']}: {m['title']}" for m in exact) if exact else 'Run papers or open the paper first.'
        raise PaperError('PAPER_NOT_FOUND', 'Paper reference is ambiguous.' if exact else f'Paper not found: {query}', hint)
    return exact[0]


def save_manifest(paper_dir, manifest):
    cache_dir = Path(paper_dir) / '.paper'
    cache_dir.mkdir(parents=True, exist_ok=True)
    data = {k: v for k, v in manifest.items() if k != 'paper_dir'}
    atomic_write_json(cache_dir / 'manifest.json', data)
