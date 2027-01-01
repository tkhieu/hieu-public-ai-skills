# Hieu Public AI Skills

Marketplace of portable AI skills for Claude Code, Claude Cowork and OpenAI Codex.

## Included plugins

- `book`: tears down and explains ebooks (PDF, EPUB, MOBI/AZW3) chapter by chapter, with web-researched real-world examples, and writes Obsidian notes. See [The `book` plugin](#the-book-plugin) below, or the full guide at [plugins/book/README.md](plugins/book/README.md).
- `paper`: finds, reads and explains scientific papers (arXiv first, plus Semantic Scholar, Crossref and bioRxiv/medRxiv), interprets their figures and tables, extracts insights, builds a cross-paper concept tree and quizzes you, all as Obsidian notes in Vietnamese by default. See [The `paper` plugin](#the-paper-plugin) below, or the full guide at [plugins/paper/README.md](plugins/paper/README.md).
- `server-auto-upgrade`: installs, verifies, reports status on, and rolls back `unattended-upgrades` (Ubuntu/Debian/Raspberry Pi OS) or `dnf5-automatic` (Fedora) over plain SSH, and can configure a Resend mail relay (msmtp) and/or Telegram notifications so its reports actually get delivered. Full usage: [plugins/server-auto-upgrade/README.md](plugins/server-auto-upgrade/README.md).
- `isolate-env`: creates an isolated Docker environment with Claude Code, Codex, the Antigravity CLI, Herdr and tmux, so you can try an unfamiliar skill or run an agent for days without touching your main machine or its logins. Full usage: [plugins/isolate-env/README.md](plugins/isolate-env/README.md).

## Installation

From Claude Code:

```bash
claude plugin marketplace add tkhieu/hieu-public-ai-skills
claude plugin install book@hieu-public-ai-skills
claude plugin install paper@hieu-public-ai-skills
claude plugin install server-auto-upgrade@hieu-public-ai-skills
claude plugin install isolate-env@hieu-public-ai-skills
```

From OpenAI Codex:

```bash
codex plugin marketplace add tkhieu/hieu-public-ai-skills
codex plugin add book@hieu-public-ai-skills
codex plugin add paper@hieu-public-ai-skills
codex plugin add server-auto-upgrade@hieu-public-ai-skills
codex plugin add isolate-env@hieu-public-ai-skills
```

Both runtimes use the same skill sources under `plugins/<plugin>/skills/`.

For Claude Cowork, add this repository as a plugin marketplace (or upload a plugin folder as a zip if your organisation allows plugin uploads), then install `book` and `paper`. Cowork refuses plugins that contain a `bin/` directory, so helper scripts live under `plugins/<plugin>/scripts/` or `skills/<skill>/scripts/`.

## The `book` plugin

Full command reference, requirements, workflows, outputs and troubleshooting: [plugins/book/README.md](plugins/book/README.md).

| Command | What it does | Note written |
|---|---|---|
| `/book:open` | Reads an ebook, detects chapters, caches their text | `00 Overview.md` |
| `/book:outline` | Maps the whole book: thesis, parts, chapter dependencies (Mermaid) | `01 Outline.md` |
| `/book:explain` | Asks for chapter, language and depth; explains the chapter with researched examples | `Chapters/Ch NN - <Title>.md` |
| `/book:concepts` | Atomic, interlinked concept notes for the graph view | `Concepts/<Concept>.md` |
| `/book:quiz` | Questions and Spaced Repetition flashcards | `Quiz/Ch NN - Quiz.md` |
| `/book:apply` | Action plan and exercises for your own context | `Apply/Ch NN - Apply.md` |
| `/book:critique` | Claims scorecard checked against newer research | `Critique/Ch NN - Critique.md` |
| `/book:ask` | Cited answers to any question about the book | `Q&A/<date> <question>.md` (optional) |
| `/book:compare` | Two books or chapters side by side | `Books/_Compare/<A> vs <B>.md` |

Notes are written to `<vault>/Books/<Title>/` with YAML frontmatter, wikilinks and callouts. The vault is taken from `--vault`, `$BOOK_VAULT`, `${XDG_CONFIG_HOME:-$HOME/.config}/book-plugin/config.json`, or the nearest folder containing `.obsidian/`; the skills ask for it on first use. In Cowork, connect both the ebook folder and the vault folder.

Reading uses PyMuPDF (`pymupdf`, `pymupdf4llm`) when it can be installed and falls back to `pypdf` (preinstalled in Cowork), EbookLib/markdownify or the standard library for EPUB, and Calibre `ebook-convert` or `mobi` for Kindle formats. Scanned (image-only) books and DRM-protected files are not supported. Research uses at most five web searches per command and prefers free page fetches of reputable international sources. In Claude Code the `book-researcher` and `book-critic` agents can run research in parallel; every skill also works without them.

Check the reader backends with `python3 plugins/book/scripts/book.py deps` (add `--install` to install the optional readers).

## The `paper` plugin

Full command reference, requirements, workflows, outputs, Zotero integration and troubleshooting: [plugins/paper/README.md](plugins/paper/README.md).

| Command | What it does | Note written |
|---|---|---|
| `/paper:find` | Searches arXiv (and optionally Semantic Scholar, Crossref, bioRxiv/medRxiv) and ranks candidates | `Papers/_Find/<date> <query>.md` (optional) |
| `/paper:open` | Fetches a paper by arXiv id/URL, DOI or local PDF; caches sections, figures, tables and references | `00 Overview.md` |
| `/paper:read` | Explains the whole paper or one section, including what the figures show | `01 Reading.md` or `Sections/<id> <title>.md` |
| `/paper:figures` | Reads each figure and table image: axes, trends, the authors' claim, and a critical check | `02 Figures.md` |
| `/paper:insights` | Contributions, method, exact results with locations, assumptions, limitations, reusable ideas | `03 Insights.md` |
| `/paper:concepts` | Atomic concept notes shared across papers, deduplicated by canonical name and aliases | `Papers/Concepts/<Concept>.md` |
| `/paper:tree` | Knowledge tree per topic: a Map of Content with Mermaid, plus an Obsidian Canvas | `Papers/Concepts/_MOC/<Topic>.md` and `.canvas` |
| `/paper:quiz` | Bloom-level quiz plus Spaced Repetition flashcards; can run the quiz in chat and record your score | `04 Quiz.md` |
| `/paper:related` | References, citing papers and recommendations, with a reading order | section in `00 Overview.md` |
| `/paper:compare` | Two or more papers side by side, comparing results only on comparable settings | `Papers/_Compare/<A> vs <B>.md` |
| `/paper:critique` | Peer-review style critique plus later replications and challenges | `05 Critique.md` |
| `/paper:ask` | Cited answers to any question about a paper | `Q&A/<date> <question>.md` (optional) |

Per-paper notes are written to `<vault>/Papers/<year> <Short title>/`, with figure images in its `Figures/` folder. Shared concept notes and maps go to `<vault>/Papers/Concepts/`. The vault, the default note language (`vi`) and an optional contact email (sent to Crossref and arXiv as a courtesy) are stored in `${XDG_CONFIG_HOME:-$HOME/.config}/paper-plugin/config.json`. You can also set the vault with `--vault` or `$PAPER_VAULT`. In Cowork, connect the vault folder and allow network access to arxiv.org.

Fetching tries arXiv's HTML version first, then the LaTeX source, which carries the original figures, then the PDF. Requests to arXiv are throttled to one every three seconds, as arXiv's API terms require. Paper content is cached only inside your vault. No API key is needed; set `S2_API_KEY` to raise the Semantic Scholar limits. PyMuPDF improves PDF text and is required to extract figures from PDF-only papers; without it the plugin falls back to `pypdf`, the parser preinstalled in Cowork. Scanned PDFs are not supported (no OCR). In Claude Code the `paper-researcher` and `paper-critic` agents can run research in parallel; every skill also works without them.

Check the backends with `python3 plugins/paper/scripts/paper.py deps` (add `--install` to install PyMuPDF).

## The `server-auto-upgrade` plugin

Full command reference, requirements, workflow, guardrails and error-code
remediation: [plugins/server-auto-upgrade/README.md](plugins/server-auto-upgrade/README.md).

| Command | What it does |
|---|---|
| `check <target>` | Read-only preflight over SSH: OS, package state, MTA presence, mail relay kind, what would change. |
| `apply <target> [options]` | Installs `unattended-upgrades`/`dnf5-automatic` if missing, writes only the config drop-ins that differ, verifies the result. |
| `status <target>` | Read-only: verification block, mail relay kind, recent log lines, last run time, reboot-required state. |
| `rollback <target>` | Restores the newest backup, or removes files that did not exist before. |
| `mail-setup <target> --from ADDR --key-ref op://... [--test-to ADDR]` | Installs `msmtp-mta` and configures it as a Resend SMTP relay. |
| `mail-test <target> --to ADDR` | Sends one test message through the configured relay. |

`target` is an `~/.ssh/config` alias or `user@host`; the control machine needs only Python 3 and OpenSSH (plus the 1Password CLI, signed in, for `mail-setup`). Host-key checking always stays on and authentication is key or agent only, never a password; any Resend API key or Telegram bot token crosses the SSH connection only as the first line of stdin, handed to the remote agent on a private file descriptor rather than an environment variable, and never appears in argv, any process's environment, JSON output, an error message, or a log.

## The `isolate-env` plugin

Full command reference, requirements, persistence behavior, the optional web link and its security
notes: [plugins/isolate-env/README.md](plugins/isolate-env/README.md).

| Command | What it does |
|---|---|
| `python3 plugins/isolate-env/skills/isolate-env/scripts/isolate_env.py create <name> [--extra-apt-packages "..."] [--web] [--web-port N]` | Copies the fixed Dockerfile/Compose templates into `<name>/` under the current directory (or `--base-dir`/`$ISOLATE_ENV_BASE_DIR`), builds, starts, verifies `claude`, `codex`, `agy` (the Antigravity CLI), `herdr` and `tmux` run inside, and prints the one-command entry point. |

Enter with `docker exec -it <name> herdr`, detach with Ctrl+B then Q, and run the same command
to re-enter. tmux remains available with `docker exec -it <name> tmux new -A -s main`. Edit
`/home/node/.config/herdr/config.toml` in the container, then run
`docker exec <name> herdr server reload-config` to apply Herdr settings.

Everyday control (`stop`, `up -d`, `down`, `build --pull --no-cache`, a root shell) is plain
`docker compose`/`docker exec`, run by hand from the environment's own folder — there is no
separate lifecycle CLI. On Linux the host user's UID and GID must both be `1000` to match the image's
fixed `node` user; on macOS any user works, and `create` checks file ownership on the real mounts.

## Validation and packaging

Run these from the repository root. The `book` and `paper` tests need PDF and EPUB libraries, which
[uv](https://docs.astral.sh/uv/) supplies here without installing them system-wide.

```bash
claude plugin validate --strict .
uv run --no-project --with pypdf,pymupdf,pymupdf4llm,ebooklib,markdownify \
  python -B -m unittest discover -s plugins/book/scripts/tests -v
uv run --no-project --with pypdf,pymupdf,pymupdf4llm,ebooklib,markdownify \
  python -B -m unittest discover -s plugins/paper/scripts/tests -v
python3 -B -m unittest discover \
  -s plugins/server-auto-upgrade/skills/server-auto-upgrade/scripts/tests -v
python3 -B -m unittest discover \
  -s plugins/isolate-env/skills/isolate-env/scripts/tests -v
```

The Docker-based tests are skipped by default. One `server-auto-upgrade` test,
`test_mail_report_only_on_error_reads_subject_not_body`, fails on a machine that has `msmtp`
installed.

## License

MIT. See [LICENSE](LICENSE).
