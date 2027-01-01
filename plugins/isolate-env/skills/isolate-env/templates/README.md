# {{NAME}}

An isolated Docker environment with Claude Code, Codex, the Antigravity CLI (`agy`), Herdr and
tmux, created by the `isolate-env` skill. Compose project: `{{PROJECT_NAME}}`. Folder: `{{ENV_DIR}}`.

## Enter it (from any directory)

```bash
docker exec -it {{NAME}} herdr
```

First time in, run `claude`, `codex login --device-auth` and `agy login --no-browser` (or your
usual login flows) inside the container to authenticate. The skill never copies logins from your
host; see the plugin's own `README.md` for what is known about each login
persisting across `down`/`up -d`.

Detach from Herdr with Ctrl+B, then Q. Run the entry command again to re-enter. tmux is still
available with `docker exec -it {{NAME}} tmux new -A -s main`.
Edit `/home/node/.config/herdr/config.toml` inside the container to change Herdr settings, then
run `docker exec {{NAME}} herdr server reload-config`. The config is seeded only when absent and
persists in `data/home/`; an existing file or symlink is left unchanged.
Environments created before isolate-env 1.3.0 have no Herdr and keep their tmux entry command;
the supported way to get Herdr is to create a new environment.

## The identity guard

Every block below that touches this folder's files -- not just `docker exec`/`docker stop`/`docker
start`, which address the container by name and need none of this -- starts the same way:

```text
cd {{ENV_DIR_Q}} && grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && ...
```

(Illustration only -- not meant to be pasted as-is; it has no command after the guard and would
leave you sitting in `{{ENV_DIR}}` for nothing. Each real block below is complete.)

`cd` first, then a check that `compose.yaml` right there starts with the exact line
`name: {{PROJECT_NAME}}` -- the Compose project name this environment was created with. If this
folder was moved or deleted, the `cd` fails. If a *different* Compose project now lives at this
path -- one with its own, different `name:` line -- that check fails too. Either way the `&&`
chain stops right there: nothing after it ever runs against the wrong folder. This is why these
blocks are safe to paste from any directory, including one with its own unrelated `.env` and
`compose.yaml`.

Every `docker compose` call below also carries `-p {{PROJECT_NAME}}` explicitly -- confirmed for
real that `-p` outranks even a foreign `COMPOSE_PROJECT_NAME` set in that folder's `.env`, so the
*project* a command acts on can only ever be this one, regardless of what `.env` claims. `-p` does
not help pick which *file* `docker compose` reads, though (an exported `COMPOSE_FILE` shell
variable still can), which is what the `cd` and the guard are for.

**Limit:** the guard checks the project *name*, not *which folder it's really this one*. An
environment later recreated with this same name `{{NAME}}` has the exact same `name:` line,
container, image and Compose project as this one -- the guard cannot tell the two apart. See
"Moving this folder" below for what that means in practice.

## Everyday commands (run from anywhere; each line is self-contained)

```bash
docker stop {{NAME}}                                                            # stop the container
docker start {{NAME}}                                                           # start it again (after a plain stop, not after `down`)
( cd {{ENV_DIR_Q}} && grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && docker compose -p {{PROJECT_NAME}} down )             # remove the container, keep data/ and work/
( cd {{ENV_DIR_Q}} && grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && docker compose -p {{PROJECT_NAME}} build --pull --no-cache )  # update Claude Code and Codex
( cd {{ENV_DIR_Q}} && grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && docker compose -p {{PROJECT_NAME}} up -d )            # (re)create -- after `down`, or after a `build` to use it
docker exec -it -u root {{NAME}} bash                                           # root shell, to install system packages
docker exec {{NAME}} isolate-env-web on                                        # turn the web link on (see "Optional web link" below)
docker exec {{NAME}} isolate-env-web off                                       # turn the web link off
docker exec {{NAME}} isolate-env-web status                                    # check whether it's on
```

`docker stop`/`docker start`/`docker exec` act on the container Docker already knows by this name,
so they need no path and no guard -- that includes the three `isolate-env-web` commands, which is
why they are listed here rather than under the identity guard above. `docker start` brings the
container back exactly as it was last running (same command, same web link state) -- it does not
re-read `compose.yaml` or `.env` at all. The `( cd ... && grep ... && docker compose ... )` lines
are wrapped in `( )` so they run in a subshell: the guarded `cd` only affects that one line, never
your actual shell.

If your shell already has `COMPOSE_FILE`, `COMPOSE_ENV_FILES`, `COMPOSE_PROFILES`, `WEB_PORT` or
`EXTRA_APT_PACKAGES` exported, or any other `COMPOSE_*` variable, a `docker compose` command above
can use those instead of this folder's own `.env` -- a shell variable always outranks the
same-named one in `.env`, confirmed for real even with the guard, a correct `cd`, and `-p` all in
place. (`COMPOSE_PROJECT_NAME` specifically cannot do this any more: `-p` on the command line
outranks it from either source, confirmed for real.) Clear every `COMPOSE_*` variable plus the two
this folder's own files interpolate, in one step that works the same in bash and zsh, before
typing any `docker compose` command by hand here:

```bash
unset $(env | sed -n 's/^\(COMPOSE_[A-Za-z0-9_]*\)=.*/\1/p') WEB_PORT EXTRA_APT_PACKAGES
```

(Safe to run even when none of those are set -- it's then a no-op. The skill's own script is not
affected by any of this -- it strips these before every `docker compose` call it makes itself.)

## Why not `docker run -it`

Closing the terminal usually kills a bare `docker run` session, and running it again creates a
different container. This Compose file keeps the settings; Herdr keeps pane processes alive inside
the container after a client closes. Entering is still one command.

## What is in this folder

```text
{{NAME}}/
├── Dockerfile          Claude Code, Codex, Antigravity CLI, Herdr, git, tmux, Node, Python, ttyd, nginx (fixed; do not edit)
├── compose.yaml         container name, volumes, restart policy, RAM limit, the published web
│                        port; first line is the project name every guard above checks for
├── .env                 EXTRA_APT_PACKAGES, WEB_PORT, TTYD_CREDENTIAL (mode 0600)
├── .gitignore / .dockerignore   exclude data/, work/ and .env
├── data/home/            login, skills, shell history, and the web link's own state -- survives
│                         `down && up`
└── work/                 your project, to try things in
```

## If this folder lives inside a project's own git repository

This folder is created under the current directory by default, so it commonly sits inside an
existing project's own repository. This folder's own `.gitignore` keeps `data/`, `work/` and `.env`
out of a `git add -A` run anywhere in that parent repository; git always honors a nested
`.gitignore`, so no extra setup is needed for `git` itself.

**Other tooling the parent project runs is a different story.** A Docker build context, a package
publish step (`npm pack`/`pip`/etc.), a backup script, or a sync tool does not necessarily look at
*this* folder's `.gitignore`/`.dockerignore` at all -- each has its own include/exclude rules, and
plenty default to "everything under this path." If any tool the parent project uses could sweep up
this folder, add `{{NAME}}/data/` and `{{NAME}}/.env` (or this whole folder) to *that tool's own*
ignore file (the parent's `.dockerignore`, `.npmignore`, a backup script's exclude list, ...) --
otherwise `data/home/` (which holds your `claude`/`codex` login tokens, and is expected to hold
`agy`'s the same way) could end up inside a Docker image, a published package, or a backup without
you noticing.

## Moving this folder

Every `docker compose`-calling block in this README.md that touches this folder's files starts
with `cd {{ENV_DIR_Q}} && `, which is the only part that is built from this folder's current
location; after a move, that one clause is all that needs to change. The web link's own
`isolate-env-web on`/`off`/`status` (see "Everyday commands" above) address the container by name
alone, exactly like `docker stop`/`start`/`exec` -- moving this folder changes nothing about them.

**From inside the new folder** (`cd` there yourself first -- that is the only manual step), paste
any block below -- "Everyday commands", "Reset without logging in again", the `WEB_PORT`-already-taken
aside, the `tailscale` command, or "Delete this environment for good" -- with its leading
`cd {{ENV_DIR_Q}} && ` dropped (in a block made of several independent lines, drop it from each
line that has it). What is left still starts with the same identity guard, now checking the folder
you're actually standing in, and still carries `-p {{PROJECT_NAME}}` on every `docker compose`
call, so it is exactly as safe as pasting the original from inside `{{ENV_DIR}}` -- pasted anywhere
else by mistake, the guard stops it there instead. In particular, plain `docker compose -p
{{PROJECT_NAME}} up -d` (the guarded line from "Everyday commands") is now also how you bring this
environment up at its new location: the relative bind-mount paths inside `compose.yaml` resolve
against the new `$PWD` automatically, with no `.env` edit needed.

The new location is still held to the same character limits the skill checked when this folder was
first created: its resolved path must not contain `:` `%` or a control character (newline, CR, tab,
...) -- `:` breaks Docker's own bind-mount syntax, `%` and control characters break Compose's own
conversion of the project directory to a `file://` URL, both confirmed for real. Moving this folder
somewhere that violates that is not checked for you (only `create` checks); pick a safe path.

**This does not protect against the name being reused.** If a *new* environment is later created
at the old path `{{ENV_DIR}}` under a *different* name, its `compose.yaml` carries that different
`name:` line, and every guard above correctly refuses to touch it. But an environment recreated
with this *same* name `{{NAME}}` gets the exact same `name: {{PROJECT_NAME}}` line, container,
image and Compose project as this one -- the guard, and `-p`, have no way to tell the two folders
apart. If you then ran this moved folder's delete block, it would stop the new environment's
container and remove its image, even though it only ever removes *this folder* from disk. **Delete
this moved copy (the "Delete this environment for good" block below, with its leading `cd` dropped)
before anything reuses the name `{{NAME}}`, at the old location or anywhere else.**

## Staying up for days

| Event | What survives |
|---|---|
| Closing the terminal | The agent keeps running; re-enter with the same command above. |
| `docker compose down` then `up` | Same as a reboot below. |
| Docker restarting, or a host reboot | The container restarts on its own (`restart: unless-stopped`); logins and files are intact. The agent process itself is not resumed automatically -- reattach and run `claude --resume` or `codex resume` by hand. |
| `apt-get install` done by hand inside the container | Lost on rebuild. Add the package via the skill (or `EXTRA_APT_PACKAGES` in `.env`, then `docker compose build`) if you want it to stick. |

A real host reboot was not exercised when this folder was created; only container recreation was.
Nor was a real `claude`/`codex` login, on purpose -- creating this folder never touches your host
logins, and this skill's own testing used fake credentials rather than a real account. Whether a
real login survives `docker compose down && up` was not itself re-verified with a real account; the
underlying claim (it's a file under `data/home/`, same as any other login data there) should hold,
but confirm it yourself the first time before relying on it for something that matters.

`agy`'s own login is expected to persist across those same events the same way `claude`'s/`codex`'s
do, though -- like theirs -- that was not verified end to end with a real account; see the plugin's
own `README.md` for the evidence.

## Keeping it clean

- **Try something risky in isolation:** make another environment (another name).
- **Reset without logging in again:**

  ```bash
  ( cd {{ENV_DIR_Q}} && grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && docker compose -p {{PROJECT_NAME}} down )
  ( cd {{ENV_DIR_Q}} && grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && cp -a data/home data/home.clean )
  ```

  When you need it, `down` again and swap `data/home` for that copy. Tokens in the copy can expire
  -- if so, log in again.
- **Delete this environment for good:** paste this whole block. `unset` runs first and
  unconditionally, so no leftover `COMPOSE_*` variable can point any of this at a different
  project; then it `cd`s in and checks the guard before capturing `d="$PWD"` and acting, so a wrong
  path, a different project at this path, or a failed `down` all stop it before anything is
  removed, and it removes exactly `"$d"`, never this folder's bare name:

  ```bash
  unset $(env | sed -n 's/^\(COMPOSE_[A-Za-z0-9_]*\)=.*/\1/p') WEB_PORT EXTRA_APT_PACKAGES && \
  cd {{ENV_DIR_Q}} && \
  grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && \
  d="$PWD" && \
  docker compose -p {{PROJECT_NAME}} down --rmi local && \
  rm -rf "$d"
  ```

  This same block, with its leading `cd {{ENV_DIR_Q}} && ` dropped, is also what deletes a moved
  copy of this environment (see "Moving this folder" above) -- `compose.yaml`'s only path-bearing
  entries are relative bind mounts, which `down --rmi local` reads correctly from wherever `$PWD`
  is, so no separate form is needed for that case.

  `--rmi local` matters: a plain `docker compose down` removes only the container and network,
  leaving the built image (`{{PROJECT_NAME}}-box`) behind -- and `isolate-env create {{NAME}}` later
  refuses to recreate the name while that image still exists, even with this folder already gone.
  That is because names are host-wide: the container, image and Compose project names Docker tracks
  are global on this host, even though each environment's own *folder* is local to wherever you
  created it -- two different projects that each try to create a `{{NAME}}`-named environment will
  collide here, even with unrelated folders.

## Optional web link (off by default unless created with `--web`)

The container's main process is never ttyd, and never depends on it: it is the same wrapper script
(`sleep infinity` after it) whether the web link is on, off, or ttyd has just crashed. Turning the
link on or off, or ttyd dying on its own, never recreates this container, never changes its ID or
start time, and never touches the Herdr or tmux session or anything running in it. `WEB_PORT` and
`TTYD_CREDENTIAL` in `.env` are always present, whether or not the link is on right now --
`WEB_PORT` is published in `compose.yaml` unconditionally (Docker cannot add a published port to a
running container, so it is reserved at creation either way; nothing listens on it until the link
is turned on).

**Turn it on, turn it off, check its state** (run from anywhere; no path, no identity guard --
these address the container by name, exactly like `docker stop`/`start`):

```bash
docker exec {{NAME}} isolate-env-web on
docker exec {{NAME}} isolate-env-web off
docker exec {{NAME}} isolate-env-web status
```

Each prints one line (`isolate-env-web: on`/`off`, or an error on stderr) and exits non-zero on
failure. `on` and `off` are safe to repeat -- already on/already off is a quick no-op, not an
error -- and each checks that the link is really in the state it just set: `on` waits for ttyd
*and* the proxy in front of it to both genuinely answer an HTTP request (not just that the port
accepts a TCP connection); `off` waits for this environment's own ttyd and nginx specifically to be
gone, not for the published port to fall silent (something that isn't ours may still be sitting on
it -- see below). Neither ever trusts, or signals, a stored PID or identity record at all -- not
even one checked against the kernel's own start-time for it, which still left a gap if this script
itself was killed between a process actually starting and anything being written about it. Instead,
ttyd and nginx are found fresh, straight from the kernel, every time: ttyd by scanning for every
live process named `ttyd` whose exact argv matches this script's own, fixed invocation of it (`off`
stops every match, not just one); nginx by whichever live process(es) hold an open file descriptor
on this script's own error log -- opened by the master before any worker forks and never reopened
by a worker, so an orphaned worker still holds it even if its master was killed directly with
nothing left to coordinate through, and even if the log file is later deleted out from under it. A
real, different ttyd/nginx a user or another skill happens to be running in the container, even one
with the same process name, is never mistaken for the link being up and is never killed, since
neither its argv (ttyd) nor its error-log fd (nginx) would ever match -- stated exactly, a process
counts as this link's own only if it uses the link's own private files, and someone who deliberately
launches their own process against those exact files is, by that same rule, using the link's own
files, same as a skill already running in this container reading the password hash or flipping the
link directly (see "This is not a security boundary..." below). This also covers something of the
user's own bound directly to this environment's one published port while the link is off (IPv4 or
IPv6, such as a plain Node `http.createServer().listen(port)` with no host given) -- that port is
also this script's fixed internal one, but merely holding it is not enough to be treated as nginx's
own: `on` refuses to start while something else holds it (naming the port in its error, and starting
nothing of its own -- if it had already started ttyd itself first, that ttyd is stopped again
before failing, so a failed `on` never leaves this environment's own ttyd running with nginx not),
and `off`/`status` leave the foreign occupant alone rather than touch or claim it. nginx is always
signaled directly, by pid, never via `nginx -s
stop` (which would otherwise re-read nginx's own, unverified pid file instead). A bare `docker exec
... isolate-env-web on` immediately followed by a browser visit should already work. `off` stops the
proxy with an immediate (not graceful) shutdown and kills ttyd, which closes any browser connection
that was open. The password hash, the on/off choice, and a marker for the current container run
(below) live under `data/home/` (bind-mounted, same as your logins), so the on/off choice survives
`docker start` after a plain `stop`, a real reboot (Docker's own `restart: unless-stopped`
behavior), and `down` followed by `up -d` -- the container's entrypoint restores it on every boot,
under a timeout so a hang there can never block the container's own main process (`sleep infinity`)
from starting. Everything else the link needs while running (ttyd/nginx's log and the socket between
them) lives under `/run` inside the container instead, reset at most once per actual container run
-- a plain restart, `docker kill` + start, and a crash all count -- so a second `boot` call or a
racing `docker exec ... on` within the same run can't wipe it out from under whatever that run
already started.

If `WEB_PORT`'s value is already taken on this host when you come back to it, this folder's `cd`
guard still applies, since this one *does* need to recreate the container to change the published
port (Docker cannot change a running container's own port mapping):

```bash
( cd {{ENV_DIR_Q}} && \
  grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && \
  tmp="$(mktemp .env.XXXXXX)" && \
  trap 'rm -f "$tmp"' EXIT && \
  chmod 600 "$tmp" && \
  sed 's/^WEB_PORT=.*/WEB_PORT=8600/' .env >| "$tmp" && \
  mv -f "$tmp" .env && \
  docker compose -p {{PROJECT_NAME}} up -d )
```

(use any other free port in place of `8600`). `.env` is replaced only after the new content is
completely written to that temporary file; a failed write leaves `.env` unchanged and never
reaches the `docker compose` call. This one *does* recreate the container (a new published port
needs it), so do it before a long run, not during one -- the web link's own on/off state survives
that recreation regardless, same as any other `down`/`up`. Picking a free port by hand has the same
limit as the automatic picker at creation time: a port still counts as taken while any other
container -- even one that's merely stopped -- has it published, but one removed with `down` (not
just stopped) no longer exists for Docker to ask about, so its old port looks free even if some
other process meant to reuse it later.

The web terminal and `docker exec -it {{NAME}} herdr` attach to the same Herdr session either
order. Closing the browser leaves its pane processes running. tmux is a separate session.

**How the password is protected.** The container never holds the plaintext password, only a salted
hash (`crypt`, SHA-512) computed once inside the container and stored under `data/home/` -- an
`nginx` reverse proxy (not ttyd itself) checks it with HTTP Basic Auth before proxying to ttyd,
which listens only on a UNIX socket, never a TCP port, so it cannot be reached except through that
proxy. The password itself never appears in this container's command, its environment, `docker
inspect {{NAME}}`, `docker compose config`, `docker logs {{NAME}}`, or any process's argument list
on the host or in the container -- confirmed by searching all of those for it. You can still read
the plaintext from `TTYD_CREDENTIAL` in this folder's `.env` (mode `0600`, same as always); nothing
prints it unless you look. An unauthenticated request gets `401`, for the page and for the
WebSocket alike; a WebSocket whose `Origin` doesn't match the request's `Host` is refused (ttyd's
own `-O` check, unchanged by the proxy in front of it) -- this also means the link works through a
reverse proxy that rewrites `Host` to a tailnet name, such as `tailscale serve` (see below), since
nginx forwards whatever `Host` the request actually arrived with.

**This is not a security boundary against something already running inside this container.** A
skill or agent running as `node` inside this container -- the same user ttyd and nginx run as --
can already read the password's hash under `data/home/`, flip the link on or off, or kill `nginx`
or `ttyd` directly; none of that is new or different from everything else it can already do in
here. The loopback-only bind, the password, and the origin check are a boundary against *other*
users of this host or devices on your network, not against a skill you haven't vetted that is
already running inside -- see "Read this before you use it" below for what this container's
isolation is, and is not.

To reach it from another device over your tailnet, run on the host (not inside the container, and
not run by the skill itself):

```bash
( cd {{ENV_DIR_Q}} && \
  grep -qxF 'name: {{PROJECT_NAME}}' compose.yaml && \
  port="$(sed -n 's/^WEB_PORT=//p' .env)" && \
  [ -n "$port" ] && \
  tailscale serve --bg --https=8501 "$port" )
```

The guard, and the explicit `[ -n "$port" ]` check, mean this only ever calls `tailscale` with a
port it actually read from *this* folder's own `.env` -- if the folder is missing, moved, belongs to
a different environment, or `.env` has no `WEB_PORT` line, the chain stops before `tailscale` runs
at all; it never falls back to an empty argument or to whatever is in your current directory. Pick a
distinct `--https=` port per environment (this repo's convention starts at `8501`) that isn't
already in use elsewhere on your tailnet. **Never use `tailscale funnel`** for this --
that would publish the terminal, and the login tokens reachable through it, to the public internet.

`tailscale serve --https=8501 off` only removes *that tailnet route* -- the loopback-only terminal
on `127.0.0.1:$WEB_PORT` keeps running exactly as before, reachable from this machine the whole
time. To actually turn the web terminal off, run `docker exec {{NAME}} isolate-env-web off`
instead (or as well).

## Read this before you use it

- **A skill running inside this container can read everything in `data/home/` -- including your
  Claude Code and Codex logins -- and can send it anywhere the container can reach.** Use a fresh
  environment for a skill you do not already trust, and prefer an API key or account with a low
  spending limit for it.
- **The container is not network-isolated.** It can reach services on your host, your LAN, and your
  tailnet, the same as any other process on this machine. There is no simple Docker option that
  blocks local/LAN/tailnet access while keeping Internet access for package installs and the
  agents themselves. If you plan to try skills you do not trust often, add network restriction
  before you do, rather than relying on this folder alone.
- No host home directory, SSH key, SSH agent or Docker socket is mounted into the container, and
  the image runs without `sudo` -- `docker exec -u root` is the only way to act as root in it.
