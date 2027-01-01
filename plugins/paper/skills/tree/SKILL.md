---
name: tree
description: Build or view the knowledge tree of concepts extracted from all papers — a Map of Content note per topic with a Mermaid diagram plus an Obsidian Canvas file laid out as a tree. Use when the user wants to see the knowledge map, concept hierarchy, MOC, canvas, graph, "cây kiến thức", or how papers and concepts connect.
argument-hint: "[topic | all]"
---

# /paper:tree

Show how everything the user has read fits together.

Before you start, read `../../references/cli.md` and `../../references/obsidian-notes.md`.

## 1. Refresh the structure

In the commands below, `$PAPER` is shorthand for `python3 "<this skill's base dir>/../../scripts/paper.py"`.
Always write the full command; do not store it in a shell variable, because zsh does not split it into words.

1. Run `$PAPER concepts reindex`, so that manual edits to concept notes are picked up. Report any
   `conflicts`, for example two notes that claim the same alias, and ask how to resolve them.
2. Run `$PAPER concepts list`. If it is empty, say so and suggest `/paper:concepts` on an open paper.
3. Ask for the topic (default: all topics), unless the arguments already give it.
4. Run `$PAPER tree --topic "<topic>"`, or with no `--topic` for all. The topic is matched against the
   registered topics, ignoring case and diacritics. On `CONCEPT_NOT_FOUND`, offer the topics from `hint`. The CLI writes the `.canvas`
   files deterministically and returns the `mermaid` text, nodes and roots for each topic.

## 2. Write or update the MOC note

Path: the `moc_path` returned for each topic (`Papers/Concepts/_MOC/<Topic>.md`). Use frontmatter
`type: paper-moc`, plus `topic` and `tags: [paper, paper/moc]`.

1. `# <Topic>`, followed by `> [!summary]`: what this part of the tree covers, and how many
   concepts and papers it has.
2. `## Bản đồ` (Map): the returned Mermaid text, in a ```mermaid block. If it has more than about
   40 nodes, show only the top two levels and point to the canvas.
3. `## Canvas`: a link `[[<Topic>.canvas]]`, with one line telling the user to open it for the
   spatial view.
4. `## Khái niệm` (Concepts): a table of concept (wikilink), parent, a one-line definition (take it
   from the note's summary), and papers.
5. `## Papers`: the papers that contribute to this topic, each linked to its `00 Overview`.
6. `## Khoảng trống` (Gaps): 2–4 observations, such as concepts with no parent, thin branches, or
   concepts that appear in only one paper. Add suggestions of what to read next, using
   `$PAPER find` or `related` if the user wants them.

Keep any text the user wrote by hand under a `## Ghi chú` heading. Never delete it.

For "all", also write or update `Papers/Concepts/_MOC/All.md`, linking every topic MOC.

## 3. Show the user

Print the Mermaid text, or a trimmed version, in the chat so they see the tree immediately. Then
give the MOC and canvas paths.
