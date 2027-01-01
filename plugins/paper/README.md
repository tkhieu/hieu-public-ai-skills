# paper

Finds, fetches, and caches a scientific paper's sections, figures, tables, and references (arXiv first, plus Semantic Scholar, Crossref, and bioRxiv/medRxiv), then drives a family of skills that read, explain, critique, quiz, and compare papers — writing Obsidian notes in Vietnamese by default, with optional two-way sync to a local Zotero library.

**Use it for:** finding papers on a topic, reading and understanding a paper (including its figures and math), extracting insights, building a cross-paper concept tree, critiquing a paper against later work, or quizzing yourself on it — all saved as linked Obsidian notes.

**Do not use it for:** scanned/image-only PDFs (no OCR — `UNSUPPORTED_FORMAT`), or as a general Zotero *write* client beyond the narrow, idempotent sync this plugin performs (see [Zotero integration](#zotero-integration)) — it never edits an existing item's own metadata and never deletes anything; the only write to a pre-existing object is completing an unfinished PDF attachment.

## Requirements & setup

- Python 3 and the bundled CLI at `plugins/paper/scripts/paper.py` (no installation step; skills invoke it with `python3`).
- An Obsidian vault folder, resolved in this order: `--vault PATH`, the `PAPER_VAULT` environment variable, the value saved at `${XDG_CONFIG_HOME:-$HOME/.config}/paper-plugin/config.json`, or the nearest ancestor of the current directory containing `.obsidian/` (`paperlib/vault.py:18-29`). If none resolve, the CLI returns `VAULT_NOT_FOUND` and the skill asks for the vault, then runs `config --set-vault`.
- Default note language `vi` (Vietnamese) and an optional contact email, both stored in the same config file:

  ```bash
  python3 plugins/paper/scripts/paper.py config
  python3 plugins/paper/scripts/paper.py config --set-vault PATH --set-lang vi --set-email you@example.com
  ```

  The email is a courtesy identifier only, never required: the shared fetcher (`paperlib/net.py:214-229`) puts it in the `User-Agent` header (`paper-plugin/1.0 (+mailto:you@example.com)`) of every outgoing HTTP request made through it, which in practice includes arXiv, Crossref, Semantic Scholar, and bioRxiv/medRxiv — not Crossref/arXiv alone.
- Optional: set `S2_API_KEY` to raise Semantic Scholar rate limits. No API key is needed for arXiv.
- Optional, better PDF handling: `pymupdf` (required to extract figures from PDF-only papers; without it the plugin falls back to `pypdf`, which is preinstalled in Cowork). Check with:

  ```bash
  python3 plugins/paper/scripts/paper.py deps
  python3 plugins/paper/scripts/paper.py deps --install   # best-effort install of PyMuPDF
  ```
- Optional Zotero integration: Zotero 10 or later, running locally, with **Settings → Advanced → General → "Allow other applications on this computer to communicate with Zotero"** enabled, exposing its local API on `http://127.0.0.1:23119`. No zotero.org account or API key is used. See [Zotero integration](#zotero-integration).
- In Claude Code, the `paper-researcher` and `paper-critic` agents can run web research in parallel with note drafting; every skill also works without them.
- In Claude Cowork, connect the vault folder and allow network access to arxiv.org.

## Quick start

```bash
# 1. Check reader backends once
python3 plugins/paper/scripts/paper.py deps

# 2. Find a paper
python3 plugins/paper/scripts/paper.py find "attention is all you need"

# 3. Open it (by arXiv id, URL, DOI, or local PDF path)
python3 plugins/paper/scripts/paper.py open 1706.03762 --vault /path/to/vault

# 4. List its sections
python3 plugins/paper/scripts/paper.py toc 1706.03762
```

In normal use, drive this through the slash commands below instead of the CLI directly — start with `/paper:open` (or `/paper:find` if you don't have an id yet), since every other `/paper:*` command needs a paper that is already open.

## Command reference

| Command | Arguments | What it does | Note written |
|---|---|---|---|
| `/paper:find` | `<topic or question> [since year]` | Searches arXiv (and optionally Semantic Scholar, Crossref, bioRxiv/medRxiv), ranks and summarizes candidates | `Papers/_Find/<date> <query>.md` (optional) |
| `/paper:open` | `<arXiv id \| URL \| DOI \| PDF path>` | Fetches and caches sections, figures, tables, references; writes the overview note | `00 Overview.md` |
| `/paper:read` | `[paper] [section] [language] [depth]` | Explains the whole paper or one section, including what figures show, in plain language | `01 Reading.md` or `Sections/<id> <title>.md` |
| `/paper:figures` | `[paper] [F3 \| T1 \| all]` | Reads each figure/table image: axes, trends, the authors' claim, a critical check | `02 Figures.md` |
| `/paper:insights` | `[paper] [language]` | Contributions, method, exact results with locations, assumptions, limitations, reusable ideas | `03 Insights.md` |
| `/paper:concepts` | `[paper] [max concepts]` | Atomic concept notes shared across papers, deduplicated by canonical name/alias | `Papers/Concepts/<Concept>.md` |
| `/paper:tree` | `[topic \| all]` | Knowledge tree per topic: a Map of Content with Mermaid, plus an Obsidian Canvas | `Papers/Concepts/_MOC/<Topic>.md` and `.canvas` |
| `/paper:quiz` | `[paper] [take \| generate] [size]` | Bloom-level quiz plus Spaced Repetition flashcards; can run the quiz in chat and record your score | `04 Quiz.md` |
| `/paper:related` | `[paper] [references \| citations \| recommended \| all]` | References, citing papers, and recommendations, with a suggested reading order | section inside `00 Overview.md` |
| `/paper:compare` | `<paper A> <paper B> [more papers]` | Two or more papers side by side, comparing results only on comparable settings | `Papers/_Compare/<A> vs <B>.md` |
| `/paper:critique` | `[paper] [language]` | Peer-review-style critique plus later replications/challenges | `05 Critique.md` |
| `/paper:ask` | `[paper] <question>` | Cited answer to any question about a paper | `Q&A/<date> <question>.md` (optional) |

Each skill is backed by one CLI, invoked as `python3 "<skill-base-dir>/../../scripts/paper.py" <subcommand> ...` (shown as `$PAPER` below — always write the full command; do not store it in a shell variable, since zsh does not word-split it).

## Typical workflows

- **Find → open → read → quiz:** `/paper:find "topic"` → `/paper:open <chosen id>` → `/paper:read` → `/paper:quiz`.
- **Deep dive on figures:** after `/paper:open`, run `/paper:figures all` to walk through every figure/table image before `/paper:read`.
- **Build a knowledge base across papers:** `/paper:concepts` on each paper you open, then `/paper:tree <topic>` to see the Map of Content.
- **Decide between approaches:** `/paper:compare <paper A> <paper B>`.
- **Check whether a paper still holds up:** `/paper:critique`, which looks for replications, failed reproductions, and superseding work.
- **Zotero users:** run `/paper:open` as usual; if Zotero is running and reachable, matching/creation happens silently (see below). If you want write access enabled, run `$PAPER zotero authorize` once yourself and approve the Zotero dialog.

## Outputs

Per-paper notes live under `<vault>/Papers/<year> <Short title>/` (figure images in its `Figures/` subfolder). Shared concept/comparison/search notes live directly under `<vault>/Papers/`:

| Skill | Note path |
|---|---|
| open | `paper_dir/00 Overview.md` |
| read | `paper_dir/01 Reading.md`, or `paper_dir/Sections/<id> <title>.md` for one section |
| figures | `paper_dir/02 Figures.md` (images already in `paper_dir/Figures/`) |
| insights | `paper_dir/03 Insights.md` |
| quiz | `paper_dir/04 Quiz.md` (appended to, not overwritten) |
| critique | `paper_dir/05 Critique.md` |
| ask | `paper_dir/Q&A/<YYYY-MM-DD> <short question>.md` |
| concepts | `Papers/Concepts/<Concept>.md` (shared, appended to) |
| tree | `Papers/Concepts/_MOC/<Topic>.md` and `<Topic>.canvas` |
| compare | `Papers/_Compare/<Paper A> vs <Paper B>.md` |
| find | `Papers/_Find/<YYYY-MM-DD> <query>.md` (only if the user wants it saved) |

If a note already exists, the skill asks whether to overwrite, create a new version (`… v2.md`), or cancel — except `04 Quiz.md` and concept notes, which are appended to. Titles are passed through `safe-name` first. If a note's language differs from the configured default, its file name gets a ` (<lang>)` suffix, e.g. `03 Insights (en).md`.

Frontmatter (YAML), per-paper notes:

```yaml
---
type: paper-insights   # paper-overview | paper-reading | paper-figures | paper-insights | paper-quiz | paper-critique | paper-qa | paper-compare | paper-find
paper: "[[00 Overview|<Paper title>]]"
arxiv: "1706.03762"     # omitted if none
authors: ["Ashish Vaswani", "Noam Shazeer"]
year: 2017
section: "3.2"          # omitted unless the note is about one section
lang: vi
source: "https://arxiv.org/abs/1706.03762"
tags: [paper, paper/1706.03762]
created: 2026-10-01
---
```

On `00 Overview.md` only, when Zotero sync produced a `zotero.key`, three extra keys follow `source`: `zotero_key`, `citekey` (omitted if Better BibTeX isn't installed), and `zotero_link` (`zotero://select/library/items/<key>`).

Concept notes get their own frontmatter (`type: paper-concept`, `aliases`, `parent`, `related`, `topics`, `papers`, `tags`, `created`) — link values are quoted so Obsidian's graph/backlinks pick them up.

Body conventions: an `H1` title, a `> [!summary]` callout, generous wikilinks, figures embedded as `![[Fig 03.png]]` with an italic caption, and callouts `> [!quote]`, `> [!example]`, `> [!tip]`, `> [!warning]`, `> [!question]`, `> [!abstract]`. Paper citations are `(§3.2)`, `(p. 5)`, `(Fig. 3)`, `(Table 2)`; other papers are cited as `[Author et al., Year](url)`; web sources collect under a final `## Sources` heading.

Caches: opened papers' sections/figures/references live inside the vault, under the paper's own folder. A small request-throttle cache lives at `${XDG_CACHE_HOME:-$HOME/.cache}/paper-plugin/throttle.json` (enforces arXiv's "one request per 3 seconds" policy) — it holds no paper content.

## Helper CLI reference (`scripts/paper.py`)

```
usage: paper.py [-h] [--vault VAULT] [--offline]
                {deps,config,find,open,papers,toc,extract,figures,search,related,concepts,tree,zotero,notes,safe-name} ...
```

`--vault PATH` and `--offline` are global options that go **before** the subcommand, e.g. `python3 paper.py --offline figures 1706.03762`. `--offline` blocks every request to arXiv/Semantic Scholar/Crossref/bioRxiv. Commands that read an already cached arXiv or DOI paper (`open` on that paper, `figures`, `toc`, and the like) keep working from the cache. A local PDF is different: `open /path/paper.pdf` reads the original file before it looks at the cache, so it fails with `PAPER_NOT_FOUND` if that file has been moved or deleted, even under `--offline`. `find` has no cached search path, so `--offline find` fails with `NETWORK_ERROR`; search requires the network. It does **not** cover `zotero status` or `zotero authorize`: both always probe the local Zotero HTTP server on `127.0.0.1:23119` regardless of `--offline` (`paperlib/cli.py:404-423` dispatches them before the offline flag is consulted) — that's a local-only connection, not the public internet, but it is still network I/O that `--offline` does not suppress.

| Subcommand | Arguments | Use it to |
|---|---|---|
| `deps` | `[--install]` | See which readers are available; `--install` best-effort installs PyMuPDF (never fails hard) |
| `config` | `[--set-vault PATH] [--set-lang vi] [--set-email you@example.com]` | Show or change the vault, default note language, and contact email (any subset of the three flags) |
| `find` | `"query" [--source arxiv\|s2\|crossref\|biorxiv\|all] [--limit 10] [--since 2023]` | Search for papers; default source is arXiv |
| `open` | `REF [--force] [--title T]` | Fetch a paper and cache its sections, figures, tables, references. `REF` is an arXiv id/URL, a DOI, or a local PDF path. Idempotent; `--force` refreshes in place |
| `papers` | | List papers already opened in the vault |
| `toc` | `PAPER` | List sections: `id`, `n`, `title`, `level`, `est_tokens` |
| `extract` | `PAPER --section all\|abstract\|3\|3.2\|2-4\|2,5 [--no-children]` | Get cached section files (`path`, `est_tokens` per item, in reading order). A section id includes subsections by default |
| `figures` | `PAPER [--id F3\|T1] [--kind figure\|table]` | List figures/tables with `caption`, `page`, `section`, and vault-relative `image` (viewable PNG/JPEG/GIF/WebP, or `null`), `image_original` (SVG/PDF source), `table_md` |
| `search` | `PAPER "query" [--limit 20]` | Find passages with location markers |
| `related` | `PAPER --kind references\|citations\|recommended [--limit 20]` | Bibliography, citing papers, or recommendations; `opened: true` flags papers already in the vault |
| `concepts lookup` | `NAME [--alias A ...]` | Check whether a concept exists, by name or alias |
| `concepts register` | `NAME --path P [--alias A ...] [--parent NAME] [--related NAME ...] [--topic T] --paper ID` | Add or merge a concept into the shared index |
| `concepts list` | `[--topic T] [--paper ID]` | List concepts |
| `concepts reindex` | | Rebuild the index from concept notes' frontmatter (run after manual edits) |
| `tree` | `[--topic T]` | Write the topic's `.canvas` file; return its Mermaid text |
| `notes` | `PAPER` | List notes already written for this paper |
| `safe-name` | `"text"` | Get an Obsidian-safe file name |
| `zotero status` | | Check whether the local Zotero server is reachable and write access is authorized (never needs a vault) |
| `zotero authorize` | | One-time: request local write access (raises an in-Zotero "Allow/Always Allow/Deny" dialog the user must click) |

`PAPER`/`REF` can be a `paper_id`, an arXiv id/URL, a DOI, the source PDF path, or part of the title. Every call prints exactly one JSON object with an `ok` field; on failure check `error.code`, `error.message`, `error.hint`.

Opening by DOI (bioRxiv/medRxiv or Crossref) gives metadata and abstract only — for full text, open the arXiv version or a local PDF. `find --source biorxiv` only resolves DOI-shaped queries (bioRxiv has no free-text search API).

Section ids: `abstract`, `1`, `3.2`, `A`, `A.1`, `refs`. Location markers in cached text: `⟦§ 3.2 Title⟧` (heading), `⟦p. 5⟧` (PDF page start), `⟦Fig 3⟧`/`⟦Table 2⟧` (inline references) — cited in notes as `(§3.2)`, `(p. 5)`, `(Fig. 3)`, `(Table 2)`. Math stays as LaTeX, copied as-is into `$…$`.

`open` reports `source_used`: `html` (best structure), `latex` (original figures), or `pdf` (fallback). Requests to arXiv are throttled to one every 3 seconds per arXiv's API terms. If `withdrawn: true` is reported, warn the user before continuing; `license` is `{"url", "name"}` or `null` — show it as `[<name>](<url>)` or "unknown".

## Zotero integration

`find` and `open` silently check a locally running Zotero 10+ over its local HTTP server; when Zotero isn't running, both behave exactly as if it didn't exist — no setup is required to use the rest of the plugin.

- **a) Find:** results may carry `zotero: {"in_library": bool|null, "key", "citekey"}`. Mention papers already in the library; `in_library: null` means the check was interrupted or timed out — never treat that as "not in the library." A one-line warning may appear in `find`'s `warnings` if the Zotero lookup was slow.
- **b) Open:** the result may carry `zotero: {"in_library", "created", "key", "citekey", "link", "annotations", "notice"}`. `annotations` (only populated when the paper was already in Zotero) lists highlights/notes to weave into the Overview. A `notice` string (e.g. authorization needed, or a search interrupted) is informational — relay it once, briefly, never as an error.
- **c) Offline / closed Zotero:** for `find` and `open`, a closed Zotero or `--offline` skips the Zotero check entirely for these two commands, so no new Zotero lookup happens. For a paper that was never synced, `zotero` is `null` or absent. For a cached paper that was synced earlier, `open` keeps the Zotero value stored in its manifest, so the result can show earlier, possibly stale Zotero information that was not re-checked this time; re-opening a cached paper later re-checks Zotero, so a paper opened before authorization still gets saved on its next `open`. This is distinct from `zotero status`/`zotero authorize`, which always probe Zotero locally even under `--offline` (see the CLI reference above).
- **d) Writes require explicit user authorization:** the plugin never raises the Zotero authorization dialog itself — only `$PAPER zotero authorize`, run by the user, does, and only the user can click "Allow"/"Always Allow" in Zotero. If `open`'s `notice` says authorization is needed, tell the user to run `zotero authorize` themselves; never claim you triggered or clicked the dialog.

Zotero sync only ever matches-or-creates (by DOI, then arXiv id, then normalized title) and attaches or repairs a PDF attachment when one is missing or incomplete — it never edits an existing item's own metadata and never deletes anything. The one write it makes to something that already exists is completing a PDF attachment record that was left without a registered file by a previous attempt, which re-runs the upload against that *same* attachment's key rather than creating a new one (`references/zotero.md:47-63`). A Zotero item is only created when the relevant library scan completed in full (an interrupted or capped scan degrades to a notice instead of risking a duplicate).

## Troubleshooting / FAQ

| `error.code` | What it means | What to do |
|---|---|---|
| `VAULT_NOT_FOUND` | No vault resolved | Ask for the vault folder (in Cowork, a connected folder), then `config --set-vault` |
| `PAPER_NOT_FOUND` | No match for the given paper | Run `papers`; if `hint` lists candidates, ask the user to pick one; otherwise offer `open` or `find` |
| `BAD_REF` | Reference isn't a recognized form | Show accepted forms: `2401.12345`, `arxiv.org/abs/…`, `10.1101/…`, or a PDF path |
| `NETWORK_ERROR` | Network unreachable (Cowork egress may be blocked) | Offer `--offline` for already-cached papers, or a local PDF |
| `RATE_LIMITED` | Hit a rate limit | Wait ~30s and retry once; don't loop |
| `NO_CONTENT` | Paper withdrawn or has no full text | Show metadata/abstract from `error.details` if present, then stop |
| `NO_BACKEND` | Missing reader package | Run `deps --install` once, then retry; name the missing package if it still fails |
| `UNSUPPORTED_FORMAT` | Scanned/image-only PDF | Explain there is no OCR support |
| `SECTION_NOT_FOUND` / `FIGURE_NOT_FOUND` | Requested section/figure doesn't exist | Show `toc` or `figures`, ask again |
| `EXTRACTION_FAILED` | Extraction failed | Report the message; retry once with `open --force` |
| `CONCEPT_NOT_FOUND` | `tree --topic` matched no registered topic | Show topics from `hint`; never invent a new topic just to build a map |
| `ZOTERO_UNAVAILABLE` | From `zotero authorize`/`zotero status` only | Tell the user to start Zotero 10+ and enable local API access in Settings → Advanced |
| `ZOTERO_AUTH_DENIED` | User denied the dialog, or it timed out | Ask them to retry `zotero authorize` and choose "Always Allow" |

Always relay any `warnings` (e.g. figures without images, a missing EPS converter) before continuing.

Run the test suite with:

```bash
python3 -B -m unittest discover -s plugins/paper/scripts/tests -v
```

## For AI agents

- **Precondition:** run `/paper:open` before any other `/paper:*` command on a given paper — every other command assumes cached sections already exist. Use `/paper:find` first if you don't have an id/DOI/PDF yet.
- **Invocation rule:** always expand `$PAPER` to the full `python3 "<skill-base-dir>/../../scripts/paper.py"` command; never type a literal `$PAPER` into the shell or store it in a variable (zsh won't word-split it). `--vault`/`--offline` go before the subcommand.
- **Parsing rule:** every CLI call prints exactly one JSON object — check `ok` before using any other field, and route failures through the `error.code` table above.
- **Safety constraints:**
  - Never print a whole section file into the conversation; read the cached file at `path` in slices when `est_tokens` is large.
  - Never invent a paper, author, number, quote, or URL during research; mark anything unverifiable `(unverified)` or drop it.
  - Web research is capped at 5 `WebSearch` calls per skill run; prefer the free structured APIs (`related`, `find`) and `WebFetch` on known high-value URLs before searching.
  - Never call `zotero authorize` in a loop, assume it succeeded without checking `ok`, or claim to have clicked the Zotero dialog yourself — only the user can.
  - Never attempt OCR or otherwise work around `UNSUPPORTED_FORMAT`.
  - If a note already exists, ask before overwriting (except quiz and concept notes, which append).
  - Default note language is Vietnamese (`vi`) unless the user or config says otherwise; keep the first occurrence of a technical term bilingual, e.g. **cơ chế chú ý** (attention mechanism).
