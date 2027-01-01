---
name: explain
description: Tear down and explain one chapter of an ebook in the user's chosen language, with real-world examples found by web research, and save it as an Obsidian note. Asks which chapter, language and depth. Use when the user wants a chapter explained, summarised in depth, broken down, taught, or "giải thích chương".
argument-hint: "[book] [chapter] [language]"
---

# /book:explain

Produce a teacher-quality breakdown of one chapter: what it says, why it matters, how its ideas
connect, and where they show up in the real world.

Before you start, read `../../references/cli.md`, `../../references/obsidian-notes.md` and
`../../references/research.md` (relative to this skill's base directory).

## 1. Gather the inputs

In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. **Book.** Take it from the arguments, or run `$BOOK books`. If exactly one book is open, use
   it. If several are open, ask which one. If none is open, run the `open` workflow first
   (see `../open/SKILL.md`).
2. **Ask the user**, in one message (use the AskUserQuestion tool when it is available), for
   anything the arguments do not already give:
   - **Chapter.** Show the `toc` as a list of `kind: chapter` entries by their book number `n`.
     Mention that front and back matter (for example `F1` Preface) can be chosen by `id`.
   - **Language** of the note. Default to the language of the user's message. Offer Vietnamese
     and English.
   - **Depth.** Offer three levels:
     - *Quick*: about 800 words, with 2 examples.
     - *Standard*: about 2,000 words, with 3–4 examples. This is the default.
     - *Deep*: about 4,000 words, with 5–6 examples, a worked exercise, and a Mermaid map.
   - **Reader profile** (optional): for example beginner, practitioner, or exam preparation.
     Default to an intelligent non-specialist.

## 2. Read the chapter properly

1. Run `$BOOK extract <book> --chapter N`. Read the file at `path`. When `est_tokens` is above
   about 25k, read it in section order using `sections`, and take working notes as you go.
2. Run `$BOOK notes <book>` to see which concept, chapter and outline notes already exist, so you
   can link to them.
3. Build a teardown skeleton before you write anything:
   - The chapter's **core question** and **thesis**.
   - **Key ideas** (3–8), each with its location marker.
   - The **argument structure**: premises, then evidence, then conclusions. For technical books,
     use definitions, then algorithms or methods, then analysis.
   - **Frameworks, models, algorithms and formulas**, with their inputs and outputs.
   - **Terms** to define.
   - **Assumptions and limits** the author states or implies.
   - **Links** to earlier and later chapters.

## 3. Research examples

Follow `research.md`. Pick the ideas that most benefit from a concrete case. In Claude Code you
may hand the research to the `book-researcher` agent, giving it the book title, chapter title,
ideas list and language, and keep drafting while it works. In Cowork or Codex, do the research
inline. Stay within the 5-search budget.

## 4. Write the note

Path: `book_dir/Chapters/Ch NN - <safe title>[ (<lang>)].md`. Use frontmatter `type: book-chapter`
and add `depth: quick|standard|deep`.

Sections, in this order:

1. `# Ch N — <Title>`, followed by `> [!summary]`: the thesis in 2–4 sentences.
2. `## Why this chapter matters`: its place in the book (link `[[01 Outline]]` if that note
   exists) and the problem it solves.
3. `## Big picture`: for *standard* and *deep*, a Mermaid mindmap or flowchart of the key ideas.
4. `## Key ideas`: one `###` per idea. For each: a plain-language explanation, then the book's
   precise version (definition, formula in LaTeX, or pseudo-code), a location citation, and an
   optional short `> [!quote]`.
5. `## Real-world examples`: the researched `> [!example]` callouts, each tied to a key idea.
6. `## Worked example`: *deep* only, and for technical chapters also *standard*. Walk through one
   problem step by step, in the book's own style.
7. `## Common misunderstandings`: `> [!warning]` callouts.
8. `## Key terms`: a table of term, meaning, and location. Use wikilinks to concept notes that exist.
9. `## Connections`: previous and next chapters, and related concepts.
10. `## Check yourself`: 3–5 questions, with answers hidden in a collapsed callout
    `> [!question]- Answers`.
11. `## Sources`: the web sources.

## 5. Quality bar (check before saving)

- Every key idea is traceable to a location marker in the chapter. Nothing is invented about the book.
- Every example has a working source link, or is marked `(unverified)`.
- Verbatim quotes are short and few, and the explanation is in your own words.
- Wikilinks point only to notes that exist or that this run creates.

After saving, tell the user the note path, give a 3-line summary, and suggest the next step:
`/book:concepts` for this chapter, `/book:quiz`, or the next chapter.
