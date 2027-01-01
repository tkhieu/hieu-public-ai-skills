"""A minimal stdlib HTML tree, tolerant of unclosed tags, for ar5iv/LaTeXML pages."""
from html.parser import HTMLParser

VOID_TAGS = {'img', 'br', 'hr', 'meta', 'link', 'input', 'area', 'base', 'col', 'embed', 'source', 'track', 'wbr'}


class Node:
    __slots__ = ('tag', 'attrs', 'children', 'parent')

    def __init__(self, tag, attrs=None, parent=None):
        self.tag = tag
        self.attrs = dict(attrs or [])
        self.children = []
        self.parent = parent

    def cls(self):
        return self.attrs.get('class', '') or ''


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node('root')
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, parent=self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, attrs, parent=self.stack[-1]))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse_tree(html_text):
    builder = TreeBuilder()
    builder.feed(html_text)
    return builder.root


def text_of(node, math_as_latex=True):
    parts = []

    def walk(n):
        if isinstance(n, str):
            parts.append(n)
            return
        if math_as_latex and n.tag == 'math':
            alt = n.attrs.get('alttext')
            parts.append(f'${alt}$' if alt else '')
            return
        for c in n.children:
            walk(c)
    walk(node)
    return ''.join(parts)


def find_all(node, tags, _acc=None, stop_at=()):
    if _acc is None:
        _acc = []
    for child in node.children:
        if isinstance(child, Node):
            if child.tag in tags:
                _acc.append(child)
            if child.tag not in stop_at:
                find_all(child, tags, _acc, stop_at)
    return _acc


def find_first(node, predicate):
    for child in node.children:
        if isinstance(child, Node):
            if predicate(child):
                return child
            found = find_first(child, predicate)
            if found is not None:
                return found
    return None
