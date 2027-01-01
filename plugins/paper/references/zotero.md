# Zotero integration design

`find` and `open` check a locally running Zotero 10+ over its local HTTP server
(`http://127.0.0.1:23119`) and degrade silently when it is not reachable. See `cli.md` for the
user-facing behavior and JSON shape; this file is the design rationale and sources.

## Write access: the local API, not a zotero.org key

Zotero 10 exposes the Web API's object model locally, including writes, without any zotero.org
account:

1. Bootstrap the instance id: any local API response carries a `Zotero-Server-ID` header.
2. `POST /api/local/authorize` with that header and `{"appName": "paper-plugin"}` raises an
   **in-Zotero** "Allow / Always Allow / Deny" dialog. "Always Allow" returns a reusable key
   (`{"key", "remember": true}`); plain "Allow" is single-use and is never persisted.
3. Writes carry the key as `Zotero-API-Key: <key>` and the same `Zotero-Server-ID`, using
   identical syntax to the Web API (`POST/PUT/PATCH/DELETE` on `/api/users/0/items`,
   `/collections`, etc.).

This plugin never calls step 2 on its own — only `paper.py zotero authorize`, run by the user,
does — because it raises a dialog that needs a human click. A stored key is dropped (and
write-outs degrade to a one-line notice) if the running instance's `Zotero-Server-ID` no longer
matches the one it was issued for, or if `probe()` sees anything but a genuine 2xx (a 403 means
the local API is reachable but "Allow other applications..." is off, which is not "available").

Every create (`POST` to `/items` or `/collections`) also carries a `Zotero-Write-Token`: a
client-generated 32-char token that lets the local API reject a retried request instead of
double-creating the object. This plugin never does `PUT`/`PATCH`/`DELETE`, so the versioned
alternative (`If-Unmodified-Since-Version`) does not apply here. Confirmed against pyzotero's own
local-API support (`src/pyzotero/_client.py`/`_upload.py` on `urschrei/pyzotero@main`): every
`create_items`/`create_collections`/attachment-prelim call sets
`Zotero-Write-Token: uuid.uuid4().hex` regardless of local vs. web mode, and the three-step file
upload's own `/file` calls use `If-None-Match`/`If-Match` instead (not a write token, since they
are not an object create).

Sources: [Zotero Local API](https://www.zotero.org/support/dev/web_api/v3/local_api),
[Zotero Web API write requests](https://www.zotero.org/support/dev/web_api/v3/write_requests)
(`Zotero-Write-Token`, `If-Unmodified-Since-Version`),
[Zotero Web API file upload](https://www.zotero.org/support/dev/web_api/v3/file_upload),
[zotero-mcp PR #472](https://github.com/54yyyu/zotero-mcp/pull/472) (independent confirmation of
the local-write flow via `zotero-mcp authorize-local`), [pyzotero](https://github.com/urschrei/pyzotero)
(`local=True` support; confirms the write-token precondition in practice). Verified live against
a running Zotero 10.0.5 instance: `GET /api/users/0/items` returns 200 with a `Zotero-Server-ID`
header, and `GET /api/users/0/collections` lists collections, with no key required for either
(read access needs no authorization; only writes do).

## PDF attachments

A PDF is attached via the Web API's three-step upload protocol (authorize → upload → register),
run against the same local port, in three cases: `open` creates a new item with none yet; a
matched item has no PDF attachment at all; or a matched item has a PDF attachment *record* with
no registered file (a stub left behind by a previous attach attempt that never finished). The
last two never create a second parent or a duplicate attachment -- `_ensure_pdf_attached()`
inspects the item's already-fetched (and required-complete, see below) children first, and a
repair re-runs the upload steps against the *existing* attachment's own key.

"Has a registered file" is judged by `_attachment_file_registered()`, per the Web API's own
file-upload docs: "After the upload has been registered, the attachment item will reflect the
new metadata (filename, mtime, md5)" -- a populated `md5` is the attachment confirming a file
exists, not just that the record was created. A local file already on disk (same
key/filename/containment checks as `local_pdf_path()`) counts too. None of this acts unless the
children listing itself was a complete scan (`SCAN_COMPLETE`): an interrupted listing might be
hiding an attachment this would otherwise duplicate, so "do nothing" is the only safe move.

Every call into `attach_pdf()`/`_upload_pdf_file()` is wrapped in `try/except PaperError` inside
`_ensure_pdf_attached()` -- a Zotero hiccup mid-upload degrades to a notice, never crashes
`/paper open`. This plugin has not exercised the live upload path against a real
write-authorized instance (that requires the one-time manual "Always Allow" click this plugin
deliberately never triggers); it is covered by fixture tests for the documented shapes (the
`{"exists": 1}` short-circuit, the full binary-upload path, and the repair path).

## Matching (feature a) and citation keys

Library matching tries, in order: DOI (`q=<doi>&qmode=everything`, compared via the same
`doi_key()` normalization `refs.py`/`vault.py` already use), then arXiv id (checked against the
`archiveID` field, falling back to a regex over `extra`), then a normalized exact title. This
mirrors the existing cross-source dedup in `cli.find_papers`.

A match search is fully paginated (no result cap) rather than capped, because the queries
involved are narrow and specific (an exact DOI/arXiv id, or Zotero's own `titleCreatorYear` quick
search mode) and therefore cheap to scan completely — the one exception that matters is `find`'s
batch annotation of many results, which is bounded by a wall-clock budget instead (see below).
Crucially, `find_match()`/`_paginated_get()` report not just a match but a completeness verdict
(`SCAN_COMPLETE` / `SCAN_CAPPED` / `SCAN_INTERRUPTED`): a transport error, a non-200, or even an
unparseable `Total-Results` header mid-scan never raises, but also never gets silently conflated
with "no match" when a write decision depends on it. `ensure_collection()` and `sync_open()`'s
item-creation path both refuse to create anything unless the relevant listing/search was
`SCAN_COMPLETE` — otherwise they degrade to a `ZOTERO_WRITE_FAILED`/notice, since absence was
never actually established and creating could duplicate an object sitting on an unscanned page.

`find`'s multi-result annotation (`annotate_matches()`) is bounded by `ANNOTATE_BUDGET_SECONDS`
(3s) shared across the *whole batch* -- the same deadline is threaded all the way into each
result's `find_match()` call and from there into `_paginated_get()`'s own page loop, which checks
it *between* pages (never mid-request) and caps each page request's own timeout at whatever of
the budget remains. So one slow result's search can't eat the time budget meant for the rest of
the batch either. Once the deadline passes, every result that wasn't confidently resolved gets
`{"in_library": null}` -- status unknown, never a confident `false` -- and a one-line warning
surfaces once for the whole command.

Every scan also has a deadline even with no caller-supplied one: `DEFAULT_SCAN_DEADLINE_SECONDS`
(10s) is what bounds a single `open`'s Zotero lookups, which aren't part of `find`'s tighter
per-batch budget. `MAX_SCAN_PAGES` (1000) is a second, clock-independent net against the same
failure mode -- a server that keeps answering full pages with no `Total-Results` header could
otherwise paginate forever regardless of the clock.

Citation keys come from Better BibTeX's JSON-RPC endpoint (`/better-bibtex/json-rpc`,
`item.citationkey`), confirmed live. Its absence (BBT not installed) is indistinguishable from
"no key yet" from this plugin's point of view, and both simply omit `citekey`.

## Safety: never trust a remote-looking path into the filesystem

`local_pdf_path()` builds a filesystem path from two fields in the local API's JSON response
(`key`, `filename`). Both are validated before being joined into a path: `key` must match
Zotero's own 8-character key alphabet (`2-9A-HJ-NP-Z`, excluding `0/1/O/I`), `filename` must have
no directory component, and the resolved path is required to stay under `<data dir>/storage`
(`Path.relative_to()` raises if it would not). Anything that fails validation is treated as "no
local copy", not an error — Zotero's own local API is the one serving this data, but it costs
nothing to not trust it blindly for path construction. Likewise, `config_path()`'s key file is
written through `os.open(..., 0o600)` + a forced `os.chmod` + a post-write `os.stat` check, so a
permissions failure (an unusual umask/ACL) raises `ZOTERO_AUTH_DENIED` instead of silently
leaving (or failing to notice) a readable key file.

## Scope notes

- PDF attachment is attempted whenever `open` creates a *new* Zotero item, independent of
  whether the paper's own content came from HTML/LaTeX or the PDF-tier fallback — fetched lazily
  (only once a new item is actually being created) via `arxiv_src.fetch_pdf`, or reused from
  whatever `open` already cached to disk when the PDF tier ran.
- DOI-only opens (bioRxiv/medRxiv, Crossref) stay metadata-only, as before; reusing a local
  Zotero PDF to upgrade a DOI open to full text (feature c, generalized) is out of scope here.
- A paper already cached in the vault still re-runs the Zotero sync on every plain `open` (no
  `--force`) — matching makes this idempotent (an already-created item is found, not recreated)
  — so a paper opened before the user ran `zotero authorize` gets saved the next time they open
  it, instead of being stuck unsynced forever. `--offline` always skips this (and every other
  Zotero call) entirely, and Zotero being unreachable leaves a previously-cached `zotero` value
  untouched rather than erasing it.
