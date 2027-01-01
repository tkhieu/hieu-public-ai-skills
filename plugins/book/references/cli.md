# Book CLI quick reference

Every `book` skill drives one script. Resolve its path from the skill's own base directory, and
run it as a full command:

```bash
python3 "<skill-base-dir>/../../scripts/book.py" toc <book>
```

In this document and in the skills, `$BOOK` is shorthand for `python3 "<skill-base-dir>/../../scripts/book.py"`.
Write the full command each time. Do not store it in a shell variable: zsh, the default shell on
macOS, does not split a variable into words, so `$BOOK toc …` would fail there.

Every call prints exactly one JSON object. Check `ok` before using any other field.
On failure, read `error.code`, `error.message` and `error.hint`, then follow the table below.
Never print a whole chapter file into the conversation. Read the cached Markdown file at the
returned `path`, in slices when `est_tokens` is large.

## Commands

`$BOOK` in this table is display shorthand only. Before you run a command, expand it to the full
form, for example `python3 "<skill-base-dir>/../../scripts/book.py" toc <book>`. Never type `$BOOK` into the shell.

| Command | Use it to |
|---|---|
| `$BOOK deps` | Show available backends per format. |
| `$BOOK deps --install` | Install the high-quality readers (PyMuPDF and friends). Run it once when `deps` shows missing backends. It never fails hard. |
| `$BOOK config` / `$BOOK config --set-vault PATH` | Show or remember the Obsidian vault. |
| `$BOOK open FILE [--title T] [--force]` | Read a book, detect chapters, and cache all chapter text. Idempotent: reopening the same file returns the existing book and ignores a new `--title`. `--force` re-extracts the book in its existing folder. With `--title`, it also renames the book in its manifest, but keeps the folder name and `book_id` so that existing notes and links still work. A different file with the same title gets its own folder, `<Title> (<hash>)`. |
| `$BOOK books` | List books already opened in the vault. |
| `$BOOK toc BOOK` | List entries (`id`, `n`, `title`, `kind`, `pages`). |
| `$BOOK extract BOOK --chapter 3` (or `3-5`, `3,7`, `F1`, `B2`) | Get the cached chapter file `path`, size, `sections` and `quality`. |
| `$BOOK search BOOK "query" [--chapter N] [--limit 20]` | Find passages with their location markers. |
| `$BOOK notes BOOK` | List notes already written for this book, so you can link to them and not duplicate them. |
| `$BOOK safe-name "text"` | Get an Obsidian-safe file name. |

`BOOK` may be a `book_id`, the source file path, or part of the title.
All commands accept `--vault PATH`.

## Chapter numbering

`n` is the book's own chapter number. `--chapter 3` means "Chapter 3" as printed in the book.
Front matter, back matter and parts have `n: null` and are addressed by `id`: `F1`, `F2`, … for
front matter (preface, introduction), `B1`, … for back matter (appendices, index), and `P1`, …
for parts. When you show a table of contents to the user, show chapters by `n` and list the
front and back matter separately with their `id`.

`open` caches fast plain text. The first `extract` of a chapter upgrades it to structured
Markdown when PyMuPDF4LLM is available, so that first call can take longer. The `quality` field
is then `markdown`; otherwise it stays `plain`.

## Location markers

Chapter text carries markers on their own line: `⟦p. 123⟧` (PDF printed page), and
`⟦§ Section title⟧` or `⟦loc 37%⟧` (EPUB/MOBI). Cite them in notes as `(p. 123)` or `(§ Section title)`.

## Error handling

| `error.code` | What to do |
|---|---|
| `VAULT_NOT_FOUND` | Ask the user for their Obsidian vault folder (in Cowork it must be a connected folder), then run `config --set-vault`. |
| `BOOK_NOT_FOUND` | Run `books`. If nothing matches, ask for the ebook file and run `open`. If `hint` lists candidates, ask the user to pick one. |
| `NO_BACKEND` | Run `deps --install` once, then retry. If it still fails, tell the user which package is missing. For MOBI/AZW3, suggest converting to EPUB with Calibre. |
| `DRM_PROTECTED` | Stop. Explain that DRM-protected books cannot be read. Never try to remove DRM. |
| `UNSUPPORTED_FORMAT` | Explain that PDF, EPUB, MOBI and AZW3 text ebooks are supported, and scanned or image-only books are not. |
| `CHAPTER_NOT_FOUND` | Show `toc` and ask again. |
| `EXTRACTION_FAILED` | Report the message. Retry once with `open --force`. |

If `open` returns `warnings` (for example, chapters guessed from fixed page chunks), tell the user
before you continue.
