# Research protocol: real-world examples on a budget

Goal: support the book's ideas with real, verifiable examples, preferably from international
sources, while spending as little as possible.

## Budget

- Use at most **5 WebSearch calls per skill run**. WebSearch is billed per search; WebFetch is not.
- Before searching again, prefer WebFetch on known high-quality URLs: Wikipedia, official docs,
  papers (arXiv, ACM, publisher pages), reputable outlets (HBR, The Economist, Nature, major
  newspapers), and the engineering blogs of well-known companies.
- If WebSearch is unavailable or denied, continue with WebFetch on known URLs plus your own
  knowledge, and mark every example that has no fetched source as `(unverified)`.

## Method

1. List the 3–6 chapter ideas that most need a concrete example.
2. Write one precise English query per idea. Put international sources first, even when the note
   is in another language.
3. Fetch the best 1–2 results per idea and extract the specifics: who, what, when, and numbers.
4. Choose the type of example in this order of preference:
   1. A documented case study or incident.
   2. Industry usage (a product or company that uses the idea).
   3. The historical origin of the idea.
   4. A small worked example you construct yourself.
5. Reject sources that are paywalled, SEO spam, undated, or off-topic. Never invent a statistic,
   quote, company, or URL.

## Output format (per example)

```markdown
> [!example] <Short title>
> <2–5 sentences on what happened or how the idea is used, and exactly which chapter idea it illustrates.>
> Source: [<Title> — <Publisher>](<url>)
```

Return the list of examples plus a `Sources` list. When the `book-researcher` agent is available
(Claude Code), you may delegate this protocol to it and keep drafting the rest of the note in
parallel. Otherwise, run the protocol inline.
