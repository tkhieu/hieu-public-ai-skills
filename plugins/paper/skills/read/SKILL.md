---
name: read
description: Read and explain a scientific paper, either the whole paper or one section, in the user's language (Vietnamese by default), including what its figures show and plain-language explanations of methods and math. Saves an Obsidian note. Use when the user wants a paper explained, walked through, taught, translated, or "đọc / giải thích paper".
argument-hint: "[paper] [section] [language] [depth]"
---

# /paper:read

Explain the paper as a patient expert would, to a smart reader who has not read it yet. Cover what
it claims, how it works, what the evidence shows, and why it matters.

Before you start, read `../../references/cli.md`, `../../references/obsidian-notes.md` and
`../../references/research.md`.

## 1. Gather inputs

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. **Paper.** Take it from the arguments, or run `$PAPER papers`. If exactly one paper is open, use it.
   If several are open, ask which one. If none is open, run the `open` workflow (`../open/SKILL.md`).
2. **Ask the user**, in one message (use AskUserQuestion when it is available), for anything the
   arguments do not already give:
   - **Scope.** The whole paper is the default. Otherwise, one section: show `toc`.
   - **Language.** The default is the configured `lang`, usually Vietnamese.
   - **Depth.**
     - *Quick*: about 800 words.
     - *Standard*: about 2,500 words. This is the default.
     - *Deep*: about 5,000 words, with every equation explained and a worked example.
   - **Background** (optional): for example a newcomer to the field, an engineer, or a researcher.

## 2. Read

1. Run `$PAPER extract <paper> --section all`, or only the chosen section. Read the files in order.
   For long papers, read section by section, and keep working notes for each one: claim, method,
   evidence, location.
2. Run `$PAPER figures <paper>`. For every figure or table that the scope cites (`⟦Fig N⟧`), open its
   `image` file with your image-reading tool and look at it. Note:
   - what the axes or columns show;
   - the trend or comparison;
   - the takeaway the authors draw;
   - anything surprising.

   Never describe a figure you did not look at. If `image` is null, say that you are working from
   the caption only.
3. Run `$PAPER notes <paper>` and `$PAPER concepts list --paper <paper_id>`, to find notes you can link to.

## 3. Write the note

The path is `paper_dir/01 Reading.md` for the whole paper, or
`paper_dir/Sections/<id> <safe title>.md` for one section. Use frontmatter `type: paper-reading`,
plus `depth` and, for a single section, `section`.

1. `# <Title>`, followed by `> [!summary]`: the paper in 3–4 sentences.
2. `## Bối cảnh` (Context): the problem, why earlier approaches fall short, and what is new. Cite
   locations.
3. `## Ý tưởng chính` (Core idea): the intuition first, then the precise version.
4. `## Phương pháp` (Method): one `###` per component. Give the plain-language explanation first,
   then the formula in LaTeX, with every symbol defined. For *standard* and *deep*, add a Mermaid
   diagram of the pipeline or architecture.
5. `## Thí nghiệm và kết quả` (Experiments and results): the setup (datasets, baselines,
   metrics), then the key numbers with their table or figure location. Embed the key figures as
   `![[Fig NN.png]]`, each followed by a 2–4 sentence interpretation.
6. `## Hạn chế` (Limitations): the ones the authors state, and the ones you can infer. Put them in
   `> [!warning]` callouts, and mark inferred ones as such.
7. `## Ví dụ minh họa` (Worked example): *deep* only. Walk a tiny input through the method by hand.
8. `## Thuật ngữ` (Terms): a table of term (English), meaning (in the note language), and location.
   Link to concept notes that exist.
9. `## Câu hỏi tự kiểm tra`: 3–5 questions, with the answers in a collapsed `> [!question]- Đáp án` callout.
10. `## Sources`: any external links you used. Use the research protocol only when context
    outside the paper is essential.

## 4. Quality bar

- Every claim about the paper has a location (`§`, `p.`, `Fig.`, `Table`).
- Every number is copied exactly from the paper.
- Every figure interpretation comes from looking at the image.
- Quotes are short. The explanation is in your own words.

After saving, give the path and a 3-line summary. Suggest `/paper:insights`, `/paper:concepts`
or `/paper:quiz` next.
