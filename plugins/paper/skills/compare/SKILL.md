---
name: compare
description: Compare two or more scientific papers side by side — problem, method, assumptions, datasets, results (only on comparable settings), cost and limitations — and save a comparison note in Obsidian. Use when the user wants to compare papers, approaches or methods, "so sánh paper", or decide which approach to use.
argument-hint: "<paper A> <paper B> [more papers]"
---

# /paper:compare

Help the user understand how papers differ, and which one fits their need.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`.

## 1. Inputs

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve 2–4 papers. Run `$PAPER papers`, and open any that are missing with the `open` workflow.
2. Ask what the comparison is for, if it is unclear: understanding the field, choosing a method
   to use, or a literature review. This sets the emphasis.
3. For each paper, read its abstract, method and results sections (`extract`) and its results
   tables (`figures --kind table`). Reuse `03 Insights.md` when it exists, and verify its numbers.

## 2. Compare honestly

Build the matrix:
- problem framing
- core idea
- architecture or method
- assumptions
- data and compute needs
- datasets and metrics
- headline results
- limitations
- code availability
- year

**Comparable results only:** put numbers side by side only when the dataset, split and metric
match. Otherwise, mark them "không so sánh trực tiếp được" (not directly comparable) and explain
why. If the papers cite each other, say who improves on whom, and by how much, with the location.

## 3. Note

Path: `Papers/_Compare/<Short A> vs <Short B>[ vs …].md`. Use frontmatter `type: paper-compare`,
plus `papers: ["<id>", …]` and links to each `00 Overview` in the body.

1. `# <A> vs <B>`, followed by `> [!summary]`: the key difference, and when to prefer each.
2. `## Bảng so sánh` (Comparison table): the matrix, with a location in every cell that holds a
   number.
3. `## Khác biệt cốt lõi` (Core differences): 3–5 differences, explained.
4. `## Kết quả` (Results): only the comparable settings, plus the caveats.
5. `## Khi nào dùng cái nào` (When to use which): decision guidance, as `> [!tip]` callouts.
6. `## Khái niệm chung` (Shared concepts): wikilinks to shared concept notes (`concepts list --paper`).
7. `## Sources`.

Give the note path and the one-paragraph verdict.
