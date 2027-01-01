---
name: critique
description: Critically review a scientific paper like a careful peer reviewer — soundness of claims vs evidence, experimental design, baselines, statistics, reproducibility, threats to validity — and check later work that challenged, failed to replicate or superseded it. Saves a critique note in Obsidian. Use when the user wants a critique, review, weaknesses, "phản biện", or to know whether a paper still holds up.
argument-hint: "[paper] [language]"
---

# /paper:critique

Give the user an honest, evidence-based assessment of how much to trust the paper today.

Before you start, read `../../references/cli.md`, `../../references/obsidian-notes.md` and
`../../references/research.md`.

## 1. Internal review (the paper itself)

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve the paper, as in `../read/SKILL.md`. Read all the sections, and look at the results
   figures and tables.
2. Assess these points, citing a location for each:
   - **Claims vs evidence:** does every headline claim have direct experimental support?
   - **Baselines:** are they strong, tuned and recent? Are any obvious ones missing?
   - **Evaluation:** are the datasets, splits and metrics appropriate? Is there any leakage risk?
   - **Statistics:** how many runs, are there variances or error bars, are there significance
     tests, and are the effect sizes meaningful?
   - **Ablations:** do they isolate the claimed contribution?
   - **Reproducibility:** are code, data, hyperparameters and compute disclosed?
   - **Scope:** are the generalisation claims beyond what was tested?

## 2. External check (later evidence)

Follow `research.md`. In Claude Code, you may hand this to the `paper-critic` agent. Elsewhere,
run it inline.

1. Run `$PAPER related <paper> --kind citations --limit 30`. Find the citing papers whose titles or
   abstracts suggest replication, critique, failure analysis, or improvement.
2. Fetch the OpenReview discussion if one exists, and the official repo's issues if they are relevant.
3. Use at most 5 WebSearch calls, for example `"<title>" replication`, `"<method>" limitations`,
   `"<method>" fails`.

## 3. Note `05 Critique.md`

Use frontmatter `type: paper-critique`, plus `verdict: strong|solid|mixed|weak`.

1. `# Phản biện — <Title>`, followed by `> [!summary]`: the verdict, and the 2–3 reasons for it.
2. `## Điểm mạnh` (Strengths): with evidence.
3. `## Điểm yếu` (Weaknesses): ordered by severity, each in a `> [!warning]` callout with its
   location. Separate them clearly into **Lỗi nghiêm trọng** (undermines the claim) and
   **Hạn chế** (narrows the claim).
4. `## Bằng chứng sau này` (Later evidence): what later papers found, as `> [!example]` callouts
   with sources. Keep these clearly apart from your own internal critique.
5. `## Còn đúng hôm nay không?` (Does it still hold?): what still holds, what is outdated, and
   what has been superseded, and by what.
6. `## Câu hỏi cho tác giả` (Questions for the authors): 3–5 sharp questions.
7. `## Sources`.

Be fair. A limitation that the authors state honestly is not a flaw. Never attribute a criticism to
a source that does not make it.
