"""The cross-paper concept index: Papers/Concepts/_index.json."""
import re
from pathlib import Path

from .core import PaperError, atomic_write_json, fold, read_json

EMPTY_INDEX = {'version': 1, 'concepts': {}, 'keys': {}}


def index_path(vault):
    return Path(vault) / 'Papers' / 'Concepts' / '_index.json'


def load_index(vault):
    data = read_json(index_path(vault), None)
    if not data or 'concepts' not in data:
        return {'version': 1, 'concepts': {}, 'keys': {}}
    data.setdefault('keys', {})
    return data


def save_index(vault, index):
    atomic_write_json(index_path(vault), index)


def lookup(vault, name, aliases=None):
    index = load_index(vault)
    for candidate in [name, *(aliases or [])]:
        canonical = index['keys'].get(fold(candidate))
        if canonical:
            entry = index['concepts'][canonical]
            return {'exists': True, 'canonical': canonical, 'path': entry['path'],
                     'aliases': entry['aliases'], 'papers': entry['papers']}
    return {'exists': False, 'canonical': None, 'path': None, 'aliases': [], 'papers': []}


def _creates_cycle(index, canonical, new_parent):
    """Would setting canonical's parent to new_parent close an ancestry loop?"""
    cur = new_parent
    seen = set()
    while cur is not None:
        if cur == canonical:
            return True
        if cur in seen:
            break  # a pre-existing cycle elsewhere; not this call's concern
        seen.add(cur)
        cur = index['concepts'].get(cur, {}).get('parent')
    return False


def register(vault, name, path, aliases=None, parent=None, related=None, topic=None, paper=None):
    aliases = list(aliases or [])
    related = list(related or [])
    index = load_index(vault)
    candidate_keys = {fold(c) for c in [name, *aliases]}
    colliding = []
    for existing_canonical, existing_entry in index['concepts'].items():
        entry_keys = {fold(existing_canonical)} | {fold(a) for a in existing_entry['aliases']}
        if entry_keys & candidate_keys:
            colliding.append(existing_canonical)
    created = not colliding
    merged_from = []
    merge_warnings = []
    if created:
        canonical = name
        entry = {'path': path, 'aliases': [], 'parent': None, 'related': [], 'topics': [], 'papers': []}
        index['concepts'][canonical] = entry
        merged_into = None
    else:
        canonical = colliding[0]  # dict preserves registration order: the first match is the oldest
        entry = index['concepts'][canonical]
        merged_into = canonical if fold(name) != fold(canonical) else None
        for other in colliding[1:]:
            other_entry = index['concepts'].pop(other)
            entry['aliases'] = sorted((set(entry['aliases']) | {other} | set(other_entry['aliases'])) - {canonical},
                                       key=fold)
            entry['papers'] = sorted(set(entry.get('papers', [])) | set(other_entry.get('papers', [])))
            entry['related'] = sorted(set(entry.get('related', [])) | set(other_entry.get('related', [])))
            entry['topics'] = sorted(set(entry.get('topics', [])) | set(other_entry.get('topics', [])))
            if not entry.get('parent') and other_entry.get('parent'):
                candidate_parent = other_entry['parent']
                if _creates_cycle(index, canonical, candidate_parent):
                    merge_warnings.append(
                        f'Did not inherit parent "{candidate_parent}" from merged concept "{other}": '
                        f'it would create an ancestry cycle with "{canonical}".')
                else:
                    entry['parent'] = candidate_parent
            merged_from.append(other)
        # An established entry's path is never overwritten; the caller gets it back in `entry`
        # so the skill appends to the existing note instead of creating a new one.
        if merged_from:
            # Remap any other concept's parent/related that pointed at an absorbed name, then
            # validate the whole parent graph: a remap can itself close a cycle elsewhere.
            for other_canonical, other_entry2 in index['concepts'].items():
                if other_entry2.get('parent') in merged_from:
                    other_entry2['parent'] = canonical
                if any(r in merged_from for r in other_entry2.get('related', [])):
                    other_entry2['related'] = sorted({canonical if r in merged_from else r
                                                        for r in other_entry2['related']})
            for other_canonical, other_entry2 in index['concepts'].items():
                stale_parent = other_entry2.get('parent')
                if stale_parent and _creates_cycle(index, other_canonical, stale_parent):
                    merge_warnings.append(
                        f'Dropped "{other_canonical}"\'s parent "{stale_parent}" after merging '
                        f'"{canonical}": it closed an ancestry cycle.')
                    other_entry2['parent'] = None
    alias_set = set(entry['aliases'])
    if fold(name) != fold(canonical):
        alias_set.add(name)
    alias_set.update(aliases)
    alias_set -= {canonical}
    entry['aliases'] = sorted(alias_set, key=fold)
    if parent:
        resolved_parent = index['keys'].get(fold(parent), parent)
        if _creates_cycle(index, canonical, resolved_parent):
            raise PaperError('BAD_ARGS', f'Setting parent to "{parent}" would create an ancestry cycle.',
                              'Choose a parent that is not a descendant of this concept.')
        entry['parent'] = resolved_parent
    if related:
        resolved = {index['keys'].get(fold(r), r) for r in related}
        entry['related'] = sorted(set(entry.get('related', [])) | resolved)
    if topic and topic not in entry.get('topics', []):
        entry.setdefault('topics', []).append(topic)
    if paper and paper not in entry.get('papers', []):
        entry.setdefault('papers', []).append(paper)
    # Rebuild the key index from scratch: cheap at this scale, and avoids stale entries left
    # behind by a merge (keys that pointed at a now-removed canonical).
    index['keys'] = {}
    for c, e in index['concepts'].items():
        index['keys'][fold(c)] = c
        for alias in e['aliases']:
            index['keys'][fold(alias)] = c
    save_index(vault, index)
    return {'entry': {canonical: entry}, 'created': created, 'merged_into': merged_into, 'merged_from': merged_from,
            'warnings': merge_warnings}


def list_concepts(vault, topic=None, paper=None):
    index = load_index(vault)
    items = []
    for canonical, entry in index['concepts'].items():
        if topic and topic not in entry.get('topics', []):
            continue
        if paper and paper not in entry.get('papers', []):
            continue
        items.append({'canonical': canonical, **entry})
    items.sort(key=lambda e: fold(e['canonical']))
    return items


def _unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    m = re.match(r'^\[\[(.+)\]\]$', value)
    return m.group(1) if m else value


def _split_flow_list(inner):
    parts, cur, in_quote = [], '', False
    for ch in inner:
        if ch == '"':
            in_quote = not in_quote
        if ch == ',' and not in_quote:
            parts.append(cur)
            cur = ''
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    return [p.strip() for p in parts]


def parse_frontmatter(text):
    m = re.match(r'^---\s*\n(.*?)\n---\s*\n?', text, re.DOTALL)
    if not m:
        return {}
    lines = m.group(1).splitlines()
    data, i = {}, 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or ':' not in line:
            i += 1
            continue
        key, _, value = line.partition(':')
        key, value = key.strip(), value.strip()
        if value == '':
            items, j = [], i + 1
            while j < len(lines) and re.match(r'^\s*-\s+', lines[j]):
                items.append(_unquote(re.sub(r'^\s*-\s+', '', lines[j]).strip()))
                j += 1
            data[key] = items if items else None
            i = j if items else i + 1
            continue
        if value.startswith('[') and value.endswith(']'):
            data[key] = [_unquote(x) for x in _split_flow_list(value[1:-1]) if x.strip()]
        else:
            data[key] = _unquote(value)
        i += 1
    return data


def reindex(vault):
    concepts_dir = Path(vault) / 'Papers' / 'Concepts'
    index = {'version': 1, 'concepts': {}, 'keys': {}}
    conflicts = []
    if not concepts_dir.is_dir():
        save_index(vault, index)
        return 0, conflicts
    for path in sorted(concepts_dir.glob('*.md')):
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        fm = parse_frontmatter(text)
        if fm.get('type') != 'paper-concept':
            continue
        canonical = path.stem

        def as_list(value):
            if value is None:
                return []
            return value if isinstance(value, list) else [value]
        entry = {'path': f'Concepts/{path.name}', 'aliases': as_list(fm.get('aliases')),
                 'parent': fm.get('parent') or None, 'related': as_list(fm.get('related')),
                 'topics': as_list(fm.get('topics')), 'papers': as_list(fm.get('papers'))}
        index['concepts'][canonical] = entry
        for key_name in [canonical, *entry['aliases']]:
            key = fold(key_name)
            if key in index['keys'] and index['keys'][key] != canonical:
                conflicts.append({'key': key_name, 'existing': index['keys'][key], 'new': canonical})
                continue
            index['keys'][key] = canonical
    save_index(vault, index)
    return len(index['concepts']), conflicts
