---
name: related
description: Map the papers around a scientific paper — its key references, the papers citing it, and recommended similar work — using free scholarly APIs (Semantic Scholar, Crossref, the parsed bibliography), and suggest a reading order. Use when the user asks for related work, prior work, follow-ups, citations, "paper liên quan", or what to read next.
argument-hint: "[paper] [references | citations | recommended | all]"
---

# /paper:related

Place the paper in its research lineage, and tell the user what to read next.

Before you start, read `../../references/cli.md`, `../../references/obsidian-notes.md` and
`../../references/research.md`.

## 1. Gather

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve the paper, as in `../read/SKILL.md`. Ask which view the user wants: references (what it
   builds on), citations (what came after), recommended, or all. The default is all.
2. Run `$PAPER related <paper> --kind <kind> --limit 20` for each view. Relay `warnings`. When
   Semantic Scholar is unavailable, `references` falls back to the parsed bibliography, so say
   that citation counts may be missing.
3. For references, search the paper's text (`$PAPER search <paper> "<author or title words>"`) to
   see *how* the paper uses each important reference: as a baseline, a component, something it
   contrasts with, or a dataset.

## 2. Select and explain

Do not dump 60 entries. Pick:
- **Nền tảng** (Foundations): the 3–6 references the paper relies on most, each with its role
  and the location where it is used.
- **Tiếp nối** (Follow-ups): the 3–6 citing papers that matter most, ranked by citations and
  relevance. Give one line each on what they changed: improved, extended, challenged, or applied.
- **Tương tự** (Similar): 2–4 recommendations that offer a different angle.

Mark entries with `opened: true` as already in the vault, and link their `00 Overview`. You may
WebFetch an abstract page to describe a paper accurately, within the research budget. Never
invent relationships.

## 3. Output

Write a `## Paper liên quan` section, appended to `00 Overview.md` or replacing an older one with
the same heading. It holds the three groups, plus a short Mermaid `graph LR` of the lineage
(foundations → this paper → follow-ups), and a suggested **reading order** of 3–5 papers with
reasons.

Offer to open any of them with `/paper:open`.
