#!/usr/bin/env python3
"""Create one isolated Docker environment for trying out agent skills.

Copies the fixed templates (Dockerfile, compose.yaml, .gitignore,
.dockerignore, README.md) from this skill's templates/ directory into
<base_dir>/<name>/, builds and starts it, verifies claude, codex, agy, herdr and tmux
run inside as the non-root user, initializes the web link's password hash
inside the container, and reports the entry command.

Python 3 stdlib only. Prints one JSON object to stdout: {"ok": true, ...} or
{"ok": false, "error": {"code", "message", "hint"}}.
"""
import argparse
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import traceback
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
MAX_PACKAGES = 20
MAX_PACKAGE_LEN = 100
REQUIRED_UID = 1000
REQUIRED_GID = 1000
# apt-get treats a bare trailing '-' as "remove this package" (e.g. "git-"
# tries to remove "git", which is in our own base image). A trailing '+'
# ("ensure installed") is harmless here -- EXTRA_APT_PACKAGES only ever
# installs -- and must stay allowed: real package names end in it (g++,
# clang++-16), and apt itself falls back to the literal name when the
# stripped form doesn't resolve (confirmed: `g++` installs correctly even
# though apt's own modifier parsing considers the trailing '+').
MIN_FREE_BYTES = 6 * 1024**3  # headroom for a ~2.89 GB image plus build cache
OUTPUT_TAIL_CHARS = 4000
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
FIXED_FILES = ("Dockerfile",)
NAMED_FILES = ("compose.yaml", "README.md")
PLAIN_COPIES = {"gitignore": ".gitignore", "dockerignore": ".dockerignore"}


class UserError(Exception):
    """An actionable failure: (code, message, hint). Nothing is changed."""

    def __init__(self, code, message, hint=""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def fail(code, message, hint=""):
    return {"ok": False, "error": {"code": code, "message": message, "hint": hint}}


def validate_name(name):
    if not name or len(name) > 63 or not NAME_RE.match(name):
        raise UserError(
            "INVALID_NAME",
            f"Invalid environment name: {name!r}",
            "Use lowercase letters, digits and hyphens only, not starting or "
            "ending with a hyphen, 1-63 characters (e.g. 'seo-test').",
        )
    return name


def validate_packages(raw):
    """Parse and validate a whitespace-separated extra-apt-packages string."""
    if raw is None:
        return ""
    tokens = raw.split()
    if len(tokens) > MAX_PACKAGES:
        raise UserError(
            "INVALID_PACKAGE",
            f"Too many extra apt packages ({len(tokens)} > {MAX_PACKAGES}).",
            "Ask for fewer packages, or install the rest by hand with "
            "`docker exec -u root` after the environment is up.",
        )
    for token in tokens:
        if len(token) > MAX_PACKAGE_LEN or not PACKAGE_RE.match(token):
            raise UserError(
                "INVALID_PACKAGE",
                f"Invalid apt package name: {token!r}",
                "Debian package names are lowercase letters, digits, "
                "'+', '.', '-', and must start with a letter or digit.",
            )
        if token.endswith("-"):
            raise UserError(
                "INVALID_PACKAGE",
                f"Invalid apt package name: {token!r}",
                "A name ending in '-' tells apt-get to remove that package "
                "instead of installing it (e.g. 'git-' removes git, which "
                "this image depends on). Drop the trailing '-'.",
            )
    return " ".join(tokens)


def base_dir_for(args_base_dir):
    """The parent directory new environments are created under: an explicit
    --base-dir wins, then $ISOLATE_ENV_BASE_DIR, then the current working
    directory of the process invoking this script -- not this script's own
    directory, so `create` always lands next to wherever it was run from."""
    configured = args_base_dir or os.environ.get("ISOLATE_ENV_BASE_DIR") or os.getcwd()
    return Path(configured).expanduser().resolve()


# There is only one compose file now (compose.yaml), and no sed command in
# the generated README interpolates a path into its replacement text, so
# neither of those can be corrupted by a character in the path. Two real
# breakages remain, both confirmed against this exact directory structure
# (compose.yaml plus a `./data/home:/home/node` bind mount):
#   ':' -- Docker's own bind-mount short syntax ("source:target[:mode]")
#          breaks on an absolute source containing ':' ("invalid volume
#          specification", confirmed with a real `docker compose up -d`).
#   '%' and any control character (newline, CR, tab, ...) -- `docker compose`
#          converts the project directory to a file:// URL while validating
#          the compose file, and a bare '%' or a control character there
#          breaks that conversion ("invalid URL escape" / "invalid control
#          character in URL", both confirmed with a real `docker compose
#          config`).
# '$', '#', '&' and '\' no longer need to be rejected: confirmed with a real
# `docker compose up -d` plus `docker inspect` (bind-mount source resolved
# correctly) under a directory containing each, one at a time.
UNSAFE_BASE_DIR_CHARS = ":%"


def check_base_dir_is_docker_safe(base_dir):
    """Rejects a resolved base directory before anything is created, if its
    path would break Docker's own bind-mount syntax or Compose's file://
    conversion of the project directory (see UNSAFE_BASE_DIR_CHARS above)."""
    text = str(base_dir)
    found = sorted(set(ch for ch in text if ch in UNSAFE_BASE_DIR_CHARS or ord(ch) < 0x20 or ord(ch) == 0x7F))
    if found:
        raise UserError(
            "INVALID_BASE_DIR",
            f"{base_dir} contains a character that breaks a Docker bind "
            f"mount or Compose's own path handling: "
            f"{', '.join(repr(ch) for ch in found)}.",
            "Use a base directory (or --base-dir / ISOLATE_ENV_BASE_DIR) "
            "whose resolved path has none of ':' '%' or control characters "
            "such as newline or tab.",
        )


def host_ids_match_image():
    return os.getuid() == REQUIRED_UID and os.getgid() == REQUIRED_GID


def check_host_uid():
    """On Linux a bind mount keeps numeric owners, so the IDs must match. On
    macOS, Docker runs in a VM whose file sharing maps ownership to the Mac
    user; check_bind_mounts() proves that once the container is up."""
    if os.name != "posix" or sys.platform == "darwin":
        return
    if not host_ids_match_image():
        uid, gid = os.getuid(), os.getgid()
        raise UserError(
            "UID_MISMATCH",
            f"Host UID:GID is {uid}:{gid}, but the container image user is "
            f"{REQUIRED_UID}:{REQUIRED_GID}.",
            "This skill does not remap ownership. Run it as a user whose "
            "UID and GID are both 1000, or accept broken file permissions "
            "and fix them yourself -- the skill refuses to guess.",
        )


def first_existing_ancestor(path):
    path = Path(path)
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return Path(path.anchor or "/")  # pragma: no cover - unreachable on a real filesystem


def docker_root_dir(run=subprocess.run):
    """Docker's data root, or None if it can't be determined or read."""
    try:
        result = run(
            ["docker", "info", "--format", "{{.DockerRootDir}}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    path = result.stdout.strip()
    return path or None


def check_disk_space(base_dir, disk_usage=shutil.disk_usage, run=subprocess.run):
    """Refuses to start if either filesystem that matters -- where the
    environment folder is created, and Docker's own data root -- is too low
    on space for a multi-gigabyte image build. Checked before anything is
    created. Docker's data root is skipped, not failed on, if it can't be
    read (e.g. permission denied to stat it)."""
    checked = {}
    env_fs = first_existing_ancestor(base_dir)
    checked[str(env_fs)] = disk_usage(env_fs).free

    root = docker_root_dir(run=run)
    if root:
        try:
            root_fs = first_existing_ancestor(root)
            checked[str(root_fs)] = disk_usage(root_fs).free
        except OSError:
            pass  # Docker's data root isn't readable from here; skip it.

    low = {path: free for path, free in checked.items() if free < MIN_FREE_BYTES}
    if low:
        details = ", ".join(f"{path} ({free / 1024**3:.1f} GiB free)" for path, free in low.items())
        raise UserError(
            "LOW_DISK_SPACE",
            f"Not enough free disk space: {details}.",
            f"Free at least {MIN_FREE_BYTES / 1024**3:.0f} GiB on each filesystem listed "
            "(images here run ~2.89 GB, and a build briefly uses more than that in layers "
            "and cache) before creating an environment.",
        )


def port_binds(port):
    """True only if a real socket can bind 127.0.0.1:port right now --
    cheap and immediate, but blind to a port Docker still reserves for a
    *stopped* container (see docker_reserved_web_ports() below): nothing
    is listening on that port while the container is stopped, so this
    alone would see it as free."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


RESERVING_HOST_IPS = ("127.0.0.1", "", "0.0.0.0", "::")
"""Host IPs in a container's own PortBindings that this skill's own
127.0.0.1-only publish would collide with: "" and "0.0.0.0" both mean
every IPv4 interface, which includes 127.0.0.1; "::" means every IPv6
interface, which by default (net.ipv6.bindv6only=0, the Linux and Docker
default) also occupies the equivalent IPv4 port. A binding on some other,
specific address (e.g. a LAN IP) is left alone -- it does not collide with
a 127.0.0.1-only publish."""


def docker_reserved_web_ports(run=subprocess.run):
    """Every host port any existing container -- running or stopped --
    has published in a way that would collide with this skill's own
    127.0.0.1-only publish (see RESERVING_HOST_IPS above), keyed by port,
    mapped to that container's name. Docker keeps a stopped container's
    own published port reserved in its internal bookkeeping even once
    nothing is actually listening on it (its userland proxy, and the real
    OS-level bind, are long gone), so a second container can grab that
    same port while the first is stopped, and the first then fails to
    restart with "port is already allocated" -- a real socket probe alone
    cannot see this coming, because nothing is listening on the port
    while the container that reserves it is merely stopped, not removed.
    A container removed with `docker compose down` no longer exists, so
    Docker no longer reserves its port either; this cannot see or protect
    that case (documented in the generated README, next to the existing
    steps for a WEB_PORT found taken later)."""
    try:
        ids_result = run(
            ["docker", "ps", "-aq"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not list Docker containers.",
            "Check that Docker is running and reachable.",
        ) from None
    if ids_result.returncode:
        raise UserError(
            "PREREQ_MISSING", "`docker ps` failed.",
            "Check that Docker is running and reachable.",
        )
    ids = [line.strip() for line in ids_result.stdout.splitlines() if line.strip()]
    if not ids:
        return {}
    try:
        inspected = run(
            ["docker", "inspect", *ids], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not inspect Docker containers.",
            "Check that Docker is running and reachable.",
        ) from None
    if inspected.returncode:
        raise UserError(
            "PREREQ_MISSING", "`docker inspect` failed.",
            "Check that Docker is running and reachable.",
        )
    try:
        containers = json.loads(inspected.stdout)
    except (json.JSONDecodeError, TypeError):
        raise UserError(
            "PREREQ_MISSING", "Could not parse `docker inspect` output.",
            "Check that Docker is running and reachable.",
        ) from None
    reserved = {}
    for container in containers or []:
        name = (container.get("Name") or "").lstrip("/") or "an existing container"
        bindings = (container.get("HostConfig") or {}).get("PortBindings") or {}
        for binding_list in bindings.values():
            for binding in binding_list or []:
                if (binding or {}).get("HostIp") not in RESERVING_HOST_IPS:
                    continue
                try:
                    port = int((binding or {}).get("HostPort"))
                except (TypeError, ValueError):
                    continue
                reserved[port] = name
    return reserved


def check_port_available(port, run=subprocess.run):
    """Refuses to start if the web port is already bound on 127.0.0.1, or
    already reserved by any existing container -- even one that is
    stopped right now -- before anything is created."""
    if port is None:
        return
    if not port_binds(port):
        raise UserError(
            "PORT_IN_USE",
            f"127.0.0.1:{port} is already in use.",
            "Pick a different --web-port, or stop whatever is using that port.",
        )
    owner = docker_reserved_web_ports(run=run).get(port)
    if owner is not None:
        raise UserError(
            "PORT_IN_USE",
            f"127.0.0.1:{port} is reserved by the existing container {owner!r}, "
            "even though nothing is listening on it right now.",
            f"{owner!r} may still be in use -- removing it is not suggested here. "
            f"Pick a different --web-port instead; Docker keeps a stopped "
            "container's own published port reserved for it.",
        )


def find_free_web_port(start=8501, run=subprocess.run):
    """The first free 127.0.0.1 port at or after `start` -- used when the
    caller did not name one explicitly. Fetches every container's own
    reserved host port once, then probes a real socket bind per
    candidate, skipping both. Every environment now publishes a web port
    whether or not --web was passed (see create()), so this never raises
    PORT_IN_USE itself: that error is reserved for a port the user
    actually named -- running out of free ports in the whole range is a
    distinct, much rarer condition (NO_FREE_PORT)."""
    reserved = docker_reserved_web_ports(run=run)
    port = start
    while port <= 65535:
        if port not in reserved and port_binds(port):
            return port
        port += 1
    raise UserError(
        "NO_FREE_PORT",
        f"No free 127.0.0.1 port found starting at {start}.",
        "Free up a port in that range, or pass --web-port explicitly.",
    )


def check_prerequisites(run=subprocess.run):
    for tool in ("docker",):
        if shutil.which(tool) is None:
            raise UserError(
                "PREREQ_MISSING", f"Required executable not found: {tool}",
                "Install Docker Engine and Docker Compose v2.",
            )
    try:
        result = run(
            ["docker", "compose", "version"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not run 'docker compose version'.",
            "Install the Docker Compose v2 plugin.",
        ) from None
    if result.returncode:
        raise UserError(
            "PREREQ_MISSING", "'docker compose' is not available.",
            "Install the Docker Compose v2 plugin (docker compose version).",
        )
    try:
        result = run(
            ["docker", "info"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not reach the Docker daemon.",
            "Start Docker and make sure your user can run `docker info`.",
        ) from None
    if result.returncode:
        raise UserError(
            "PREREQ_MISSING", "The Docker daemon is not reachable.",
            "Start Docker and make sure your user can run `docker info`.",
        )


def container_exists(name, run=subprocess.run):
    try:
        result = run(
            ["docker", "ps", "-a", "--filter", f"name=^/{name}$", "--format", "{{.Names}}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not list Docker containers.",
            "Check that Docker is running and reachable.",
        ) from None
    if result.returncode:
        raise UserError(
            "PREREQ_MISSING", "`docker ps` failed.",
            "Check that Docker is running and reachable.",
        )
    return name in result.stdout.split()


def project_containers(project_name, run=subprocess.run):
    """Names of every container (stopped included) belonging to a Compose
    project, by its `com.docker.compose.project` label -- not by guessing a
    container name. A project can exist with no container named after it at
    all (e.g. a hand-edited `container_name:`), so this check is separate
    from container_exists()."""
    try:
        result = run(
            ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project_name}",
             "--format", "{{.Names}}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not list Docker containers.",
            "Check that Docker is running and reachable.",
        ) from None
    if result.returncode:
        raise UserError(
            "PREREQ_MISSING", "`docker ps` failed.",
            "Check that Docker is running and reachable.",
        )
    return [line for line in result.stdout.splitlines() if line]


def image_tag_for(name):
    return f"isolate-env-{name}-box"


def image_exists(name, run=subprocess.run):
    """True if the built image this environment's name would reuse already
    exists -- e.g. from an environment that was `docker compose down`'d
    (which does not remove images) but never deleted, possibly under a
    different base directory. A fresh build would otherwise start from, and
    silently inherit layers of, that leftover image instead of a clean one."""
    try:
        result = run(
            ["docker", "images", "-q", image_tag_for(name)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not list Docker images.",
            "Check that Docker is running and reachable.",
        ) from None
    if result.returncode:
        raise UserError(
            "PREREQ_MISSING", "`docker images` failed.",
            "Check that Docker is running and reachable.",
        )
    return bool(result.stdout.strip())


def project_networks(project_name, run=subprocess.run):
    """Names of every Docker network carrying this Compose project's label,
    by the same label project_containers() uses -- a project can leave a
    network behind even with no container of its own, if removal failed or
    was never attempted (e.g. `docker compose down` was never run)."""
    try:
        result = run(
            ["docker", "network", "ls", "--filter",
             f"label=com.docker.compose.project={project_name}", "--format", "{{.Name}}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise UserError(
            "PREREQ_MISSING", "Could not list Docker networks.",
            "Check that Docker is running and reachable.",
        ) from None
    if result.returncode:
        raise UserError(
            "PREREQ_MISSING", "`docker network ls` failed.",
            "Check that Docker is running and reachable.",
        )
    return [line for line in result.stdout.splitlines() if line]


PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")


def render(text, name, project_name, env_dir):
    """{{ENV_DIR}} is the plain absolute path, for display; {{ENV_DIR_Q}} is
    the same path through shlex.quote(), for pasting straight into a shell
    command (bash and zsh parse this quoting form identically), so the
    generated README's commands work as-is even when the environment lives
    under a base directory whose path has spaces or quote characters.

    Substitutes every placeholder in one re.sub() pass rather than chained
    .replace() calls: re.sub() scans the *original* text once and never
    rescans a replacement value it has just inserted, so a base directory
    whose name literally contains "{{ENV_DIR}}" or another placeholder (a
    value, not a template token) renders exactly, instead of that value's
    own "{{...}}" substring being expanded a second time."""
    values = {
        "NAME": name,
        "PROJECT_NAME": project_name,
        "ENV_DIR": str(env_dir),
        "ENV_DIR_Q": shlex.quote(str(env_dir)),
    }
    return PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text)


def write_env_dir(env_dir, name, project_name, extra_apt_packages, web_port, ttyd_credential):
    """Create env_dir and its fixed contents. Refuses to touch an env_dir
    that already exists, even though callers also check this first.

    WEB_PORT and TTYD_CREDENTIAL are always written, whether or not --web
    was passed -- the port is published at creation either way (Docker
    cannot add a published port to a running container later), and the
    credential is what create() feeds the container's own
    `isolate-env-web init` over stdin right after this, so `isolate-env-web
    on` never needs it again."""
    if env_dir.exists():
        raise FileExistsError(f"{env_dir} already exists")
    data_dir = env_dir / "data"
    home_dir = data_dir / "home"
    work_dir = env_dir / "work"
    home_dir.mkdir(parents=True)
    work_dir.mkdir(parents=True)
    if os.name == "posix":
        os.chmod(data_dir, 0o700)

    for filename in FIXED_FILES:
        shutil.copyfile(TEMPLATES_DIR / filename, env_dir / filename)
    for filename in NAMED_FILES:
        text = (TEMPLATES_DIR / filename).read_text(encoding="utf-8")
        (env_dir / filename).write_text(render(text, name, project_name, env_dir), encoding="utf-8")
    for source_name, dest_name in PLAIN_COPIES.items():
        shutil.copyfile(TEMPLATES_DIR / source_name, env_dir / dest_name)

    env_lines = [
        f"EXTRA_APT_PACKAGES={extra_apt_packages}",
        f"WEB_PORT={web_port}",
        f"TTYD_CREDENTIAL={ttyd_credential}",
    ]
    write_private_file(env_dir / ".env", "\n".join(env_lines) + "\n")


def write_private_file(path, text):
    """Creates path mode 0600 from the moment it exists -- never briefly at
    a wider mode before a later chmod. os.open()'s mode is only ever
    narrowed by umask, never widened, so this is 0600 or stricter on any
    POSIX umask. On Windows the mode argument is a no-op, same as chmod
    would be."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
    except BaseException:
        os.unlink(path)
        raise


# Variables a host shell may have exported that would silently outrank this
# environment's own .env, because Compose always prefers an inherited shell
# variable over the same-named one in .env: every COMPOSE_* variable
# (COMPOSE_PROJECT_NAME most dangerously -- it can point `docker compose
# build`/`up` at a completely different project), plus the two variables
# compose.yaml interpolates itself (EXTRA_APT_PACKAGES, WEB_PORT). Confirmed
# by a real run with a harmless other Compose project: without stripping
# these, an exported COMPOSE_FILE pointed `docker compose` at that other
# project's file instead of this environment's own, from inside this
# environment's own directory. TTYD_CREDENTIAL is not interpolated by
# compose.yaml at all -- the web link's password never travels through
# Compose or the container's environment, only over stdin into `isolate-env-
# web init` (see init_web_auth() below) -- so there is nothing to strip it
# from. DOCKER_* (DOCKER_HOST, DOCKER_CONTEXT, ...) and anything else the
# caller's shell set are deliberately left untouched.
def compose_subprocess_env():
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("COMPOSE_") or key in ("EXTRA_APT_PACKAGES", "WEB_PORT"):
            del env[key]
    return env


def docker_compose(env_dir, project_name, args, timeout, run=subprocess.run):
    """Runs with cwd=env_dir and `-p project_name`, no -f flags: there is
    only one compose file (compose.yaml), found by `docker compose`
    automatically from the working directory; the web link's on/off state
    is controlled afterwards, inside the running container, by
    `isolate-env-web`, not by which compose file is read. `-p` is passed
    explicitly, not left to Compose's own default (the containing folder's
    name, here, since compose.yaml's own `name:` line only applies when no
    -p/-f/env override exists) -- confirmed for real that `-p` outranks even
    a foreign COMPOSE_PROJECT_NAME set in .env, so this command can only
    ever target this environment's own project, never whatever `.env` or
    the caller's shell happens to say, as long as the caller's own shell
    hasn't exported a same-named variable that would outrank it, which
    compose_subprocess_env() strips."""
    try:
        return run(
            ["docker", "compose", "-p", project_name, *args], cwd=str(env_dir),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
            env=compose_subprocess_env(),
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, "", "timed out")


def retry_hint(env_dir, project_name):
    quoted = shlex.quote(str(env_dir))
    return (
        f"cd {quoted} && docker compose -p {project_name} build --pull --no-cache "
        f"&& docker compose -p {project_name} up -d"
    )


def redact(text, secret):
    return text.replace(secret, "[REDACTED]") if secret else text


def report_compose_failure(step, result, ttyd_credential):
    """Prints the real, bounded output to stderr (never stdout, which must
    stay exactly one JSON object) and returns a short tail safe to put in
    the JSON error's hint. The ttyd credential, if any, is scrubbed from
    both -- `docker compose up` carries it in the box service's
    environment, and a failure could in principle echo it back."""
    combined = redact((result.stdout or "") + (result.stderr or ""), ttyd_credential)
    print(f"--- {step} failed; full output below ---", file=sys.stderr)
    print(combined, file=sys.stderr, flush=True)
    tail = combined.strip()[-OUTPUT_TAIL_CHARS:]
    return tail


def build_and_start(env_dir, project_name, ttyd_credential=None, run=subprocess.run):
    build = docker_compose(env_dir, project_name, ["build"], 900, run=run)
    if build.returncode:
        tail = report_compose_failure("docker compose build", build, ttyd_credential)
        raise UserError(
            "BUILD_FAILED",
            "`docker compose build` failed; see stderr for the full output.",
            f"Retry: {retry_hint(env_dir, project_name)}\n\nLast output:\n{tail}",
        )
    up = docker_compose(env_dir, project_name, ["up", "-d"], 180, run=run)
    if up.returncode:
        tail = report_compose_failure("docker compose up -d", up, ttyd_credential)
        raise UserError(
            "START_FAILED",
            "`docker compose up -d` failed; see stderr for the full output.",
            f"Retry: {retry_hint(env_dir, project_name)}\n\nLast output:\n{tail}",
        )


def exec_in(name, argv, run=subprocess.run, timeout=30):
    try:
        return run(
            ["docker", "exec", name, *argv], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(argv, 1, "", "exec failed")


def check_bind_mounts(name, env_dir, project_name, run=subprocess.run):
    """Has the container user create a file in each bind mount, then checks
    that it appears on this machine owned by the current user. Catches a
    setup that does not map ownership, or a remote Docker daemon."""
    for container_dir, host_dir in (
        ("/home/node", env_dir / "data" / "home"),
        ("/work", env_dir / "work"),
    ):
        filename = f".isolate-env-check-{secrets.token_hex(8)}"
        host_file = host_dir / filename
        problem = None
        try:
            if exec_in(name, ["touch", f"{container_dir}/{filename}"], run=run).returncode:
                problem = "the container user cannot write to it"
            elif not host_file.exists():
                problem = "a file written there does not appear on this machine"
            elif host_file.stat().st_uid != os.getuid():
                problem = "a file written there is not owned by you on this machine"
        finally:
            host_file.unlink(missing_ok=True)
        if problem:
            raise UserError(
                "MOUNT_CHECK_FAILED",
                f"{host_dir} is not usable as {container_dir} in the container: {problem}.",
                "Check that Docker runs on this machine (not a remote context) and "
                "that its file sharing includes this folder. The container keeps "
                f"running; nothing was deleted. Retry: {retry_hint(env_dir, project_name)}",
            )


def verify_tools(name, env_dir, project_name, run=subprocess.run):
    checks = {
        "claude": ["claude", "--version"],
        "codex": ["codex", "--version"],
        "agy": ["agy", "--version"],
        "herdr": ["herdr", "--version"],
        "tmux": ["tmux", "-V"],
    }
    versions = {}
    for tool, argv in checks.items():
        result = exec_in(name, argv, run=run)
        if result.returncode:
            raise UserError(
                "VERIFY_FAILED",
                f"`docker exec {name} {' '.join(argv)}` failed inside the container.",
                "The container keeps running; data was not touched. Retry: "
                f"{retry_hint(env_dir, project_name)}",
            )
        versions[tool] = result.stdout.strip()
    return versions


def exec_with_stdin(name, argv, input_text, run=subprocess.run, timeout=30):
    """Like exec_in(), but feeds input_text to the exec'd process over
    stdin instead of /dev/null -- used only to hand the web link's
    plaintext password to `isolate-env-web init` inside the container,
    which never otherwise appears in that process's own argv, in this
    script's argv, or anywhere Docker records."""
    try:
        return run(
            ["docker", "exec", "-i", name, *argv], input=input_text,
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(argv, 1, "", "exec failed")


def init_web_auth(name, ttyd_credential, run=subprocess.run):
    """Computes the web link's salted password hash inside the container
    (over stdin, never as an argument) and stores it under the bind-mounted
    home directory -- done once per environment, whether or not --web was
    passed, so `isolate-env-web on` can be run later without the password
    ever needing to be typed or read again."""
    result = exec_with_stdin(name, ["isolate-env-web", "init"], ttyd_credential + "\n", run=run)
    if result.returncode:
        raise UserError(
            "WEB_INIT_FAILED",
            "Could not initialize the web link's password inside the container.",
            "The container keeps running; nothing else was touched. Output: "
            + redact((result.stdout or "") + (result.stderr or ""), ttyd_credential),
        )


def start_web_link(name, run=subprocess.run):
    """Turns the web link on right after `create --web`, the same way the
    user would later with `docker exec <name> isolate-env-web on`."""
    result = exec_in(name, ["isolate-env-web", "on"], run=run, timeout=30)
    if result.returncode:
        raise UserError(
            "WEB_START_FAILED",
            "`docker exec <name> isolate-env-web on` failed to turn the web link on.",
            f"The container and the environment it created keep running; retry: "
            f"docker exec {name} isolate-env-web on\n\nOutput:\n"
            f"{(result.stdout or '') + (result.stderr or '')}",
        )


def image_size(name, run=subprocess.run):
    try:
        inspect = run(
            ["docker", "inspect", name, "--format", "{{.Image}}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
        if inspect.returncode:
            return None
        image_id = inspect.stdout.strip()
        size = run(
            ["docker", "image", "inspect", image_id, "--format", "{{.Size}}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
        if size.returncode:
            return None
        return int(size.stdout.strip())
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def generate_ttyd_credential():
    """The web link's plaintext password -- just the password, not
    "user:password": the username is the fixed string "agent" (baked into
    both the generated README and isolate-env-web's own htpasswd line), so
    nothing here needs to carry it."""
    return secrets.token_urlsafe(18)


def create(args, run=subprocess.run):
    name = validate_name(args.name)
    extra_apt_packages = validate_packages(args.extra_apt_packages)
    if args.web_port is not None and not 1 <= args.web_port <= 65535:
        raise UserError(
            "INVALID_PORT", f"Invalid --web-port {args.web_port!r}.",
            "Use a TCP port between 1 and 65535.",
        )
    base_dir = base_dir_for(args.base_dir)
    check_base_dir_is_docker_safe(base_dir)

    check_host_uid()
    check_prerequisites(run=run)

    env_dir = base_dir / name
    project_name = f"isolate-env-{name}"
    if env_dir.exists():
        raise UserError(
            "ALREADY_EXISTS", f"{env_dir} already exists.",
            "Choose a different name, or remove that folder yourself if it "
            "is unused -- this skill never deletes existing data.",
        )
    if container_exists(name, run=run):
        raise UserError(
            "ALREADY_EXISTS", f"A Docker container named {name!r} already exists.",
            "Choose a different name, or remove the existing container "
            f"yourself first (docker rm -f {name}).",
        )
    existing_project = project_containers(project_name, run=run)
    leftover_image = image_exists(name, run=run)
    leftover_networks = project_networks(project_name, run=run)
    if existing_project or leftover_image or leftover_networks:
        found, removal = [], []
        if existing_project:
            found.append(f"container(s) {', '.join(existing_project)}")
            removal.append(f"docker rm -f {' '.join(existing_project)}")
        if leftover_image:
            found.append(f"image {image_tag_for(name)!r}")
            removal.append(f"docker rmi {image_tag_for(name)}")
        if leftover_networks:
            found.append(f"network(s) {', '.join(leftover_networks)}")
            removal.append(f"docker network rm {' '.join(leftover_networks)}")
        raise UserError(
            "ALREADY_EXISTS",
            f"A Compose project named {project_name!r} already has leftovers "
            f"from a previous environment, even though no folder or "
            f"container is named {name!r} here: {'; '.join(found)}.",
            "These may belong to an environment that still exists under a "
            "different base directory and was only `docker compose down`'d "
            "there -- down does not remove the image, so it would look "
            "deleted but isn't. Only remove them yourself if you are sure "
            "they are unused: " + "; ".join(removal) + ". (Deleting an "
            "environment for good needs `docker compose down --rmi local` "
            "before removing its folder, or recreating the same name hits "
            "this same error.)",
        )
    check_disk_space(base_dir, run=run)

    # Every environment publishes one host port on 127.0.0.1, whether or
    # not --web was passed: Docker cannot add a published port to a
    # running container, so it has to be chosen now, fixed in .env, and
    # never need the container recreated just to turn the link on or off
    # later. An explicit --web-port must be free now or this fails;
    # without one, the next free port starting at 8501 is picked silently.
    if args.web_port is not None:
        check_port_available(args.web_port, run=run)
        web_port = args.web_port
    else:
        web_port = find_free_web_port(run=run)

    ttyd_credential = generate_ttyd_credential()
    base_dir.mkdir(parents=True, exist_ok=True)
    write_env_dir(env_dir, name, project_name, extra_apt_packages, web_port, ttyd_credential)

    build_and_start(env_dir, project_name, ttyd_credential=ttyd_credential, run=run)
    if os.name == "posix" and not host_ids_match_image():
        check_bind_mounts(name, env_dir, project_name, run=run)
    versions = verify_tools(name, env_dir, project_name, run=run)
    size = image_size(name, run=run)

    # Computes the password's salted hash inside the container (over
    # stdin) regardless of --web, so `isolate-env-web on` works later
    # without the password ever needing to be read again.
    init_web_auth(name, ttyd_credential, run=run)
    web_on = False
    if args.web:
        start_web_link(name, run=run)
        web_on = True

    return {
        "ok": True,
        "name": name,
        "env_dir": str(env_dir),
        "project_name": project_name,
        "entry_command": f"docker exec -it {name} herdr",
        "versions": versions,
        "image_size_bytes": size,
        "web": {
            "port": web_port,
            "on": web_on,
            "url": f"http://127.0.0.1:{web_port}",
            "credential_file": str(env_dir / ".env"),
        },
    }


class JsonArgumentParser(argparse.ArgumentParser):
    """Argparse normally prints usage text to stderr and exits 2 on any
    parse error (missing argument, bad --web-port value, ...), which breaks
    the "exactly one JSON object on stdout" contract every other failure
    path here honors. Subparsers created via add_subparsers() default to
    this same class, so overriding error() here covers both the top-level
    and the 'create' parser. --help/-h is unaffected: it calls exit(),
    never error()."""

    def error(self, message):
        print(json.dumps(fail("BAD_ARGS", message)))
        sys.exit(1)


def main(argv=None):
    parser = JsonArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)

    create_parser = sub.add_parser("create", help="Create and start a new isolated environment")
    create_parser.add_argument("name", help="Environment name: lowercase letters, digits, hyphens")
    create_parser.add_argument(
        "--base-dir", default=None,
        help="Parent directory for environments (default: the current working "
             "directory, or $ISOLATE_ENV_BASE_DIR)",
    )
    create_parser.add_argument(
        "--extra-apt-packages", default=None,
        help="Space-separated extra Debian package names to install in the image",
    )
    create_parser.add_argument(
        "--web", action="store_true",
        help="Turn the web link on now (127.0.0.1 only, password-protected); "
             "its port is reserved either way and it can be turned on later "
             "with `docker exec <name> isolate-env-web on`",
    )
    create_parser.add_argument(
        "--web-port", type=int, default=None,
        help="Host port for the web link, 127.0.0.1 only (default: the first "
             "free port starting at 8501); must be free now if given explicitly",
    )

    args = parser.parse_args(argv)
    try:
        if args.action == "create":
            result = create(args)
        else:  # pragma: no cover - argparse enforces this
            raise UserError("BAD_ARGS", f"Unknown action {args.action!r}")
    except UserError as error:
        print(json.dumps(fail(error.code, error.message, error.hint)))
        return 1
    except Exception as error:  # noqa: BLE001 - stdout must still be exactly one JSON object
        traceback.print_exc(file=sys.stderr)
        print(json.dumps(fail(
            "INTERNAL_ERROR", f"Unexpected {type(error).__name__}: {error}",
            "This is likely a bug in the skill itself, not your input; see stderr "
            "for the traceback. The environment folder, if one was created, was "
            "not deleted.",
        )))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
