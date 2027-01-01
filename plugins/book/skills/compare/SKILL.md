---
name: compare
description: Compare two opened ebooks, or two chapters (from the same or different books), on thesis, concepts, methods, evidence and recommendations, saved as an Obsidian note. Use when the user wants to contrast books or chapters, pick which book to read, or "so sánh".
argument-hint: "<book A[:chapter]> <book B[:chapter]> [focus]"
---

# /book:compare

Put two books, or two chapters, side by side.

Read `../../references/cli.md` and `../../references/obsidian-notes.md` first.
In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

## Steps

1. **Inputs.** Resolve both sides with `$BOOK books`. Each side is a whole book or a chapter
   (`book:N`). If a book is not open, run the `open` workflow for it. Ask for the language and an
   optional **focus**, for example "which is better for beginners", "approach to X", or
   "evidence quality".
2. **Gather:**
   - For whole books, reuse `00 Overview.md` and `01 Outline.md` when they exist. Otherwise,
     survey each book the way the `outline` skill does, reading section titles plus chapter
     intros and summaries.
   - For chapters, read both chapter files (`$BOOK extract`).
   - Use `$BOOK search` on both sides for the focus terms, so the comparison rests on matched
     passages and not on impressions.
3. **Compare along these dimensions:** thesis and goal, audience and prerequisites, key concepts
   (shared, unique, or conflicting terms, including the same idea under different names),
   methods or frameworks, evidence and rigour, practical recommendations, and style and
   readability. Cite locations on both sides.
4. **Write the note** `<vault>/Books/_Compare/<A> vs <B>[ (<lang>)].md`, with frontmatter
   `type: book-compare`. Set `book` to a list of both overview links, and add
   `compared: ["<A>", "<B>"]`. It contains:
   - `# <A> vs <B>`, then `> [!summary]` with the bottom line.
   - `## At a glance`: a comparison table, one row per dimension.
   - `## Where they agree`
   - `## Where they differ`: include a Mermaid diagram when it clarifies the difference.
   - `## Complementary reading plan`
   - `## Recommendation`: answer the user's focus question directly.
5. Report the bottom line to the user.
