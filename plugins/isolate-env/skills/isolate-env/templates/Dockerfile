# syntax=docker/dockerfile:1
#
# Fixed template. Do not edit per environment: pass build arguments instead
# (EXTRA_APT_PACKAGES is set from the environment's .env file). If you need a
# different base image or toolchain, create a new environment rather than
# hand-editing this file in place.
FROM node:24-bookworm-slim

ARG TARGETARCH
ARG TTYD_VERSION=1.7.7
# Pinned release checksums from https://github.com/tsl0922/ttyd/releases/download/1.7.7/SHA256SUMS
ARG TTYD_SHA256_AMD64=8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55
ARG TTYD_SHA256_ARM64=b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165
ARG HERDR_VERSION=0.9.5
# SHA-256 digests published with the v0.9.5 GitHub release assets.
ARG HERDR_SHA256_AMD64=14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d
ARG HERDR_SHA256_ARM64=17d7536f2da50859523680ef279dffcac8e4a235f4e46fe8da6c2ec44141897c
# Antigravity CLI (agy). Google documents only an unversioned, unpinned
# installer (`curl -fsSL https://antigravity.google/cli/install.sh | bash`,
# see https://antigravity.google/docs/getting-started?tab=cli) -- there is no
# published, stable, versioned download URL or checksum file (no
# SHA256SUMS/.sha256, no release notes page with artifact links). That
# script itself resolves a per-architecture JSON manifest from Google's own
# auto-updater host (https://antigravity-cli-auto-updater-974169037036.
# us-central1.run.app/manifests/linux_{amd64,arm64}.json) to a versioned
# storage.googleapis.com tarball URL plus a SHA-512 checksum, so the values
# below were read from that manifest (version 1.6.7, resolved on 2026-12-31)
# rather than from any stable, published index -- the trade-off this
# accepts: a future release could reuse this same path, and Google could
# restructure the manifest/storage layout at any time outside of a version
# bump, without this URL ever being guaranteed stable the way a GitHub
# release asset is. The SHA-512 pin still makes a changed artifact at this
# URL fail the build loudly rather than install something unverified.
ARG AGY_VERSION=1.6.7-6098544143237120
ARG AGY_SHA512_AMD64=2de21550d8eebf98b21e7c5bbb430dadece3dc66a1ae021cab3feeab2fe42b76fc5729f446f4d7158f645225034b78465dcbdbcda4b7cab20500744de58fba6b
ARG AGY_SHA512_ARM64=07912ba513449f8804faf28dccf258482a104121f1c661f517f61dba1518533abcccef3451ef7b0463648a7260745ef2f088964a1c2de82d9727aacbab57eddd
ARG EXTRA_APT_PACKAGES=""

# nginx-light (~7 MB) is the web link's reverse proxy -- see
# /usr/local/bin/isolate-env-web below for why it, not ttyd, holds the
# password and the published port.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      git tmux curl ripgrep python3 ca-certificates less nginx-light ${EXTRA_APT_PACKAGES} \
 && rm -rf /var/lib/apt/lists/*

# ttyd powers the optional web link (isolate-env-web, below); it ships in
# the base image so toggling the link never needs its own build. It is
# started with no -c credential and listening only on a UNIX socket (never
# a TCP port), so it is unreachable except through the proxy in front of it.
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) arch=x86_64; sum="$TTYD_SHA256_AMD64" ;; \
      arm64) arch=aarch64; sum="$TTYD_SHA256_ARM64" ;; \
      *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/ttyd \
      "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.${arch}"; \
    echo "${sum}  /usr/local/bin/ttyd" | sha256sum -c -; \
    chmod +x /usr/local/bin/ttyd

# Herdr's API and client sockets live in /run/herdr, not in the
# bind-mounted home. Session layout remains in Herdr's normal config directory.
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) arch=x86_64; sum="$HERDR_SHA256_AMD64" ;; \
      arm64) arch=aarch64; sum="$HERDR_SHA256_ARM64" ;; \
      *) echo "unsupported TARGETARCH for herdr: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/herdr \
      "https://github.com/herdrdev/herdr/releases/download/v${HERDR_VERSION}/herdr-linux-${arch}"; \
    echo "${sum}  /usr/local/bin/herdr" | sha256sum -c -; \
    chmod 755 /usr/local/bin/herdr; \
    mkdir -p /run/herdr /etc/herdr; \
    chown node:node /run/herdr; \
    chmod 700 /run/herdr

# This read-only image copy seeds a new user's editable, persisted config at boot.
RUN printf '%s\n' \
      'onboarding = false' \
      '[terminal]' \
      'default_shell = "/bin/bash"' \
      'new_cwd = "/work"' \
      '[update]' \
      'version_check = false' \
      'manifest_check = false' \
      > /etc/herdr/config.toml

# Antigravity CLI (agy, see the ARGs above for the install source and its
# trade-off). Downloaded as the per-architecture tarball the official
# installer's own manifest resolves to, SHA-512-verified, then the single
# `antigravity` member it contains is installed as `agy` -- outside
# /home/node (the bind mount would otherwise hide it), and not writable by
# `node` (it is owned by root, same as ttyd and the npm-installed CLIs
# below), so agy's own background self-updater (which needs to write its
# install directory -- see AGY_CLI_DISABLE_AUTO_UPDATE below for why it is
# also disabled outright) cannot modify this pinned build at runtime.
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) agy_dir=linux-x64; agy_file=cli_linux_x64.tar.gz; sum="$AGY_SHA512_AMD64" ;; \
      arm64) agy_dir=linux-arm; agy_file=cli_linux_arm64.tar.gz; sum="$AGY_SHA512_ARM64" ;; \
      *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    tmp="$(mktemp -d)"; \
    curl -fsSL -o "$tmp/agy.tar.gz" \
      "https://storage.googleapis.com/antigravity-public/antigravity-cli/${AGY_VERSION}/${agy_dir}/${agy_file}"; \
    echo "${sum}  $tmp/agy.tar.gz" | sha512sum -c -; \
    tar -xzf "$tmp/agy.tar.gz" -C "$tmp" antigravity; \
    mv "$tmp/antigravity" /usr/local/bin/agy; \
    chmod 755 /usr/local/bin/agy; \
    rm -rf "$tmp"

# Static nginx config for the web link: a fixed container-side port (7681).
# Its state is deliberately split across two directories (see
# /usr/local/bin/isolate-env-web below for why): the password hash lives
# under /home/node/.isolate-env-web (bind-mounted, survives `down` + `up`),
# but nginx's own pid file, error log, temp paths, and the socket it proxies
# to all live under /run/isolate-env-web -- this container's own writable
# layer, never bind-mounted, reset at most once per actual container run
# (see ensure_runtime_matches_current_run() below, called from `boot` and
# from `on`/`off`/`status` alike). isolate-env-web never reads that pid file
# back to identify the process, by design: ttyd and nginx are each found
# fresh, straight from a live /proc scan, every single time (see
# find_our_ttyd_pids()/our_nginx_pids() below), never from any stored
# record. auth_basic here is the only thing that ever checks the password;
# ttyd itself never sees it. proxy_pass goes to a UNIX socket, not a port,
# so ttyd is reachable only through this proxy.
RUN mkdir -p /etc/isolate-env && cat > /etc/isolate-env/nginx.conf <<'NGINX_CONF_EOF'
worker_processes 1;
pid /run/isolate-env-web/nginx.pid;
error_log /run/isolate-env-web/nginx-error.log warn;

events {
    worker_connections 64;
}

http {
    client_body_temp_path /run/isolate-env-web/tmp/client_body;
    proxy_temp_path /run/isolate-env-web/tmp/proxy;
    fastcgi_temp_path /run/isolate-env-web/tmp/fastcgi;
    uwsgi_temp_path /run/isolate-env-web/tmp/uwsgi;
    scgi_temp_path /run/isolate-env-web/tmp/scgi;
    access_log off;

    server {
        listen 7681;

        location / {
            auth_basic "isolate-env";
            auth_basic_user_file /home/node/.isolate-env-web/htpasswd;

            proxy_pass http://unix:/run/isolate-env-web/ttyd.sock:/;
            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_set_header Host $http_host;
            proxy_read_timeout 300s;
        }
    }
}
NGINX_CONF_EOF

# The web link's on/off/status control, run via `docker exec <name>
# isolate-env-web <action>` -- never by the container's main process. Stores
# only a salted password hash (never the password itself) under the
# bind-mounted home directory, so it survives `down` + `up` without ever
# putting the password in this container's environment, command line, or
# logs. See the plugin README's "Web link" section for the full design.
RUN cat > /usr/local/bin/isolate-env-web <<'ISOLATE_ENV_WEB_EOF'
#!/usr/bin/env python3
"""Turns the web link on/off, or reports its state. Run via
`docker exec <name> isolate-env-web {init|on|off|status}`; the container's
entrypoint runs `isolate-env-web boot` once at startup, under a bounded
timeout (see isolate-env-entrypoint.sh), before `sleep infinity` takes
over, to restore whatever on/off state was last recorded. None of this
ever runs as the container's own main process, so neither it nor an agent
in tmux is ever affected by nginx or ttyd starting, stopping, or crashing.

Two directories hold this link's state, deliberately split:
- WEB_DIR (/home/node/.isolate-env-web, bind-mounted, survives `down` +
  `up`): the password hash, the on/off flag, and the current run's
  marker (below) -- nothing that could ever be mistaken for a live PID
  across a container restart.
- RUNTIME_DIR (/run/isolate-env-web, this container's own writable layer,
  NOT bind-mounted): the UNIX socket and logs for whichever ttyd/nginx
  are running *in this run*. Reset exactly once per run (see
  ensure_runtime_matches_current_run below).

Neither ttyd nor nginx has a PID or identity file at all, by design:
review found that even a start-time-checked one left a gap no amount of
extra checking could close, because nothing can write such a record
atomically with the process it describes actually starting -- a `boot`
killed by its own timeout, or `on` itself killed or crashing, right after
ttyd or nginx had genuinely started but before anything was written about
it, left that process running with no record of it anywhere, which `off`
then `on` could not repair (reproduced in review for both ttyd and nginx).
So every check asks the kernel directly, fresh, every time, instead of
trusting anything written earlier: find_our_ttyd_pids() scans for every
live process named "ttyd" whose exact argv matches this script's own,
fixed invocation of it, so a real, differently-invoked ttyd a user
started themselves in the container (confirmed in review to otherwise
pass a bare comm check) is never matched, and `off` stops every match,
not just the first found.

our_nginx_pids() scans instead for whichever live process(es) named
"nginx" hold an open fd on this script's own error log (NGINX_ERROR_LOG)
-- opened once by the master before any worker forks and never reopened
by a worker, so an orphaned worker still holds it even with no master
left to coordinate through (reproduced in review too), and held even if
the log file is later deleted out from under it (verified directly
against a running container in every case: master, worker, orphaned
worker, and after deletion). A first design instead checked whoever held
the kernel socket for LISTEN_PORT, this script's own internal, fixed
port -- review rejected that: LISTEN_PORT is also this container's one
published port, so with the link off a user may well run something of
their own there, and a bare "whoever holds this port" check would then
treat that foreign process as ours, letting `off` kill it and `on` skip
starting our own while reporting success. A differently configured
nginx, logging somewhere else entirely, never holds our exact error-log
fd. port_bound() checks only whether *anything* holds LISTEN_PORT, never
who -- used solely to recognize that foreign-occupant case up front, in
_turn_on() and cmd_status(), so `on` refuses cleanly instead of trying
and failing to bind, and `off`/`status` never touch or claim it. nginx is
also never stopped via `nginx -s stop` (which would read nginx's pid
straight out of its own pid-directive file, with no ownership check of
its own, and signal whatever is there) -- every nginx process found this
way is signaled directly, by pid.

The ownership rule, stated exactly: a process counts as this link's own
if it uses the link's own private paths under RUNTIME_DIR -- ttyd
serving TTYD_ARGV's exact SOCK_PATH, or nginx writing NGINX_ERROR_LOG.
Someone who deliberately launches their own process against those exact
paths is, by that same rule, using the link's own files -- indistinguishable
from this script's own ttyd/nginx by anything checked here, and no
stronger claim than that is made. That is the same limit already
documented elsewhere: this was never a boundary against a skill or agent
already running as the same user inside this container.

`on`/`off`/`status`/`boot` all serialize through one file lock, and each
calls ensure_runtime_matches_current_run() while holding it: RUNTIME_DIR
is reset at most once per actual container run (identified by the host's
boot_id plus PID 1's own kernel start time -- see that function), whichever
of them notices the change first, so a `docker exec ... on` that wins the
lock before the entrypoint's own `boot` has run, or a second `boot` call in
the same run, can never delete the UNIX socket out from under a ttyd/nginx
this same run already started.

`init` (run once by the skill itself at `create` time, piping the password
on stdin) computes a salted hash and stores it under the bind-mounted home
directory -- the password itself is never written to disk in the container,
never appears in this process's own argv (read from stdin instead), and
nothing here ever puts it in the container's environment."""
import fcntl
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", category=DeprecationWarning)
import crypt  # noqa: E402 -- deprecated in 3.13, still present on bookworm's python3.11

WEB_DIR = Path("/home/node/.isolate-env-web")
RUNTIME_DIR = Path("/run/isolate-env-web")
HTPASSWD = WEB_DIR / "htpasswd"
ENABLED_FILE = WEB_DIR / "enabled"
LOCK_FILE = WEB_DIR / "lock"
RUN_MARKER_FILE = WEB_DIR / "run_marker"
BOOT_ID_FILE = Path("/proc/sys/kernel/random/boot_id")
SOCK_PATH = RUNTIME_DIR / "ttyd.sock"
TTYD_LOG = RUNTIME_DIR / "ttyd.log"
NGINX_ERROR_LOG = RUNTIME_DIR / "nginx-error.log"
NGINX_CONF = "/etc/isolate-env/nginx.conf"
LISTEN_PORT = 7681
NGINX_REALM = "isolate-env"
TTYD_ARGV = ["ttyd", "-W", "-i", str(SOCK_PATH), "-O", "herdr"]
TMP_SUBDIRS = ("client_body", "proxy", "fastcgi", "uwsgi", "scgi")
LOCK_TIMEOUT_SECONDS = 30


def fail(message):
    print(f"isolate-env-web: {message}", file=sys.stderr)
    sys.exit(1)


def ensure_dirs():
    WEB_DIR.mkdir(mode=0o700, exist_ok=True)
    RUNTIME_DIR.mkdir(mode=0o700, exist_ok=True)
    tmp = RUNTIME_DIR / "tmp"
    tmp.mkdir(mode=0o700, exist_ok=True)
    for name in TMP_SUBDIRS:
        (tmp / name).mkdir(mode=0o700, exist_ok=True)


def reset_runtime_dir():
    """Clears every leftover file from an earlier run of this same
    container. RUNTIME_DIR itself is created once at image build time,
    owned by `node`, and never removed here -- only emptied -- since
    `node` has no permission to create a new directory directly under
    /run. Called only from ensure_runtime_matches_current_run(), never
    unconditionally: calling this more than once *in the same run* would
    delete the UNIX socket out from under a ttyd/nginx this run itself
    already started, even though neither is ever identified from
    anything stored under here (see find_our_ttyd_pids()/our_nginx_pids()
    below). boot.log is kept, so its diagnostic history survives
    restarts too, same as the persistent state in WEB_DIR."""
    ensure_dirs()
    for child in RUNTIME_DIR.iterdir():
        if child.name == "boot.log":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)
    ensure_dirs()


def write_private_file(path, text):
    """Writes path mode 0600, replacing any previous content only once the
    new content is completely written -- a crash mid-write never corrupts
    the live file."""
    tmp_path = Path(str(path) + f".tmp{os.getpid()}")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, ValueError):
        return False
    except PermissionError:
        return True
    return True


def process_comm(pid):
    """The process's own command name, straight from the kernel -- set by
    the binary at exec(), not by anything this script wrote. Not enough
    by itself: a real, unrelated ttyd or nginx a user started themselves
    would pass this check too, which is exactly why find_our_ttyd_pids()/
    our_nginx_pids() each check something further before trusting it."""
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return None


def pid_start_time(pid):
    """Field 22 of /proc/<pid>/stat: the kernel tick count, since boot, at
    which this exact PID was created by fork/clone. Fixed for that PID's
    entire lifetime and never reused -- only used by current_run_marker()
    below, for PID 1 specifically, to tell one container run from the
    next. Parsed after the last ')' in the line, since the comm field
    before it (field 2) is the one part of /proc/<pid>/stat that cannot
    be split on whitespace reliably."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = data[data.rfind(")") + 2:].split()
    try:
        return int(fields[19])  # fields[] starts at stat's field 3 (state); field 22 is index 19
    except (IndexError, ValueError):
        return None


def proc_cmdline(pid):
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return [part.decode(errors="replace") for part in raw.split(b"\0") if part]


def find_our_ttyd_pids():
    """Scans every live process for this script's own ttyd, fresh, every
    time -- never a stored PID or identity file, so a start interrupted
    between ttyd actually launching and anything being written about it
    (reproduced in review: `boot` killed by its own timeout, or `on`
    itself killed or crashing, right in that window) still leaves it
    fully findable and stoppable, with nothing left to repair. A process
    only counts as ours if it is alive, named "ttyd" by the kernel, and
    was launched with this script's exact, unchanging argv (TTYD_ARGV) --
    a real, differently-invoked ttyd a user started themselves in the
    container (confirmed in review to otherwise pass a bare comm check)
    has different argv and is never matched. Returns every match, not
    just the first, so `off` stops all of them even if, by some race,
    more than one ever existed at once."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if process_comm(pid) == "ttyd" and proc_cmdline(pid) == TTYD_ARGV:
            found.append(pid)
    return found


def ttyd_running():
    return bool(find_our_ttyd_pids())


def port_bound(port):
    """Whether anything at all -- ours or not -- is listening on this TCP
    port right now, straight from the kernel's own tables (/proc/net/tcp
    *and* /proc/net/tcp6, state 0A == TCP_LISTEN). Checking only tcp
    missed Node's own default `.listen(port)` with no host given, which
    binds the IPv6 wildcard -- and the kernel's default
    net.ipv6.bindv6only=0 means that single bind also occupies the IPv4
    port space our own nginx binds, so it is a real conflict even though
    it never appears in tcp at all (reproduced in review). tcp6 may not
    exist at all (IPv6 disabled); that is not an error, just nothing
    more to check there. Any listener on this port counts, in either
    table, regardless of its exact address -- telling which IPv6
    bindings truly collide with an IPv4-only bind this way is only cheap
    for the wildcard case just described, and a listener this script
    could not start next to anyway is treated the same either way. Never
    used to decide what counts as *our* nginx (see our_nginx_pids(),
    below, for why merely holding LISTEN_PORT is not enough for that) --
    used only to recognize a foreign occupant of it up front, in
    _turn_on() and cmd_status()."""
    port_hex = f"{port:04X}"
    for path in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        try:
            lines = path.read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 4:
                continue
            if fields[3] == "0A" and fields[1].rsplit(":", 1)[-1] == port_hex:
                return True
    return False


def our_nginx_pids():
    """Every live process named "nginx" that holds an open fd on this
    script's own error log (NGINX_ERROR_LOG) -- opened once by the
    master before it forks any worker and never reopened by a worker, so
    every worker inherits it too and still holds it even if its master
    is later killed directly with nothing left to coordinate through
    (reproduced in review), and even if this file is later deleted out
    from under an open fd (the kernel then appends " (deleted)" to the
    symlink's target; the fd itself keeps working regardless) -- all
    verified directly against a running container. Deliberately not
    "whoever holds LISTEN_PORT": review pointed out LISTEN_PORT is also
    this container's one published port, so with the link off a user may
    well run something of their own there, and a bare port-based check
    would then wrongly treat that foreign process as ours. A differently
    configured nginx, logging somewhere else entirely, never holds this
    exact fd."""
    target = str(NGINX_ERROR_LOG)
    target_deleted = f"{target} (deleted)"
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if process_comm(pid) != "nginx":
            continue
        try:
            fd_names = os.listdir(entry / "fd")
        except OSError:
            continue
        for fd_name in fd_names:
            try:
                link = os.readlink(entry / "fd" / fd_name)
            except OSError:
                continue
            if link == target or link == target_deleted:
                found.append(pid)
                break
    return found


def nginx_running():
    return bool(our_nginx_pids())


def current_run_marker():
    """Identifies this container's current run. The host's boot_id is a
    random value the kernel generates once per real boot of the host (or
    of the whole Docker VM, on Docker Desktop) and exposes read-only at
    /proc/sys/kernel/random/boot_id -- it only changes on a genuine host
    reboot, never on a plain container restart. PID 1's own start-time
    (see pid_start_time()) is what actually distinguishes one container
    *run* from the next: `docker restart`, `docker kill` + start, and a
    crash followed by Docker's own restart policy all give the container a
    brand new PID 1, with a new start-time, even though the host itself
    never rebooted and boot_id stays the same. Combining both this way
    changes on any of: a plain restart, kill + start, or a real host
    reboot -- and stays identical across any number of calls within one
    run, which is exactly the property ensure_runtime_matches_current_run
    needs."""
    try:
        boot_id = BOOT_ID_FILE.read_text().strip()
    except OSError:
        boot_id = "unknown-boot"
    return f"{boot_id} {pid_start_time(1)}"


def ensure_runtime_matches_current_run():
    """Resets RUNTIME_DIR exactly once per container run, not once per
    call -- the run's marker (above), recorded in the persistent WEB_DIR,
    is what tells a genuinely new run from merely another action racing an
    earlier one in the same run. Without this, a second `boot` call in the
    same run (or a manual `docker exec ... on` that gets the lock before
    the entrypoint's own `boot` has run) would unconditionally wipe
    RUNTIME_DIR out from under a ttyd/nginx this same run already started,
    leaving it alive but untracked, and unstoppable by `off`. Must be
    called under _Locked() by every action that reads or trusts
    RUNTIME_DIR -- on/off/status/boot -- not only `boot`."""
    ensure_dirs()
    marker = current_run_marker()
    recorded = RUN_MARKER_FILE.read_text().strip() if RUN_MARKER_FILE.exists() else None
    if recorded != marker:
        reset_runtime_dir()
        write_private_file(RUN_MARKER_FILE, marker + "\n")


def ttyd_answers():
    """A real HTTP request straight at ttyd's own UNIX socket, bypassing
    nginx entirely -- the only way to tell "ttyd's process exists" apart
    from "ttyd is actually serving", since nginx's auth_basic runs before
    proxy_pass and would otherwise mask ttyd being unreachable behind it."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(SOCK_PATH))
            sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            return sock.recv(16).startswith(b"HTTP/")
    except OSError:
        return False


def nginx_answers():
    """A real HTTP exchange on the published port, confirmed to come
    from our own proxy specifically -- its exact 401 challenge, naming
    our own auth realm -- not just any HTTP server that happens to
    answer there. Review pointed out LISTEN_PORT is also this
    container's one published port, so a foreign process could sit
    there too and pass a bare "got an HTTP reply" check; requesting with
    no Authorization header and checking for nginx's own 401 plus
    WWW-Authenticate realm closes that."""
    try:
        with socket.create_connection(("127.0.0.1", LISTEN_PORT), timeout=2) as sock:
            sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            sock.settimeout(2)
            data = b""
            while len(data) < 4096 and b"\r\n\r\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
    except OSError:
        return False
    head = data.split(b"\r\n\r\n", 1)[0]
    return head.startswith(b"HTTP/1.1 401") and f'realm="{NGINX_REALM}"'.encode() in head


def fully_up():
    return nginx_running() and ttyd_running() and nginx_answers() and ttyd_answers()


def fully_down():
    # Not "and not nginx_answers()": a foreign process we never touch
    # (see our_nginx_pids()) can keep answering on LISTEN_PORT after our
    # own ttyd/nginx are genuinely gone, and that must still count as down.
    return not nginx_running() and not ttyd_running() and not ttyd_answers()


class _Locked:
    """Serializes init/on/off/boot through one file lock in WEB_DIR
    (released automatically by the kernel if the holding process ever
    dies, restart included, so this can never deadlock across a crash) --
    without this, two callers could each decide ttyd isn't running yet and
    both start one, leaving an orphan process that nothing tracks."""

    def __enter__(self):
        ensure_dirs()
        self.fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
        deadline = time.time() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() > deadline:
                    os.close(self.fd)
                    fail("timed out waiting for another isolate-env-web on/off/boot to finish")
                time.sleep(0.2)

    def __exit__(self, *exc_info):
        os.close(self.fd)
        return False


def cmd_init():
    password = sys.stdin.readline().rstrip("\n")
    if not password:
        fail("no password given on stdin")
    with _Locked():
        ensure_dirs()
        hashed = crypt.crypt(password, crypt.mksalt(crypt.METHOD_SHA512))
        write_private_file(HTPASSWD, f"agent:{hashed}\n")
        if not ENABLED_FILE.exists():
            write_private_file(ENABLED_FILE, "0\n")
    print("isolate-env-web: initialized")


def _start_ttyd():
    SOCK_PATH.unlink(missing_ok=True)
    log = open(TTYD_LOG, "a")
    subprocess.Popen(
        TTYD_ARGV, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        start_new_session=True,
    )
    for _ in range(50):
        if SOCK_PATH.exists():
            return
        time.sleep(0.1)
    raise RuntimeError("ttyd did not create its socket in time; see /run/isolate-env-web/ttyd.log")


def _run_cleanup(stop_fn):
    """Runs one cleanup step, swallowing whatever it raises -- so one
    step's own failure (review: e.g. a PermissionError from os.kill when
    the process was started as another user) never hides another step's
    failure, or escapes as a raw traceback instead of a clean message.
    Returns None on success, or a short description of what went wrong."""
    try:
        stop_fn()
    except Exception as exc:  # noqa: BLE001 -- reporting it, not handling it
        return f"{type(exc).__name__}: {exc}"
    return None


def _start_nginx():
    try:
        result = subprocess.run(
            ["nginx", "-c", NGINX_CONF], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            "nginx did not finish starting within its own 15s timeout; "
            "see /run/isolate-env-web/nginx-error.log"
        )
    if result.returncode:
        raise RuntimeError(f"nginx failed to start: {result.stderr.strip()}")
    # nginx daemonizes; confirmed up once our own error-log-fd scan
    # (our_nginx_pids(), above) finds it -- not by trusting anything
    # nginx itself wrote about its own pid.
    for _ in range(20):
        if our_nginx_pids():
            return
        time.sleep(0.1)
    raise RuntimeError("nginx did not start listening in time; see /run/isolate-env-web/nginx-error.log")


def _turn_on():
    if not HTPASSWD.exists():
        fail("the web link was never initialized for this environment (needs 1.1.1+; recreate it)")
    ensure_dirs()
    if port_bound(LISTEN_PORT) and not nginx_running():
        # Checked before starting anything: LISTEN_PORT is also this
        # container's one published port, so a user may be running
        # something of their own there while the link is off (review).
        # Never touched -- `on` simply cannot start while that is true.
        fail(
            f"port {LISTEN_PORT} inside this container is already in use by "
            "a process this script doesn't own; leaving it alone -- the web "
            "link cannot start until it's gone"
        )
    we_started_ttyd = not ttyd_running()
    try:
        if we_started_ttyd:
            _start_ttyd()
        if not nginx_running():
            _start_nginx()
    except BaseException as exc:  # noqa: BLE001 -- cleaned up and reported below, not handled silently
        # Whatever failed or was interrupted -- starting ttyd itself
        # (review: if it fails, or is interrupted, after ttyd was
        # actually launched via Popen above, a detached, orphaned ttyd
        # would otherwise be left behind with nothing to show for it),
        # starting nginx (its own explicit failure, a real nginx that is
        # running despite its own command's timeout, or an OSError
        # straight out of the subprocess call itself -- review: e.g. the
        # nginx binary missing or unusable), or a KeyboardInterrupt --
        # Ctrl-C over a `docker exec -it` -- partway through either step
        # (BaseException, not just Exception, so this catches that too;
        # neither step above ever raises SystemExit itself any more, so
        # this can never swallow one) -- clean up in one place, every
        # step attempted regardless of whether an earlier one raised:
        # stop any nginx of ours that is running now -- whether this
        # call itself just started it, or it was already up from
        # before and _start_ttyd() is what failed -- since without a
        # ttyd behind it (this call's or a pre-existing one that
        # nothing here touches) it would be left serving nothing; then
        # -- only if this call is the one that started it -- the ttyd
        # too. A ttyd already running before this call is never
        # touched either way. Each step's own failure is reported, not
        # hidden behind the other, and none of it ever reaches the
        # caller as a raw traceback.
        if isinstance(exc, KeyboardInterrupt):
            problem = "interrupted while starting the web link"
        else:
            # str(exc) is empty for some exceptions (KeyboardInterrupt
            # included, when raised with no args) -- review: a blank
            # problem here would still print "isolate-env-web: ; ..."
            # instead of something a reader can act on.
            problem = str(exc) or type(exc).__name__
        problems = [problem]
        stop_problem = _run_cleanup(_stop_nginx)
        if stop_problem:
            problems.append(f"also could not stop nginx afterward: {stop_problem}")
        if we_started_ttyd:
            stop_problem = _run_cleanup(_stop_ttyd)
            if stop_problem:
                problems.append(f"also could not stop ttyd afterward: {stop_problem}")
        fail("; ".join(problems))
    write_private_file(ENABLED_FILE, "1\n")
    for _ in range(20):
        # Only a real answer from both ttyd and the proxy in front of it
        # counts -- a bare TCP connect to nginx's own listener would
        # already succeed even if ttyd behind it never actually restarted
        # (confirmed: this is exactly how the old check could report "on"
        # while nothing real was reachable).
        if ttyd_answers() and nginx_answers():
            return True
        time.sleep(0.25)
    return False


def cmd_on():
    with _Locked():
        ensure_runtime_matches_current_run()
        ok = _turn_on()
    if ok:
        print("isolate-env-web: on")
        return
    fail(
        "the web link did not start answering on 127.0.0.1; see "
        "/run/isolate-env-web/nginx-error.log and /run/isolate-env-web/ttyd.log"
    )


def _signal_each(pids, sig):
    """Sends sig to every one of these pids, continuing past any single
    pid's own failure to signal it (review: e.g. a PermissionError,
    started as another user) instead of stopping at the first one that
    isn't simply already gone (ProcessLookupError, not a failure) -- so
    one unsignallable pid among several never leaves the rest
    unsignalled too. Returns the pids that could not be signalled, in
    the same order; never raises itself, so a caller attempting both
    SIGTERM and SIGKILL can combine both rounds' failures into one
    final error. Shared by _stop_ttyd() and _stop_nginx() below."""
    failed = []
    for pid in pids:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass
        except Exception:  # noqa: BLE001 -- collected, reported by the caller
            failed.append(pid)
    return failed


def _fail_on_unsignalled(failed, what):
    if failed:
        raise RuntimeError(
            f"could not signal {what} pid(s): "
            + ", ".join(str(pid) for pid in sorted(set(failed)))
        )


def _stop_ttyd():
    """Finds and signals every one of this script's own ttyd processes,
    fresh (find_our_ttyd_pids(), above) -- never a stored PID, so a start
    interrupted between ttyd actually launching and anything being
    recorded about it is still fully stoppable here, with nothing to
    repair first, and more than one (should that ever happen) is
    stopped the same way, not just the first found."""
    pids = find_our_ttyd_pids()
    if not pids:
        return
    failed = _signal_each(pids, signal.SIGTERM)
    for _ in range(20):
        if not any(pid_alive(pid) for pid in pids):
            break
        time.sleep(0.1)
    failed += _signal_each([pid for pid in pids if pid_alive(pid)], signal.SIGKILL)
    _fail_on_unsignalled(failed, "ttyd")


def _stop_nginx():
    """Same idea for nginx, generalized to every pid our_nginx_pids()
    (above) finds holding our own error-log fd, not just the master
    -- so a master killed directly (bypassing this script and `nginx -s
    stop` entirely) while its worker survives and keeps serving on the
    inherited socket is still fully recoverable: the orphaned worker is
    found and signaled the same way, with no master needed to coordinate
    through. Signaled directly, by pid -- never via `nginx -s stop`,
    which would instead re-read nginx's own pid-directive file, with no
    ownership check of its own, and signal whatever is in it at that
    moment. SIGTERM is nginx's fast shutdown for both a master and a
    worker individually, unlike SIGQUIT's graceful drain -- turning the
    link off is meant to really close any open browser session, not let
    it linger."""
    pids = our_nginx_pids()
    if not pids:
        return
    failed = _signal_each(pids, signal.SIGTERM)
    for _ in range(20):
        if not our_nginx_pids():
            break
        time.sleep(0.1)
    failed += _signal_each(our_nginx_pids(), signal.SIGKILL)
    _fail_on_unsignalled(failed, "nginx")


def _turn_off():
    ensure_dirs()
    # Both attempted regardless of whether the other raised (review: a
    # pid either couldn't signal, from _fail_on_unsignalled() above),
    # same as _turn_on()'s own cleanup -- so one stuck nginx process
    # never stops ttyd from being stopped too, and `off` still reports
    # a clean, non-zero failure instead of a raw traceback either way.
    problems = []
    stop_problem = _run_cleanup(_stop_nginx)
    if stop_problem:
        problems.append(f"could not stop nginx: {stop_problem}")
    stop_problem = _run_cleanup(_stop_ttyd)
    if stop_problem:
        problems.append(f"could not stop ttyd: {stop_problem}")
    if problems:
        fail("; ".join(problems))
    SOCK_PATH.unlink(missing_ok=True)
    write_private_file(ENABLED_FILE, "0\n")
    for _ in range(20):
        # Our own processes gone is success, even if something we don't
        # own still answers on LISTEN_PORT -- `off` never touches a
        # foreign occupant of it (see our_nginx_pids()), so it must not
        # wait on that occupant to fall silent either.
        if not nginx_running() and not ttyd_running():
            return True
        time.sleep(0.1)
    return False


def cmd_off():
    with _Locked():
        ensure_runtime_matches_current_run()
        ok = _turn_off()
    if ok:
        print("isolate-env-web: off")
        return
    fail("this environment's own ttyd or nginx is still running after trying to turn the web link off")


def cmd_status():
    with _Locked():
        ensure_runtime_matches_current_run()
        enabled = ENABLED_FILE.exists() and ENABLED_FILE.read_text().strip() == "1"
        is_nginx_running = nginx_running()
        foreign = port_bound(LISTEN_PORT) and not is_nginx_running
        up = fully_up()
        down = fully_down()
        diagnostics = (
            f"nginx_running={is_nginx_running} ttyd_running={ttyd_running()} "
            f"nginx_answers={nginx_answers()} ttyd_answers={ttyd_answers()} "
            f"foreign_port_occupant={foreign}"
        )
    # Checked first, unconditionally, so this can never report "on" just
    # because LISTEN_PORT answers -- that answer may come from a process
    # we don't own and never touch (review: our own internal port is also
    # this container's one published port, so a user may run something
    # of their own there while the link is off).
    if foreign:
        fail(
            f"port {LISTEN_PORT} inside this container is held by a process "
            "this script doesn't own; the web link stays off until it's gone"
        )
    if enabled and up:
        print("isolate-env-web: on")
        return
    if not enabled and down:
        print("isolate-env-web: off")
        return
    fail(
        f"inconsistent state (enabled={enabled} {diagnostics}); "
        "run 'isolate-env-web off' then 'on' to repair"
    )


def cmd_boot():
    """Run once by the entrypoint, under a bounded timeout (see
    isolate-env-entrypoint.sh), before `sleep infinity` takes over --
    must never raise: a broken web link must never stop the container's
    real main process from starting. `fail()`'s SystemExit, and any
    other unexpected error, is swallowed and logged, not let through --
    the entrypoint only guards against a timeout or a non-zero exit, not
    an unhandled exception."""
    try:
        with _Locked():
            ensure_runtime_matches_current_run()
            if ENABLED_FILE.exists() and ENABLED_FILE.read_text().strip() == "1" and HTPASSWD.exists():
                _turn_on()
    except SystemExit:
        pass
    except Exception as error:  # noqa: BLE001 -- must never block boot
        print(f"isolate-env-web: boot error: {error}", file=sys.stderr)


ACTIONS = {"init": cmd_init, "on": cmd_on, "off": cmd_off, "status": cmd_status, "boot": cmd_boot}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ACTIONS:
        fail(f"usage: isolate-env-web {{{'|'.join(a for a in ACTIONS if a != 'boot')}}}")
    ACTIONS[sys.argv[1]]()


if __name__ == "__main__":
    main()
ISOLATE_ENV_WEB_EOF
RUN chmod 755 /usr/local/bin/isolate-env-web

# Resets leftover runtime state and restores the web link's last on/off
# state (see isolate-env-web's own `boot` action, above) before handing off
# to the container's real main process -- so this script itself is what
# `restart: unless-stopped`, a plain `docker restart`, and a `docker
# compose down && up` all bring back, never something that depends on
# nginx/ttyd starting successfully. The Herdr seed has a 5s timeout and 2s
# kill backstop; its stale-temp cleanup has a separate 3s/2s bound. A stalled
# home mount cannot keep either step ahead of web boot indefinitely.
# `timeout --kill-after` bounds web `boot` itself: 90s is above its worst legitimate case (up to 30s
# waiting for the file lock, plus up to 5s for ttyd's socket, 15s for the
# nginx subprocess call, and 5s polling for both to answer -- about 55s
# total), and the 15s kill-after is a hard backstop in case SIGTERM alone
# does not end it. The combined timeout budgets are at most 117s. Every
# command before `exec sleep infinity` is bounded, so
# a hung seed or `boot` cannot stop the container's real main process from
# starting -- the one thing this entrypoint exists to guarantee. A boot
# that is killed mid-way leaves nothing broken to repair: every file it
# writes is replaced atomically (see write_private_file), and anything it
# already started (ttyd, nginx) is never identified from anything
# recorded in the first place, only found fresh from the kernel directly
# every time, so a later `off` then `on` finds and fixes exactly what is
# really there regardless of when boot was interrupted. The log target
# is under /run/isolate-env-web (pre-created
# and owned by `node` at build time, see below), never
# /home/node/.isolate-env-web, which does not exist yet the very first time
# this ever runs -- before `create()`'s own `isolate-env-web init` call has
# created it -- and a failed redirect would otherwise skip running `boot`
# at all on that first boot.
RUN cat > /usr/local/bin/isolate-env-entrypoint.sh <<'ENTRYPOINT_EOF'
#!/bin/sh
# Seed at boot: Compose can start without create, and the home bind mount hides image files.
if ! timeout --kill-after=2 5 python3 - <<'PY' >>/run/isolate-env-web/boot.log 2>&1
import os
import tempfile
from pathlib import Path

config = Path('/home/node/.config/herdr/config.toml')
if not os.path.lexists(config):
    config.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=config.parent, prefix='.config.toml.seed-isolate-env-', delete=False) as output:
            temporary = Path(output.name)
            output.write(Path('/etc/herdr/config.toml').read_bytes())
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary, config)
    except FileExistsError:
        pass
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
PY
then
  echo 'isolate-env: could not seed Herdr config; continuing' >>/run/isolate-env-web/boot.log 2>&1
fi
if ! timeout --kill-after=2 3 python3 - <<'PY' >>/run/isolate-env-web/boot.log 2>&1
import os
import stat
from pathlib import Path

for temporary in Path('/home/node/.config/herdr').glob('.config.toml.seed-isolate-env-*'):
    details = temporary.lstat()
    if (stat.S_ISREG(details.st_mode) and details.st_uid == os.getuid()
            and stat.S_IMODE(details.st_mode) == 0o600):
        temporary.unlink(missing_ok=True)
PY
then
  echo 'isolate-env: could not clean stale Herdr seed files; continuing' >>/run/isolate-env-web/boot.log 2>&1
fi
timeout --kill-after=15 90 isolate-env-web boot >>/run/isolate-env-web/boot.log 2>&1
status=$?
if [ "$status" -ne 0 ]; then
  echo "isolate-env-web: boot did not finish within its 90s/15s timeout budget (exit $status) -- continuing without the web link; repair later with 'docker exec <name> isolate-env-web off' then 'on'" >>/run/isolate-env-web/boot.log 2>&1
fi
exec sleep infinity
ENTRYPOINT_EOF
RUN chmod 755 /usr/local/bin/isolate-env-entrypoint.sh

# The web link's runtime state directory (see isolate-env-web, above) --
# created and owned by `node` here, while still root, because `node` has no
# permission to create a new directory directly under /run itself; `boot`
# only ever empties this directory's contents afterward, never removes it.
RUN mkdir -p /run/isolate-env-web \
 && chown node:node /run/isolate-env-web \
 && chmod 700 /run/isolate-env-web

# Installed while still root, into the image's default npm prefix
# (/usr/local) -- outside /home/node, so the bind-mounted home never shadows
# the CLIs. No sudo is installed; root access is `docker exec -u root`.
RUN npm install -g @anthropic-ai/claude-code @openai/codex \
 && echo 'set -g default-command bash' > /etc/tmux.conf

ENV LANG=C.UTF-8 \
    SHELL=/bin/bash \
    HERDR_SOCKET_PATH=/run/herdr/herdr.sock \
    DISABLE_AUTOUPDATER=1 \
    AGY_CLI_DISABLE_AUTO_UPDATE=true

USER node
WORKDIR /work
CMD ["/usr/local/bin/isolate-env-entrypoint.sh"]
