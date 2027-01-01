"""Deterministic BFS tree layout: JSON Canvas 1.0 + Mermaid rendering of the concept index."""
import hashlib
import re

from .core import fold

NODE_W, NODE_H = 220, 120
SLOT = NODE_W + 60
Y_STEP = 220


def _hid(name):
    return hashlib.sha1(name.encode('utf-8')).hexdigest()[:12]


def _mermaid_id(name):
    return 'n' + re.sub(r'[^A-Za-z0-9]', '_', name)[:40] + '_' + hashlib.sha1(name.encode('utf-8')).hexdigest()[:6]


def _subtree_width(node, children_map, cache):
    if node in cache:
        return cache[node]
    children = children_map.get(node, [])
    width = SLOT if not children else sum(_subtree_width(c, children_map, cache) for c in children)
    cache[node] = width
    return width


def _layout(roots, children_map):
    positions, cache = {}, {}

    def place(nodes, center_x, depth):
        total = sum(_subtree_width(n, children_map, cache) for n in nodes)
        cursor = center_x - total / 2
        for n in nodes:
            w = _subtree_width(n, children_map, cache)
            cx = cursor + w / 2
            positions[n] = (cx - NODE_W / 2, depth * Y_STEP)
            place(children_map.get(n, []), cx, depth + 1)
            cursor += w
    place(roots, 0, 0)
    return positions


def _descendants(node, children_map, acc=None):
    acc = set() if acc is None else acc
    for child in children_map.get(node, []):
        acc.add(child)
        _descendants(child, children_map, acc)
    return acc


def _related_pairs(concepts, names):
    seen = []
    added = set()
    for c in concepts:
        for rel in c.get('related', []):
            if rel not in names or rel == c['canonical']:
                continue
            pair = tuple(sorted((c['canonical'], rel)))
            if pair in added:
                continue
            added.add(pair)
            seen.append(pair)
    return seen


def build(concepts, topic_label):
    """concepts: list of dicts with canonical, path, parent, related, within one topic scope."""
    names = {c['canonical'] for c in concepts}
    by_name = {c['canonical']: c for c in concepts}
    parent_of = {c['canonical']: c['parent'] for c in concepts if c.get('parent') in names}

    def cycles_back(start):
        seen, cur = set(), start
        while cur in parent_of:
            cur = parent_of[cur]
            if cur == start or cur in seen:
                return True
            seen.add(cur)
        return False

    children_map = {}
    roots = []
    for c in concepts:
        parent = c.get('parent')
        if parent and parent in names and not cycles_back(c['canonical']):
            children_map.setdefault(parent, []).append(c['canonical'])
        else:
            roots.append(c['canonical'])
    for key in children_map:
        children_map[key].sort(key=fold)
    roots.sort(key=fold)
    positions = _layout(roots, children_map)

    node_ids = {name: _hid(f'concept-{name}') for name in positions}
    nodes = [{'id': node_ids[name], 'type': 'file', 'file': f"Papers/{by_name[name]['path']}",
              'x': round(x), 'y': round(y), 'width': NODE_W, 'height': NODE_H}
             for name, (x, y) in positions.items()]

    edges = []
    for parent, children in children_map.items():
        for child in children:
            edges.append({'id': _hid(f'parent-{parent}-{child}'), 'fromNode': node_ids[child],
                          'toNode': node_ids[parent], 'fromSide': 'top', 'toSide': 'bottom'})
    for a, b in _related_pairs(concepts, names):
        edges.append({'id': _hid(f'related-{a}-{b}'), 'fromNode': node_ids[a], 'toNode': node_ids[b],
                      'fromSide': 'right', 'toSide': 'left', 'color': '4', 'label': 'related'})

    all_x = [p[0] for p in positions.values()] or [0]
    header_x = (min(all_x) + max(all_x) + NODE_W) / 2 - 110
    header_y = (min((p[1] for p in positions.values()), default=0)) - 150
    nodes.append({'id': _hid(f'header-{topic_label}'), 'type': 'text', 'text': f'# {topic_label}',
                  'x': round(header_x), 'y': round(header_y), 'width': 220, 'height': 60})
    for root in roots:
        subtree = _descendants(root, children_map) | {root}
        xs = [positions[n][0] for n in subtree]
        ys = [positions[n][1] for n in subtree]
        pad = 30
        gx, gy = min(xs) - pad, min(ys) - pad
        gw, gh = max(xs) + NODE_W - min(xs) + pad * 2, max(ys) + NODE_H - min(ys) + pad * 2
        nodes.append({'id': _hid(f'group-{root}'), 'type': 'group', 'label': root,
                      'x': round(gx), 'y': round(gy), 'width': round(gw), 'height': round(gh)})

    mermaid = _mermaid(children_map, concepts, names)
    stats = {'nodes': len(positions), 'edges': len(edges), 'roots': len(roots)}
    return {'nodes': nodes, 'edges': edges}, mermaid, stats


def _mermaid(children_map, concepts, names):
    ids = {c['canonical']: _mermaid_id(c['canonical']) for c in concepts}
    lines = ['graph TD']
    for name, node_id in ids.items():
        label = name.replace('"', "'")
        lines.append(f'  {node_id}["{label}"]')
    for parent, children in children_map.items():
        for child in children:
            lines.append(f'  {ids[child]} --> {ids[parent]}')
    for a, b in _related_pairs(concepts, names):
        lines.append(f'  {ids[a]} -.-> {ids[b]}')
    return '\n'.join(lines)
