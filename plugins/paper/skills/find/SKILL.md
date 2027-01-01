---
name: find
description: Find scientific papers on a topic on arXiv and other free scholarly sources (Semantic Scholar, Crossref, bioRxiv/medRxiv), rank and summarise the best candidates in the user's language, and open the chosen ones. Use when the user wants to search for papers, find literature, "tìm paper", or does not yet have an arXiv id.
argument-hint: "<topic or question> [since year]"
---

# /paper:find

Turn a topic into a short, well-chosen reading list.

Before you start, read `../../references/cli.md` and `../../references/research.md`.

## 1. Search

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. If the topic is vague, ask one clarifying question: the angle, recent work only or classic
   papers too, and theory or application. Skip this when the request is clear.
2. Write 1–3 precise English queries. Run `$PAPER find "<query>" --limit 10` (arXiv), and, when
   the user wants breadth or citation counts, `--source all`. Add `--since <year>` when recency
   matters. Relay `warnings`, for example a source that failed or was rate limited.
3. Merge the results. Rank them by relevance to the user's goal, then by citations when known,
   then by recency. Mark the seminal or survey papers.

## 2. Present

Show 5–8 candidates in the user's language, as a numbered list:
- **Title** (year), first author et al.
- One sentence on what the paper does, in the user's language, based on the abstract.
- Why it is relevant, and its citations if known.
- Its arXiv id or DOI.

Point out one good **starting paper** (a survey or the seminal paper) and one **recent** paper.
Never list a paper the tools did not return. You may add a well-known paper you are confident
about only if you verify it with `$PAPER find "<exact title>"`.

When a result has `zotero.in_library: true` (see "Zotero integration" in `cli.md`), mark it as
already in the user's Zotero library.

## 3. Next

Ask which papers to open, and run the `open` workflow (`../open/SKILL.md`) for each one the user
picks. If the user wants the list saved, write `Papers/_Find/<YYYY-MM-DD> <query>.md` with
frontmatter `type: paper-find` and the list.
