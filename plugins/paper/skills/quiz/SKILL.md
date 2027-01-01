---
name: quiz
description: Test understanding after reading a scientific paper — generate Bloom-level questions with answers and explanations plus Spaced Repetition flashcards in an Obsidian note, and optionally run the quiz interactively in chat, grade it and record the score. Use when the user wants a quiz, test, flashcards, review, "kiểm tra", "ôn tập" or "câu hỏi" about a paper.
argument-hint: "[paper] [take | generate] [size]"
---

# /paper:quiz

Check whether the user really understood the paper, and leave behind flashcards for spaced review.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`.

## 1. Inputs

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve the paper, as in `../read/SKILL.md`. Read its sections, plus `03 Insights.md` if it exists.
2. Ask, in one message, for anything the arguments do not give:
   - **Mode.** *Làm bài ngay* (take it now, interactively in chat; the default) or *Chỉ tạo đề*
     (generate the note only).
   - **Size.**
     - *Light*: 6 questions.
     - *Standard*: 10 questions. This is the default.
     - *Exam*: 16 questions.
   - **Scope.** The whole paper (the default), or chosen sections.

## 2. Write the questions

Mix the Bloom levels at roughly these shares:
- 25% **Nhớ** (remember): definitions, what the method is called, which dataset was used.
- 30% **Hiểu** (understand): explain why a component exists, or interpret a figure.
- 25% **Áp dụng** (apply): use the method on a small new case, or compute something from the formula.
- 20% **Phân tích** (analyse): compare with a baseline, find the weakness, predict an ablation's
  effect.

Use these formats: multiple choice (4 options, with plausible distractors), short answer, and at
least one question built on a figure (embed `![[Fig NN.png|500]]`). For *standard* and larger, add
one numeric question drawn from a table. Every question has an answer, a 1–3 sentence
explanation, and the paper location that proves it. Never ask about details the paper does not
contain.

## 3. Note `04 Quiz.md`

Path: `paper_dir/04 Quiz.md`. Use frontmatter `type: paper-quiz`, plus `size`. If the note exists,
add a new `## Bộ câu hỏi <date>` set instead of overwriting.

- `# Quiz — <Title>`, followed by `> [!summary]`: the scope and the level mix.
- `## Câu hỏi` (Questions): numbered and tagged with their level, for example `**[Hiểu]**`. Each
  answer goes in a collapsed callout `> [!question]- Đáp án`, containing the answer, the
  explanation and the location.
- `## Flashcards`: one line `#flashcards/papers/<paper_id>`, then 8–20 cards in Spaced Repetition
  syntax:
  - `Câu hỏi::Đáp án` for single-line facts.
  - `Thuật ngữ:::Định nghĩa` for reversible terms.
  - Multi-line cards: the question lines, then a line containing only `?`, then the answer lines.
  - Cloze cards with `==highlight==`.

  Keep each card atomic, with one fact per card.
- `## Attempts`: a table of date, score, weak areas. It starts empty.

## 4. Interactive mode

1. Ask the questions one or two at a time, without showing the answers. For multiple choice, use
   AskUserQuestion when it is available.
2. After each answer, mark it ✅, 🟡 (partly right) or ❌. Give the explanation and the location.
   Be encouraging and precise.
3. At the end, give a score out of 10 and the weak areas by level and section. Recommend which
   section or figure to re-read, with the command, for example `/paper:read <paper> 3.2`.
4. Append a row to `## Attempts` in `04 Quiz.md` with the date, score and weak areas.
