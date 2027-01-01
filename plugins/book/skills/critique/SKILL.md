---
name: critique
description: Critically evaluate an ebook chapter — weak arguments, missing evidence, outdated claims, and what other authors or research say against or beyond it — using international web research, saved as an Obsidian note. Use when the user wants a critical reading, counter-arguments, fact-check, "is this still true", or "phản biện".
argument-hint: "[book] [chapter] [language]"
---

# /book:critique

Read the chapter the way a sharp, fair reviewer would.

Read `../../references/cli.md`, `../../references/obsidian-notes.md` and
`../../references/research.md` first.
In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

## Steps

1. **Inputs.** Ask for the book, the chapter, and the language, unless the arguments give them.
   Note the book's publication year from the overview note or the front matter. Currency matters.
2. **Read** the chapter (`$BOOK extract`) and reconstruct its **claims**: each one with its
   location, the evidence the author offers, and the type of that evidence (proof, data,
   anecdote, authority, or assertion).
3. **Evaluate internally:**
   - logical gaps, hidden assumptions, and overgeneralisation;
   - cherry-picked or anecdotal evidence;
   - scope limits the author does not state.

   For technical or mathematical books, check correctness claims, conditions, and edge cases
   instead of opinions. Say so if the chapter is essentially settled knowledge.
4. **Evaluate externally.** Follow `research.md`, with at most 5 WebSearch calls, and look for:
   - newer research, data, or practice that confirms, qualifies, or refutes the main claims;
   - notable critics or competing schools of thought;
   - replication problems, and whether any examples in the book are outdated.

   In Claude Code you may delegate this step to the `book-critic` agent. Otherwise, do it inline.
5. **Be fair.** Steelman the author before criticising. Separate "wrong" from "incomplete" and
   from "a matter of taste". Grade each claim **Holds / Qualified / Contested / Outdated**, and
   give your confidence.
6. **Write the note** `Critique/Ch NN - Critique[ (<lang>)].md`, with frontmatter
   `type: book-critique`. It contains:
   - `# Ch N — Critique`, then `> [!summary]` with the overall verdict.
   - `## Claims scorecard`: a table of claim, location, evidence type, grade, and a one-line reason.
   - `## Strongest parts`
   - `## Weaknesses`: `> [!warning]` callouts.
   - `## What others say`: sourced findings, in `> [!example]` or plain paragraphs with links.
   - `## What's changed since publication`
   - `## Verdict & how to read this chapter`
   - `## Sources`
7. Report the verdict and the single most important caveat to the user.
