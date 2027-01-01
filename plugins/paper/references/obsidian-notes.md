# Obsidian note conventions

Per-paper notes live in `paper_dir` (`<vault>/Papers/<year> <Short title>/`). Shared notes live in
`<vault>/Papers/`.

## Paths

| Skill | Note path |
|---|---|
| open | `paper_dir/00 Overview.md` |
| read | `paper_dir/01 Reading.md`, or `paper_dir/Sections/<id> <title>.md` for a single section |
| figures | `paper_dir/02 Figures.md` (images are already in `paper_dir/Figures/`) |
| insights | `paper_dir/03 Insights.md` |
| quiz | `paper_dir/04 Quiz.md` |
| critique | `paper_dir/05 Critique.md` |
| ask | `paper_dir/Q&A/<YYYY-MM-DD> <short question>.md` |
| concepts | `Papers/Concepts/<Concept>.md`, shared by all papers |
| tree | `Papers/Concepts/_MOC/<Topic>.md` and `<Topic>.canvas` |
| compare | `Papers/_Compare/<Paper A> vs <Paper B>.md` |
| find | `Papers/_Find/<YYYY-MM-DD> <query>.md`, only when the user wants it saved |

- Pass every title through `safe-name` before using it as a file name.
- The default note language is the configured `lang`, which is `vi` unless changed. If a note uses
  another language, add ` (<lang>)` before `.md`, for example `03 Insights (en).md`.
- If the note already exists, ask whether to overwrite it, make a new version (`… v2.md`), or
  cancel. The exceptions are `04 Quiz.md` and concept notes, which are appended to.

## Frontmatter (per-paper notes)

```yaml
---
type: paper-insights      # paper-overview | paper-reading | paper-figures | paper-insights | paper-quiz | paper-critique | paper-qa | paper-compare | paper-find
paper: "[[00 Overview|<Paper title>]]"
arxiv: "1706.03762"       # omit if none
authors: ["Ashish Vaswani", "Noam Shazeer"]
year: 2017
section: "3.2"            # omit unless the note is about one section
lang: vi
source: "https://arxiv.org/abs/1706.03762"
tags: [paper, paper/1706.03762]
created: 2026-10-01
---
```

Keep these keys in this order and use today's date. Add skill-specific keys only when a skill
says so. When a note sits outside `paper_dir` (compare, find), link papers by their full path:
`"[[Papers/2017 Attention Is All You Need/00 Overview|Attention Is All You Need]]"`.

On `00 Overview.md` only, when `open`'s result has a `zotero.key`, add these keys after `source`:

```yaml
zotero_key: "ABCD1234"
citekey: "vaswani2017attention"   # omit if Better BibTeX is not installed (zotero.citekey is null)
zotero_link: "zotero://select/library/items/ABCD1234"
```

## Frontmatter (concept notes)

```yaml
---
type: paper-concept
aliases: ["Self-attention", "Tự chú ý"]
parent: "[[Attention mechanism]]"
related: ["[[Transformer]]", "[[Softmax]]"]
topics: ["Deep learning"]
papers: ["1706.03762"]
tags: [paper, paper/concept]
created: 2026-10-01
---
```

Link values must be quoted, so the YAML stays valid. Quoted links in `parent` and `related` show
up in Obsidian's graph and backlinks. `aliases` holds every synonym, abbreviation and
translation. The CLI uses it to avoid duplicate concepts.

## Body style

- Start with an `H1` title, then a `> [!summary]` callout of 2–4 sentences.
- Link generously: `[[00 Overview]]`, `[[03 Insights]]`, `[[Self-attention]]`. Only link notes
  that `notes`, `concepts list` or this run show exist. Otherwise, write the term in plain bold.
- Embed figures with `![[Fig 03.png]]` (or `![[Fig 03.png|600]]` for width), followed by the caption in italics.
- Use these callouts:
  - `> [!quote]` for short verbatim quotes, with their location.
  - `> [!example]` for researched examples, with a link.
  - `> [!tip]` for reusable ideas.
  - `> [!warning]` for caveats and limitations.
  - `> [!question]` for open questions.
  - `> [!abstract]` for the paper's own abstract, kept short.
- Cite the paper by location: `(§3.2)`, `(p. 5)`, `(Fig. 3)` or `(Table 2)`. Cite other papers as
  `[Author et al., Year](https://arxiv.org/abs/…)`. Collect web sources under `## Sources`.
- Use Mermaid for diagrams and LaTeX (`$…$`, `$$…$$`) for formulas.
- Quote at most 2 sentences at a time, and only a handful per note. Explain in your own words.

## Language

Write the note body in the chosen language. The default is Vietnamese. The first time a technical
term appears, keep the original English term in parentheses, for example **cơ chế chú ý**
(attention mechanism). After that, use whichever form is clearer for the reader. Frontmatter keys,
file names of concept notes, and canonical concept names stay in English. Translations go into
`aliases`.
