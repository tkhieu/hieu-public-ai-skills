# book

Reads an ebook (PDF, EPUB, MOBI, AZW3), detects its table of contents, caches every chapter's text, and drives a family of skills that explain, outline, quiz, critique, and apply the book's ideas — each writing an Obsidian note with web-researched real-world examples.

**Use it for:** studying a non-fiction ebook chapter by chapter, building an Obsidian knowledge base (overview, outline, concept notes, quizzes, critiques) from it, or asking cited questions about its content.

**Do not use it for:** scanned/image-only books or DRM-protected files. DRM-protected files are detected and refused (`DRM_PROTECTED`). Scanned/image-only PDFs are **not** detected or refused — format detection only checks the file's magic bytes (`booklib/cli.py:54-64`), and the PDF reader extracts whatever text layer is present, which is empty per page on a pure-image scan, with no scan check (`booklib/formats/pdf.py:65-107`). There is no OCR, so a scanned PDF will silently cache empty or near-empty chapter text instead of raising a clear error — treat unexpectedly short or empty extracted chapters as a sign of this.

## Requirements & setup

- Python 3 and the bundled CLI at `plugins/book/scripts/book.py` (no installation step; skills invoke it with `python3`).
- An Obsidian vault folder. The vault is resolved in this order: `--vault PATH`, the `BOOK_VAULT` environment variable, the value saved at `${XDG_CONFIG_HOME:-$HOME/.config}/book-plugin/config.json`, or the nearest ancestor folder containing `.obsidian/`. If none resolve, the CLI returns `VAULT_NOT_FOUND` and the skill asks you for the vault folder, then runs `config --set-vault`.
- Optional, better-quality readers: `pymupdf` and `pymupdf4llm` (upgrade PDF text to structured Markdown and are required to detect chapters reliably in some PDFs). EPUB falls back to EbookLib + `markdownify` or the standard library; MOBI/AZW3 falls back to Calibre's `ebook-convert` or the `mobi` package. Check what's available with:

  ```bash
  python3 plugins/book/scripts/book.py deps
  python3 plugins/book/scripts/book.py deps --install   # best-effort install of the optional readers
  ```
- In Claude Code, the `book-researcher` and `book-critic` agents can run web research in parallel with note drafting; every skill also works without them (research runs inline instead).
- In Claude Cowork, connect both the ebook's folder and the vault folder before running `/book:open`.

## Quick start

```bash
# 1. Check reader backends once
python3 plugins/book/scripts/book.py deps

# 2. Open a book (also usable directly from the CLI; the /book:open skill wraps this)
python3 plugins/book/scripts/book.py open /path/to/book.pdf --vault /path/to/vault

# 3. List its table of contents
python3 plugins/book/scripts/book.py toc "book.pdf"
```

In normal use, drive this through the slash commands below instead of the CLI directly — start with `/book:open`, since every other `/book:*` command needs a book that is already open.

## Command reference

| Command | Arguments | What it does | Note written |
|---|---|---|---|
| `/book:open` | `[path to ebook]` | Reads the ebook, detects chapters, caches all chapter text, writes the overview note | `00 Overview.md` |
| `/book:outline` | `[book] [language]` | Surveys the whole book (thesis, parts, chapter dependencies) without fully explaining every chapter; includes a Mermaid diagram | `01 Outline.md` |
| `/book:explain` | `[book] [chapter] [language]` | Asks chapter, language, depth; explains the chapter with researched real-world examples | `Chapters/Ch NN - <Title>.md` |
| `/book:concepts` | `[book] [chapter or range] [language]` | Extracts atomic, interlinked concept notes for the vault's graph view | `Concepts/<Concept>.md` |
| `/book:quiz` | `[book] [chapter or range] [language]` | Generates review questions and Spaced-Repetition-plugin-compatible flashcards; size Light (8 cards/5 questions), Standard (15/8, default), or Exam (25 cards/12 questions/2 problems) | `Quiz/Ch NN - Quiz.md` |
| `/book:apply` | `[book] [chapter] [context]` | Turns a chapter's ideas into actions/exercises for the user's own job, project, or codebase | `Apply/Ch NN - Apply.md` |
| `/book:critique` | `[book] [chapter] [language]` | Evaluates claims against newer research via web search, graded as Holds/Qualified/Contested/Outdated | `Critique/Ch NN - Critique.md` |
| `/book:ask` | `[book] <question>` | Answers a free-form question about the book, with page/section citations | `Q&A/<date> <question>.md` (optional — only if the user wants it saved) |
| `/book:compare` | `<book A[:chapter]> <book B[:chapter]> [focus]` | Compares two books, or two chapters, on thesis/concepts/methods/evidence/recommendations | `Books/_Compare/<A> vs <B>.md` |

Each skill is backed by one CLI, invoked as `python3 "<skill-base-dir>/../../scripts/book.py" <subcommand> ...` (shown as `$BOOK` below — always write the full command; do not store it in a shell variable, since zsh does not word-split it).

## Typical workflows

- **Read a book chapter by chapter:** `/book:open` once, then `/book:outline` for the big picture, then `/book:explain` per chapter, optionally followed by `/book:concepts` and `/book:quiz` for that chapter.
- **Apply a chapter to your own work:** `/book:explain` first to build understanding, then `/book:apply` with your context (role, project, constraints).
- **Fact-check a chapter:** `/book:critique`, which researches newer sources before grading each claim.
- **Decide between two books:** `/book:compare` after both are opened.
- **Look something up without a full chapter breakdown:** `/book:ask` with your question.

## Outputs

All notes for a book live under `<vault>/Books/<Title>/` (comparisons go to `<vault>/Books/_Compare/`). Paths relative to that folder:

| Skill | Note path |
|---|---|
| open | `00 Overview.md` |
| outline | `01 Outline.md` |
| explain | `Chapters/Ch NN - <Chapter title>.md` |
| concepts | `Concepts/<Concept>.md` |
| quiz | `Quiz/Ch NN - Quiz.md` |
| apply | `Apply/Ch NN - Apply.md` |
| critique | `Critique/Ch NN - Critique.md` |
| ask | `Q&A/<YYYY-MM-DD> <short question>.md` |
| compare | `<vault>/Books/_Compare/<Book A> vs <Book B>.md` |

`NN` is the book's own chapter number, zero-padded to two digits; front/back matter use `id`s like `F1`/`B1` instead (e.g. `Ch F1 - Preface.md`). If the note language isn't English, its file name gets a ` (<lang code>)` suffix, e.g. `Ch 03 - Brute Force (vi).md`.

Frontmatter (YAML), same key order in every note:

```yaml
---
type: book-chapter   # book-overview | book-outline | book-chapter | book-concept | book-quiz | book-apply | book-critique | book-qa | book-compare
book: "[[00 Overview|<Book title>]]"
author: "<Author(s)>"
chapter: 3            # omitted when the note isn't about one chapter
lang: vi
source: "<source file name>"
tags: [book, book/<book-id>]
created: 2026-10-01
---
```

Body conventions: an `H1` title, a `> [!summary]` callout, generous wikilinks, and callouts `> [!quote]`, `> [!example]`, `> [!tip]`, `> [!warning]`, `> [!question]`. Book citations are `(p. 123)` or `(§ Section)`; web sources are collected under a final `## Sources` heading. Verbatim quotes stay short (≤2 sentences, a handful per note) — notes explain in their own words rather than reproducing long passages.

Cached chapter text and the book manifest live inside the vault, under the book's own folder — there is no separate cache directory outside the vault.

## Helper CLI reference (`scripts/book.py`)

```
usage: book.py [-h] [--vault VAULT] {deps,config,open,books,toc,extract,search,notes,safe-name} ...
```

| Subcommand | Arguments | Use it to |
|---|---|---|
| `deps` | `[--install]` | Show available reader backends per format; `--install` best-effort installs PyMuPDF and friends (never fails hard) |
| `config` | `[--set-vault PATH]` | Show, or remember, the Obsidian vault |
| `open` | `FILE [--title T] [--force]` | Read a book, detect chapters, cache all chapter text. Idempotent — reopening the same file returns the existing book and ignores a new `--title`. `--force` re-extracts in place. A different file with the same title gets its own `<Title> (<hash>)` folder |
| `books` | | List books already opened in the vault |
| `toc` | `BOOK` | List entries: `id`, `n`, `title`, `kind`, `pages` |
| `extract` | `BOOK --chapter N` (also `3-5`, `3,7`, `F1`, `B2`) | Get the cached chapter file's `path`, size, `sections`, and `quality` (`plain` or `markdown`) |
| `search` | `BOOK "query" [--chapter N] [--limit 20]` | Find passages with their location markers |
| `notes` | `BOOK` | List notes already written for this book, to link to and avoid duplicating |
| `safe-name` | `"text"` | Get an Obsidian-safe file name |

`BOOK` may be a `book_id`, the source file path, or part of the title. All subcommands accept `--vault PATH`. Every call prints exactly one JSON object with an `ok` field; on failure, check `error.code`, `error.message`, `error.hint`.

Chapter numbering: `n` is the book's own printed chapter number. Front matter, back matter, and parts have `n: null` and are addressed by `id` (`F1…`, `B1…`, `P1…`). `open` caches fast plain text; the first `extract` of a chapter upgrades it to structured Markdown when PyMuPDF4LLM is available (slower first call), reflected in the `quality` field.

Location markers embedded in chapter text: `⟦p. 123⟧` (PDF page) and `⟦§ Section title⟧` or `⟦loc 37%⟧` (EPUB/MOBI) — cited in notes as `(p. 123)` or `(§ Section title)`.

## Troubleshooting / FAQ

| `error.code` | What it means | What to do |
|---|---|---|
| `VAULT_NOT_FOUND` | No vault resolved from `--vault`, `$BOOK_VAULT`, saved config, or an ancestor `.obsidian/` folder | Ask for the vault folder, then `config --set-vault`. In Cowork it must be a connected folder |
| `BOOK_NOT_FOUND` | No match for the given book | Run `books`; if nothing matches, ask for the ebook file and run `open`. If `hint` lists candidates, ask the user to pick one |
| `NO_BACKEND` | No reader backend available for this format | Run `deps --install` once and retry; for MOBI/AZW3 suggest converting to EPUB with Calibre |
| `DRM_PROTECTED` | The file is DRM-protected | Stop — explain it can't be read. Never attempt DRM removal |
| `UNSUPPORTED_FORMAT` | File signature isn't PDF/EPUB/MOBI/AZW3 | Explain that only those formats are supported |
| `DRM_PROTECTED` | Encrypted/password-protected EPUB, MOBI/AZW3, or PDF | Stop; explain DRM-protected books can't be read. Never attempt DRM removal |
| (no error — empty/near-empty chapter text) | A scanned/image-only PDF: format detection passes (it only checks magic bytes) but the text layer is empty, and there is no OCR | If extracted chapter text looks empty or far too short for its page count, tell the user the book is likely scanned and unsupported — don't assume extraction succeeded just because `open`/`extract` returned `ok: true` |
| `CHAPTER_NOT_FOUND` | The requested chapter doesn't exist | Show `toc` and ask again |
| `EXTRACTION_FAILED` | Extraction failed | Report the message; retry once with `open --force` |

If `open` returns `warnings` (e.g. chapters guessed from fixed page chunks), surface that to the user before continuing.

Run the test suite with:

```bash
python3 -B -m unittest discover -s plugins/book/scripts/tests -v
```

## For AI agents

- **Precondition:** run `/book:open` (or `$BOOK open`) before any other `/book:*` command on a given file — every other command assumes cached chapters already exist.
- **Invocation rule:** always expand `$BOOK` to the full `python3 "<skill-base-dir>/../../scripts/book.py"` command; never type a literal `$BOOK` into the shell or store it in a variable (zsh won't word-split it).
- **Parsing rule:** every CLI call prints exactly one JSON object — check `ok` before using any other field, and route failures through the `error.code` table above rather than guessing a fix.
- **Safety constraints:**
  - Never print a whole chapter file into the conversation; read the cached file at `path` in slices when `est_tokens` is large.
  - Never invent a statistic, quote, company, or URL during research; mark any unsourced example `(unverified)`.
  - Web research is capped at 5 `WebSearch` calls per skill run (see `references/research.md`); prefer `WebFetch` on known high-quality URLs before searching again.
  - Never attempt to remove DRM or otherwise defeat `DRM_PROTECTED`.
  - Keep verbatim quotes from the book short and sparse — explain in your own words instead of reproducing long passages.
  - If a note already exists at the target path, ask whether to overwrite, create a new version (`… v2.md`), or cancel — don't silently overwrite.
