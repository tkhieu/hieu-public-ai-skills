---
name: outline
description: Map a whole ebook — its central thesis, how each chapter contributes, and how chapters depend on each other — as an Obsidian note with a Mermaid diagram. Use when the user wants the big picture, a book map, a structural overview, or "tổng quan cuốn sách" before or after reading chapters.
argument-hint: "[book] [language]"
---

# /book:outline

Build a map of the whole book without explaining every chapter in full.

Read `../../references/cli.md` and `../../references/obsidian-notes.md` first.
In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

## Steps

1. **Resolve the book** with `$BOOK books`. If it is not open yet, run the `open` workflow first.
   Ask for the note language if it is unclear.
2. **Survey efficiently.** Do not read every chapter in full. For each chapter from
   `$BOOK toc`, run `extract` and read only:
   - its `sections` titles,
   - roughly the first and last 1,500 words (introduction and summary or exercises),
   - any chapter summary section.

   If `00 Overview.md` or existing chapter notes (see `$BOOK notes`) already hold this
   information, reuse them.
3. **Synthesise:**
   - The book's **central thesis** or promise, and the reader's intended transformation.
   - **Parts or arcs**: groups of chapters that belong together, using `kind: part` entries when
     they exist.
   - For each chapter: one sentence on its **contribution**, 3–5 key ideas, and its
     **prerequisites** (which earlier chapters it builds on).
   - **Recurring themes** that span the book.
   - A **reading strategy**: the chapters a busy reader must read, which ones can be skimmed,
     and suggested orders for different goals.
4. **Write `01 Outline.md`**, with frontmatter `type: book-outline`. It contains:
   - `# <Title> — Outline`, then `> [!summary]` with the thesis.
   - `## Map`: a Mermaid `flowchart TD` showing chapters as nodes, grouped in subgraphs by part,
     with edges for prerequisites. Keep node labels short (`C3[3 Brute Force]`).
   - `## Chapter by chapter`: one `###` per chapter linking `[[Ch NN - <Title>]]`, followed by its
     contribution, key ideas (with locations), and prerequisites.
   - `## Recurring themes`
   - `## How to read this book`
5. Update `00 Overview.md` with a link to `[[01 Outline]]` in its "Suggested path" section,
   without rewriting anything else.
6. Report the note path and the 3 most important insights about the book's structure.
