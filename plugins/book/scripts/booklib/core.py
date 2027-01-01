"""Shared book models, location handling, and chapter selection."""
import re
import unicodedata


class BookError(Exception):
    def __init__(self, code, message, hint=""):
        super().__init__(message)
        self.code, self.hint = code, hint


def fold(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', value).casefold() if not unicodedata.combining(c))


def safe_name(value):
    value = re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', '', value)
    value = re.sub(r'\s+', ' ', value).strip(' .')
    return value[:120].rstrip(' .') or 'Untitled'


def slug(value):
    return re.sub(r'[^a-z0-9]+', '-', fold(value).encode('ascii', 'ignore').decode()).strip('-') or 'book'


def word_count(text):
    return len(re.findall(r'\b\w+\b', text, re.UNICODE))


def chapter_kind(title):
    name = fold(title).strip()
    if re.match(r'^(?:chapter|chuong)\s+\w+|^\d+[.\s]', name):
        return 'chapter'
    if re.search(r'\b(part|phan)\b', name) and not re.search(r'\bchapter\b', name):
        return 'part'
    if re.search(r'\b(preface|foreword|introduction|prologue|contents|acknowledg|loi noi dau)\b', name):
        return 'front'
    if re.search(r'\b(index|appendix|bibliography|references|glossary|epilogue|afterword)\b', name):
        return 'back'
    return 'chapter'


def assign_ids(chapters):
    """Give numbered chapters their book numbers and other entries stable IDs."""
    chapter_entries = [c for c in chapters if c['kind'] == 'chapter']
    title_numbers = []
    for chapter in chapter_entries:
        match = re.match(r'^(?:chapter|chương)\s+(\d+)\b|^(\d+)(?:[.\s]|$)', chapter['title'], re.IGNORECASE)
        title_numbers.append(int(match.group(1) or match.group(2)) if match else None)
    use_titles = title_numbers == list(range(1, len(chapter_entries) + 1))
    counts = {'front': 0, 'part': 0, 'back': 0, 'chapter': 0}
    prefixes = {'front': 'F', 'part': 'P', 'back': 'B'}
    for chapter in chapters:
        kind = chapter['kind']
        counts[kind] += 1
        if kind == 'chapter':
            number = title_numbers[counts[kind] - 1] if use_titles else counts[kind]
            chapter['n'] = number
            chapter['id'] = str(number)
        else:
            chapter['n'] = None
            chapter['id'] = f'{prefixes[kind]}{counts[kind]}'
    return chapters


def choose_chapters(entries, total, unit='page'):
    """Choose a TOC level with 3-80 chapter-like entries, retaining parts and front/back."""
    entries = [dict(e) for e in entries if e.get('title') and 0 <= e.get('start', -1) < total]
    for e in entries:
        e['kind'] = chapter_kind(e['title'])
    scores = []
    for level in sorted({e['level'] for e in entries}):
        candidates = [e for e in entries if e['level'] == level and e['kind'] == 'chapter']
        matching = [e for e in candidates if re.search(r'(chapter|chương|^\d+[.\s])', e['title'], re.IGNORECASE)]
        if 3 <= len(matching) <= 80:
            scores.append((1, -level, len(matching), level, True))
        elif 3 <= len(candidates) <= 80:
            scores.append((0, -level, len(candidates), level, False))
    if scores:
        _, _, _, level, only_matching = max(scores)
        selected = [e for e in entries if (e['level'] == level and (not only_matching or e['kind'] != 'chapter' or re.search(r'(chapter|chương|^\d+[.\s])', e['title'], re.IGNORECASE))) or e['kind'] == 'part']
    else:
        level = min((e['level'] for e in entries if e['kind'] == 'chapter'), default=None)
        selected = [e for e in entries if e['level'] == level or e['kind'] == 'part'] if level is not None else []
    selected.sort(key=lambda e: e['start'])
    selected = [e for i, e in enumerate(selected) if i == 0 or e['start'] != selected[i-1]['start'] or e['kind'] == 'part']
    if not selected:
        return []
    chapters, parent = [], None
    for i, e in enumerate(selected):
        end = next((x['start'] - 1 for x in selected[i+1:] if x['start'] > e['start'] and x['kind'] != 'part'), total-1)
        if e['kind'] == 'part':
            parent = e['title']
        chapters.append({'title': e['title'],
                         'level': e['level'], 'kind': e['kind'], 'parent': parent if e['kind'] != 'part' else None,
                         'loc_start': e['start'] + 1, 'loc_end': max(e['start'], end) + 1,
                         'pages': [e['start']+1, max(e['start'], end)+1] if unit == 'page' else None})
    return assign_ids(chapters)


def section_markers(text):
    """Mark headings and approximately 2,000 character progress intervals."""
    lines = text.splitlines()
    result, sections, count = [], [], 0
    length = max(len(text), 1)
    next_mark = 2000
    for line in lines:
        heading = re.match(r'^#{1,6}\s+(.+)', line)
        if heading:
            title = heading.group(1).strip()
            marker = f'⟦§ {title}⟧'
            result.append(marker)
            sections.append({'title': title, 'loc': marker})
        while count + len(line) >= next_mark:
            cut = next_mark - count
            result.append(line[:cut])
            line = line[cut:]
            count += cut
            result.append(f'⟦loc {min(100, round(count / length * 100))}%⟧')
            next_mark += 2000
        result.append(line)
        count += len(line) + 1
    return '\n'.join(result).strip() + '\n', sections
