---
name: isolate-env
description: Creates an isolated Docker environment with Claude Code, Codex, the Antigravity CLI (agy), Herdr and tmux so you can try a skill or run an agent for days without touching the host machine or its logins. Use when the user wants a sandbox or a throwaway box for a reasonably trusted skill they haven't fully vetted yet. Not a security boundary against a skill assumed malicious (host/LAN/tailnet stay reachable); not for CI, production deployment, or multi-host setups.
compatibility: Requires Docker with the Compose v2 plugin. On Linux the host user's UID and GID must both be 1000; on macOS any user works with Docker Desktop.
user-invocable: true
argument-hint: "<name> [extra apt packages to add]"
metadata:
  author: Hieu Tran
  version: "1.3.0"
---

# Isolate Env

Creates `<name>/` in the **current working directory** — the directory the user or agent is
actually in when this is invoked, not this skill's own directory — with a fixed Dockerfile and
Docker Compose setup, builds it, starts it, and verifies Claude Code, Codex, the Antigravity CLI
(`agy`), Herdr and tmux run inside as a non-root user. `--base-dir` or `$ISOLATE_ENV_BASE_DIR` override
that default, in that order. It
only **creates** the environment. Afterwards you use plain `docker`/`docker compose` commands —
there is no separate lifecycle tool, no network sandbox, and no devcontainer here. Do not build any
of that; if the user asks for a management CLI, a diff tool, or network blocking, tell them those
were deliberately left out (see the plugin's `README.md`) and point them to this skill's templates
to adapt by hand.

The created folder commonly sits inside a project's own git repository, since it is created under
the current directory by default. Its own `.gitignore`/`.dockerignore` keep `data/`, `work/` and
`.env` out of that project's own `git add -A` and Docker builds of *that* folder. **When the
created folder lands inside a git repository or some other parent project, tell the user once,
right after creation, that `data/home/` holds `claude`'s/`codex`'s login tokens (and is expected to hold
`agy`'s the same way) and that the parent
project's own `.dockerignore` or publish/backup ignore list should exclude this folder too — its
own `.gitignore`/`.dockerignore` only cover `git` and a Docker build rooted *at* this folder, not
whatever the parent project's own tooling does.** Do not edit the parent project's ignore files
yourself; only say this to the user. Names are still host-wide — the container, image and Compose
project Docker creates are global on this machine — even though each environment's folder is local
to wherever it was created, so two unrelated projects that each try to create a same-named
environment will still collide (`ALREADY_EXISTS`).

## What you may change per environment

- The environment **name**: lowercase letters, digits and hyphens.
- **Extra `apt` packages**, only if the user names specific ones they want in the image (e.g. "also
  put `jq` and `unzip` in there").

Never rewrite `templates/Dockerfile` or hand-edit the `Dockerfile` the script copies into a new
environment. It is a fixed template; the only supported variation is the `EXTRA_APT_PACKAGES` build
argument, which the script wires up for you. If a request needs a different base image, a different
toolchain, or anything else the template doesn't cover, say so plainly instead of improvising a
one-off Dockerfile.

## Running it

Locate this skill's own directory (the one containing this file) to find the script, but **run it
from the user's current working directory — do not `cd` into the skill's directory first.** The
script's own location only matters for finding `isolate_env.py` and its `templates/`; the
environment it creates lands under the caller's current directory (or `--base-dir` /
`$ISOLATE_ENV_BASE_DIR` if given), which is why calling it by absolute path, without changing
directory, matters:

```bash
SKILL_DIR=/absolute/path/to/isolate-env
python3 "$SKILL_DIR/scripts/isolate_env.py" create NAME
```

(`NAME` stands for the environment name the user asked for; substitute it, don't paste it literally.)

With extra packages the user asked for:

```bash
python3 "$SKILL_DIR/scripts/isolate_env.py" create NAME --extra-apt-packages "jq unzip"
```

With the optional web terminal link (off unless asked for; see [Web link](#web-link) below), add
`--web`, and `--web-port 8501` (or another port) only if the user asked for a specific one:

```bash
python3 "$SKILL_DIR/scripts/isolate_env.py" create NAME --web
```

The script prints exactly one JSON line to stdout:

- Success: `{"ok": true, "name", "env_dir", "project_name", "entry_command", "versions",
  "image_size_bytes", "web": {"port", "on", "url", "credential_file"}}`. Report both `env_dir`
  (the absolute path of the folder that was just created — do not assume it is the user's current
  directory; a `--base-dir` or `$ISOLATE_ENV_BASE_DIR` may have redirected it) and `entry_command`
  to the user verbatim — the latter is the one command that enters the environment, from any
  directory, now and later: `docker exec -it <name> herdr`. Detach with Ctrl+B, then Q;
  run the same command to re-enter. `docker exec -it <name> tmux new -A -s main` remains available.
  The editable Herdr config is `/home/node/.config/herdr/config.toml` inside the container;
  after editing it, run `docker exec <name> herdr server reload-config`. The file is seeded only
  when absent and persists in the bind-mounted home.
  Environments created before 1.3.0 have no Herdr and retain their tmux entry command; create a
  new environment to get Herdr. `web` is always present
  (even without `--web`) — `web.port` is the published port and `web.on` says whether the link is
  on right now; report `web.url` and mention `web.credential_file` (the `.env` path, not the
  password itself) when `web.on` is true.
- Failure: `{"ok": false, "error": {"code", "message", "hint"}}`. `hint` on a build or start failure
  is the exact retry command, run from the environment's own folder; relay it as-is. The script
  never deletes a folder it already created, even on failure — say so if the user worries about lost
  work.

| Error code | Meaning | What to do |
|---|---|---|
| `INVALID_NAME` / `INVALID_PACKAGE` / `INVALID_PORT` | Bad input, nothing touched | Fix the name/packages/port and retry |
| `UID_MISMATCH` | Linux only: host UID or GID isn't 1000 | Stop. This skill refuses to guess at ownership; do not override it |
| `MOUNT_CHECK_FAILED` | The container can't write to `data/home/` or `work/`, or its files don't come back owned by the user (checked when host IDs aren't 1000, i.e. on macOS) | Check that Docker runs locally, not through a remote context, and shares this folder; the container keeps running and nothing was deleted |
| `ALREADY_EXISTS` | That name's folder or container already exists, or a Compose project of that name does under a different container name — Docker names are host-wide even though each environment's folder is only local to where it was created, so two unrelated projects using the same name still collide | Pick a different name, or have the user remove the old one themselves |
| `PREREQ_MISSING` | Docker/Compose missing or unreachable | Ask the user to install/start Docker |
| `LOW_DISK_SPACE` | Too little free space on the environment folder's filesystem or Docker's data root | Free space, or point `--base-dir`/Docker's storage elsewhere; nothing was created |
| `PORT_IN_USE` | An explicit `--web-port` is already bound on `127.0.0.1`, or already reserved by another container (even one that is currently stopped — Docker keeps a stopped container's own published port reserved) (never raised when no `--web-port` was given — the next free port is picked instead, also skipping ports reserved by stopped containers) | Pick a different `--web-port`; the hint names the reserving container, but removing it is not suggested — it may still be in use. Nothing was created |
| `NO_FREE_PORT` | No free port was found anywhere in the auto-pick range (8501–65535) — distinct from `PORT_IN_USE`, which is only for a port the user actually named | Free up a port in that range, or pass `--web-port` explicitly; nothing was created |
| `BUILD_FAILED` / `START_FAILED` | `docker compose build`/`up` failed | The real output was printed to stderr and a bounded tail is in `hint`, along with the exact retry command; the folder is untouched, nothing was deleted |
| `VERIFY_FAILED` | `claude`, `codex`, `agy`, `herdr` or `tmux` didn't run inside | Name the failing tool from the message; the container keeps running |
| `WEB_INIT_FAILED` | Could not set up the web link's password hash inside the container | The container keeps running; this happens for every environment, not just `--web` — retry by hand if it was transient |
| `WEB_START_FAILED` | `--web` was passed but `docker exec <name> isolate-env-web on` failed | The container and environment keep running without the link on; retry with `docker exec <name> isolate-env-web on` |
| `BAD_ARGS` | A malformed CLI argument (e.g. a non-numeric `--web-port`), not something this skill validates itself | Fix the argument and retry; `--help` still prints plain text, not JSON |
| `INTERNAL_ERROR` | A bug in the script itself, not your input | Not something to retry around; the full traceback is on stderr |

First time inside, the user still has to run `claude`, `codex login --device-auth` and
`agy login --no-browser` (like `codex login --device-auth`, it prints a URL and reads a pasted
code — no local browser or port needed) themselves — this skill never copies credentials from the
host. `agy`'s login is expected to persist across `down`/`up -d` the same way `claude`'s/`codex`'s
do, but this was not confirmed with a real account; see the plugin's own `README.md` for the
evidence.

## Web link

Pass `--web` only when the user explicitly asks to reach the environment from a browser or another
device (e.g. over Tailscale) — it is off by default either way. Unlike 1.1.0 and earlier, turning
it on or off never recreates the container or ends whatever the agent in it was doing: the
container's main process never depends on ttyd, and the link is toggled afterwards with
`docker exec <name> isolate-env-web on`/`off`/`status` (name-addressed, no folder needed, safe to
repeat), not by editing `.env`. `WEB_PORT` and `TTYD_CREDENTIAL` are always written into `.env` and
the port is always published in `compose.yaml`, whether or not `--web` was passed — Docker cannot
add a published port to a running container later, so it is reserved at creation either way.
The web terminal opens the same Herdr session as `docker exec -it <name> herdr`, even when the web
client connects first; tmux remains a separate session.

When creating an environment, the script:

- Picks the port: an explicit `--web-port` must be free now, and not reserved by any other existing
  container (running or stopped — a stopped container's own published port stays reserved in
  Docker's own bookkeeping even though nothing is listening on it; a wildcard bind on that container,
  `0.0.0.0` or `::`, counts as reserving it too, since either would collide with this skill's own
  `127.0.0.1`-only publish), or `create` fails with `PORT_IN_USE` naming that container — the hint
  never suggests removing it, only picking a different port, since it may still be in use. Without an
  explicit port, the next free one starting at `8501` is picked silently, skipping the same
  reservations (so a second `--web` environment never collides with the first, and neither can later
  make the other fail to restart with "port is already allocated"); running out of free ports in the
  whole range is the separate, much rarer `NO_FREE_PORT`. An environment removed with `down` no
  longer exists, so this cannot see or protect a port it held.
- Generates a random password and writes it, with the port, into the environment's `.env` (mode
  `0600` from the moment the file exists) — report the `.env` path from the result, not the
  password itself, unless the user asks to see it.
- Feeds that password to `isolate-env-web init` inside the container over stdin, regardless of
  `--web` — the container computes and keeps only a salted hash (`crypt`, SHA-512) under the
  bind-mounted home directory; the plaintext password is never written inside the container. If
  `--web` was passed, immediately follows with `isolate-env-web on`.
- An `nginx` reverse proxy (not ttyd itself) checks that hash with HTTP Basic Auth before proxying
  to ttyd, which listens only on a UNIX socket (`-i`), never a TCP port — so it is unreachable
  except through that proxy. ttyd itself still runs with `-W` (writable; read-only by default since
  1.7.4) and `-O` (WebSocket origin checking, rejecting a mismatched `Origin`/`Host`). `on`, `off`
  and `status` never trust a stored PID, or any identity record of one, at all — not even one
  checked against the kernel's own start-time for it. Review found that even that left a gap: a
  `boot` killed by its own timeout, or `on` itself killed or crashing, right after ttyd or nginx had
  genuinely started but before anything was written about it, left that process running with no
  record of it anywhere, which `off` then `on` could not repair. So ttyd and nginx are instead found
  fresh, straight from the kernel, every single time: ttyd by scanning for every live process named
  `ttyd` whose exact argv matches this script's own, fixed invocation of it (`off` stops every match,
  not just one); nginx by whichever live process(es) hold an open file descriptor on this script's
  own error log — opened by the master before any worker forks and never reopened by a worker, so an
  orphaned worker still holds it even if its master was killed directly with nothing left to
  coordinate through, and even if the log file is later deleted out from under it. An earlier design
  instead checked whoever held the kernel socket for this script's own internal, fixed port; a
  second review round rejected that, since that port is also this container's one published port, so
  a user or skill may deliberately run something of their own there while the link is off, and a bare
  "holds this port" check would then treat that foreign process as this environment's own. A real,
  unrelated `ttyd`/`nginx` a user or skill started themselves in the container is never killed and
  never counted as this environment's own process, even one with the same process name, since neither
  its argv (ttyd) nor its error-log fd (nginx) would ever match — merely holding the published port
  is not enough either way. Stated exactly: a process counts as this link's own only if it uses the
  link's own private files (ttyd's socket, nginx's error log); someone who deliberately points their
  own process at those exact files is, by that same rule, using the link's own files, the same limit
  already true of a skill already running in this container (it can already read the password hash
  or flip the link directly). If something else is already holding that port — checked over both
  IPv4 and IPv6, since a plain Node `.listen(port)` with no host binds the IPv6 wildcard, which also
  occupies the IPv4 port space nginx itself binds — `on` refuses to start (naming the port in its
  error, stopping its own ttyd again first if it had already started one) rather than touch it, and
  `off`/`status` leave it alone too. nginx
  is always signaled directly, by pid, never via `nginx -s stop` (which would instead re-read nginx's
  own, unverified pid file). Socket, log, and ttyd's own `.sock` file live under `/run`, reset at most once per
  actual container run — a plain `restart`, `docker kill` + start, or a crash all count, identified
  by the host's `boot_id` plus PID 1's own kernel start time, so a second `boot` call or a racing
  `docker exec ... on` in the same run can never re-wipe that out from under a ttyd/nginx the run
  already started. `on` and `status` also require ttyd and the proxy to really answer an HTTP
  request (not just that the port accepts a TCP connection) before reporting success. A hung `boot`
  is bounded by a timeout in the entrypoint, so it can never prevent the container's own main process
  from starting. The password
  never appears in the container's command, its environment, `docker inspect <name>`,
  `docker compose config`, `docker logs <name>`, or any process's argument list on the host or in
  the container — confirmed by searching all of those for it; the user can still read it from
  `TTYD_CREDENTIAL` in `.env` (mode `0600`) if they ask. **This is not a boundary against something
  already running inside the container** — a skill running as the same `node` user that ttyd and
  nginx run as can already read the password hash, flip the link, or kill either process; say so
  plainly if asked how private any of this really is against an agent already in the container,
  versus other users of the host or devices on the network.

Never run `tailscale` yourself from this skill. If the user wants the link reachable over their
tailnet, tell them to run, on the host:

```bash
tailscale serve --bg --https=TAILNET_PORT WEB_PORT
```

(`TAILNET_PORT` is a distinct `--https=` port per environment, picked by the user; `WEB_PORT` is the
value already written into that environment's `.env` -- the generated `README.md` has the exact
command, which reads it from there instead of relying on it being typed correctly.) Warn them
explicitly never to use `tailscale funnel` for this (it would publish the terminal, and the logins
reachable through it, to the public internet). Also warn that `tailscale serve --https=TAILNET_PORT
off` only removes that tailnet
route — the loopback-only terminal keeps running on `127.0.0.1` until it is turned off the way
described above. The full command reference and warnings are in the generated `README.md` and
in the plugin's own `README.md`.

## Safety you must relay to the user

- **A skill running inside the container can read every login and token under `data/home/` and send
  them anywhere the container can reach.** Recommend a fresh environment for any skill the user
  doesn't already trust, and an API key/account with a low spending limit for it.
- **The container is not network-isolated.** It can reach the host, the LAN, and the tailnet, same
  as any other local process. Say this plainly; do not imply otherwise.
- After a real reboot, Docker restarts the container on its own, but the agent process inside it is
  not resumed automatically — the user has to reattach and run `claude --resume` or `codex resume`.
  Neither a real host reboot nor a real `claude`/`codex` login surviving `down`/`up` was exercised
  while building this plugin (on purpose, for logins — this skill never touches real host
  credentials); say so if asked how confident that claim is.
- `codex`'s own built-in sandbox (`codex sandbox ...`, built on bubblewrap) does not work inside this
  container under Docker's default settings — it needs to create an unprivileged user namespace,
  which the container's default capabilities block (confirmed: `bwrap: No permissions to create a
  new namespace...`). The Docker container is the isolation boundary here; do not propose
  `--privileged`, added capabilities, or host sysctl changes to make Codex's inner sandbox work, as
  that weakens the outer one. If Codex's own approval/sandbox policy keeps blocking commands inside
  the container for this reason, tell the user to set Codex's sandbox mode to trust this
  already-isolated container (e.g. a less restrictive `sandbox_mode` in its own config) rather than
  nesting sandboxes.

## Local regression checks

```bash
cd "$SKILL_DIR"
python3 -B -m unittest discover -s scripts/tests -v
```

These create nothing in Docker: every Docker-calling function takes an injectable `run` callable, and
the tests replace it with canned results. The end-to-end test, which does build and run a real
environment, is skipped unless `ISOLATE_ENV_E2E=1` is set. They cover name/package validation, the UID gate, template
rendering, and that duplicate names, build failures and verify failures change nothing they
shouldn't and report the right error.
