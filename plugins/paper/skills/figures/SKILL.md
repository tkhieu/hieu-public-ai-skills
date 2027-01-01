---
name: figures
description: Explain the figures, charts, diagrams and tables of a scientific paper in detail by actually looking at each image — axes, encodings, trends, comparisons, the authors' conclusion and anything suspicious — and save a figure guide note in Obsidian. Use when the user asks about a figure, chart, plot, table, "hình", "biểu đồ" or "bảng" in a paper.
argument-hint: "[paper] [F3 | T1 | all]"
---

# /paper:figures

Teach the user to read the paper's visuals. A good figure guide lets someone understand the
results section from the figures alone.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`.

## 1. Inputs

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve the paper, as in `../read/SKILL.md`.
2. Run `$PAPER figures <paper>`. If the user did not name a figure, show the list of id, kind and
   caption (truncated), and ask: all figures (the default when there are 12 or fewer), only
   results figures, or specific ids.
3. For each chosen item, run `$PAPER search <paper> "Fig N"` (or `"Table N"`) to find where the text
   discusses it. Read those passages, plus the caption.

## 2. Look, then explain

For each figure or table:

1. Open its `image` file with your image-reading tool. If `image` is null, say that only the
   caption and text are available, and skip the visual reading. For tables, also read `table_md`
   when it exists, and copy numbers from it rather than from the image.
2. Write these parts:
   - **Đây là gì** (What it is): the type (line chart, bar chart, heatmap, architecture diagram,
     ablation table…) and what one mark, row or cell represents.
   - **Trục và mã hóa** (Axes and encodings): the axes, with units and scale (log or linear),
     colours and legend, and error bars.
   - **Đọc kết quả** (What it shows): the main trend or comparison, with 2–3 concrete values read
     from the figure. Mark approximate readings with "≈".
   - **Tác giả kết luận** (Authors' claim): what the text says the figure proves, with its location.
   - **Nhận xét** (Critical eye): whether the visual really supports the claim. Look for missing
     baselines, cherry-picked ranges, a truncated y-axis, overlapping error bars, small samples, and
     single runs.
3. For architecture or method diagrams, walk through the data flow step by step, and add a Mermaid
   re-drawing when it makes the flow clearer.

## 3. Note

Path: `paper_dir/02 Figures.md`. If the note already exists, update or append the requested
figures. Use frontmatter `type: paper-figures`.

- `# Hình và bảng — <Title>`, followed by `> [!summary]`: what the visuals collectively show.
- One `## Fig N — <short caption>` (or `## Table N`) per item. Under it: `![[Fig NN.png|700]]`, the
  caption in italics, then the five parts above. For tables, a compact Markdown copy of the key
  rows is allowed.
- End with `## Đọc nhanh` (Quick read): a 5-row table of figure, one-line takeaway, and trust level
  (high, medium or low), with the reason.

## 4. Quality bar

- Never describe a figure you did not look at.
- Every number you read off a figure is either exact (from a table or the text) or marked "≈".
- If the image is unreadable, too small or cropped wrongly, say so. Suggest `open --force` after
  `deps --install` when PyMuPDF was missing.

Give the note path and the 2–3 most important takeaways.
