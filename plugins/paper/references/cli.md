# Paper CLI quick reference

Every `paper` skill drives one script. Resolve its path from the skill's own base directory, and
run it as a full command:

```bash
python3 "<skill-base-dir>/../../scripts/paper.py" toc 1706.03762
```

In this document and in the skills, `$PAPER` is shorthand for `python3 "<skill-base-dir>/../../scripts/paper.py"`.
Write the full command each time. Do not store it in a shell variable: zsh, the default shell on
macOS, does not split a variable into words, so `$PAPER toc …` would fail there.

Every call prints exactly one JSON object. Check `ok` before you use any other field.
On failure, read `error.code`, `error.message` and `error.hint`, then follow the table below.
Never print a whole section file into the conversation. Read the cached Markdown file at the
returned `path`, and read it in slices when `est_tokens` is large.

## Commands

`$PAPER` in this table is display shorthand only. Before you run a command, expand it to the full
form, for example `python3 "<skill-base-dir>/../../scripts/paper.py" toc 1706.03762`. Never type `$PAPER` into the shell.

| Command | Use it to |
|---|---|
| `$PAPER deps` / `$PAPER deps --install` | See which readers are available. Install PyMuPDF, which is needed for PDF figures and better PDF text. Run the install once, when `deps` shows it missing. It never fails hard. |
| `$PAPER config` | Show the vault, the default note language (`vi` unless changed) and the contact email. |
| `$PAPER config --set-vault PATH --set-lang vi --set-email you@example.com` | Change these settings. Any of the three flags can be given on its own. |
| `$PAPER find "query" [--source arxiv\|s2\|crossref\|biorxiv\|all] [--limit 10] [--since 2023]` | Search for papers. The default source is arXiv. |
| `$PAPER open REF [--force] [--title T]` | Fetch a paper and cache its sections, figures, tables and references. `REF` can be an arXiv id or URL, a DOI, or a local PDF path. Opening is idempotent. `--force` refreshes the paper in place. |
| `$PAPER papers` | List the papers already opened in the vault. |
| `$PAPER toc PAPER` | List sections (`id`, `n`, `title`, `level`, `est_tokens`). |
| `$PAPER extract PAPER --section all\|abstract\|3\|3.2\|2-4\|2,5 [--no-children]` | Get the cached section files: `items` lists the `path` and `est_tokens` of each, in reading order. A section id includes its subsections by default (`3.2` returns `3.2`, `3.2.1`, …). Pass `--no-children` to get only the section itself. |
| `$PAPER figures PAPER [--id F3\|T1] [--kind figure\|table]` | List figures and tables, numbered as the paper numbers them (`F3` is the paper's Figure 3). Each item has a `caption`, `page`, `section` and vault-relative paths: `image` is always a PNG, JPEG, GIF or WebP file that you can look at, or `null` when no viewable image could be produced; `image_original` is the original SVG or PDF when one was converted; `table_md` is the table as Markdown. |
| `$PAPER search PAPER "query" [--limit 20]` | Find passages, with their location markers. |
| `$PAPER related PAPER --kind references\|citations\|recommended [--limit 20]` | Get the bibliography, the papers that cite this one, or recommended papers. `opened: true` marks papers already in the vault. |
| `$PAPER concepts lookup NAME [--alias A ...]` | Check whether a concept already exists, matching on its name or an alias. It returns `exists`, `canonical` and `path`. |
| `$PAPER concepts register NAME --path P [--alias A ...] [--parent NAME] [--related NAME ...] [--topic T] --paper ID` | Add a concept to the shared index, or merge it into an existing one. |
| `$PAPER concepts list [--topic T] [--paper ID]` | List concepts. |
| `$PAPER concepts reindex` | Rebuild the index from the frontmatter of the concept notes. Run it after the user edits concept notes by hand. |
| `$PAPER tree [--topic T]` | Write the topic's `.canvas` file and return its Mermaid text. |
| `$PAPER notes PAPER` | List the notes already written for this paper, so you can link to them and avoid duplicates. |
| `$PAPER safe-name "text"` | Get an Obsidian-safe file name. |
| `$PAPER zotero status` | Check whether the local Zotero HTTP server is reachable and whether write access is authorized. Never needs a vault. |
| `$PAPER zotero authorize` | One-time: ask Zotero for local write access. Raises an "Allow / Always Allow / Deny" dialog **in Zotero itself** — the user must click it. Choosing "Always Allow" stores a key outside the repo so later `open` calls can save automatically; never run this in a loop or assume it succeeded without checking `ok`. |

`PAPER` can be a `paper_id`, an arXiv id or URL, a DOI, the source PDF path, or part of the title.
The global options `--vault PATH` and `--offline` (use the cache only, never the network) go
**before** the subcommand: `$PAPER --offline figures 1706.03762`.

Opening by DOI (bioRxiv/medRxiv or Crossref) gives metadata and the abstract only. For the full
text, open the arXiv version if one exists, or a local PDF. `find --source biorxiv` only resolves
DOI-shaped queries, because bioRxiv has no free-text search API.

## Sections and location markers

Section ids are `abstract`, `1`, `3.2`, `A`, `A.1` and `refs`. Section text carries markers on their
own line:
- `⟦§ 3.2 Title⟧` at each heading.
- `⟦p. 5⟧` at each page start, when the text came from a PDF.
- `⟦Fig 3⟧` and `⟦Table 2⟧`, inline where the paper refers to a figure or table.

In notes, cite them as `(§3.2)`, `(p. 5)`, `(Fig. 3)` or `(Table 2)`. Math is LaTeX. Copy it as-is
into `$…$`.

`open` reports `source_used`:
- `html` gives the best structure.
- `latex` gives the original figures.
- `pdf` is the fallback.

If it reports `withdrawn: true`, warn the user before you continue. `license` is
`{"url", "name"}` or `null`. Show it in the Overview as `[<name>](<url>)`, or as "unknown".

## Zotero integration

`find` and `open` silently check a locally running Zotero 10+ (no zotero.org account needed);
when Zotero is not running, both behave exactly as if Zotero did not exist.

- `find` results may carry `zotero: {"in_library": bool|null, "key", "citekey"}` when Zotero is
  reachable. Mention papers already in the library. `in_library: null` means the check was
  interrupted or ran out of time (never treat it as "not in the library"). If the Zotero lookup
  is slow, `find`'s `warnings` may include a one-line notice that it stopped checking early.
- `open`'s result may carry a `zotero` object: `{"in_library", "created", "key", "citekey",
  "link", "annotations", "notice"}`. `annotations` (only populated when the paper was already in
  Zotero) is a list of `{"type", "text", "comment", "color", "page_label"}` highlights/notes —
  weave a short "Zotero highlights" note into the Overview when non-empty. A `notice` string
  (for example "Not authorized to write to Zotero..." or a library search being interrupted) is
  informational; relay it once, briefly, never as an error. `zotero` is `null`/absent when Zotero
  is not running or `--offline` was passed. Re-opening an already-cached paper (no `--force`)
  re-checks Zotero too, so a paper opened before the user authorized Zotero still gets saved the
  next time it's opened.
- Put `zotero_key`, `citekey` (omit if absent) and `zotero_link` (`zotero://select/library/items/<key>`)
  into the Overview frontmatter when `zotero.key` is present — see obsidian-notes.md.
- If the user asks to save to Zotero and `open`'s `notice` says authorization is needed, tell them
  to run `$PAPER zotero authorize` themselves and approve the Zotero dialog that appears; never
  claim you triggered or clicked it.

## Error handling

| `error.code` | What to do |
|---|---|
| `VAULT_NOT_FOUND` | Ask for the Obsidian vault folder. In Cowork, it must be a connected folder. Then run `config --set-vault`. |
| `PAPER_NOT_FOUND` | Run `papers`. If `hint` lists candidates, ask the user to pick one. Otherwise, offer to `open` the paper, or to `find` it. |
| `BAD_REF` | Show the accepted forms: `2401.12345`, `arxiv.org/abs/…`, `10.1101/…`, or a PDF path. |
| `NETWORK_ERROR` | Say that the network is unreachable. In Cowork, this means egress may be blocked. Offer `--offline` for papers that are already cached, or a local PDF. |
| `RATE_LIMITED` | Wait about 30 seconds and retry once. Do not loop. |
| `NO_CONTENT` | The paper is withdrawn, or has no full text. Show the metadata and abstract from `error.details` (when present), and stop. |
| `NO_BACKEND` | Run `deps --install` once, then retry. If it still fails, name the missing package. |
| `UNSUPPORTED_FORMAT` | Explain that scanned or image-only PDFs are not supported, because there is no OCR. |
| `SECTION_NOT_FOUND` / `FIGURE_NOT_FOUND` | Show `toc` or `figures`, and ask again. |
| `EXTRACTION_FAILED` | Report the message, then retry once with `open --force`. |
| `CONCEPT_NOT_FOUND` | `tree --topic` matched no registered topic (matching ignores case and diacritics). Show the topics listed in `hint`, and ask which one to use. Never invent a new topic just to build a map. |
| `ZOTERO_UNAVAILABLE` | Only from `zotero authorize`/`zotero status`. Tell the user to start Zotero 10+ and enable "Allow other applications on this computer to communicate with Zotero" (Settings > Advanced > General). |
| `ZOTERO_AUTH_DENIED` | The user denied the Zotero dialog, or it timed out. Ask them to retry `zotero authorize` and choose "Always Allow". |

Always relay `warnings`, such as figures without images, or a missing EPS converter, before you continue.
