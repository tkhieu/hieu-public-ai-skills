"""Extract sections, figures, tables and math from arXiv HTML (ar5iv/LaTeXML structure)."""
import re
from urllib.parse import urljoin

from ..core import ARXIV_ID_RE, DOI_RE, dedupe_id, slug
from .htmltree import Node, find_all, find_first, parse_tree, text_of

HEADING_TAGS = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
APPENDIX_LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'


def _heading_of(node):
    for c in node.children:
        if isinstance(c, Node) and c.tag in HEADING_TAGS:
            return c
    return None


def _numbered_title(heading):
    tag_span = find_first(heading, lambda n: 'ltx_tag' in n.cls())
    if tag_span is not None:
        number = text_of(tag_span).strip().rstrip('. ')
        full = text_of(heading).strip()
        prefix = text_of(tag_span)
        title = full[len(prefix):].strip(' .:') if full.startswith(prefix) else full
        return number or None, title or full
    full = text_of(heading).strip()
    m = re.match(r'^([A-Za-z]?\d+(?:\.\d+)*)[.\s]+(.+)$', full)
    if m:
        return m.group(1), m.group(2).strip()
    return None, full


def _caption_info(node, tag_classes=('ltx_tag',)):
    """Return (caption_text_or_None, label_number_or_None) for a figure/table float."""
    cap = find_first(node, lambda n: n.tag in ('figcaption', 'caption'))
    if cap is None:
        return None, None
    text = text_of(cap).strip()
    tag = find_first(cap, lambda n: any(c in n.cls() for c in tag_classes))
    number = None
    if tag is not None:
        prefix = text_of(tag)
        if text.startswith(prefix):
            text = text[len(prefix):].strip(' :.')
        m = re.search(r'(\d+)', prefix)
        if m:
            number = int(m.group(1))
    return (text or None), number


def _table_markdown(table):
    rows = []
    for tr in find_all(table, {'tr'}):
        cells = [text_of(c).strip() for c in tr.children if isinstance(c, Node) and c.tag in ('td', 'th')]
        if cells:
            rows.append(cells)
    if not rows:
        return ''
    width = max(len(r) for r in rows)
    rows = [r + [''] * (width - len(r)) for r in rows]
    lines = ['| ' + ' | '.join(rows[0]) + ' |', '| ' + ' | '.join(['---'] * width) + ' |']
    for r in rows[1:]:
        lines.append('| ' + ' | '.join(r) + ' |')
    return '\n'.join(lines)


def extract(html_text, base_url=''):
    root = parse_tree(html_text)
    sections, figures, tables = [], [], []
    counters = {}
    used_ids = set()
    current_section = [None]

    def next_counter(key):
        counters[key] = counters.get(key, 0) + 1
        return counters[key]

    def figure_or_table_number(kind, node):
        _, label_number = _caption_info(node)
        return label_number if label_number is not None else next_counter(kind)

    def render_body(node):
        parts = []

        def walk(n):
            if isinstance(n, str):
                parts.append(n)
                return
            if n.tag == 'section':
                if 'ltx_paragraph' in n.cls():
                    heading = _heading_of(n)
                    if heading is not None:
                        parts.append(f"\n⟦§ {text_of(heading).strip()}⟧\n")
                    for c in n.children:
                        if c is not heading:
                            walk(c)
                return
            if n.tag == 'math':
                alt = n.attrs.get('alttext')
                parts.append(f'${alt}$' if alt else text_of(n))
                return
            if n.tag in HEADING_TAGS:
                return
            if n.tag == 'figure':
                inner_table = find_first(n, lambda x: x.tag == 'table')
                caption, _ = _caption_info(n)
                if inner_table is not None:
                    if caption is None:
                        return  # an uncaptioned table float is not a citable table
                    number = figure_or_table_number('table', n)
                    tables.append({'number': number, 'kind': 'table', 'caption': caption,
                                    'markdown': _table_markdown(inner_table), 'section': current_section[0]})
                    parts.append(f'\n⟦Table {number}⟧\n')
                    return
                number = figure_or_table_number('figure', n)
                src = None
                img = find_first(n, lambda x: x.tag == 'img')
                obj = find_first(n, lambda x: x.tag == 'object')
                if img is not None and img.attrs.get('src'):
                    src = urljoin(base_url, img.attrs['src'])
                elif obj is not None and obj.attrs.get('data'):
                    src = urljoin(base_url, obj.attrs['data'])
                figures.append({'number': number, 'kind': 'figure', 'caption': caption, 'src': src,
                                 'section': current_section[0]})
                parts.append(f'\n⟦Fig {number}⟧\n')
                return
            if n.tag == 'table':
                caption, label_number = _caption_info(n)
                if not caption:
                    # not a citable table float (e.g. an equation-alignment or layout table) -
                    # keep its content (such as nested math) inline instead of tracking it
                    for c in n.children:
                        walk(c)
                    return
                number = label_number if label_number is not None else next_counter('table')
                tables.append({'number': number, 'kind': 'table', 'caption': caption,
                                'markdown': _table_markdown(n), 'section': current_section[0]})
                parts.append(f'\n⟦Table {number}⟧\n')
                return
            if n.tag == 'p':
                for c in n.children:
                    walk(c)
                parts.append('\n\n')
                return
            if n.tag == 'li':
                parts.append('- ')
                for c in n.children:
                    walk(c)
                parts.append('\n')
                return
            for c in n.children:
                walk(c)
        for c in node.children:
            walk(c)
        text = re.sub(r'[ \t]+', ' ', ''.join(parts))
        return re.sub(r'\n{3,}', '\n\n', text).strip()

    appendix_counter = [0]

    def visit(node, depth, parent_path):
        if depth == 0:
            for c in node.children:
                if isinstance(c, Node) and c.tag == 'section':
                    visit(c, 1, ())
                elif isinstance(c, Node):
                    visit(c, 0, parent_path)
            return
        if 'ltx_paragraph' in node.cls():
            return  # folded into the parent's body by render_body(); not an indexed section
        heading = _heading_of(node)
        number, title = _numbered_title(heading) if heading is not None else (None, None)
        if title is None:
            return
        node_id = node.attrs.get('id', '')
        is_appendix = node_id.startswith('Sx')
        low = title.casefold()
        if low.startswith('abstract'):
            kind, sect_id = 'abstract', 'abstract'
        elif 'reference' in low or 'bibliograph' in low:
            kind, sect_id = 'references', 'refs'
        elif is_appendix:
            kind = 'appendix'
            if number:
                sect_id = number
            elif depth == 1:
                appendix_counter[0] += 1
                sect_id = APPENDIX_LETTERS[min(appendix_counter[0], 26) - 1]
            else:
                parent_letter = parent_path[-1] if parent_path else 'A'
                sect_id = f'{parent_letter}.{next_counter(("appendix", parent_path))}'
        elif number:
            kind, sect_id = 'section', number
        else:
            kind, sect_id = 'section', slug(title)[:16] or f'sec{next_counter(parent_path)}'
        sect_id = dedupe_id(used_ids, sect_id)
        current_section[0] = sect_id
        body = render_body(node)
        markdown = f'⟦§ {sect_id} {title}⟧\n\n{body}\n'
        sections.append({'id': sect_id, 'n': sect_id, 'title': title, 'level': depth, 'kind': kind,
                          'markdown': markdown, 'chars': len(markdown)})
        for c in node.children:
            if isinstance(c, Node) and c.tag == 'section' and 'ltx_paragraph' not in c.cls():
                visit(c, depth + 1, parent_path + (sect_id,))

    visit(root, 0, ())
    bibliography = parse_bibliography(root)
    return {'sections': sections, 'figures': figures, 'tables': tables, 'bibliography': bibliography}


def parse_bibliography(root):
    items = []
    for li in find_all(root, {'li'}):
        if 'bibitem' not in li.cls():
            continue
        text = re.sub(r'\s+', ' ', text_of(li)).strip()
        if not text:
            continue
        arxiv_match = ARXIV_ID_RE.search(text)
        doi_match = DOI_RE.search(text)
        items.append({'raw': text, 'arxiv_id': arxiv_match.group(1) if arxiv_match else None,
                       'doi': doi_match.group(0).rstrip('.,);') if doi_match else None})
    return items
