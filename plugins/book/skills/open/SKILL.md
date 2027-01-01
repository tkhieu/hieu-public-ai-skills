---
name: open
description: Open an ebook (PDF, EPUB, MOBI, AZW3) for study. Reads its table of contents, caches every chapter, and writes a "00 Overview" note into the user's Obsidian vault. Use when the user wants to start reading, load, import or register a book, or before any other /book command when the book has not been opened yet.
argument-hint: "[path to ebook]"
---

# /book:open

Load a book once so that every other `/book:*` command can work from its cached chapters.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`
(both relative to this skill's base directory).

## Steps

1. **Locate the tool.** `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
   Always write the full command; do not store it in a shell variable, because zsh does not split it into words.
2. **Vault.** Run `$BOOK config`. On `VAULT_NOT_FOUND`, ask the user for the Obsidian vault
   folder, then run `$BOOK config --set-vault <path>`. In Cowork, remind the user that both the
   vault and the ebook folder must be connected folders.
3. **Readers.** Run `$BOOK deps`. If PyMuPDF is missing, run `$BOOK deps --install` once. If the
   install fails (for example, no network), continue with the fallback readers and tell the user
   in one sentence that quality may be lower.
4. **File.** Use the path from the arguments. If there is none, ask for it. If the user names a
   book instead of giving a path, run `$BOOK books` first, because it may already be open.
5. **Open.** Run `$BOOK open <file>`. Handle errors as described in `cli.md`. Report any
   `warnings` to the user.
6. **Check the chapters.** Show a compact table of the chapters (`n`, title, pages). Below it,
   list the front and back matter on one line with their ids (for example `F1 Preface`). If the detection
   looks wrong (a single chapter, dozens of tiny chapters, parts treated as chapters), say so
   and offer `open --force --title …` or explain the limitation. Do not guess silently.
7. **Write `00 Overview.md`** in `book_dir`, with frontmatter `type: book-overview` and these
   sections:
   - `> [!summary]`: what the book is about, who it is for, and its central promise, based on the
     front matter and the first chapter. Read at most the preface/introduction and skim chapter
     titles. Do not read the whole book.
   - `## Metadata`: title, author(s), format, reader backend, page count, and the source file name.
   - `## Chapters`: a list with one line per chapter. Each line is the wikilink target the
     explain skill will create (`[[Ch 03 - <Title>]]`), followed by the chapter title. Links to
     notes that do not exist yet are fine in Obsidian.
   - `## Suggested path`: 3–5 bullets on how to study this book with the other commands.
8. **Next step.** Tell the user where the note is and suggest `/book:outline` or
   `/book:explain`.

Write in the user's language. If it is unknown, match the language of their message.
