# Research protocol: free first, sources always

Use this protocol whenever a skill needs information beyond the paper itself: related work,
follow-ups, replications, critiques, or real-world applications.

## Budget and order

1. **Free structured APIs first, through the CLI.** `related` (Semantic Scholar, Crossref and the
   parsed bibliography) and `find` cost nothing extra. Use them before any web search.
2. **WebFetch next.** Fetch known high-value URLs directly, such as arXiv abstract pages, the
   official project pages and GitHub repos named in the paper, OpenReview reviews
   (`openreview.net/forum?id=…`), Hugging Face Papers pages, Wikipedia, and official docs.
3. **WebSearch last.** Make at most **5 WebSearch calls per skill run**, using precise English
   queries. Put international sources first, even when the note is in Vietnamese.
4. If WebSearch is unavailable, continue with steps 1 and 2. Mark any claim without a fetched
   source as `(unverified)`.

## Source quality

- Prefer peer-reviewed venues, arXiv papers, official repositories and benchmarks, and the
  authors' own pages.
- Treat blogs, forums and social posts as leads, never as proof.
- Never invent a paper, an author, a number, a quote or a URL. If you cannot verify a citation,
  drop it.

## Output format

```markdown
> [!example] <Short title>
> <2–5 sentences: what it is, and which idea from the paper it supports, extends or challenges.>
> Source: [<Title> — <Venue/Publisher>, <Year>](<url>)
```

End the note with `## Sources`, a deduplicated list. In Claude Code, you may delegate this protocol
to the `paper-researcher` agent, or to `paper-critic` for critiques, and keep drafting the note in
parallel. Everywhere else, run it inline.
