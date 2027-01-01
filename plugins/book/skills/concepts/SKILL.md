---
name: concepts
description: Extract the key concepts from an ebook chapter (or chapter range) into atomic, interlinked Obsidian notes so the vault's graph view becomes a knowledge map of the book. Use when the user wants concept notes, a glossary, Zettelkasten/atomic notes, or "khái niệm".
argument-hint: "[book] [chapter or range] [language]"
---

# /book:concepts

Turn a chapter into atomic notes, one concept per note, linked to each other and back to the chapter.

Read `../../references/cli.md` and `../../references/obsidian-notes.md` first.
In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

## Steps

1. **Inputs.** Resolve the book, then ask for the chapter or range (for example `3` or `3-5`) and
   the language, unless the arguments already give them. The user may say "whole book"; in that
   case, process chapters one at a time and confirm first, because it creates many notes.
2. **Read** the chapter file(s) from `$BOOK extract`. Run `$BOOK notes <book>` to list the concept
   notes that already exist.
3. **Select concepts.** Pick 5–15 per chapter that a reader must understand: definitions,
   named methods, algorithms, laws, models, and named distinctions. Skip trivia. Merge synonyms
   into one canonical name, using the book's own term.
4. **For each concept:**
   - If `Concepts/<Name>.md` already exists, **append** a `## In Ch N` section instead of
     overwriting the note, and add the new chapter to its `chapters` frontmatter list.
   - Otherwise, create `Concepts/<safe name>.md` with frontmatter `type: book-concept`, plus
     `aliases: [...]` (translations and abbreviations) and `chapters: [N]`. Its body contains:
     - `# <Concept>`, then `> [!summary]` with a one-sentence definition in the user's language.
     - `## Explanation`: a plain explanation, then the precise form (formula, pseudo-code, or
       criteria), with a location citation.
     - `## Example`: a small example, preferably one taken from the book, with its location.
     - `## Related`: wikilinks to the other concepts in this batch, or to existing ones, each
       with a few words on the relationship (for example "special case of", "contrasts with",
       "used by").
     - `## Appears in`: `[[Ch NN - <Title>]]` links.
   - Web research is optional here. Use at most 2 WebSearch calls, and only for concepts the book
     leaves unclear.
5. **Index.** Create or update `Concepts/_Index.md` (`type: book-concept`), a table of concept,
   one-line meaning, and chapters, sorted alphabetically.
6. If the chapter note `Chapters/Ch NN - …` exists, turn the first plain-text mention of each
   concept in its `## Key terms` table into a wikilink. Make no other edits to that note.
7. Report how many notes you created and how many you updated, and suggest opening the Obsidian
   graph view filtered by `tag:#book/<book-id>`.
