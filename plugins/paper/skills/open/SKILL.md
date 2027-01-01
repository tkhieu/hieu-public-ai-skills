---
name: open
description: Open a scientific paper for study, from an arXiv id or URL, a DOI (bioRxiv/medRxiv), or a local PDF. Fetches and caches sections, figures, tables and references, then writes a "00 Overview" note into the user's Obsidian vault. Use when the user wants to load, import, start reading or "mở paper", or before any other /paper command when the paper is not open yet.
argument-hint: "<arXiv id | URL | DOI | PDF path>"
---

# /paper:open

Get a paper into the vault and give the user a one-page orientation, so they can decide how to read it.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`
(relative to this skill's base directory).

## 1. Prepare

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Run `$PAPER config`. If there is no vault, or you get `VAULT_NOT_FOUND`, ask the user for their
   Obsidian vault folder. In Cowork, it must be a connected folder. Then run
   `$PAPER config --set-vault <path>`. If `lang` was never set, the default is `vi`. Mention it once
   and offer to change it with `--set-lang`.
2. Run `$PAPER deps`. If PyMuPDF is missing, run `$PAPER deps --install` once. If it still fails,
   tell the user what they lose: no figure images from PDF-only papers, and plainer PDF text.
   Then continue anyway.
3. If the user gave no reference, ask for one: an arXiv id or URL, a DOI, or a PDF path. If they
   gave only a topic, switch to `../find/SKILL.md`.

## 2. Open

Run `$PAPER open "<ref>"`. Opening takes a few seconds per request, because arXiv allows one
request every 3 seconds. Tell the user it is fetching.

- Handle errors with the table in `cli.md`.
- Relay every warning.
- If `withdrawn: true`, say so clearly, together with the reason.
- If the result has a `zotero` object, see "Zotero integration" in `cli.md`. Relay its `notice`
  (if any) once, briefly. Never try to authorize Zotero yourself.

Then run `$PAPER toc <paper_id>`, `$PAPER figures <paper_id>` and `$PAPER extract <paper_id> --section abstract`.
Read the abstract file, and skim the introduction and conclusion sections, using `extract` on them.

## 3. Write `00 Overview.md`

Path: `paper_dir/00 Overview.md`. Use frontmatter `type: paper-overview`, plus these keys:
- `venue` (if known)
- `license` (the license `name`)
- `source_used`
- `status: opened`
- `zotero_key`, `citekey`, `zotero_link` when `zotero.key` is present (see obsidian-notes.md)

Write in the configured language, Vietnamese by default.

1. `# <Title>`, followed by `> [!summary]` with 3 sentences: the problem, the idea, and the
   headline result. Each part should be traceable to the abstract or introduction.
2. `## Thông tin` (or the equivalent in the note language): authors, year, venue, arXiv id and
   version, DOI, license as `[<name>](<url>)`, and links (abs, PDF, HTML, code repo if the paper names one).
3. `## Abstract`: a short `> [!abstract]` paraphrase. Do not paste the full abstract.
4. `## Cấu trúc bài`: the section list from `toc`, as a table of id, title, and one line on what
   the section does.
5. `## Hình và bảng`: a count, plus the 2–3 most important figures embedded with `![[Fig NN.png]]`
   and their captions. Choose them by how often the text cites them, and by whether they appear
   in the introduction or results.
6. `## Đọc thế nào`: a suggested reading path for this paper (for example abstract → Fig 1 → §3 →
   §5 results → limitations), and the estimated reading load from `est_tokens`.
7. `## Ghi chú`: links to the notes that the next commands will create. Write the names as plain
   text until the notes exist.
8. If `zotero.annotations` is non-empty (the paper was already in Zotero with highlights), add a
   short `## Highlight từ Zotero` section summarizing the most relevant ones, each as a
   `> [!quote]` with its page label and any comment.

## 4. Finish

Tell the user the note path, `source_used`, and how many sections, figures and tables were found.
Suggest the next step: `/paper:read` for a full explanation, `/paper:insights`, or `/paper:figures`.
