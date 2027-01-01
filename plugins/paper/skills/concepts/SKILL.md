---
name: concepts
description: Extract the key concepts of a scientific paper into atomic Obsidian concept notes that are shared across all papers, merging into existing notes instead of duplicating them (canonical name plus aliases), with parent/related links that grow a knowledge tree. Use when the user wants concept notes, a glossary, Zettelkasten notes, "khái niệm", or to add a paper to their knowledge tree.
argument-hint: "[paper] [max concepts]"
---

# /paper:concepts

Turn the paper's vocabulary into a growing, deduplicated knowledge tree. One concept is one note,
shared by every paper that uses it.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`.

## 1. Collect candidates

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Resolve the paper, as in `../read/SKILL.md`. Read its sections, or `03 Insights.md` and
   `01 Reading.md` if they exist (check `notes`).
2. Pick 5–15 concepts. The user can change the cap. Choose from:
   - the methods and components the paper introduces;
   - the established techniques it builds on;
   - the metrics and datasets that matter;
   - the theoretical ideas it uses.

   Skip generic words such as "model" or "training".
3. For each concept, decide:
   - the **canonical name**: the standard English term, in Title or Sentence case;
   - **aliases**: abbreviations, spelling variants, and the translation in the note language;
   - a **parent**: the broader concept it is a kind or part of;
   - 1–4 **related** concepts;
   - one or two **topics**: the broad field, for example "Deep learning" or "Information retrieval".

   Prefer parents and topics that already exist. Run `$PAPER concepts list` to see the tree.

## 2. Deduplicate, then write

For each concept, in order from parents down to children:

1. Run `$PAPER concepts lookup "<canonical>" --alias "<a1>" --alias "<a2>"`.
2. **If `exists` is true:** open the note at `path`, and append without rewriting what is there.
   - Add the new aliases to `aliases`, and the paper id to `papers`, in the frontmatter.
   - Add a section `## Trong <Paper short title> (<year>)`: 2–5 sentences on how *this* paper
     uses, changes or evaluates the concept, with locations and a link
     `[[Papers/<paper folder>/00 Overview|<short title>]]`.
   - Do not rename the note, and do not change its canonical name, even if yours differs.
3. **If `exists` is false:** create `Papers/Concepts/<safe canonical>.md` with concept frontmatter,
   and this body:
   - `# <Canonical>`, followed by `> [!summary]`: a 1–2 sentence definition in the note language.
   - `## Giải thích` (Explanation): the intuition, then the precise definition, with a formula if
     there is one.
   - `## Ví dụ` (Example): a small concrete example.
   - `## Liên hệ` (Links): parent and related concepts, with relation words ("là một dạng của",
     "dùng trong", "đối lập với").
   - `## Trong <Paper short title> (<year>)`: as above.
4. Register it, even if it already existed, so that aliases, papers, links and topics merge:
   `$PAPER concepts register "<canonical>" --path "<path>" --alias … --parent "<parent>" --related … --topic "<topic>" --paper <paper_id>`.
   If `merged_into` differs from your name, use that note from then on.

A parent you name that does not exist yet must be created first, as a short note, so the tree has
no dangling links.

## 3. Finish

1. Run `$PAPER tree --topic "<each topic touched>"`. This refreshes the canvas. Then update the MOC
   notes as described in `../tree/SKILL.md`, step 2.
2. Tell the user which concepts were created, which were merged into existing notes, and which
   topics grew. Suggest `/paper:tree` to view the map, or `/paper:quiz`.

If the user edited concept notes by hand, run `$PAPER concepts reindex` first, so that lookup sees
their changes.
