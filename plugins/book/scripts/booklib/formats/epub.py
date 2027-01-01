"""EPUB 2/3 reader with a standard-library fallback."""
import html
import re
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote

from ..core import BookError, assign_ids, chapter_kind, choose_chapters, section_markers
from ..deps import available


class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip = [], 0
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1
        if self.skip:
            return
        if re.fullmatch(r'h[1-6]', tag):
            self.parts.append('\n\n' + '#' * int(tag[1]) + ' ')
        elif tag in ('p', 'div', 'section', 'article', 'li', 'blockquote'):
            self.parts.append('\n\n')
        elif tag == 'br':
            self.parts.append('\n')
    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.skip:
            self.skip -= 1
        elif not self.skip and tag in ('p', 'div', 'section', 'article', 'li', 'blockquote'):
            self.parts.append('\n')
    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)
    def text(self):
        result = html.unescape(''.join(self.parts))
        result = re.sub(r'[ \t]+', ' ', result)
        return re.sub(r'\n{3,}', '\n\n', result).strip()


def _local(tag):
    return tag.rsplit('}', 1)[-1]


def _text(node, name):
    return next((''.join(child.itertext()).strip() for child in node.iter() if _local(child.tag) == name), '')


def _resolve(base, href):
    return str(PurePosixPath(base).parent / unquote(href.split('#')[0]))


def _nav(z, filename):
    root = ET.fromstring(z.read(filename))
    entries = []
    for nav in root.iter():
        if _local(nav.tag) == 'nav' and ('toc' in str(nav.attrib.get('{http://www.idpf.org/2007/ops}type', 'toc'))):
            for item in nav.iter():
                if _local(item.tag) == 'a' and item.attrib.get('href'):
                    entries.append((_resolve(filename, item.attrib['href']), ''.join(item.itertext()).strip()))
            break
    return entries


def _ncx(z, filename):
    root = ET.fromstring(z.read(filename))
    result = []
    for point in root.iter():
        if _local(point.tag) == 'navPoint':
            label = _text(point, 'text')
            src = next((x.attrib.get('src') for x in point if _local(x.tag) == 'content'), None)
            if src:
                result.append((_resolve(filename, src), label))
    return result


def _read_zip(path):
    with zipfile.ZipFile(path) as z:
        encrypted = set()
        if 'META-INF/encryption.xml' in z.namelist():
            root = ET.fromstring(z.read('META-INF/encryption.xml'))
            for data in root.iter():
                if _local(data.tag) == 'EncryptedData':
                    encrypted.update(unquote(x.attrib['URI']).lstrip('/') for x in data.iter()
                                     if _local(x.tag) == 'CipherReference' and x.attrib.get('URI'))
        container = ET.fromstring(z.read('META-INF/container.xml'))
        opf = next(e.attrib['full-path'] for e in container.iter() if _local(e.tag) == 'rootfile')
        root = ET.fromstring(z.read(opf))
        metadata = next(x for x in root if _local(x.tag) == 'metadata')
        title = _text(metadata, 'title')
        authors = [''.join(x.itertext()).strip() for x in metadata if _local(x.tag) == 'creator']
        manifest = next(x for x in root if _local(x.tag) == 'manifest')
        items = {x.attrib['id']: x.attrib for x in manifest}
        spine = next(x for x in root if _local(x.tag) == 'spine')
        ordered = [items[x.attrib['idref']] for x in spine if x.attrib.get('idref') in items]
        content_paths = {_resolve(opf, item['href']) for item in ordered}
        if encrypted & content_paths:
            raise BookError('DRM_PROTECTED', 'EPUB content is encrypted.', 'Use an unprotected EPUB.')
        nav_item = next((x for x in items.values() if 'nav' in x.get('properties', '').split()), None)
        ncx_item = next((x for x in items.values() if x.get('media-type') == 'application/x-dtbncx+xml'), None)
        names = {}
        try:
            if nav_item:
                names = dict(_nav(z, _resolve(opf, nav_item['href'])))
            if not names and ncx_item:
                names = dict(_ncx(z, _resolve(opf, ncx_item['href'])))
        except (KeyError, ET.ParseError):
            pass
        sections = []
        for item in ordered:
            filename = _resolve(opf, item['href'])
            if filename not in z.namelist():
                continue
            parser = HTMLText()
            parser.feed(z.read(filename).decode('utf-8', 'replace'))
            body = parser.text()
            if not body:
                continue
            heading = next((m.group(1).strip() for line in body.splitlines() if (m := re.match(r'^#{1,6}\s+(.+)', line))), '')
            name = names.get(filename) or heading or PurePosixPath(filename).stem
            sections.append((name, body, filename))
    return title, authors, sections


def read(path):
    try:
        title, authors, sections = _read_zip(path)
    except BookError:
        raise
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
        raise BookError('EXTRACTION_FAILED', 'Could not read EPUB.', str(exc)) from exc
    if not sections:
        raise BookError('EXTRACTION_FAILED', 'EPUB has no readable spine content.')
    backend = 'stdlib'
    if available('fitz'):
        try:
            import fitz
            doc = fitz.open(path)
            toc = [{'level': level, 'title': name, 'start': max(page-1, 0)}
                   for level, name, page in doc.get_toc() if page > 0]
            chapters = choose_chapters(toc, len(doc), unit='section')
            if chapters:
                pages = [page.get_text(sort=True) for page in doc]
                content = {}
                for chapter in chapters:
                    start, end = chapter['loc_start'], chapter['loc_end']
                    heading = next((line.strip() for line in pages[start-1].splitlines() if line.strip()), chapter['title'])
                    body = '# ' + heading + '\n\n' + '\n\n'.join(pages[start-1:end])
                    content[chapter['id']] = section_markers(body)[0]
                    chapter['loc_start'] = round((start-1)/len(pages)*100)
                    chapter['loc_end'] = round(end/len(pages)*100)
                doc.close()
                return {'title': title, 'authors': authors, 'backend': 'pymupdf', 'page_count': None,
                        'chapters': chapters, 'content': content, 'warnings': []}
            doc.close()
        except Exception:  # noqa: BLE001, S110 - try the next backend
            pass
    if available('ebooklib') and available('markdownify'):
        try:
            import ebooklib.epub
            import markdownify
            book = ebooklib.epub.read_epub(str(path))
            converted = {}
            for item in book.get_items():
                if item.get_type() == 9:
                    converted[item.get_name()] = markdownify.markdownify(item.get_content().decode('utf-8', 'replace'))
            if converted and any(filename in converted for _, _, filename in sections):
                sections = [(name, converted.get(filename, body), filename) for name, body, filename in sections]
                backend = 'ebooklib+markdownify'
        except Exception:  # noqa: BLE001, S110 - retain the stdlib result
            pass
    chapters, content = [], {}
    for number, (name, body, _) in enumerate(sections, 1):
        kind = chapter_kind(name)
        marked, _ = section_markers(body)
        chapters.append({'title': name, 'level': 1, 'kind': kind, 'parent': None,
                         'loc_start': round((number-1) / len(sections) * 100), 'loc_end': round(number / len(sections) * 100), 'pages': None})
        content[number] = marked
    assign_ids(chapters)
    content = {chapter['id']: content[index] for index, chapter in enumerate(chapters, 1)}
    return {'title': title, 'authors': authors, 'backend': backend, 'page_count': None,
            'chapters': chapters, 'content': content, 'warnings': []}
