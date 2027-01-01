---
name: apply
description: Turn an ebook chapter's ideas into concrete actions, exercises and experiments for the user's own context (job, project, team, codebase, life), saved as an Obsidian note. Use when the user asks how to use, practice, implement or apply what a chapter teaches, or "áp dụng".
argument-hint: "[book] [chapter] [context]"
---

# /book:apply

Bridge from understanding to doing.

Read `../../references/cli.md`, `../../references/obsidian-notes.md` and
`../../references/research.md` first.
In the commands below, `$BOOK` is shorthand for `python3 "<this skill's base dir>/../../scripts/book.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

## Steps

1. **Inputs.** Ask for the book, the chapter, the language, and, most importantly, the user's
   **context**. Offer choices: their role, current project or goal, constraints (time, team,
   tools), and skill level. If they are working in a repository or folder, you may look at it
   briefly to ground the advice, but only when they agree.
2. **Read** the chapter (`$BOOK extract`) and the existing chapter note if there is one. List the
   chapter's actionable ideas and cite their locations.
3. **Map ideas to the user's context.** For each actionable idea:
   - **Where it applies** for this user, specifically.
   - **The first small step** they can take this week, with a concrete done-criterion.
   - **A practice exercise or experiment**, and how to measure whether it worked.
   - **Pitfalls**, meaning where applying the idea naively fails.
4. Optionally find 1–3 real examples of people or companies applying the idea in a similar
   context. Follow `research.md` and use at most 3 WebSearch calls.
5. **Write the note** `Apply/Ch NN - Apply[ (<lang>)].md`, with frontmatter `type: book-apply`
   and `context: "<one-line context>"`. It contains:
   - `# Ch N — Applying <Title>`, then `> [!summary]`.
   - `## Your context`
   - `## Action plan`: an Obsidian task list (`- [ ] …`) ordered by effort and impact, with each
     task linked to the idea it applies.
   - `## Exercises & experiments`
   - `## Pitfalls`: `> [!warning]` callouts.
   - `## Examples`: only if you researched any.
   - `## Review in 2 weeks`: 3 reflection questions.
   - `## Sources`
6. Report the top 3 actions to the user.
