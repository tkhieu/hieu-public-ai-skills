# isolate-env

Creates `<name>/` in the current directory (or under `--base-dir`/`$ISOLATE_ENV_BASE_DIR`): a
Dockerfile, a Compose setup, and a README, that boot a clean container with Claude Code, Codex, the
Antigravity CLI (`agy`), Herdr, git and tmux, so you can try an unfamiliar skill or run an agent for days
without touching your main machine or its logins. The skill only **creates** the environment —
afterwards you drive it with plain `docker`/`docker compose` commands.

**Use it for:** a disposable sandbox to try a skill, a long-running agent task that should survive
you closing the terminal, or a clean room to re-test something without old skills/hooks left behind.

**Do not use it for:** a lifecycle manager for many environments, automatic diffing of what an agent
changed, network-blocked sandboxes, or IDE devcontainers — all deliberately left out; see
[Considered and rejected](#considered-and-rejected).

## Requirements

- Docker and the Docker Compose v2 plugin (`docker compose version`). On macOS, Docker Desktop
  includes both.
- **Linux:** the host user's UID **and** GID must both be `1000` — the image's `node` user is fixed
  at `1000:1000` (from the upstream `node` image), and the skill refuses to guess at remapped
  ownership. If that doesn't match, fix it before using this skill; it will not create broken files
  for you.
- **macOS:** any user works. Docker Desktop's file sharing maps ownership between the container and
  your account, and `create` checks that on the real mounts after starting the container
  (`MOUNT_CHECK_FAILED` if it doesn't hold). Tested with Docker Desktop on Apple silicon; other
  Docker runtimes are untested but go through the same check.
- Enough disk for one image per environment. The 1.3.0 image measured 2,891,578,750 bytes
  (2.69 GiB / 2.89 GB); the previous image measured
  2,850,267,031 bytes (2.65 GiB / 2.85 GB). A build needs extra space for layers; `create`
  requires at least 6 GiB free before starting.
- Python 3 on the host to run the script directly (no install step beyond the plugin itself).

## Quick start

```bash
SKILL_DIR=/absolute/path/to/isolate-env   # a plugin install may live in a runtime cache
python3 "$SKILL_DIR/scripts/isolate_env.py" create seo-test
```

Run this from wherever you want the environment to live — it lands in `./seo-test/` under your
**current directory**, not a fixed location, so `cd` into the project it belongs with first (or
pass `--base-dir`/set `$ISOLATE_ENV_BASE_DIR` to put it somewhere else). Call the script by its
absolute path without `cd`-ing into `$SKILL_DIR` itself, or you will create it there instead.

On success this prints one JSON line including `"env_dir"` (the folder's absolute path) and
`"entry_command"`:

```bash
docker exec -it seo-test herdr
```

Run that from anywhere, now and every time after. Detach with Ctrl+B, then Q; the same command
reattaches. tmux remains available with `docker exec -it seo-test tmux new -A -s main`.
The first time in, log in by hand: `claude`,
`codex login --device-auth` and `agy login --no-browser` (or your usual flows) — nothing is copied
from the host. An environment created under an isolate-env version earlier than 1.2.0 has no `agy`
at all; create a new environment to get it (there is no supported way to add it to an existing one
other than recreating). Environments created before 1.3.0 have no Herdr and keep their tmux entry
command. Create a new environment to get Herdr; upgrading an existing one is unsupported.

## What gets created

```text
seo-test/   (created under the current directory by default)
├── Dockerfile          Claude Code, Codex, Antigravity CLI, Herdr, git, tmux, Node, Python, ttyd, nginx (fixed; not per-environment)
├── compose.yaml        container name, volumes, restart policy, RAM limit, the published web port
├── .env                EXTRA_APT_PACKAGES, WEB_PORT, TTYD_CREDENTIAL (mode 0600, always)
├── .gitignore / .dockerignore   exclude data/, work/ and .env from git and from the build context
├── README.md           the commands below, specific to this environment
├── data/home/           login, skills, shell history, and the web link's own on/off state --
│                        bind-mounted as the container's /home/node
└── work/                your project, to try things in -- bind-mounted as /work
```

`Dockerfile` is copied verbatim every time; the only supported customization is extra `apt`
packages, via `--extra-apt-packages "jq unzip"` at creation time (validated against Debian package
name syntax), which becomes the `EXTRA_APT_PACKAGES` build argument and is persisted in `.env` so a
later plain `docker compose build` still includes it.

## Command reference

### `scripts/isolate_env.py create <name>`

| Flag | Meaning |
|---|---|
| `<name>` | Required. Lowercase letters, digits, hyphens; 1-63 chars; not starting/ending with a hyphen. |
| `--base-dir PATH` | Parent directory for environments. Default: the current working directory, or `$ISOLATE_ENV_BASE_DIR`. |
| `--extra-apt-packages "pkg1 pkg2"` | Extra Debian packages to build into the image. Validated; rejects shell metacharacters and a bare trailing `-` (apt's own "remove this" modifier -- see [Security](#security)). |
| `--web` | Turn the web link on now. Its port is reserved either way (see [Web link](#web-link-off-by-default-unless-created-with---web) below) -- `--web` only decides whether it is *on* right after creation; it can be turned on or off later regardless. |
| `--web-port N` | Host port for the web link (default: the first free port at or after `8501`). Must be free now if given explicitly; pick a different one per environment if you run more than one. |

Before creating anything, `create` also checks: the name/container don't already exist; nor does a
Compose project of the same name under a *different* container name (a hand-edited
`container_name:`, say -- checked by the `com.docker.compose.project` label, not by guessing a
container name), nor a leftover image tag (`isolate-env-<name>-box`, left behind by a `docker
compose down` that was never followed by `--rmi`) or network from a previous environment of that
name under *any* base directory, even one with no running or stopped container at all; free space
on both the environment folder's filesystem and Docker's data root (skipped, not failed on, if the
latter isn't readable); and, only when `--web-port` was given explicitly, that it isn't already
bound on `127.0.0.1`, and isn't reserved by any other existing container -- running or stopped, by
name, from Docker's own `HostConfig.PortBindings` -- (`PORT_IN_USE` either way, naming the
container in the second case) -- without `--web-port`, the next free port is picked silently
instead, skipping ports reserved the same way, since a port is always reserved regardless of
`--web`. Any of these failing
leaves the filesystem and Docker exactly as they were, and the error names the actual leftovers
found and how to remove them, with a warning that they might belong to an environment elsewhere
that was only taken down, not deleted. These collisions are checked host-wide: the container,
image, and Compose project names Docker tracks are global on this machine, even though each
environment's own *folder* is purely local to wherever `create` was run — two unrelated projects
that each create a same-named environment in their own, unrelated directories will still collide
here.

Exit code `0` and `{"ok": true, ...}` on success; `1` and `{"ok": false, "error": {...}}` otherwise.
A failure never deletes a folder the command already created. On a build or start failure, the real
`docker compose` output is printed to stderr (with the web link's password, if any, redacted) and a
bounded tail of it, plus the exact retry command (shell-quoted, so it also works under a `--base-dir`
containing spaces), is in the JSON `error.hint`. A malformed argument (`--web-port nope`, a missing
`<name>`, ...) also yields one JSON object with `error.code: "BAD_ARGS"`, never argparse's usual
plain-text usage message on stderr with nothing on stdout -- `--help` is unaffected and stays plain
text. An unexpected bug in the script itself still yields that one JSON object
(`error.code: "INTERNAL_ERROR"`), never a raw Python traceback on stdout -- the traceback goes to
stderr instead.

### Commands you run yourself

This file has no real environment to fill a path into, so the exact, ready-to-paste commands --
everyday `stop`/`up -d`/`down`/`build --pull --no-cache`, moving the folder, and deleting it for
good -- live in that environment's own generated `README.md`, inside its folder, with its real
absolute path already filled in. Duplicating them here with a placeholder path would risk going
stale or being copied as-is with the placeholder still in it; read them from that file instead.

**Upgrading this plugin does not touch any environment's own generated `README.md`.** An
environment created under an older version keeps the commands that version wrote -- for example,
one created under 1.0.0 still has that version's GNU-only `sed -i` edits, not the portable
`mktemp`-and-`mv` form 1.1.0+ generates, and needs GNU tools on its `PATH` for those commands to
work. Recreate the environment (or edit its `README.md` by hand) to pick up a newer version's
commands.

Those path-bearing commands there start with an **identity guard**: `cd` into the folder, then
check that `compose.yaml` there starts with the exact line naming this environment's own Compose
project, before doing anything else; every `docker compose` call there also carries `-p` with that
same project name explicitly, so it cannot act on a different project even if `.env` or your shell
claims otherwise. A moved or deleted folder, or a different project now sitting at the same path,
fails the guard and stops the whole command before it touches anything. `docker stop`/`docker
start`/`docker exec`/`docker ps` need none of this -- they already work from anywhere by container
name alone, no folder or path involved at all (replace `seo-test` with your own environment's name).
That includes turning the web link on, off, or checking its state (see
[Web link](#web-link-off-by-default-unless-created-with---web) below) -- also name-addressed, also
no folder needed:

```bash
docker stop seo-test                    # stop the container
docker start seo-test                   # start it again (after a plain stop, not after `down`)
docker exec -it -u root seo-test bash   # root shell, to install system packages by hand
docker exec seo-test isolate-env-web on # turn the web link on
```

If your shell already has any `COMPOSE_*` variable exported (`COMPOSE_FILE`, `COMPOSE_PROJECT_NAME`,
`COMPOSE_ENV_FILES`, ... -- all of them outrank the same-named entry in `.env`, even with the
identity guard and a correct `cd` in place), or `WEB_PORT` or `EXTRA_APT_PACKAGES`, a `docker
compose` command you type by hand can act on a different project instead. Clear all of them in one
step, the same in bash and zsh (a no-op if none are set), before typing any `docker compose`
command by hand:

```bash
unset $(env | sed -n 's/^\(COMPOSE_[A-Za-z0-9_]*\)=.*/\1/p') WEB_PORT EXTRA_APT_PACKAGES
```

## Persistence

| Event | What survives |
|---|---|
| Closing the terminal | Herdr keeps its server and pane processes running; reattach with the entry command. |
| `docker compose down` then `up` | Container recreated; `data/home` and `work` (bind mounts) are untouched, including the web link's on/off state, which lives under `data/home/`. |
| The container's main process dying, or Docker restarting it | `restart: unless-stopped` brings the container back automatically (verified: killing the `sleep infinity` process raises `RestartCount` and the container returns to `running` within seconds). The agent process itself is not resumed — reattach and run `claude --resume` / `codex resume`. |
| A real host reboot | Not exercised while building this plugin; only container recreation (`down`/`up` and an in-container process death) was. Docker's own restart policy should behave the same way after a reboot, since the daemon restarts containers with `unless-stopped` on startup, but this was not verified end-to-end on real hardware. |
| A real `claude`/`codex` login across recreation | Also not exercised -- this plugin's own testing used fake credentials on purpose, never a real account, and nothing here copies host logins in. A login is just a file under `data/home/`, so it should survive the same way any other file there does, but that specific claim was not re-verified with a real account. |
| A real `agy` login across recreation | Expected to persist the same way `claude`'s/`codex`'s do, not confirmed with a real account -- see [Antigravity CLI (`agy`)](#antigravity-cli-agy) below. |

## Herdr in 1.3.0

Herdr 0.9.5 is pinned to the GitHub release binaries. Both downloads matched their published
SHA-256 values: `14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d`
for amd64 and `17d7536f2da50859523680ef279dffcac8e4a235f4e46fe8da6c2ec44141897c`
for arm64. Only amd64 was executed. The image installs it at root-owned `/usr/local/bin/herdr`;
the Dockerfile runs no agent integration installer. On container boot, a node-owned, writable
`/home/node/.config/herdr/config.toml` is seeded in the persisted home only if the path is absent.
An existing file or symlink is left alone. The seeded defaults skip onboarding, start bash in
`/work`, and disable background version and manifest checks. Edit that file from inside the
container to change Herdr settings, then run `docker exec <name> herdr server reload-config`.
A new pane used an edited working directory after reload. See [Herdr's configuration guide](https://herdr.dev/tui/docs/configuration/)
for settings that need a restart. With a read-only home mount, container boot continued and
Herdr still opened a usable pane; the config cannot be saved there until the mount is writable.
`herdr update` remains a manual command, but the `node` user cannot replace the root-owned binary.

Closing a terminal or detaching with Ctrl+B then Q leaves pane processes running; use the entry
command again to re-enter. Two terminal clients can attach at once. The pane viewport resized
when a larger client attached; separate focus behavior between clients was not tested. New panes
started `/bin/bash` in `/work` with `C.UTF-8`, `xterm-256color`, 256 colors, and working `claude`,
`codex` and `agy --version` commands.

The API and client sockets use `/run/herdr/herdr.sock` and `/run/herdr/herdr-client.sock`,
outside the bind mount. Logs and `session.json` use bind-mounted `~/.config/herdr`. After
`docker restart`, Compose stop/start or down/up, or `docker kill` followed by start, run the
entry command to reopen Herdr without manual cleanup. The saved pane layout returns with new
shells; running pane processes end on container restart. Saving a just-changed layout is
asynchronous: a restart before Herdr writes `session.json` can restore the previous layout.
Docker Desktop on Mac was not tested for this release.

## Antigravity CLI (`agy`)

**Install source and version.** Google documents only an unversioned, unpinned installer
(`curl -fsSL https://antigravity.google/cli/install.sh | bash`, from
[antigravity.google/docs/getting-started?tab=cli](https://antigravity.google/docs/getting-started?tab=cli))
with no published, stable, versioned download URL and no checksum file (no `SHA256SUMS`, no
`.sha256`, no signature) -- unlike `ttyd`, which this image pins from a GitHub release asset plus
its own published `SHA256SUMS`. That installer script itself works by resolving a per-architecture
JSON manifest from Google's own auto-updater host
(`antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_{amd64,arm64}.json`)
to a versioned `storage.googleapis.com` tarball URL plus a SHA-512 checksum. This image pins the
exact URL and SHA-512 that manifest returned for version `1.6.7` when this was built (2026-12-31),
for both architectures, and verifies that checksum at build time -- the same approach as `ttyd`,
just sourced from the installer's own trusted manifest rather than a published release page. The
trade-off: nothing guarantees that exact path stays the download location for `1.6.7` specifically,
or that Google won't restructure the manifest/storage layout, independent of any `agy` version
bump -- there is no stable, published index to pin against instead. The checksum still makes a
changed artifact at that URL fail the build loudly rather than install something unverified. The
other architecture's tarball was downloaded and its SHA-512 and ELF machine type (`aarch64`)
confirmed, but **not executed**, since this was built on `amd64`.

**Where it lives.** `/usr/local/bin/agy`, owned by root, not under `/home/node` -- the same place
and ownership as `ttyd` and the npm-installed `claude`/`codex`, so the bind-mounted home directory
never shadows it.

**Self-update.** `agy` ships a background self-updater that, left alone, periodically rewrites its
own binary in place and needs write access to its own install directory to do that. This image
disables it outright with `AGY_CLI_DISABLE_AUTO_UPDATE=true` (the documented opt-out), the same
intent as the existing `DISABLE_AUTOUPDATER=1` for Claude Code/Codex -- and even without that,
`/usr/local/bin` is owned by root while `agy` always runs as `node`, so it has no write access to
replace itself there anyway. To get a newer `agy`, recreate the environment under a newer version
of this plugin that bumps the pinned version (there is currently no `isolate-env`-level command to
do this in place) -- unlike Claude Code/Codex, which `docker compose build --pull --no-cache`
already re-installs at `latest` on every rebuild, `agy` is version-pinned the same way `ttyd` is, so
that same rebuild reinstalls the exact same pinned build, not a newer one.

**Login.** `agy login --no-browser` is this environment's equivalent of `codex login
--device-auth`: confirmed by actually running it, logged out, in a plain `node:24-bookworm-slim`
container with a copy of the checksum-verified `agy` binary added (run as `node`), it prints a
Google OAuth URL and then reads a pasted authorization code or full callback URL from stdin --
no local browser and no local callback port are ever needed, so it works the same over `docker exec`
or the web link, including from another device. A fake code pasted there attempted a real token
exchange with Google over the network (confirmed separately, on the real, fully built image: the
same fake-code attempt reached Google and was refused with `invalid_grant`, not a certificate
error, confirming certificate verification works there). Plain `agy login` tries to open a browser
first, which has nothing to open inside a container; always use `--no-browser` here.

**Login persistence.** Observed directly, not just inferred, though not by completing a real login:
in that same plain `node:24-bookworm-slim` container (not this image itself -- just `strace`
installed there, next to the copied-in binary), `strace` on `agy login --status` (logged out) and
on `agy login --no-browser` (given a fake code) both show `agy` looking for and reading its login at
a plain file, `~/.gemini/antigravity-cli/antigravity-oauth-token`, under the user's home directory --
here, inside the bind-mounted `data/home/`, the same place `claude`'s and `codex`'s own credential
files already live. No D-Bus, Secret Service, or other keyring socket call appeared anywhere in
either trace. Planting an obviously-fake file at that exact path (never a real token) made `agy`
open and read it in full before rejecting it as invalid, confirming both the path and that its
contents, not just its presence, are checked. That `agy` also *writes* its login back to that same
file after a real success was never observed -- no login was ever completed -- it is an inference,
from the read path it already uses there, and from the binary's own strings naming a file-based
credential-storage class, `meshclient.FileCredentialStorage`, next to strings like `in_container`
and `pid1_systemd`. This is at odds with Google's own documentation, which describes only a host-OS
keyring (Secret Service over D-Bus on Linux) as the storage. A real `agy login` was not completed
end to end (this plugin never touches real accounts), so the positive case -- a valid login actually
read back as signed in after `down`/`up -d` -- was not directly observed either; what was observed
is the read side of the storage mechanism, at a path under the same bind-mounted home directory this
plugin already relies on for `claude`/`codex` persistence. Treat `agy` logins as expected to persist
the same way theirs do, and tell the user plainly that this is inferred, not confirmed with a real
account, if asked.

## Web link (off by default unless created with `--web`)

**Changed in 1.1.1 -- an environment created under 1.1.0 or earlier keeps its old behavior**
(toggling the link by hand-editing `COMPOSE_FILE` in `.env`, which recreates the container and ends
whatever was running) **until it is recreated.** Everything below describes an environment created
under 1.1.1+.

The container's main process never depends on ttyd: it is the same wrapper script regardless of
whether the web link is on, off, or ttyd has crashed, so turning it on or off, or ttyd dying on its
own, never recreates the container, never changes its ID or start time, and never touches the Herdr
or tmux session or anything running in it. `WEB_PORT` and `TTYD_CREDENTIAL` are always written into `.env`,
and `WEB_PORT` is always published in `compose.yaml` -- whether or not `--web` was passed -- because
Docker cannot add a published port to a running container later, so it has to be reserved at
creation either way; nothing listens on it until the link is turned on.

The link is turned on, off, or checked with `docker exec <name> isolate-env-web on`/`off`/`status`
-- name-addressed, no folder, no identity guard needed, safe to repeat, each printing one line and
exiting non-zero with a clear message on failure. The exact commands are also in that environment's
own generated `README.md`. The password hash, the on/off choice, and a marker for the current
container run (below) live under `data/home/` (bind-mounted), so the on/off choice survives `docker
start` after a plain `stop`, a real restart (`restart: unless-stopped`), and `down` followed by `up
-d` -- the container's entrypoint restores it on every boot, under a timeout (below) so a hang there
can never block the container's own main process from starting. Everything else ttyd/nginx need
while running (their log and the UNIX socket between them) lives under `/run` inside the container
instead, reset at most once per actual container run -- a plain restart, `docker kill` + start, and
a crash all count, identified by the host's `boot_id` plus PID 1's own kernel start time, so a
second `boot` in the same run, or a `docker exec ... on` that gets the lock first, can never re-wipe
that state out from under a ttyd/nginx the run already started. Neither process has a PID file at
all: `on`/`off`/`status` find ttyd and nginx fresh, straight from the kernel, every time, instead of
trusting any record of one -- a design change made after review found that even a start-time-checked
PID file left a gap, since nothing can write that record atomically with the process actually
starting; a `boot` killed by its own timeout, or `on` itself killed, right after ttyd or nginx had
actually started but before anything was written about it, left that process running with no record
at all, which `off` then `on` could not repair. ttyd is found by scanning for a live process named
`ttyd` whose exact argv matches this script's own, fixed invocation of it, so a real, differently
invoked ttyd a user started themselves in the container (confirmed in review to otherwise pass a
bare comm check) is never matched, and `off` stops every match, not just one. nginx is found by
whichever live process(es) hold an open file descriptor on this script's own error log -- opened by
the master before any worker forks and never reopened by a worker, so an orphaned worker still holds
it even if its master was killed directly with nothing left to coordinate through, and even if the
log file is later deleted out from under it. An earlier design instead checked whoever held the
kernel socket for this script's own internal, fixed port: review rejected that, since that port is
also this container's one published port, so a user may deliberately run something of their own
there while the link is off, and a bare "holds this port" check would then treat it as ours. A
process merely holding that port, without also holding our error-log fd, is left alone (checked over
both IPv4 and IPv6, since a plain Node `.listen(port)` with no host binds the IPv6 wildcard, which
also occupies the IPv4 port space nginx itself binds): `on` refuses to start while it's there
(naming the port in its error, and stopping its own ttyd again first if it had already started one),
and `off`/`status` never touch or claim it. Stated exactly: a process counts as this link's own only
if it uses the link's own private files (ttyd's socket, nginx's error log) -- someone who
deliberately points their own process at those exact files is, by that same rule, using the link's
own files, the same limit already noted below for a skill already running in this container. Every
nginx process this script does recognize as its own is signaled directly, by pid, never
via `nginx -s stop` (which would instead re-read nginx's own, unverified pid file). Changing `WEB_PORT` itself still
needs the container recreated (Docker cannot change a running container's port mapping) -- that
`.env` edit, with the identity guard, is also in the generated `README.md`. One limit on the
automatic port picker worth knowing before relying on it: it sees a port as taken if any existing
container, even one that's merely stopped, still has it published -- but an environment removed
with `down` (not just stopped) no longer exists for Docker to ask about, so its old port is not
protected from being handed to a new environment once it's gone.

An `nginx` reverse proxy (not ttyd itself) sits in front of `ttyd` 1.7.7 (binary pinned and
SHA-256-checked for both `x86_64` and `aarch64` at build time): it listens on the published,
**`127.0.0.1`-only** port, checks `TTYD_CREDENTIAL` with HTTP Basic Auth against a hash computed
inside the container, and proxies WebSockets to ttyd over a UNIX socket (`-i`) -- ttyd itself never
binds a TCP port, so it is unreachable except through that proxy. ttyd still runs with `-W`
(writable; read-only by default since 1.7.4 -- without it, typed input is silently dropped) and
`-O` (WebSocket origin checking, rejecting a mismatched `Origin`/`Host` -- unaffected by the proxy,
since nginx forwards whatever `Host` the request actually arrived with, which is what makes this
work behind `tailscale serve`, below). An unauthenticated request gets `401`, for the page and the
WebSocket alike.

The web client and `docker exec -it <name> herdr` attach to the same Herdr session either order.
Closing the web client leaves Herdr running, and turning the link off and on does not end an
entry client or its pane process. This was tested through ttyd's authenticated WebSocket;
a graphical browser UI was not tested. The link remains off by default. tmux is a separate session.

**How the password is protected.** The container never holds the plaintext password, only a salted
hash (`crypt`, SHA-512), computed inside the container (over `docker exec -i ... isolate-env-web
init`'s stdin, never a command-line argument) and stored under `data/home/`. The password itself
never appears in the container's command, its environment, `docker inspect <name>`, `docker compose
config`, `docker logs <name>`, or any process's argument list on the host or in the container --
confirmed by searching all of those for it. The user can still read the plaintext from
`TTYD_CREDENTIAL` in `.env` (mode `0600`, as always); nothing prints it unless asked.

**This is not a security boundary against something already running inside the container.** A
skill or agent running as the same `node` user that `ttyd` and `nginx` run as can already read the
password hash under `data/home/`, flip the link, or kill either process -- none of that is new or
different from everything else it can already do in there. The loopback-only bind, the password,
and the origin check are a boundary against other users of this host or devices on the network, not
against a skill you haven't vetted that is already running inside; see [Security](#security) below
for what this plugin's isolation is, and is not.

To reach it from another device over your tailnet, run on the host yourself (the skill never runs
`tailscale`) -- the exact command, which reads `WEB_PORT` out of that environment's own `.env` by
its absolute path (safe to run from anywhere; it never reads a `.env` in your current directory
instead), is in that environment's own generated `README.md`.

Pick a distinct `--https=` port per environment (this convention starts at `8501`) that isn't
already in use elsewhere on your tailnet. **Never use `tailscale funnel`** — that
publishes the terminal, and the logins reachable through it, to the public internet.

`tailscale serve --https=8501 off` only removes *that tailnet route*; the loopback-only terminal on
`127.0.0.1:$WEB_PORT` keeps running, reachable from this machine, exactly as before. Run `docker
exec <name> isolate-env-web off` to actually stop the web terminal.

## Keeping an environment clean

- **Try something risky in isolation:** make another environment, a different name.
- **Reset without logging in again:** see "Reset without logging in again" in that environment's
  own `README.md` -- `docker compose down`, then copy `data/home` to `data/home.clean` by its real
  absolute path; swap it back in the same way later. Tokens in the copy can expire; log in again if
  so.
- **Delete an environment for good:** see "Delete this environment for good" in that environment's
  own `README.md`, inside its folder -- it has a ready-to-paste block with the real absolute path
  and name already filled in. `--rmi local` matters there: plain `down` removes only the container
  and network, leaving the built image (`isolate-env-<name>-box`) behind, which makes `create`
  refuse to recreate that name later (see "Command reference" above) even though the folder is
  gone -- names are host-wide even though folders are local, see "Security" below.

## Security

- **Names are host-wide; folders are not.** The container, image and Compose project names Docker
  tracks are global on this machine, so two unrelated projects that each create a same-named
  environment in their own, unrelated directories still collide (`ALREADY_EXISTS`) -- even though
  each environment's folder itself is purely local to wherever `create` was run.
- **This folder can live inside a project's own git repository** -- that is the point of the
  current-directory default. Its own `.gitignore` keeps `data/`, `work/` and `.env` out of a `git
  add -A` run anywhere in that parent repository (confirmed with a real repository: adding
  everything at the parent's root never stages this folder's `data/`, `work/` or `.env`). Other
  tooling the parent project runs is not covered by that: a Docker build context, a package publish
  step, a backup script or a sync tool has its own include/exclude rules and usually does not look
  at this folder's `.gitignore`/`.dockerignore` at all. If such a tool could sweep up this folder,
  add it (or at least its `data/` and `.env`) to *that tool's own* ignore file in the parent project
  -- otherwise `data/home/` (your `claude`/`codex` login tokens, and, as expected but not confirmed,
  `agy`'s too) could end up inside a built image, a published package, or a backup unnoticed.
- **A skill running inside the container can read every login and token in `data/home/` and send
  them anywhere the container can reach.** This is isolation for reasonably trusted skills you
  haven't fully vetted yet, not a security boundary against one assumed malicious -- it does not
  block network access (see below). Use a fresh environment per skill, and prefer an API key or
  account with a low spending limit for it.
- **The container is not network-isolated.** It can reach the host, the LAN and the tailnet like any
  other local process; there is no single Docker option that blocks that while keeping outbound
  Internet access for package installs and the agents themselves.
- No host home directory, SSH key, SSH agent or Docker socket is mounted in. The image has no
  `sudo`; `docker exec -u root <name> bash` is the only way to act as root inside it.
- `data/` (and therefore the login tokens under `data/home/`) is created mode `0700`; `.env` (which
  can hold the web link's password) is created mode `0600` from the moment it exists, not chmodded
  after the fact. Both are excluded from `.gitignore` and `.dockerignore`, and the build context
  never includes them.
- `--extra-apt-packages` rejects a name ending in a bare `-`: apt-get treats that as "remove this
  package" rather than install it (confirmed: `apt-get install -s git-` targets "git", one of this
  image's own base packages, for removal). A trailing `+` stays allowed -- it only ever means
  "ensure installed" to apt, which real package names like `g++` rely on and which this skill
  already intends.
- `codex`'s own built-in sandbox (`codex sandbox`, bubblewrap-based) does not run inside this
  container under Docker's default settings: it needs to create an unprivileged user namespace,
  which the container's default capabilities block. Confirmed inside a running environment:

  ```
  $ docker exec <name> codex sandbox -- echo hi
  bwrap: No permissions to create a new namespace, likely because the kernel does not allow
  non-privileged user namespaces. ...
  ```

  This plugin does not add `--privileged`, extra capabilities, or a host sysctl change to make that
  inner sandbox work, since doing so would weaken the outer one, which is the actual isolation
  boundary here. If Codex's own approval policy keeps wanting its sandbox, configure Codex (its own
  `sandbox_mode`/profile, not this plugin) to trust the already-isolated container instead.
- `agy`'s login is expected to persist the same way `claude`'s/`codex`'s do (observed: it looks for
  and reads a plain file under the bind-mounted home directory, with no keyring calls seen in the
  traces; that it also writes there is inferred, not observed), though this was not confirmed with
  a real account -- see
  [Antigravity CLI (`agy`)](#antigravity-cli-agy) above for the install source, its pinned-version
  trade-off, and the full login-persistence evidence.

## Local regression checks

```bash
cd plugins/isolate-env/skills/isolate-env
python3 -B -m unittest discover -s scripts/tests -v
```

No Docker access is required: every Docker-calling function in `isolate_env.py` takes an injectable
`run` callable, which the tests replace with canned results.

The end-to-end test is skipped by default. It builds a real environment under a random name, checks
file ownership in both directions, runs the generated README's `down`, `up`, web link and delete
commands, and removes what it created:

```bash
cd plugins/isolate-env/skills/isolate-env
ISOLATE_ENV_E2E=1 python3 -B -m unittest discover -s scripts/tests -p 'test_e2e*.py' -v
```

## Considered and rejected

| Option | Why not |
|---|---|
| A lifecycle CLI (`isolate-env stop/start/rm/list`) | Plain `docker`/`docker compose` already does this; add one only once you have 4-5 environments and keep mixing them up. |
| Automatic diffing of what an agent changed | Add if you've had to manually hunt for what a skill changed more than a couple of times. |
| A network-blocked sandbox | No simple Docker option blocks LAN/tailnet while keeping Internet access; add this first if you start trying skills of unknown origin regularly. |
| `devcontainer.json` | Useful if you attach an IDE; this plugin targets terminal-first use (Herdr, tmux and `ttyd`). |
| A bare `docker run -it` | Fewest files, but closing the terminal usually kills the agent, and re-running creates a different container each time. |
