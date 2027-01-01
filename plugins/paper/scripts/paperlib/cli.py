"""JSON command interface for the paper plugin."""
import argparse
import contextlib
import hashlib
import json
import math
import re
import sys
from pathlib import Path

from . import canvas as canvas_mod
from . import concepts as concepts_mod
from . import paperops
from . import vault as vault_mod
from . import zotero as zotero_mod
from .core import PaperError, doi_key, est_tokens, fold, safe_name, strip_diacritics
from .deps import report
from .refs import parse_ref
from .sources import arxiv as arxiv_src
from .sources import biorxiv as biorxiv_src
from .sources import crossref as crossref_src
from .sources import s2 as s2_src


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise PaperError('BAD_ARGS', message, 'Run paper.py --help for usage.')


def build_parser():
    p = Parser(prog='paper.py')
    p.add_argument('--vault')
    p.add_argument('--offline', action='store_true')
    sub = p.add_subparsers(dest='command', required=True, parser_class=Parser)

    def command(name):
        cmd = sub.add_parser(name)
        cmd.add_argument('--vault', dest='command_vault')
        cmd.add_argument('--offline', dest='command_offline', action='store_true')
        return cmd

    deps = command('deps')
    deps.add_argument('--install', action='store_true')

    config = command('config')
    config.add_argument('--set-vault')
    config.add_argument('--set-lang')
    config.add_argument('--set-email')

    find = command('find')
    find.add_argument('query')
    find.add_argument('--source', choices=['arxiv', 's2', 'crossref', 'biorxiv', 'all'], default='arxiv')
    find.add_argument('--limit', type=int, default=10)
    find.add_argument('--since', type=int)

    op = command('open')
    op.add_argument('ref')
    op.add_argument('--force', action='store_true')
    op.add_argument('--title')

    command('papers')

    toc = command('toc')
    toc.add_argument('paper')

    extract = command('extract')
    extract.add_argument('paper')
    extract.add_argument('--section', required=True)
    extract.add_argument('--no-children', action='store_true')

    figures = command('figures')
    figures.add_argument('paper')
    figures.add_argument('--id')
    figures.add_argument('--kind', choices=['figure', 'table'])

    search = command('search')
    search.add_argument('paper')
    search.add_argument('query')
    search.add_argument('--limit', type=int, default=20)

    related = command('related')
    related.add_argument('paper')
    related.add_argument('--kind', choices=['references', 'citations', 'recommended'], required=True)
    related.add_argument('--limit', type=int, default=20)

    concepts = command('concepts')
    concepts_sub = concepts.add_subparsers(dest='concepts_command', required=True, parser_class=Parser)

    def concepts_command(name):
        cmd = concepts_sub.add_parser(name)
        cmd.add_argument('--vault', dest='command_vault')
        cmd.add_argument('--offline', dest='command_offline', action='store_true')
        return cmd
    lookup = concepts_command('lookup')
    lookup.add_argument('name')
    lookup.add_argument('--alias', action='append', default=[])
    register = concepts_command('register')
    register.add_argument('name')
    register.add_argument('--path', required=True)
    register.add_argument('--alias', action='append', default=[])
    register.add_argument('--parent')
    register.add_argument('--related', action='append', default=[])
    register.add_argument('--topic')
    register.add_argument('--paper', required=True)
    listc = concepts_command('list')
    listc.add_argument('--topic')
    listc.add_argument('--paper')
    concepts_command('reindex')

    tree = command('tree')
    tree.add_argument('--topic')

    zotero = command('zotero')
    zotero_sub = zotero.add_subparsers(dest='zotero_command', required=True, parser_class=Parser)
    zotero_sub.add_parser('authorize')
    zotero_sub.add_parser('status')

    notes = command('notes')
    notes.add_argument('paper')

    safe = command('safe-name')
    safe.add_argument('text')
    return p


def parse_section_spec(spec, valid_ids):
    if spec.strip().casefold() == 'all':
        return list(valid_ids)
    ids = []
    for chunk in spec.split(','):
        chunk = chunk.strip()
        if not chunk:
            continue
        if chunk.casefold() == 'abstract':
            ids.append('abstract')
            continue
        range_m = re.fullmatch(r'(\d+)-(\d+)', chunk)
        if range_m:
            a, b = int(range_m.group(1)), int(range_m.group(2))
            if b < a:
                raise PaperError('BAD_ARGS', f'Invalid section range: {chunk}', 'Use ascending section numbers.')
            ids.extend(str(n) for n in range(a, b + 1))
            continue
        if chunk == 'refs' or re.fullmatch(r'\d+(\.\d+)*', chunk) or re.fullmatch(r'[A-Z](\.\d+)*', chunk):
            ids.append(chunk)
            continue
        raise PaperError('BAD_ARGS', f'Invalid section specification: {chunk}',
                          'Use all, abstract, N, N.M, N-M, or a comma-separated list.')
    ids = list(dict.fromkeys(ids))
    invalid = [i for i in ids if i not in valid_ids]
    if invalid:
        raise PaperError('SECTION_NOT_FOUND', f'Section not found: {invalid[0]}',
                          f"Available: {', '.join(valid_ids) or '(none)'}")
    return ids


def extract_sections(manifest, spec, include_children=True):
    index = {s['id']: s for s in manifest['sections_index']}
    order = {s['id']: i for i, s in enumerate(manifest['sections_index'])}
    requested = parse_section_spec(spec, list(index.keys()))
    ids, seen = [], set()
    for rid in requested:
        group = [rid]
        if include_children:
            group += [sid for sid in index if sid != rid and sid.startswith(rid + '.')]
        for sid in sorted(group, key=lambda x: order[x]):
            if sid not in seen:
                seen.add(sid)
                ids.append(sid)
    items = []
    for sid in ids:
        s = index[sid]
        path = Path(s['path'])
        if not path.is_file():
            raise PaperError('EXTRACTION_FAILED', f'Cached section {sid} is missing.', 'Reopen the paper with --force.')
        items.append({'id': sid, 'title': s['title'], 'path': str(path), 'chars': s['chars'],
                      'est_tokens': s.get('est_tokens', est_tokens(path.read_text(encoding='utf-8')))})
    return {'items': items}


def search_paper(manifest, query, limit=20):
    if not query.strip() or limit < 1:
        raise PaperError('BAD_ARGS', 'Query must be nonempty and limit at least 1.')
    terms = re.findall(r'\w+', strip_diacritics(query))
    documents = []
    for s in manifest['sections_index']:
        path = Path(s['path'])
        if not path.is_file():
            raise PaperError('EXTRACTION_FAILED', f"Cached section {s['id']} is missing.", 'Reopen the paper with --force.')
        body = path.read_text(encoding='utf-8')
        loc = ''
        for paragraph in re.split(r'\n\s*\n', body):
            marker = re.search(r'⟦(?:p\. [^⟧]+|§ [^⟧]+)⟧', paragraph)
            if marker:
                loc = marker.group()
            passage = re.sub(r'⟦[^⟧]+⟧', '', paragraph).strip()
            if passage:
                documents.append((s['id'], s['title'], loc, passage))
    normalized = [re.findall(r'\w+', strip_diacritics(d[3])) for d in documents]
    avglen = sum(map(len, normalized)) / max(len(normalized), 1)
    df = {term: sum(term in words for words in normalized) for term in terms}
    hits = []
    for (sid, title, loc, passage), words in zip(documents, normalized):
        if not terms or not all(term in words for term in terms):
            continue
        score = 0.0
        for term in terms:
            freq = words.count(term)
            idf = math.log(1 + (len(documents) - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * freq * 2.2 / (freq + 1.2 * (0.25 + 0.75 * len(words) / max(avglen, 1)))
        folded_passage = strip_diacritics(passage)
        pos = min((folded_passage.find(term) for term in terms if term in folded_passage), default=0)
        snippet = passage[max(0, pos - 100):pos + 200].replace('\n', ' ').strip()
        hits.append({'section': sid, 'title': title, 'loc': loc, 'snippet': snippet, 'score': round(score, 4)})
    hits.sort(key=lambda h: h['score'], reverse=True)
    return {'hits': hits[:limit]}


def figures_list(manifest, id_filter=None, kind_filter=None):
    items = manifest.get('figures', [])
    if id_filter:
        items = [i for i in items if i['id'] == id_filter]
        if not items:
            raise PaperError('FIGURE_NOT_FOUND', f'Figure/table not found: {id_filter}',
                              'Run figures without --id to list all.')
    if kind_filter:
        items = [i for i in items if i['kind'] == kind_filter]
    warnings = [f"{i['id']} has no rendered image." for i in items if i['image'] is None and not i.get('table_md')]
    return {'items': items, 'warnings': warnings}


def related_paper(vault, manifest, kind, limit=20, offline=False, email=None):
    warnings, items, source = [], [], None
    arxiv_id, doi = manifest.get('arxiv_id'), manifest.get('doi')
    if not offline and (arxiv_id or doi):
        try:
            items = s2_src.related(kind, arxiv_id=arxiv_id, doi=doi, limit=limit, email=email, offline=offline)
            if items:
                source = 's2'
        except PaperError as exc:
            warnings.append(f'Semantic Scholar failed: {exc}')
    if not items and kind == 'references' and not offline and doi:
        try:
            items = crossref_src.references(doi, limit=limit, email=email, offline=offline)
            if items:
                source = 'crossref'
        except PaperError as exc:
            warnings.append(f'Crossref failed: {exc}')
    if not items:
        refs_path = Path(manifest['paper_dir']) / '.paper' / 'refs.json'
        parsed = vault_mod.read_json(refs_path, []) or []
        items = [{'source': 'parsed', 'title': r.get('raw'), 'authors': [], 'year': None,
                  'arxiv_id': r.get('arxiv_id'), 'doi': r.get('doi'), 'url': None, 'citations': None}
                 for r in parsed][:limit]
        if items:
            source = 'parsed-bibliography'
            warnings.append('Falling back to the parsed bibliography.')
    opened_arxiv = {m.get('arxiv_id') for m in vault_mod.manifests(vault) if m.get('arxiv_id')}
    opened_doi = {doi_key(m.get('doi')) for m in vault_mod.manifests(vault) if m.get('doi')}
    for item in items:
        item['opened'] = bool((item.get('arxiv_id') and item['arxiv_id'] in opened_arxiv) or
                               (doi_key(item.get('doi')) and doi_key(item.get('doi')) in opened_doi))
    return {'items': items, 'source': source, 'warnings': warnings}


def find_papers(query, source='arxiv', limit=10, since=None, offline=False, email=None):
    warnings = []
    sources = {'arxiv': arxiv_src.search, 's2': s2_src.search, 'crossref': crossref_src.search,
               'biorxiv': biorxiv_src.search}
    if source == 'all':
        results, seen_arxiv, seen_doi = [], set(), set()
        applicable, failures = 0, 0
        for name, fn in sources.items():
            if name == 'biorxiv' and not biorxiv_src.is_applicable(query):
                continue  # not a success or a failure: bioRxiv has no free-text search
            applicable += 1
            try:
                kwargs = {'since': since} if name == 'arxiv' else {}
                for r in fn(query, limit=limit, email=email, offline=offline, **kwargs):
                    aid, doi = r.get('arxiv_id'), doi_key(r.get('doi'))
                    if (aid and aid in seen_arxiv) or (doi and doi in seen_doi):
                        continue
                    if aid:
                        seen_arxiv.add(aid)
                    if doi:
                        seen_doi.add(doi)
                    results.append(r)
            except PaperError as exc:
                failures += 1
                warnings.append(f'{name} failed: {exc}')
        if applicable and failures == applicable and not results:
            raise PaperError('NETWORK_ERROR', f'All sources failed for query: {query}',
                              '; '.join(warnings)[-500:] or 'check connection / Cowork egress')
        results = results[:limit]
    else:
        kwargs = {'since': since} if source == 'arxiv' else {}
        results = sources[source](query, limit=limit, email=email, offline=offline, **kwargs)
    if since and source != 'arxiv':
        results = [r for r in results if not r.get('year') or r['year'] >= since]
    zotero_notice = zotero_mod.annotate_matches(results, offline=offline)
    if zotero_notice:
        warnings.append(zotero_notice)
    return {'results': results, 'warnings': warnings}


def papers_list(vault):
    return {'papers': [{'paper_id': m['paper_id'], 'title': m['title'], 'year': m.get('year'),
                        'paper_dir': m['paper_dir'], 'arxiv_id': m.get('arxiv_id')}
                       for m in vault_mod.manifests(vault)]}


def notes_list(manifest):
    root = Path(manifest['paper_dir'])
    results = []
    for path in sorted(root.rglob('*.md')):
        if '.paper' in path.parts:
            continue
        body = path.read_text(encoding='utf-8', errors='replace')
        front = re.match(r'^---\s*\n(.*?)\n---', body, re.DOTALL)
        kind = re.search(r'^type:\s*(.+)$', front.group(1), re.MULTILINE) if front else None
        results.append({'path': str(path.relative_to(root)), 'type': kind.group(1).strip(' "\'') if kind else None})
    return {'notes': results}


HASHED_LABEL_SUFFIX_RE = re.compile(r' \([0-9a-f]{10}\)$')


def _topic_label(topic):
    """A filesystem-safe label for a topic, as a pure function of the topic string alone, so
    the same topic always maps to the same canvas/MOC filename regardless of which other
    topics share the run (a single `tree --topic X` call must agree with `tree`'s full run).
    'All' is reserved for the aggregate scope, so a topic literally named "all" (any case)
    always hashes too, even though safe_name() would otherwise leave it unchanged - and so
    does any topic whose safe name already *looks* like a hashed label (` (<10 hex>)`), so a
    plain label can never collide with another topic's hashed one."""
    safe = safe_name(topic)
    if safe == topic and topic.casefold() != 'all' and not HASHED_LABEL_SUFFIX_RE.search(safe):
        return safe
    digest = hashlib.sha1(topic.encode('utf-8')).hexdigest()
    return f'{safe or "topic"} ({digest[:10]})'


def _resolve_topic(full_topics, topic):
    """Resolve --topic against the registered topics the same way concept names are matched
    (fold(): case/diacritic-insensitive), returning the registered topic's exact spelling.
    'All'/'all' (any case) always means the aggregate and returns None without a lookup.
    Raises CONCEPT_NOT_FOUND - and writes nothing - if zero or more than one topic matches."""
    if topic.casefold() == 'all':
        return None
    key = fold(topic)
    matches = [t for t in full_topics if fold(t) == key]
    if len(matches) == 1:
        return matches[0]
    hint = (f'Matches more than one topic: {", ".join(matches)}' if matches else
            f'Existing topics: {", ".join(full_topics)}' if full_topics else 'No topics are registered yet.')
    raise PaperError('CONCEPT_NOT_FOUND', f'No topic matches: {topic}', hint)


def tree_command(vault, topic=None):
    index = concepts_mod.load_index(vault)
    all_concepts = [{'canonical': name, **entry} for name, entry in index['concepts'].items()]
    full_topics = sorted({t for c in all_concepts for t in c.get('topics', [])})
    if topic:
        resolved = _resolve_topic(full_topics, topic)
    # Check every topic in the index (not just this call's scope) for a label collision, even
    # for a single `tree --topic X` run: X might not collide with itself, but could still
    # collide with some other already-registered topic whose canvas must not be overwritten.
    # _topic_label() guarantees no real topic's label can ever literally equal 'All' (reserved
    # for the aggregate), so only topic-vs-topic collisions need checking here.
    seen = {}
    for src_topic in full_topics:
        label = _topic_label(src_topic)
        key = label.casefold()
        if key in seen:
            raise PaperError('EXTRACTION_FAILED',
                              f'Topics "{seen[key]}" and "{src_topic}" both produce the canvas filename "{label}".',
                              'Rename one of the colliding topics so they differ beyond case.')
        seen[key] = src_topic
    if topic:
        if resolved is None:  # 'All'/'all': the aggregate
            scopes = [('All', all_concepts)]
        else:
            scopes = [(_topic_label(resolved), [c for c in all_concepts if resolved in c.get('topics', [])])]
    else:
        scopes = [(_topic_label(t), [c for c in all_concepts if t in c.get('topics', [])]) for t in full_topics]
        scopes.append(('All', all_concepts))  # always the plain aggregate label; never hashed
    moc_dir = (Path(vault) / 'Papers' / 'Concepts' / '_MOC').resolve()
    results = []
    for label, concepts in scopes:
        canvas, mermaid, stats = canvas_mod.build(concepts, label)
        canvas_path, moc_path = moc_dir / f'{label}.canvas', moc_dir / f'{label}.md'
        for p in (canvas_path, moc_path):
            try:
                p.resolve().relative_to(moc_dir)
            except ValueError:
                raise PaperError('BAD_ARGS', f'Invalid topic name: {topic}', 'Use a simple topic name.')
        canvas_path.parent.mkdir(parents=True, exist_ok=True)
        canvas_path.write_text(json.dumps(canvas, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        results.append({'topic': label, 'canvas_path': str(canvas_path), 'moc_path': str(moc_path),
                        'mermaid': mermaid, **stats})
    return {'topics': results}


def run(args):
    vault_arg = getattr(args, 'command_vault', None) or args.vault
    offline = bool(getattr(args, 'command_offline', False) or args.offline)
    if args.command == 'safe-name':
        return {'name': safe_name(args.text)}
    if args.command == 'deps':
        return report(args.install, offline)
    if args.command == 'config':
        if args.set_vault or args.set_lang or args.set_email:
            vault_mod.set_config(vault=args.set_vault, lang=args.set_lang, email=args.set_email)
        return vault_mod.config_summary(vault_arg)
    cfg = vault_mod.load_config()
    email = cfg.get('email')
    if args.command == 'find':
        return find_papers(args.query, args.source, args.limit, args.since, offline, email)
    if args.command == 'zotero':
        if args.zotero_command == 'authorize':
            return zotero_mod.authorize()
        if args.zotero_command == 'status':
            return zotero_mod.status()
        raise PaperError('BAD_ARGS', 'Unknown zotero subcommand.')
    vault, _source = vault_mod.resolve_vault(vault_arg)
    if args.command == 'open':
        ref = parse_ref(args.ref)
        opener = {'arxiv': paperops.open_arxiv, 'doi': paperops.open_doi, 'path': paperops.open_local_pdf}[ref['kind']]
        return opener(vault, ref, force=args.force, title_override=args.title, email=email, offline=offline)
    if args.command == 'papers':
        return papers_list(vault)
    if args.command == 'concepts':
        if args.concepts_command == 'lookup':
            return concepts_mod.lookup(vault, args.name, args.alias)
        if args.concepts_command == 'register':
            return concepts_mod.register(vault, args.name, args.path, args.alias, args.parent, args.related,
                                           args.topic, args.paper)
        if args.concepts_command == 'list':
            return {'concepts': concepts_mod.list_concepts(vault, args.topic, args.paper)}
        if args.concepts_command == 'reindex':
            count, conflicts = concepts_mod.reindex(vault)
            return {'count': count, 'conflicts': conflicts}
        raise PaperError('BAD_ARGS', 'Unknown concepts subcommand.')
    if args.command == 'tree':
        return tree_command(vault, args.topic)
    m = vault_mod.find_paper(vault, args.paper)
    if args.command == 'toc':
        return {'sections': [{k: s[k] for k in ('id', 'n', 'title', 'level', 'chars', 'est_tokens')}
                             for s in m['sections_index']]}
    if args.command == 'extract':
        return extract_sections(m, args.section, include_children=not args.no_children)
    if args.command == 'figures':
        return figures_list(m, args.id, args.kind)
    if args.command == 'search':
        return search_paper(m, args.query, args.limit)
    if args.command == 'related':
        return related_paper(vault, m, args.kind, args.limit, offline, email)
    if args.command == 'notes':
        return notes_list(m)
    raise PaperError('BAD_ARGS', 'Unknown command.')


def main(argv=None):
    try:
        args = build_parser().parse_args(argv)
        with contextlib.redirect_stdout(sys.stderr):
            payload = {'ok': True, **run(args)}
        code = 0
    except PaperError as exc:
        error = {'code': exc.code, 'message': str(exc), 'hint': exc.hint}
        if exc.details is not None:
            error['details'] = exc.details
        payload = {'ok': False, 'error': error}
        code = 1
    except Exception as exc:  # noqa: BLE001 - keep the JSON error contract for unexpected failures
        payload = {'ok': False, 'error': {'code': 'EXTRACTION_FAILED', 'message': str(exc), 'hint': 'Retry or check the paper and vault.'}}
        code = 1
    print(json.dumps(payload, ensure_ascii=False))
    return code
