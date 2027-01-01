---
name: insights
description: Extract the valuable takeaways of a scientific paper — main contributions, method, key results with exact numbers and locations, assumptions, limitations and reusable ideas — into an Obsidian insights note. Use when the user wants the key points, highlights, "điều hay", "rút trích", TL;DR with evidence, or what to remember or reuse from a paper.
argument-hint: "[paper] [language]"
---

# /paper:insights

Distil what is worth remembering and reusing, with every claim tied to evidence in the paper.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`.

## 1. Read for evidence

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve the paper, as in `../read/SKILL.md`. Language is the configured `lang` unless the user
   asks for another.
2. Run `$PAPER extract <paper> --section all` and read it. If `01 Reading.md` exists (check `notes`),
   use it to orient yourself, but verify every claim against the section files.
3. Run `$PAPER figures <paper>`. Look at the results figures and tables you will cite, and read
   numbers from `table_md` when it exists.

## 2. Build the extraction

Fill this schema before writing. Each item has a location.

| Field | What to capture |
|---|---|
| Contributions | The 2–5 things the authors claim are new. Separate the claimed novelty from the actual delta over prior work. |
| Method | The core mechanism in 3–6 steps, plus the key equation if there is one. |
| Results | The headline numbers. For each: metric, value, baseline value, dataset, and location (`Table 2`, `Fig. 4`, `§5.1`). Copy them exactly. |
| Ablations | Which components matter, and by how much. |
| Assumptions | Explicit assumptions, and implicit ones (data, compute, distribution, evaluation). |
| Limitations | The ones the authors state, and the ones you can infer (mark these "suy luận"). |
| Reusable ideas | Techniques, tricks, evaluation designs or framings that transfer to other problems. Say where they would apply. |
| Open questions | What the paper leaves unanswered. |

## 3. Write `03 Insights.md`

Path: `paper_dir/03 Insights.md`. Use frontmatter `type: paper-insights`.

1. `# Điểm hay — <Title>`, followed by `> [!summary]`: a TL;DR in 3 sentences.
2. `## Đóng góp chính` (Contributions): a numbered list, each item with a location.
3. `## Phương pháp tóm tắt` (Method): steps, plus a formula, plus a Mermaid flow when it helps.
4. `## Kết quả quan trọng` (Results): a table of claim, metric, value, baseline, Δ, and location.
   Embed at most 2 key figures.
5. `## Ablation`: what really matters.
6. `## Giả định và hạn chế` (Assumptions and limitations): `> [!warning]` callouts, with inferred
   ones marked.
7. `## Ý tưởng tái sử dụng` (Reusable ideas): one `> [!tip]` per idea, saying *what*, *why it
   works*, and *where else to use it*.
8. `## Câu hỏi mở` (Open questions): `> [!question]` callouts.
9. `## Ghi nhớ trong 1 phút` (One-minute recap): 5 bullet points.

## 4. Quality bar

- Every result number matches the paper exactly. If you are unsure, quote the location and don't
  round.
- Hype words from the paper ("state-of-the-art", "significantly") are kept only when backed by a
  number or a statistical test that you can cite.
- Inferred content is visibly marked.

After saving, suggest `/paper:concepts`, so the key terms join the knowledge tree, and then
`/paper:quiz`.
