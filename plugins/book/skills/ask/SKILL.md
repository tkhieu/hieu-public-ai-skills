---
name: ask
description: Answer a free-form question about an opened ebook with citations to page or section, searching the whole book, and optionally save the answer as an Obsidian Q&A note. Use when the user asks anything about a book's content ("what does the author say about…", "where is … explained", "sách nói gì về…").
argument-hint: "[book] <question>"
---

# /book:ask

Answer from the book itself, with evidence.

Read `../../references/cli.md` and `../../references/obsidian-notes.md` first.
In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

## Steps

1. **Resolve the book** (`$BOOK books`). If the user did not pick one and only one book is open,
   use it. Take the question from the arguments or ask for it. Answer in the language of the
   question.
2. **Retrieve evidence:**
   - Derive 2–4 keyword queries from the question: the book's likely English terms, synonyms, and
     the user's own words.
   - Run `$BOOK search <book> "<query>" --limit 15` for each query.
   - Open the chapter files for the top hits and read enough context around each hit (the
     surrounding section) to answer correctly. Do not answer from snippets alone.
   - If the question is about one chapter, pass `--chapter N`.
3. **Answer.**
   - Give the direct answer first. Then give the supporting explanation with location
     citations `(p. N)` / `(§ …)`, and a short `> [!quote]` when the exact wording matters.
   - Clearly separate **what the book says** from **your own addition or interpretation**.
   - If the book does not cover the question, say so plainly. You may then add general knowledge,
     but label it as coming from outside the book.
4. **Save (optional).** Ask whether to save the answer. If the user agrees, write
   `Q&A/<YYYY-MM-DD> <safe short question>.md` with frontmatter `type: book-qa` and add
   `question: "<question>"`. Link any related chapter and concept notes that exist.
