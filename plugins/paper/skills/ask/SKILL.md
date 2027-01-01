---
name: ask
description: Answer a free-form question about one or more opened scientific papers, grounded in the paper text and figures with section, page, figure or table citations, in the user's language. Saves notable answers as Obsidian Q&A notes. Use when the user asks anything specific about a paper — "paper này nói gì về…", "tại sao…", "hỏi về paper".
argument-hint: "[paper] <question>"
---

# /paper:ask

Answer exactly what was asked, grounded in the paper, and say plainly what the paper does not say.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`.

## 1. Find the evidence

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve the paper, as in `../read/SKILL.md`. If the question names several papers, resolve each one.
2. Run `$PAPER search <paper> "<keywords>" --limit 20`. Use 2–3 keyword variants, including the
   English terms when the question is in Vietnamese. Read the surrounding passages with
   `extract` on the hit sections.
3. If the question is about a figure or table, run `$PAPER figures <paper> --id …` and look at the image.

## 2. Answer

- Lead with the direct answer in 1–3 sentences, then the explanation.
- Cite every claim: `(§3.2)`, `(p. 5)`, `(Fig. 3)`, `(Table 2)`.
- Separate **what the paper says** from **your inference**, and label the inference
  ("Suy luận: …").
- If the paper does not answer the question, say so. Then offer outside context with sources,
  following `../../references/research.md`, or `/paper:related`.
- Answer in the configured language unless the user wrote in another one.

## 3. Save (optional)

If the answer is substantial, or the user asks to save it, write
`paper_dir/Q&A/<YYYY-MM-DD> <short question>.md` with frontmatter `type: paper-qa`. The body is
the question as `# <question>`, then `> [!summary]` holding the direct answer, then the full
answer, then `## Sources`. Link concept notes that exist.
