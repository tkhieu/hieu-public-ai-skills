---
name: quiz
description: Generate review questions and spaced-repetition flashcards for an ebook chapter, saved as an Obsidian note compatible with the Obsidian Spaced Repetition plugin. Use when the user wants to test understanding, revise, make flashcards, prepare for an exam, or "ôn tập / câu hỏi".
argument-hint: "[book] [chapter or range] [language]"
---

# /book:quiz

Help the user remember and check their understanding of a chapter.

Read `../../references/cli.md` and `../../references/obsidian-notes.md` first.
In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

## Steps

1. **Inputs.** Ask for the book, the chapter or range, the language, and the size, unless the
   arguments already give them. Size options:
   - *Light*: 8 cards and 5 questions.
   - *Standard*: 15 cards and 8 questions. This is the default.
   - *Exam*: 25 cards, 12 questions, and 2 problems.
2. **Read** the chapter via `$BOOK extract`. Also read the existing chapter note and concept notes
   if they exist, and keep the terminology consistent with them.
3. **Write questions across Bloom levels:**
   - about 30% *remember* (definitions, facts),
   - about 40% *understand/apply* (explain why, use the method on a new input),
   - about 30% *analyse/evaluate* (compare, find the flaw, choose the best approach).

   For technical chapters, include small computational problems (trace this algorithm, compute
   the complexity). Every question must be answerable from the chapter; cite its location.
4. **Write the note** `Quiz/Ch NN - Quiz[ (<lang>)].md`, with frontmatter `type: book-quiz` and
   tags that include `flashcards/<book-id>`. It contains:
   - `# Ch N — Quiz`, then `> [!summary]` naming what is being tested.
   - `## Flashcards`, in Spaced Repetition plugin syntax:
     - single-line cards: `Question::Answer`
     - reversible term cards: `Term:::Definition`
     - multi-line cards: question lines, a line containing only `?`, then the answer lines.

     Put a blank line between cards. Keep answers short. Add ` (p. N)` at the end of each answer.
   - `## Questions`: numbered questions. Each answer goes in its own collapsed callout
     `> [!check]- Answer` containing the answer, a short explanation, and the location.
   - `## Problems`: *exam* only. Full worked solutions go in collapsed callouts.
5. Offer to quiz the user interactively right now: ask one question at a time, grade the answer,
   and explain it. Do this only if the user wants it.
