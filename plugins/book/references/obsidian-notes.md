# Obsidian note conventions

All notes live in the book folder returned as `book_dir` (`<vault>/Books/<Title>/`).

## Paths

| Skill | Note path (relative to `book_dir`) |
|---|---|
| open | `00 Overview.md` |
| outline | `01 Outline.md` |
| explain | `Chapters/Ch NN - <Chapter title>.md` |
| concepts | `Concepts/<Concept>.md` (one note per concept) |
| quiz | `Quiz/Ch NN - Quiz.md` |
| apply | `Apply/Ch NN - Apply.md` |
| critique | `Critique/Ch NN - Critique.md` |
| ask | `Q&A/<YYYY-MM-DD> <short question>.md` |
| compare | `<vault>/Books/_Compare/<Book A> vs <Book B>.md` |

- `NN` is the book's chapter number `n`, zero-padded to two digits. For front or back matter,
  use the `id` instead (for example `Ch F1 - Preface.md`).
- Pass every title through `safe-name` before using it as a file name.
- If the note language is not English, add ` (<lang code>)` before `.md`, for example
  `Ch 03 - Brute Force (vi).md`. The same chapter explained in two languages then gives two notes.
- If the note already exists, ask whether to overwrite it, create a new version (`… v2.md`), or cancel.

## Frontmatter

```yaml
---
type: book-chapter        # book-overview | book-outline | book-chapter | book-concept | book-quiz | book-apply | book-critique | book-qa | book-compare
book: "[[00 Overview|<Book title>]]"
author: "<Author(s)>"
chapter: 3                # omit when the note is not about one chapter
lang: vi
source: "<source file name>"
tags: [book, book/<book-id>]
created: 2026-10-01
---
```

Use today's date. Keep these keys in this order. Add skill-specific keys only when a skill says so.

## Body style

- Start with an `H1` title, then a `> [!summary]` callout of 2–4 sentences.
- Link generously with wikilinks: `[[00 Overview]]`, `[[Ch 03 - Brute Force]]`, and
  `[[Concepts/Big-O notation|Big-O notation]]`. Only link a concept note that `notes` shows exists
  or that this run creates. Otherwise, write the concept in plain bold text.
- Use these callouts:
  - `> [!quote]` for short verbatim quotes, with their location.
  - `> [!example]` for researched examples, with a source link.
  - `> [!tip]` for practical takeaways.
  - `> [!warning]` for caveats and common misreadings.
  - `> [!question]` for open questions.
- Cite the book by location: `(p. 123)` or `(§ Section)`. Cite the web with Markdown links
  `[Title — Publisher](url)`, and collect all web sources under a final `## Sources` heading.
- Use Mermaid code blocks for diagrams and LaTeX (`$…$`, `$$…$$`) for formulas. Obsidian renders both.
- Keep verbatim quotes short: at most 2 sentences each, and only a handful per note. Explain in
  your own words, and never reproduce long passages of the book.

## Language

Write the note body in the language the user chose. The first time a key technical term appears,
keep the book's original term and add a translation, for example **Brute force** (vét cạn).
Frontmatter keys stay in English.
