"""Docker integration tests for the server-auto-upgrade remote agent.

Skipped unless both Docker is available and SAU_DOCKER_TESTS=1 is set, since
these pull real distro images and run apt-get for real. Runs the agent
directly inside each container as root over `docker exec -i <c> bash -s`, so
no ssh is involved.

    SAU_DOCKER_TESTS=1 python3 -B -m unittest discover -s scripts/tests -v
"""
import base64
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote_to_bytes

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import importlib

sau = importlib.import_module("server-auto-upgrade")

AGENT_PATH = Path(__file__).resolve().parent.parent / "remote" / "sau-agent.sh"
DNF5_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "dnf5_automatic"

DOCKER_AVAILABLE = shutil.which("docker") is not None
RUN_DOCKER_TESTS = os.environ.get("SAU_DOCKER_TESTS") == "1"

SKIP_REASON = None
if not DOCKER_AVAILABLE:
    SKIP_REASON = "docker is not installed"
elif not RUN_DOCKER_TESTS:
    SKIP_REASON = "set SAU_DOCKER_TESTS=1 to run"

OWNED_PATHS = [
    "/etc/apt/apt.conf.d/20auto-upgrades",
    "/etc/apt/apt.conf.d/52unattended-upgrades-local",
    "/etc/systemd/system/apt-daily-upgrade.timer.d/override.conf",
    "/etc/needrestart/conf.d/50-server-auto-upgrade.conf",
]


def b64(items):
    return base64.b64encode("\n".join(items).encode()).decode()


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], capture_output=True, timeout=kwargs.pop("timeout", 60), **kwargs)


def image_pullable(image):
    pulled = docker("image", "inspect", image)
    if pulled.returncode == 0:
        return True
    pull = docker("pull", image, timeout=600)
    return pull.returncode == 0


def run_agent(container, env, timeout=600, user=None):
    preamble = "".join(f"export {k}={v!s}\n" for k, v in env.items())
    agent_src = AGENT_PATH.read_text()
    payload = (preamble + agent_src).encode()
    cmd = ["docker", "exec", "-i"]
    if user:
        cmd += ["-u", user]
    cmd += [container, "bash", "-s"]
    proc = subprocess.run(
        cmd,
        input=payload,
        capture_output=True,
        timeout=timeout,
    )
    lines = [l for l in proc.stdout.decode(errors="replace").splitlines() if l.strip()]
    for line in reversed(lines):
        try:
            return json.loads(line), proc
        except ValueError:
            continue
    return None, proc


def run_mail_setup(container, env, secret, timeout=600, user=None, preexported=None):
    """Mirrors what the local CLI does for `mail-setup`: the secret arrives
    as the first stdin line, consumed by MAIL_SETUP_REMOTE_CMD's own `read`
    and handed to the agent on file descriptor 3 (never an environment
    variable) before the agent script starts parsing its own stdin - see
    that constant's comment in server-auto-upgrade.py. `docker exec`
    stands in for ssh; no ssh is involved anywhere in this suite.

    `preexported`: extra `NAME=VALUE` pairs passed via `docker exec -e`,
    which docker sets directly in the started bash process's own initial
    environment - exactly like a variable already exported by a remote
    login shell's profile, PAM, or SSH environment forwarding. Used to
    regression-test that `k`/`SAU_SECRET_CAPTURED`/`SECRET` being
    pre-exported under those names can't carry the key into this
    process's environment (see test_inherited_export_attribute...)."""
    preamble = "".join(f"export {k}={v!s}\n" for k, v in env.items())
    agent_src = AGENT_PATH.read_text()
    secret_b64 = base64.b64encode(secret.encode()).decode()
    payload = (secret_b64 + "\n" + preamble + agent_src).encode()
    cmd = ["docker", "exec", "-i"]
    if user:
        cmd += ["-u", user]
    for name, value in (preexported or {}).items():
        cmd += ["-e", f"{name}={value}"]
    cmd += [container, "bash", "-c", sau.MAIL_SETUP_REMOTE_CMD]
    proc = subprocess.run(cmd, input=payload, capture_output=True, timeout=timeout)
    lines = [l for l in proc.stdout.decode(errors="replace").splitlines() if l.strip()]
    for line in reversed(lines):
        try:
            return json.loads(line), proc
        except ValueError:
            continue
    return None, proc


def container_gateway(container):
    proc = docker(
        "inspect", container, "--format", '{{(index .NetworkSettings.Networks "bridge").Gateway}}'
    )
    return proc.stdout.decode().strip()


def scan_ps_during(container, fn):
    """Runs fn() while continuously polling `docker exec <container> ps -eo
    args` on a background thread, as fast as the docker CLI round-trip
    allows. Returns (fn()'s return value, set of every distinct ps snapshot
    seen) so a test can assert a secret never showed up in any of them."""
    snapshots = set()
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            proc = docker("exec", container, "ps", "-eo", "args")
            snapshots.add(proc.stdout.decode(errors="replace"))

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    try:
        result = fn()
    finally:
        stop.set()
        thread.join(timeout=5)
    return result, snapshots


def scan_proc_during(container, fn, needles):
    """Runs fn() while continuously scanning every /proc/<pid>/environ and
    /proc/<pid>/cmdline inside the container for any of `needles` (the
    secret, in whatever forms it might appear), on a background thread
    polling as fast as the docker CLI round-trip allows. Returns (fn()'s
    return value, list of needles actually seen) so a test can assert the
    list comes back empty."""
    hits = []
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            proc = docker(
                "exec",
                container,
                "sh",
                "-c",
                "for f in /proc/[0-9]*/environ /proc/[0-9]*/cmdline; do "
                "tr '\\0' '\\n' <\"$f\" 2>/dev/null; done",
            )
            text = proc.stdout.decode(errors="replace")
            for needle in needles:
                if needle in text and needle not in hits:
                    hits.append(needle)

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    try:
        result = fn()
    finally:
        stop.set()
        thread.join(timeout=5)
    return result, hits


class FakeSMTPServer:
    """A minimal SMTP server for the Docker tests: accepts EHLO, AUTH LOGIN
    and AUTH PLAIN (the password is read to keep the protocol moving but
    never stored - this fixture must not become a second place a secret
    could leak from), MAIL FROM, RCPT TO and DATA, and records each
    completed transaction. Stands in for Resend so these tests never touch
    the real service or a real API key.

    `reject_auth_echo=True` switches to a different fixture mode: instead
    of accepting auth, it rejects it with a 535 response that echoes the
    submitted password back in the error text, in three different forms
    (raw, its own base64 re-encoding, and the raw AUTH PLAIN token) -
    simulating a misbehaving or malicious SMTP server, which msmtp then
    reports verbatim via "server message: ...". This is the test surface
    proving MAIL_SEND_FAILED's fixed diagnostic never passes server text
    through at all, rather than trying (and failing) to redact it."""

    def __init__(self, reject_auth_echo=False):
        self.reject_auth_echo = reject_auth_echo
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(5)
        self.transactions = []
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        self.sock.settimeout(1.0)
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(10)
            f = conn.makefile("rwb")

            def send(line):
                f.write((line + "\r\n").encode())
                f.flush()

            def readline():
                return f.readline().decode(errors="replace").rstrip("\r\n")

            send("220 fake.smtp ESMTP")
            mail_from = None
            rcpt_to = []
            data_lines = []
            auth_user = None
            while True:
                line = readline()
                if line == "":
                    break
                upper = line.upper()
                if upper.startswith("EHLO") or upper.startswith("HELO"):
                    send("250-fake.smtp")
                    send("250 AUTH LOGIN PLAIN")
                elif upper.startswith("AUTH LOGIN"):
                    send("334 VXNlcm5hbWU6")
                    user_b64 = readline()
                    try:
                        auth_user = base64.b64decode(user_b64).decode(errors="replace")
                    except Exception:
                        auth_user = None
                    send("334 UGFzc3dvcmQ6")
                    pass_b64 = readline()
                    if self.reject_auth_echo:
                        password = base64.b64decode(pass_b64).decode(errors="replace")
                        send(f"535 Authentication failed for user with password {password}")
                    else:
                        send("235 Authentication successful")  # password discarded, never kept
                elif upper.startswith("AUTH PLAIN"):
                    parts = line.split(" ", 2)
                    payload = parts[2] if len(parts) > 2 else None
                    if payload is None:
                        send("334 ")
                        payload = readline()
                    password = None
                    try:
                        decoded = base64.b64decode(payload).decode(errors="replace")
                        pieces = decoded.split("\x00")
                        auth_user = pieces[1]
                        password = pieces[2]
                    except Exception:
                        auth_user = None
                    if self.reject_auth_echo and password is not None:
                        # Echoes the raw key, its own base64 re-encoding,
                        # AND the raw AUTH PLAIN token (base64 of
                        # \0resend\0<key>) - three different encodings a
                        # misbehaving/malicious server could put a
                        # submitted credential into, none of which a
                        # literal-substring redactor keyed on the plain
                        # password value alone would catch in every form.
                        key_b64 = base64.b64encode(password.encode()).decode()
                        send(
                            f"535 Auth failed raw={password} b64key={key_b64} authtoken={payload}"
                        )
                    else:
                        send("235 Authentication successful")
                elif upper.startswith("MAIL FROM"):
                    mail_from = line.split(":", 1)[1].strip().strip("<>")
                    send("250 OK")
                elif upper.startswith("RCPT TO"):
                    rcpt_to.append(line.split(":", 1)[1].strip().strip("<>"))
                    send("250 OK")
                elif upper.startswith("DATA"):
                    send("354 End data with <CR><LF>.<CR><LF>")
                    while True:
                        dline = readline()
                        if dline == ".":
                            break
                        data_lines.append(dline)
                    send("250 OK")
                    self.transactions.append(
                        {
                            "mail_from": mail_from,
                            "rcpt_to": list(rcpt_to),
                            "data": "\n".join(data_lines),
                            "auth_user": auth_user,
                        }
                    )
                    mail_from, rcpt_to, data_lines = None, [], []
                elif upper.startswith("QUIT"):
                    send("221 Bye")
                    break
                else:
                    send("250 OK")
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def stop(self):
        self._stop = True
        try:
            self.sock.close()
        except Exception:
            pass


class FakeTelegramServer:
    """A minimal HTTP sink standing in for api.telegram.org's `sendMessage`
    endpoint: accepts the POST, records the decoded form fields (chat_id,
    text), and replies with a configurable status/body - default a
    Bot-API-shaped success, settable to a Bot-API-shaped error to exercise
    TELEGRAM_SEND_FAILED. Reachable from the container through the docker
    bridge gateway via SAU_TG_API_BASE (a SAU_TEST_MODE-only override - see
    telegram_api_base() in sau-agent.sh); the real Telegram API is never
    contacted by anything in this suite."""

    def __init__(self):
        self.requests = []
        self.response = (200, b'{"ok":true,"result":{"message_id":1}}')
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                fields = parse_qs(body.decode(errors="replace"))
                # Recovers the "text" field's exact percent-decoded bytes
                # without going through a lossy str decode first (unlike
                # `fields` above), so a test can assert curl's own
                # data-urlencode payload is valid UTF-8 byte-for-byte -
                # catching a truncation that landed mid-multi-byte-sequence,
                # which `errors="replace"` would otherwise silently paper
                # over with a replacement character.
                text_raw_bytes = None
                for part in body.split(b"&"):
                    if part.startswith(b"text="):
                        # application/x-www-form-urlencoded (what curl's
                        # data-urlencode produces) encodes a space as "+",
                        # which unquote_to_bytes alone does not translate
                        # back (that's unquote_plus's job, but it has no
                        # bytes-level equivalent) - done manually here,
                        # before the percent-decoding, to recover the
                        # original bytes exactly.
                        text_raw_bytes = unquote_to_bytes(
                            part[len(b"text=") :].replace(b"+", b" ")
                        )
                        break
                outer.requests.append(
                    {
                        "path": self.path,
                        "chat_id": fields.get("chat_id", [None])[0],
                        "text": fields.get("text", [None])[0],
                        "text_raw_bytes": text_raw_bytes,
                    }
                )
                status, resp_body = outer.response
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)

            def log_message(self, *args, **kwargs):
                pass

        self.server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def start_container(image, containers_registry, timeout=120):
    if not image_pullable(image):
        raise unittest.SkipTest(f"could not pull {image}; reporting explicitly instead of silently skipping")
    name = f"sau-test-{uuid.uuid4().hex[:10]}"
    proc = docker("run", "-d", "--name", name, image, "sleep", "3600", timeout=timeout)
    if proc.returncode != 0:
        raise AssertionError(f"failed to start container for {image}: {proc.stderr.decode(errors='replace')}")
    containers_registry.append(name)
    docker("exec", name, "sh", "-c", "apt-get update -qq", timeout=300)
    return name


def apt_conf_d_hashes(container):
    proc = docker(
        "exec",
        container,
        "sh",
        "-c",
        "find /etc/apt/apt.conf.d -type f -exec sha256sum {} + | sort",
    )
    return proc.stdout


def snapshot_owned_paths(container, paths=OWNED_PATHS):
    """Returns {path: bytes_or_None} - None means the path does not exist."""
    snap = {}
    for path in paths:
        exists = docker("exec", container, "test", "-e", path)
        if exists.returncode == 0:
            snap[path] = docker("exec", container, "cat", path).stdout
        else:
            snap[path] = None
    return snap


@unittest.skipUnless(DOCKER_AVAILABLE and RUN_DOCKER_TESTS, SKIP_REASON or "")
class UbuntuIntegrationTests(unittest.TestCase):
    containers = []

    @classmethod
    def tearDownClass(cls):
        for name in cls.containers:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)

    def _start_container(self, image):
        if not image_pullable(image):
            self.skipTest(f"could not pull {image}; reporting explicitly instead of silently skipping")
        name = f"sau-test-{uuid.uuid4().hex[:10]}"
        proc = docker("run", "-d", "--name", name, image, "sleep", "3600", timeout=120)
        if proc.returncode != 0:
            self.fail(f"failed to start container for {image}: {proc.stderr.decode(errors='replace')}")
        self.__class__.containers.append(name)
        self.addCleanup(lambda: subprocess.run(["docker", "rm", "-f", name], capture_output=True))
        docker("exec", name, "sh", "-c", "apt-get update -qq", timeout=300)
        return name

    def _assert_lifecycle(self, image, needrestart_supported):
        container = self._start_container(image)

        # Fix #8: snapshot every owned path - most absent on a fresh image -
        # BEFORE apply, so rollback can be checked for true byte-for-byte
        # restoration (or correct re-absence), not just "the two files we
        # happened to touch in this test".
        baseline = snapshot_owned_paths(container)
        self.assertTrue(all(v is None for v in baseline.values()), baseline)

        before = apt_conf_d_hashes(container)
        result, proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        after = apt_conf_d_hashes(container)
        self.assertEqual(before, after, "check must not write any files")

        # Exercises every owned-file branch (timer override + needrestart,
        # the latter only effective on 24.04/26.04) and a blacklist entry
        # that must survive apt-config's own parser (fix #1), plus a mail
        # address with no MTA installed on a bare image (fix #6b).
        apply_env = {
            "SAU_ACTION": "apply",
            "SAU_UPGRADE_TIME": "04:00",
            "SAU_NEEDRESTART": "list",
            "SAU_BLACKLIST_B64": b64(["sau-test-pkg$"]),
            "SAU_MAIL": "admin@example.com",
        }
        result, proc = run_agent(container, apply_env)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])

        # Fix #6b: no MTA on a bare image -> NO_MTA warning, not silence.
        self.assertTrue(
            any("NO_MTA" in w for w in result["warnings"]), result["warnings"]
        )

        # Fix #1 (Docker-side): apt-config itself must parse the rendered
        # file cleanly and show our blacklist entry verbatim - proof the
        # rendered quoting is not just locally well-formed but accepted by
        # the real apt.conf parser.
        dump = docker("exec", container, "apt-config", "dump")
        self.assertEqual(dump.returncode, 0, dump.stderr.decode(errors="replace"))
        self.assertIn(b'"sau-test-pkg$"', dump.stdout)
        self.assertIn(b"Unattended-Upgrade::SyslogEnable", dump.stdout)

        # Fix #2/#3: verification must have actually run (not been lost in
        # a subshell) and found the settings it just wrote.
        self.assertEqual(result["verify"]["apt_config_missing"], [])
        self.assertEqual(result["verify"]["dry_run_upgrade"]["ok"], True)
        # These containers have no systemd (PID 1 is `sleep`), so timer
        # enablement must stay "unknown" plus a warning, never a hard
        # failure - the documented container path from fix #3.
        self.assertEqual(result["verify"]["timers"]["enabled"]["apt_daily"], "unknown")
        self.assertTrue(any("systemd" in w for w in result["warnings"]), result["warnings"])

        pkg_check = docker("exec", container, "dpkg-query", "-W", "-f=${Status}", "unattended-upgrades")
        self.assertIn(b"install ok installed", pkg_check.stdout)

        timer_exists = docker("exec", container, "test", "-e", OWNED_PATHS[2])
        self.assertEqual(timer_exists.returncode, 0, "timer override should have been written")

        needrestart_exists = docker("exec", container, "test", "-e", OWNED_PATHS[3])
        if needrestart_supported:
            self.assertEqual(needrestart_exists.returncode, 0, "needrestart conf should have been written")
        else:
            self.assertNotEqual(needrestart_exists.returncode, 0, "needrestart conf must not render on this OS")

        dry_run = docker("exec", container, "unattended-upgrade", "--dry-run")
        self.assertEqual(dry_run.returncode, 0, dry_run.stderr.decode(errors="replace"))

        result2, proc2 = run_agent(container, apply_env)
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"], "second apply must be a no-op")

        result3, proc3 = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)

        # Fix #8: every owned path must be back to its pre-apply state,
        # byte-for-byte where it existed, and absent where it did not.
        after_rollback = snapshot_owned_paths(container)
        self.assertEqual(after_rollback, baseline)

    def test_ubuntu_2204(self):
        self._assert_lifecycle("ubuntu:22.04", needrestart_supported=False)

    def test_ubuntu_2404(self):
        self._assert_lifecycle("ubuntu:24.04", needrestart_supported=True)

    def test_ubuntu_2604(self):
        self._assert_lifecycle("ubuntu:26.04", needrestart_supported=True)

    def test_rollback_as_non_root_sudo_user(self):
        # Regression for: backup dirs are created root-owned 0700 under
        # check_privilege()'s SUDO_CMD. On the passwordless-sudo (non-root)
        # path, rollback used to read/stat that tree directly as the
        # unprivileged shell and failed closed with a bogus NO_BACKUP (or
        # another failure) even though a backup genuinely existed.
        container = self._start_container("ubuntu:22.04")
        install = docker("exec", container, "sh", "-c", "apt-get install -y sudo >/dev/null 2>&1")
        self.assertEqual(install.returncode, 0, "could not install sudo in the container")

        username = "sauuser"
        useradd = docker("exec", container, "useradd", "-m", "-s", "/bin/bash", username)
        self.assertEqual(useradd.returncode, 0, useradd.stderr.decode(errors="replace"))
        sudoers = docker(
            "exec",
            container,
            "sh",
            "-c",
            f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/{username} "
            f"&& chmod 0440 /etc/sudoers.d/{username}",
        )
        self.assertEqual(sudoers.returncode, 0, sudoers.stderr.decode(errors="replace"))

        result, proc = run_agent(container, {"SAU_ACTION": "check"}, user=username)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)

        result, proc = run_agent(container, {"SAU_ACTION": "apply"}, user=username)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])

        # The backup dir is created explicitly at 0700 (mkdir -m 0700), not
        # left to whatever mode mkdir's default minus umask happens to
        # produce, since it's root-owned and must stay unreadable to this
        # unprivileged user except through the sudo wrapper.
        backup_dir = docker(
            "exec", container, "find", "/var/backups/server-auto-upgrade", "-mindepth", "1", "-maxdepth", "1", "-type", "d"
        ).stdout.decode().strip()
        self.assertTrue(backup_dir, "expected a backup directory to exist after apply")
        backup_mode = docker("exec", container, "stat", "-c", "%a", backup_dir).stdout.strip()
        self.assertEqual(backup_mode, b"700")

        result2, proc2 = run_agent(container, {"SAU_ACTION": "apply"}, user=username)
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"])

        result3, proc3 = run_agent(container, {"SAU_ACTION": "rollback"}, user=username)
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)

        exists = docker("exec", container, "test", "-e", OWNED_PATHS[0])
        self.assertNotEqual(exists.returncode, 0, "20auto-upgrades should have been removed by rollback")

    def test_rollback_picks_most_recent_backup_after_rapid_applies(self):
        # Regression for: mktemp -d's random suffix doesn't sort by creation
        # order, so two applies landing in the same wall-clock second could
        # make rollback restore the OLDER backup instead of the newer one.
        container = self._start_container("ubuntu:22.04")

        result1, proc1 = run_agent(
            container, {"SAU_ACTION": "apply", "SAU_BLACKLIST_B64": b64(["first-pkg$"])}
        )
        self.assertIsNotNone(result1, proc1.stderr.decode(errors="replace"))
        self.assertTrue(result1["ok"], result1)

        result2, proc2 = run_agent(
            container, {"SAU_ACTION": "apply", "SAU_BLACKLIST_B64": b64(["second-pkg$"])}
        )
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertTrue(result2["changed"])

        result3, proc3 = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)

        content = docker("exec", container, "cat", OWNED_PATHS[1]).stdout
        # The correct rollback target is the state right after the FIRST
        # apply (what the SECOND apply's backup captured) - not the
        # pristine pre-management state, and not the second value.
        self.assertIn(b'"first-pkg$"', content)
        self.assertNotIn(b'"second-pkg$"', content)

    def test_rollback_preserves_mode_and_ownership(self):
        # Regression for: restore used to force every restored file to
        # 0644, broadening a pre-existing file's mode (e.g. 0600) instead of
        # reproducing exactly what was there before.
        container = self._start_container("ubuntu:22.04")

        seeded_path = OWNED_PATHS[0]
        seeded_content = b'# pre-existing admin file, not ours\nSomeKey "value";\n'
        docker("exec", container, "mkdir", "-p", "/etc/apt/apt.conf.d")
        write_proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c", f"cat > {seeded_path}"],
            input=seeded_content,
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))
        docker("exec", container, "chmod", "0600", seeded_path)
        docker("exec", container, "chown", "2:2", seeded_path)  # arbitrary non-root uid:gid

        baseline_mode = docker("exec", container, "stat", "-c", "%a", seeded_path).stdout.strip()
        baseline_owner = docker("exec", container, "stat", "-c", "%u:%g", seeded_path).stdout.strip()
        self.assertEqual(baseline_mode, b"600")

        result, proc = run_agent(container, {"SAU_ACTION": "apply"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])

        # apply always writes new plugin content at a fixed 0644 - correct,
        # expected behavior for a file the plugin now owns going forward.
        applied_mode = docker("exec", container, "stat", "-c", "%a", seeded_path).stdout.strip()
        self.assertEqual(applied_mode, b"644")

        result2, proc2 = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)

        restored_content = docker("exec", container, "cat", seeded_path).stdout
        restored_mode = docker("exec", container, "stat", "-c", "%a", seeded_path).stdout.strip()
        restored_owner = docker("exec", container, "stat", "-c", "%u:%g", seeded_path).stdout.strip()

        self.assertEqual(restored_content, seeded_content)
        self.assertEqual(restored_mode, baseline_mode)
        self.assertEqual(restored_owner, baseline_owner)

    def test_apply_installs_python3_dependency_before_validating_regex(self):
        # Regression for: a bare image genuinely has no python3 until
        # something installs it. The regex check must not misreport
        # "python3: command not found" as an invalid regex; instead a real
        # apply installs unattended-upgrades (which depends on python3)
        # first, still before any config file write, then validates for
        # real and correctly rejects a genuinely invalid regex.
        container = self._start_container("ubuntu:22.04")
        py3_check = docker("exec", container, "sh", "-c", "command -v python3")
        self.assertNotEqual(py3_check.returncode, 0, "python3 should not be preinstalled on a bare image")

        result, proc = run_agent(
            container, {"SAU_ACTION": "apply", "SAU_BLACKLIST_B64": b64(["foo("])}
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "BAD_ARGS")
        self.assertIn("regex", result["error"]["message"].lower())

        # The install must have happened (proving it ran before the
        # (failing) regex check, not that it was skipped because
        # validation failed first).
        pkg_check = docker("exec", container, "dpkg-query", "-W", "-f=${Status}", "unattended-upgrades")
        self.assertIn(b"install ok installed", pkg_check.stdout)

        # unattended-upgrades' own postinst may create its own default
        # /etc/apt/apt.conf.d/20auto-upgrades as a side effect of that
        # install - expected, not a bug - but our rendered content (which
        # differs: it also sets Download-Upgradeable-Packages and
        # AutocleanInterval) must never have been written, and neither
        # must either of the files only we ever create, since the whole
        # apply aborted on invalid input before reaching any of those
        # writes.
        file_20_content = docker("exec", container, "cat", OWNED_PATHS[0]).stdout
        self.assertNotIn(b"AutocleanInterval", file_20_content)
        for path in OWNED_PATHS[1:3]:
            exists = docker("exec", container, "test", "-e", path)
            self.assertNotEqual(exists.returncode, 0, f"{path} must not exist: apply aborted before writing it")

    def test_apply_dry_run_warns_when_python3_absent(self):
        # --dry-run never installs anything, so unlike a real apply it
        # cannot force python3 to exist - it must skip the syntax check
        # with a warning rather than failing or silently saying nothing.
        container = self._start_container("ubuntu:22.04")
        py3_check = docker("exec", container, "sh", "-c", "command -v python3")
        self.assertNotEqual(py3_check.returncode, 0, "python3 should not be preinstalled on a bare image")

        result, proc = run_agent(
            container,
            {"SAU_ACTION": "apply", "SAU_DRY_RUN": "1", "SAU_BLACKLIST_B64": b64(["foo("])},
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(
            any("python3" in w.lower() for w in result["warnings"]), result["warnings"]
        )

        pkg_check = docker("exec", container, "dpkg-query", "-W", "-f=${Status}", "unattended-upgrades")
        self.assertNotIn(b"install ok installed", pkg_check.stdout, "dry-run must not install anything")

    def _assert_os_release_rejected(self, image):
        if not image_pullable(image):
            self.skipTest(f"could not pull {image}; reporting explicitly instead of silently skipping")
        name = f"sau-test-{uuid.uuid4().hex[:10]}"
        proc = docker("run", "-d", "--name", name, image, "sleep", "3600", timeout=120)
        if proc.returncode != 0:
            self.fail(f"failed to start container for {image}: {proc.stderr.decode(errors='replace')}")
        self.__class__.containers.append(name)
        self.addCleanup(lambda: subprocess.run(["docker", "rm", "-f", name], capture_output=True))

        result, proc = run_agent(name, {"SAU_ACTION": "check"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

    def test_rocky_linux_is_rejected(self):
        # Fedora is supported now (see FedoraIntegrationTests below), but a
        # wholly different RPM-based distribution - which also reports
        # ID=rocky, never ID=fedora, in its own /etc/os-release - must still
        # fail closed, against a real /etc/os-release this agent never
        # wrote itself.
        self._assert_os_release_rejected("rockylinux:9")

    def test_old_fedora_version_is_rejected_even_though_fedora_itself_is_supported(self):
        # Pins check_os_supported()'s Fedora version gate (42/43/44 only)
        # against a real, older Fedora image reporting its own genuine
        # VERSION_ID, not a hand-written os-release fixture - the
        # non-Docker-gated test_cli.py suite already covers the
        # hand-written-fixture version of this same gate.
        self._assert_os_release_rejected("fedora:40")


@unittest.skipUnless(DOCKER_AVAILABLE and RUN_DOCKER_TESTS, SKIP_REASON or "")
class DebianIntegrationTests(unittest.TestCase):
    """Debian 12 (bookworm) and 13 (trixie): same lifecycle coverage as
    UbuntuIntegrationTests, plus an assertion that the Origins-Pattern
    entries this plugin now renders for Debian (see render_52_origins() in
    sau-agent.sh) actually parse and appear via the real apt-config, the
    same proof-of-real-parser standard already applied to Ubuntu's
    Allowed-Origins/Package-Blacklist above. Raspbian has no official
    Docker image, so it is covered only by the local, fixture-based
    RenderingIntegrationTests in test_cli.py (synthetic /etc/os-release
    plus apt sources files under a sandboxed SAU_ROOT) - documented here
    rather than silently skipped."""

    containers = []

    @classmethod
    def tearDownClass(cls):
        for name in cls.containers:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)

    def _start_container(self, image):
        if not image_pullable(image):
            self.skipTest(f"could not pull {image}; reporting explicitly instead of silently skipping")
        name = f"sau-test-{uuid.uuid4().hex[:10]}"
        proc = docker("run", "-d", "--name", name, image, "sleep", "3600", timeout=120)
        if proc.returncode != 0:
            self.fail(f"failed to start container for {image}: {proc.stderr.decode(errors='replace')}")
        self.__class__.containers.append(name)
        self.addCleanup(lambda: subprocess.run(["docker", "rm", "-f", name], capture_output=True))
        docker("exec", name, "sh", "-c", "apt-get update -qq", timeout=300)
        return name

    def _assert_lifecycle(self, image):
        container = self._start_container(image)

        baseline = snapshot_owned_paths(container)
        self.assertTrue(all(v is None for v in baseline.values()), baseline)

        before = apt_conf_d_hashes(container)
        result, proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["os"]["id"], "debian")
        after = apt_conf_d_hashes(container)
        self.assertEqual(before, after, "check must not write any files")

        apply_env = {
            "SAU_ACTION": "apply",
            "SAU_INCLUDE_UPDATES": "1",
            "SAU_UPGRADE_TIME": "04:00",
            "SAU_NEEDRESTART": "list",
            "SAU_BLACKLIST_B64": b64(["sau-test-pkg$"]),
            "SAU_MAIL": "admin@example.com",
        }
        result, proc = run_agent(container, apply_env)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])

        self.assertTrue(
            any("NO_MTA" in w for w in result["warnings"]), result["warnings"]
        )

        # Proof the Origins-Pattern lines this plugin renders for Debian
        # (render_52_origins()) are not just locally well-formed but
        # accepted by the real apt-config parser, and that the
        # --include-updates opt-in origin is present alongside them.
        # apt-config dump echoes the `${distro_codename}` apt macro back
        # literally, unexpanded (only unattended-upgrades itself expands it
        # at runtime) - exactly like Ubuntu's own pre-existing
        # `${distro_id}:${distro_codename}-updates` line, so these match the
        # rendered text verbatim rather than a real codename.
        dump = docker("exec", container, "apt-config", "dump")
        self.assertEqual(dump.returncode, 0, dump.stderr.decode(errors="replace"))
        self.assertIn(
            b'"origin=Debian,codename=${distro_codename},label=Debian-Security"', dump.stdout
        )
        self.assertIn(
            b'"origin=Debian,codename=${distro_codename}-security,label=Debian-Security"',
            dump.stdout,
        )
        self.assertIn(b'"origin=Debian,codename=${distro_codename}-updates"', dump.stdout)
        self.assertIn(b'"sau-test-pkg$"', dump.stdout)
        self.assertIn(b"Unattended-Upgrade::SyslogEnable", dump.stdout)

        self.assertEqual(result["verify"]["apt_config_missing"], [])
        self.assertEqual(result["verify"]["dry_run_upgrade"]["ok"], True)
        self.assertEqual(result["verify"]["timers"]["enabled"]["apt_daily"], "unknown")
        self.assertTrue(any("systemd" in w for w in result["warnings"]), result["warnings"])

        pkg_check = docker("exec", container, "dpkg-query", "-W", "-f=${Status}", "unattended-upgrades")
        self.assertIn(b"install ok installed", pkg_check.stdout)

        # needrestart does not ship by default on Debian (verified against
        # a real debian:12/debian:13 image - see render_needrestart()'s
        # comment); the conf must never be written there even with
        # --needrestart list requested above.
        needrestart_exists = docker("exec", container, "test", "-e", OWNED_PATHS[3])
        self.assertNotEqual(needrestart_exists.returncode, 0, "needrestart conf must not render on Debian")

        dry_run = docker("exec", container, "unattended-upgrade", "--dry-run")
        self.assertEqual(dry_run.returncode, 0, dry_run.stderr.decode(errors="replace"))

        result2, proc2 = run_agent(container, apply_env)
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"], "second apply must be a no-op")

        result3, proc3 = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)

        after_rollback = snapshot_owned_paths(container)
        self.assertEqual(after_rollback, baseline)

    def test_debian_12_bookworm(self):
        self._assert_lifecycle("debian:12")

    def test_debian_13_trixie(self):
        self._assert_lifecycle("debian:13")

    def test_debian_11_rejected_without_allow_eol_then_allowed_with_it(self):
        container = self._start_container("debian:11")

        result, proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

        result2, proc2 = run_agent(container, {"SAU_ACTION": "check", "SAU_ALLOW_EOL": "1"})
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertTrue(any("EOL" in w for w in result2["warnings"]), result2["warnings"])


@unittest.skipUnless(DOCKER_AVAILABLE and RUN_DOCKER_TESTS, SKIP_REASON or "")
class MailRelayIntegrationTests(unittest.TestCase):
    """mail-setup/mail-test against a fake local SMTP sink (FakeSMTPServer)
    reachable from the container through the docker bridge gateway -
    `op` and Resend are both fakes here; nothing in this class ever talks
    to the real Resend service or uses a real API key."""

    containers = []
    FAKE_SECRET = "re_fake_test_api_key_never_real"
    FROM_ADDR = "server-updates@example.com"

    @classmethod
    def tearDownClass(cls):
        for name in cls.containers:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)

    def _start(self, image):
        return start_container(image, self.containers)

    def _start_sink(self, reject_auth_echo=False):
        sink = FakeSMTPServer(reject_auth_echo=reject_auth_echo)
        self.addCleanup(sink.stop)
        return sink

    def _mail_setup_env(self, gateway, sink_port, test_to=None):
        env = {
            "SAU_ACTION": "mail-setup",
            "SAU_MAIL_FROM": self.FROM_ADDR,
            "SAU_TEST_MODE": "1",
            "SAU_SMTP_TEST_HOST": gateway,
            "SAU_SMTP_TEST_PORT": str(sink_port),
        }
        if test_to:
            env["SAU_MAIL_TEST_TO"] = test_to
        return env

    def _assert_lifecycle(self, image):
        container = self._start(image)
        sink = self._start_sink()
        gateway = container_gateway(container)
        self.assertTrue(gateway, "could not determine the container's docker bridge gateway")

        exists = docker("exec", container, "test", "-e", "/etc/msmtprc")
        self.assertNotEqual(exists.returncode, 0, "/etc/msmtprc must not pre-exist on a bare image")

        result, proc = run_mail_setup(
            container, self._mail_setup_env(gateway, sink.port, test_to="friend@example.com"), self.FAKE_SECRET
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(result["mail_relay"], "msmtp-resend")
        self.assertTrue(result["verify"]["sendmail_is_msmtp"])
        self.assertEqual(result["verify"]["msmtprc_mode"], "600")
        self.assertEqual(result["verify"]["msmtprc_owner"], "root")
        self.assertTrue(result["verify"]["config_parses"])
        self.assertEqual(result["test_mail_sent_to"], "friend@example.com")

        mode_owner = docker("exec", container, "stat", "-c", "%a %U", "/etc/msmtprc").stdout.decode().strip()
        self.assertEqual(mode_owner, "600 root")

        pkg_check = docker("exec", container, "dpkg-query", "-W", "-f=${Status}", "msmtp-mta")
        self.assertIn(b"install ok installed", pkg_check.stdout)

        # The test-to mail from mail-setup itself must have reached the sink.
        self.assertTrue(sink.transactions, "expected at least one delivered message")
        self.assertEqual(sink.transactions[-1]["mail_from"], self.FROM_ADDR)
        self.assertIn("friend@example.com", sink.transactions[-1]["rcpt_to"])

        # Idempotent re-run: same inputs, nothing left to change.
        result2, proc2 = run_mail_setup(
            container, self._mail_setup_env(gateway, sink.port), self.FAKE_SECRET
        )
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"], "second mail-setup must be a no-op")

        # Sender forcing: a message built with `From: root` (exactly what
        # unattended-upgrades' own default `Sender: root` produces) must
        # arrive with both the envelope and the From: header rewritten to
        # the configured address - this goes through the real, installed
        # msmtp directly via `sendmail -oi -t`, not through mail-test, so
        # it is msmtprc's own `from`/`set_from_header on` being proven, not
        # this plugin's own wrapper code.
        raw_message = (
            "From: root@localhost\r\n"
            "To: forced-recipient@example.com\r\n"
            "Subject: sender forcing probe\r\n"
            "\r\n"
            "body\r\n"
        )
        send_proc = subprocess.run(
            ["docker", "exec", "-i", container, "/usr/sbin/sendmail", "-oi", "-t"],
            input=raw_message.encode(),
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(send_proc.returncode, 0, send_proc.stderr.decode(errors="replace"))
        forced = sink.transactions[-1]
        self.assertEqual(forced["mail_from"], self.FROM_ADDR)
        self.assertIn("forced-recipient@example.com", forced["rcpt_to"])
        self.assertIn(f"From: {self.FROM_ADDR}", forced["data"])
        self.assertNotIn("root@localhost", forced["data"])

        # mail-test itself delivers, independent of mail-setup's own
        # --test-to.
        result3, proc3 = run_agent(
            container,
            {
                "SAU_ACTION": "mail-test",
                "SAU_MAIL_TO": "via-mail-test@example.com",
            },
        )
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)
        mail_test_txn = sink.transactions[-1]
        self.assertEqual(mail_test_txn["mail_from"], self.FROM_ADDR)
        self.assertIn("via-mail-test@example.com", mail_test_txn["rcpt_to"])

        # The password must never show up in msmtp's own logfile.
        log_check = docker("exec", container, "sh", "-c", "cat /var/log/msmtp.log 2>/dev/null || true")
        self.assertNotIn(self.FAKE_SECRET.encode(), log_check.stdout)

        # rollback removes msmtprc (it did not exist before the first
        # mail-setup on this fresh container).
        result4, proc4 = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(result4, proc4.stderr.decode(errors="replace"))
        self.assertTrue(result4["ok"], result4)
        exists_after = docker("exec", container, "test", "-e", "/etc/msmtprc")
        self.assertNotEqual(exists_after.returncode, 0, "/etc/msmtprc should have been removed by rollback")

    def test_ubuntu_2204(self):
        self._assert_lifecycle("ubuntu:22.04")

    def test_ubuntu_2404(self):
        self._assert_lifecycle("ubuntu:24.04")

    def test_ubuntu_2604(self):
        self._assert_lifecycle("ubuntu:26.04")

    def test_xtrace_with_malicious_ps4_does_not_leak_key(self):
        # Regression for: MAIL_SETUP_REMOTE_CMD ran `set +a` but not
        # `set +x` before the read, so a remote login shell already in
        # xtrace mode with a PS4 that expands a variable named `k`
        # printed the key in the trace of the wrapper's own `exec` line
        # - before that command even ran - verified directly against a
        # plain bash reproduction. `set +x` must run first, before
        # anything else in the wrapper.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)
        secret_b64 = base64.b64encode(self.FAKE_SECRET.encode()).decode()

        profile_setup = docker(
            "exec",
            "-i",
            container,
            "sh",
            "-c",
            "cat > /tmp/xtrace_profile.sh",
            input=b"set -x\nPS4='$k '\n",
        )
        self.assertEqual(profile_setup.returncode, 0, profile_setup.stderr.decode(errors="replace"))

        result, proc = run_mail_setup(
            container,
            self._mail_setup_env(gateway, sink.port),
            self.FAKE_SECRET,
            preexported={"BASH_ENV": "/tmp/xtrace_profile.sh"},
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        for needle in (self.FAKE_SECRET, secret_b64):
            self.assertNotIn(needle, json.dumps(result))
            self.assertNotIn(needle.encode(), proc.stdout)
            self.assertNotIn(needle.encode(), proc.stderr)

    def test_repairs_mode_and_owner_when_content_already_matches(self):
        # Regression for: file_matches() only ever compared content, so
        # an existing /etc/msmtprc with byte-identical content but a
        # wrong mode (0644, world-readable) or wrong owner was never
        # rewritten on a later mail-setup run - and the post-install
        # verification only failed closed on a bad mode (never repaired
        # it), while never checking owner at all.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)
        env = self._mail_setup_env(gateway, sink.port)

        result, proc = run_mail_setup(container, env, self.FAKE_SECRET)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)

        # Corrupt mode/owner only - content stays byte-identical.
        chmod = docker("exec", container, "chmod", "0644", "/etc/msmtprc")
        self.assertEqual(chmod.returncode, 0, chmod.stderr.decode(errors="replace"))
        chown = docker("exec", container, "chown", "nobody:nogroup", "/etc/msmtprc")
        self.assertEqual(chown.returncode, 0, chown.stderr.decode(errors="replace"))
        before = docker("exec", container, "stat", "-c", "%a %U", "/etc/msmtprc").stdout.decode().strip()
        self.assertEqual(before, "644 nobody")

        result2, proc2 = run_mail_setup(container, env, self.FAKE_SECRET)
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertTrue(result2["changed"], "a mode/owner-only drift must still be reported as a change")

        after = docker("exec", container, "stat", "-c", "%a %U", "/etc/msmtprc").stdout.decode().strip()
        self.assertEqual(after, "600 root")

    def test_mail_setup_as_non_root_sudo_user(self):
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)

        install = docker("exec", container, "sh", "-c", "apt-get install -y sudo >/dev/null 2>&1")
        self.assertEqual(install.returncode, 0, "could not install sudo in the container")
        username = "sauuser"
        useradd = docker("exec", container, "useradd", "-m", "-s", "/bin/bash", username)
        self.assertEqual(useradd.returncode, 0, useradd.stderr.decode(errors="replace"))
        sudoers = docker(
            "exec",
            container,
            "sh",
            "-c",
            f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/{username} "
            f"&& chmod 0440 /etc/sudoers.d/{username}",
        )
        self.assertEqual(sudoers.returncode, 0, sudoers.stderr.decode(errors="replace"))

        # Regression for: send_test_mail()'s stderr-capture temp file used
        # to be created via `sudo mktemp` (root-owned 0600) but redirected
        # into by this unprivileged shell itself, so the redirect setup
        # failed before sendmail ever ran and --test-to always reported
        # MAIL_SEND_FAILED under a non-root sudo user, regardless of
        # whether delivery would otherwise have succeeded.
        result, proc = run_mail_setup(
            container,
            self._mail_setup_env(gateway, sink.port, test_to="sudo-test-to@example.com"),
            self.FAKE_SECRET,
            user=username,
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(result["test_mail_sent_to"], "sudo-test-to@example.com")
        self.assertTrue(sink.transactions, "expected mail-setup --test-to to deliver a message")
        self.assertIn("sudo-test-to@example.com", sink.transactions[-1]["rcpt_to"])

        mode_owner = docker("exec", container, "stat", "-c", "%a %U", "/etc/msmtprc").stdout.decode().strip()
        self.assertEqual(mode_owner, "600 root", "msmtprc must still end up root-owned via sudo")

        result2, proc2 = run_mail_setup(
            container, self._mail_setup_env(gateway, sink.port), self.FAKE_SECRET, user=username
        )
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"])

        # Same regression, exercised through `mail-test` directly (no key
        # involved at all - the relay is already configured).
        result3, proc3 = run_agent(
            container,
            {"SAU_ACTION": "mail-test", "SAU_MAIL_TO": "sudo-mail-test@example.com"},
            user=username,
        )
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)
        self.assertIn("sudo-mail-test@example.com", sink.transactions[-1]["rcpt_to"])

    def test_password_never_in_ps_during_mail_setup(self):
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)

        (result, proc), snapshots = scan_ps_during(
            container,
            lambda: run_mail_setup(container, self._mail_setup_env(gateway, sink.port), self.FAKE_SECRET),
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        for snapshot in snapshots:
            self.assertNotIn(self.FAKE_SECRET, snapshot)

    def test_password_never_in_proc_environ_or_cmdline(self):
        # Regression for: an earlier design handed the key to the agent as
        # an exported SAU_SECRET_B64 environment variable, which sat in
        # the agent process's own /proc/<pid>/environ for the lifetime of
        # that process even though sau-agent.sh later unset it from its
        # in-shell environment - unsetting a shell variable does not
        # retroactively edit the kernel's copy of the environment block.
        # The fd-3 hand-off (MAIL_SETUP_REMOTE_CMD) never puts the key in
        # any process's environment or argv at all.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)
        secret_b64 = base64.b64encode(self.FAKE_SECRET.encode()).decode()

        (result, proc), hits = scan_proc_during(
            container,
            lambda: run_mail_setup(container, self._mail_setup_env(gateway, sink.port), self.FAKE_SECRET),
            [self.FAKE_SECRET, secret_b64],
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(hits, [], "secret (plain or base64) must never appear in /proc/*/environ or /proc/*/cmdline")

    def test_inherited_export_attribute_does_not_leak_key(self):
        # Regression for: `read -r k` (the wrapper), and plain reassignment
        # of SAU_SECRET_CAPTURED/SECRET/RENDERED_MSMTPRC/content/cur in
        # sau-agent.sh, all keep an inherited *export* attribute from a
        # pre-existing variable of the same name - verified directly:
        # `export k=x; read -r k <<<y; declare -p k` still prints `declare
        # -x k=y`. Worse, with allexport (`set -a`) already on in the
        # remote login shell, EVERY plain assignment is auto-exported
        # regardless of `unset`/`declare +x` beforehand - also verified
        # directly. Either one, alone, would put the key into some
        # process's own /proc/<pid>/environ despite this code never
        # calling `export` itself. `docker exec -e` pre-exports the names
        # here, and BASH_ENV points at a profile that runs `set -a`,
        # simulating a remote login shell that already has both
        # conditions - `set +a` plus `unset`/`declare +x` before every
        # read/assignment is what must stop it, for both mail-setup and a
        # failing mail-test.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)
        secret_b64 = base64.b64encode(self.FAKE_SECRET.encode()).decode()

        profile_setup = docker(
            "exec", container, "sh", "-c", "printf 'set -a\\n' > /tmp/allexport_profile.sh"
        )
        self.assertEqual(profile_setup.returncode, 0, profile_setup.stderr.decode(errors="replace"))
        preexported = {
            "k": "preexisting-should-be-cleared",
            "SAU_SECRET_CAPTURED": "preexisting-should-be-cleared",
            "SECRET": "preexisting-should-be-cleared",
            "RENDERED_MSMTPRC": "preexisting-should-be-cleared",
            "content": "preexisting-should-be-cleared",
            "cur": "preexisting-should-be-cleared",
            "BASH_ENV": "/tmp/allexport_profile.sh",
        }

        (result, proc), hits = scan_proc_during(
            container,
            lambda: run_mail_setup(
                container,
                self._mail_setup_env(gateway, sink.port),
                self.FAKE_SECRET,
                preexported=preexported,
            ),
            [self.FAKE_SECRET, secret_b64],
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            hits,
            [],
            "secret must never appear in /proc/*/environ or /proc/*/cmdline "
            "during mail-setup, even with allexport on and every "
            "secret-touching variable name pre-exported",
        )

        # Same simulated environment, now exercising a *failing* send
        # (no relay configured for this fresh user yet) through
        # mail-test, which goes through run_agent() (plain "bash -s",
        # not the fd-3 wrapper) - included to cover both action paths,
        # even though mail-test never holds the key at all.
        container2 = self._start("ubuntu:22.04")
        profile_setup2 = docker(
            "exec", container2, "sh", "-c", "printf 'set -a\\n' > /tmp/allexport_profile.sh"
        )
        self.assertEqual(profile_setup2.returncode, 0, profile_setup2.stderr.decode(errors="replace"))
        cmd = ["docker", "exec", "-i"]
        for name, value in preexported.items():
            cmd += ["-e", f"{name}={value}"]
        cmd += [container2, "bash", "-s"]
        preamble = "".join(f"export {k}={v!s}\n" for k, v in {"SAU_ACTION": "mail-test", "SAU_MAIL_TO": "nobody@example.com"}.items())
        payload = (preamble + AGENT_PATH.read_text()).encode()

        def run_failing_mail_test():
            proc2 = subprocess.run(cmd, input=payload, capture_output=True, timeout=60)
            lines = [l for l in proc2.stdout.decode(errors="replace").splitlines() if l.strip()]
            for line in reversed(lines):
                try:
                    return json.loads(line), proc2
                except ValueError:
                    continue
            return None, proc2

        (result2, proc2), hits2 = scan_proc_during(
            container2, run_failing_mail_test, [self.FAKE_SECRET, secret_b64]
        )
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertFalse(result2["ok"], result2)
        self.assertEqual(result2["error"]["code"], "MAIL_SEND_FAILED")
        self.assertEqual(hits2, [])

    def test_fd3_closed_before_first_child_process(self):
        # Regression for: fd 3 (the here-string carrying the key) stayed
        # open after the read, so every child process sau-agent.sh forks
        # afterward - starting with check_privilege()'s own `id -u` call,
        # the very first subprocess spawned for mail-setup - inherited it
        # open too. A stub `id`, placed first on PATH, records whether
        # /proc/self/fd/3 exists in *its own* process before exec'ing the
        # real `id`; this deterministically probes the first child
        # process spawned after the fd-3 read, rather than racing a
        # background `ps`/`/proc` poll against short-lived processes.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)

        marker = "/tmp/fd3_probe_result"
        docker("exec", container, "rm", "-f", marker)
        stub = (
            "#!/bin/sh\n"
            f'if [ -e /proc/self/fd/3 ]; then echo OPEN > {marker}; '
            f"else echo CLOSED > {marker}; fi\n"
            'exec /usr/bin/id "$@"\n'
        )
        setup = docker(
            "exec",
            container,
            "sh",
            "-c",
            f"mkdir -p /tmp/fd3stub && cat > /tmp/fd3stub/id <<'STUBEOF'\n{stub}STUBEOF\nchmod +x /tmp/fd3stub/id",
        )
        self.assertEqual(setup.returncode, 0, setup.stderr.decode(errors="replace"))

        env = dict(self._mail_setup_env(gateway, sink.port))
        env["PATH"] = "/tmp/fd3stub:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        result, proc = run_mail_setup(container, env, self.FAKE_SECRET)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)

        probe = docker("exec", container, "cat", marker)
        self.assertEqual(probe.returncode, 0, "the stub `id` was never invoked - test setup is broken")
        self.assertEqual(
            probe.stdout.decode().strip(),
            "CLOSED",
            "fd 3 must be closed before check_privilege()'s `id -u` - the first child process spawned",
        )

    def test_oversized_or_invalid_key_rejected_without_echo(self):
        # The key must be bounded/shape-checked, both locally (already
        # covered by ReadSecretTests in test_cli.py) and independently on
        # the target, before it ever reaches a `<<<` here-string or a
        # config file - and the rejection must never echo the value.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        env = self._mail_setup_env(container_gateway(container), sink.port)

        oversized = "a" * 300
        result, proc = run_mail_setup(container, env, oversized)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "SECRET_UNAVAILABLE")
        self.assertNotIn(oversized, json.dumps(result))
        self.assertNotIn(oversized, proc.stdout.decode(errors="replace"))
        self.assertNotIn(oversized, proc.stderr.decode(errors="replace"))
        exists = docker("exec", container, "test", "-e", "/etc/msmtprc")
        self.assertNotEqual(exists.returncode, 0, "/etc/msmtprc must not be written for an oversized key")

        invalid_chars = "re_has a space and $hell/chars"
        result2, proc2 = run_mail_setup(container, env, invalid_chars)
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertFalse(result2["ok"], result2)
        self.assertEqual(result2["error"]["code"], "SECRET_UNAVAILABLE")
        self.assertNotIn(invalid_chars, json.dumps(result2))
        self.assertNotIn(invalid_chars, proc2.stdout.decode(errors="replace"))
        self.assertNotIn(invalid_chars, proc2.stderr.decode(errors="replace"))

    def test_mail_send_failed_never_passes_through_server_text(self):
        # Regression for: redacting msmtp's stderr text turned out to be a
        # losing game - an AUTH PLAIN base64 blob containing the key
        # slipped straight past a password-literal/password-base64
        # redactor. The fix stops looking at that text at all: a fake SMTP
        # sink in "reject_auth_echo" mode rejects authentication with a
        # 535 response that echoes the raw key, its own base64
        # re-encoding, AND the raw AUTH PLAIN token back - three different
        # encodings - and MAIL_SEND_FAILED's hint must still be the fixed,
        # exit-status-keyed diagnostic text, not any of them.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink(reject_auth_echo=True)
        gateway = container_gateway(container)

        result, proc = run_mail_setup(
            container,
            self._mail_setup_env(gateway, sink.port, test_to="friend@example.com"),
            self.FAKE_SECRET,
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "MAIL_SEND_FAILED")
        secret_b64 = base64.b64encode(self.FAKE_SECRET.encode()).decode()
        for needle in (self.FAKE_SECRET, secret_b64, "AUTH PLAIN", "authtoken="):
            self.assertNotIn(needle, json.dumps(result))
            self.assertNotIn(needle, proc.stdout.decode(errors="replace"))
            self.assertNotIn(needle, proc.stderr.decode(errors="replace"))
        self.assertIn("SMTP authentication failed", result["error"]["hint"])
        self.assertIn("77", result["error"]["hint"])

    def test_secret_absent_from_json_output(self):
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)

        result, proc = run_mail_setup(
            container, self._mail_setup_env(gateway, sink.port, test_to="friend@example.com"), self.FAKE_SECRET
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertNotIn(self.FAKE_SECRET, json.dumps(result))
        self.assertNotIn(self.FAKE_SECRET, proc.stdout.decode(errors="replace"))
        self.assertNotIn(self.FAKE_SECRET, proc.stderr.decode(errors="replace"))

    def test_check_reports_msmtp_resend_only_for_managed_resend_config(self):
        # Regression for: detect_mail_relay() used to report "msmtp-resend"
        # whenever sendmail resolved to msmtp and *any* /etc/msmtprc
        # existed, regardless of its actual content. mail-setup here
        # targets the real smtp.resend.com host (no SAU_SMTP_TEST_HOST
        # override, no --test-to, so nothing ever actually connects to
        # Resend - `msmtp --pretend` only parses the config) specifically
        # so the written file's `host` line is the real one detect_
        # mail_relay() is supposed to check for.
        container = self._start("ubuntu:22.04")
        env = {"SAU_ACTION": "mail-setup", "SAU_MAIL_FROM": self.FROM_ADDR}
        result, proc = run_mail_setup(container, env, self.FAKE_SECRET)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertTrue(check_result["ok"], check_result)
        self.assertEqual(check_result["mail_relay"], "msmtp-resend")

        status_result, status_proc = run_agent(container, {"SAU_ACTION": "status"})
        self.assertIsNotNone(status_result, status_proc.stderr.decode(errors="replace"))
        self.assertEqual(status_result["mail_relay"], "msmtp-resend")

    def test_check_reports_other_for_non_resend_msmtprc(self):
        # The fake-sink config this suite uses everywhere else has the
        # `# managed by server-auto-upgrade` header but a non-Resend host
        # (the docker bridge gateway) - detect_mail_relay() must not call
        # that "msmtp-resend".
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)
        result, proc = run_mail_setup(
            container, self._mail_setup_env(gateway, sink.port), self.FAKE_SECRET
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["mail_relay"], "other")

        # A plain unmanaged msmtprc (no header at all) must also read as
        # "other", not "msmtp-resend".
        docker(
            "exec",
            container,
            "sh",
            "-c",
            "printf 'account default\\nhost smtp.resend.com\\n' > /etc/msmtprc && chmod 600 /etc/msmtprc",
        )
        check_result2, check_proc2 = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result2, check_proc2.stderr.decode(errors="replace"))
        self.assertEqual(check_result2["mail_relay"], "other")

    def test_mail_setup_fails_closed_on_empty_secret(self):
        # An empty first stdin line (e.g. `op read` returning a blank
        # value) must fail closed with SECRET_UNAVAILABLE rather than
        # writing a broken /etc/msmtprc or crashing the agent.
        container = self._start("ubuntu:22.04")
        sink = self._start_sink()
        gateway = container_gateway(container)

        env = self._mail_setup_env(gateway, sink.port, test_to="friend@example.com")
        result, proc = run_mail_setup(container, env, "")
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "SECRET_UNAVAILABLE")
        exists = docker("exec", container, "test", "-e", "/etc/msmtprc")
        self.assertNotEqual(exists.returncode, 0, "/etc/msmtprc must not be written on a failed mail-setup")


@unittest.skipUnless(DOCKER_AVAILABLE and RUN_DOCKER_TESTS, SKIP_REASON or "")
class TelegramIntegrationTests(unittest.TestCase):
    """telegram-setup/telegram-test against a fake local Telegram API sink
    (FakeTelegramServer) reachable through the docker bridge gateway - the
    real Telegram API is never contacted, and the bot token here is a fake
    value shaped like a real one, never a real credential. telegram-setup's
    remote command is byte-for-byte the same read-then-exec-on-fd-3 wrapper
    as mail-setup's (TELEGRAM_SETUP_REMOTE_CMD == MAIL_SETUP_REMOTE_CMD), so
    run_mail_setup() is reused as-is rather than duplicated."""

    containers = []
    FAKE_TOKEN = "123456789:" + "A" * 35
    CHAT_ID = "-1001234567890"

    @classmethod
    def tearDownClass(cls):
        for name in cls.containers:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)

    def _start(self, image="ubuntu:22.04"):
        return start_container(image, self.containers)

    def _start_sink(self):
        sink = FakeTelegramServer()
        self.addCleanup(sink.stop)
        return sink

    def _setup_env(self, gateway, sink_port, test_flag=False, chat_id=None):
        env = {
            "SAU_ACTION": "telegram-setup",
            "SAU_TEST_MODE": "1",
            "SAU_TG_API_BASE": f"http://{gateway}:{sink_port}",
            "SAU_TG_CHAT_ID": chat_id or self.CHAT_ID,
        }
        if test_flag:
            env["SAU_TG_TEST"] = "1"
        return env

    def _configure_telegram(self, container, gateway, sink_port, report="on-change"):
        """Writes telegram.conf AND the standalone hook for real. The fake
        sink's URL is baked into the hook file's own content at render
        time, by telegram-setup itself (render_telegram_hook() substitutes
        SAU_TG_API_BASE in at that point, under SAU_TEST_MODE=1) - never
        re-read when the hook runs later, which is why this must be passed
        here and not to _run_hook()."""
        result, proc = run_mail_setup(
            container,
            {
                "SAU_ACTION": "telegram-setup",
                "SAU_TEST_MODE": "1",
                "SAU_TG_API_BASE": f"http://{gateway}:{sink_port}",
                "SAU_TG_CHAT_ID": self.CHAT_ID,
                "SAU_TG_REPORT": report,
            },
            self.FAKE_TOKEN,
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        return result

    def _write_log(self, container, content, path="/var/log/unattended-upgrades/unattended-upgrades.log"):
        docker("exec", container, "mkdir", "-p", "/var/log/unattended-upgrades")
        write_proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c", f"cat > {path}"],
            input=content.encode(),
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))

    def _append_log(self, container, content, path="/var/log/unattended-upgrades/unattended-upgrades.log"):
        docker("exec", container, "mkdir", "-p", "/var/log/unattended-upgrades")
        proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c", f"cat >> {path}"],
            input=content.encode(),
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))

    def _snapshot_offsets(self, container, pretouch=True):
        """Runs the REAL installed run-offset snapshot script - the exact
        same one apt-daily-upgrade.service's own ExecStartPre= would run
        before every invocation (see render_telegram_dropin()/
        render_telegram_snapshot()) - directly, since these containers
        have no real systemd PID 1 to fire it automatically. Everything
        appended to either log AFTER this call is what the hook will
        treat as "this run's" own output.

        A log that genuinely does not exist yet IS a valid baseline (size
        0, sentinel inode "none" - see render_telegram_snapshot()'s own
        stat_log()), so `pretouch` defaults to creating empty logs first
        only for test convenience/determinism (most tests want a
        REAL, stat-able inode to compare against, e.g. to simulate
        rotation later) - never because the snapshot itself requires it.
        test_hook_first_run_on_a_fresh_server_with_no_logs_yet passes
        `pretouch=False` to exercise the genuinely-missing-log path end
        to end. `touch` only creates an empty file when one is genuinely
        missing, it never truncates or otherwise disturbs one a test
        already wrote."""
        if pretouch:
            docker("exec", container, "mkdir", "-p", "/var/log/unattended-upgrades")
            docker(
                "exec", container, "sh", "-c",
                "touch -a /var/log/unattended-upgrades/unattended-upgrades.log "
                "/var/log/unattended-upgrades/unattended-upgrades-dpkg.log",
            )
        proc = docker(
            "exec", container, "bash",
            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))

    def _set_reboot_required(self, container, present, mtime_ts=None):
        if not present:
            docker("exec", container, "rm", "-f", "/var/run/reboot-required")
            return
        docker("exec", container, "sh", "-c", "mkdir -p /var/run && touch /var/run/reboot-required")
        if mtime_ts:
            docker("exec", container, "touch", "-d", mtime_ts, "/var/run/reboot-required")

    def _notify_execstart_argv(self, container):
        """Reads sau-telegram-notify.service's OWN rendered ExecStart=
        line back out of the container and splits it into argv - the
        exact command systemd itself would run
        (`/usr/bin/env -i PATH=... LC_ALL=C /bin/bash --noprofile --norc
        <hook path>`, see render_telegram_service()). Tests invoke the
        hook through this same argv, rather than a hand-written
        `bash <path>`, so they exercise the real env -i scrub the unit
        relies on instead of a weaker stand-in."""
        proc = docker("exec", container, "cat", "/etc/systemd/system/sau-telegram-notify.service")
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        for line in proc.stdout.decode().splitlines():
            if line.startswith("ExecStart="):
                return shlex.split(line[len("ExecStart="):])
        self.fail("sau-telegram-notify.service has no ExecStart= line")

    def _run_hook(self, container, gateway, sink_port, result="success", exit_status=None,
                  extra_env=None, outer_env=None):
        """Invokes the INSTALLED hook the same way the unit's own
        ExecStart= does (see _notify_execstart_argv()), not via a real
        systemd unit start - these test containers run without a real
        systemd PID 1 to begin with.

        `extra_env` supplies the SAU_TEST_MODE-only overrides
        (SAU_TG_TEST_RESULT/EXIT_STATUS/HOST) the hook itself reads at
        runtime in place of `systemctl show`/a real hostname - these are
        appended as additional `env -i NAME=VALUE` assignments, exactly
        like the ones render_telegram_service() already puts there,
        never via `docker exec -e` (which would land in the ambient
        environment env -i then scrubs away before bash ever starts,
        proving nothing about the override actually reaching the hook).

        `outer_env`, by contrast, is injected via `docker exec -e` and
        represents a hostile environment the process could have
        inherited from whatever started it (BASH_ENV, SHELLOPTS, an
        exported token canary, ...) - the unit's own `env -i` is what
        must strip this before bash ever sees it, which is exactly what
        test_hook_never_leaks_token_with_xtrace_and_exported_canary and
        test_hook_never_leaks_token_with_malicious_bash_env verify.

        The run-offset binding itself needs no override at all: it is
        real state, left on disk by a real prior call to
        _snapshot_offsets() (the actual installed snapshot script) plus
        whatever was written to the logs after it."""
        argv = self._notify_execstart_argv(container)
        bash_idx = argv.index("/bin/bash")
        env = {
            "SAU_TEST_MODE": "1",
            "SAU_TG_API_BASE": f"http://{gateway}:{sink_port}",
            "SAU_TG_TEST_RESULT": result,
        }
        if exit_status is not None:
            env["SAU_TG_TEST_EXIT_STATUS"] = str(exit_status)
        if extra_env:
            env.update(extra_env)
        argv[bash_idx:bash_idx] = [f"{key}={value}" for key, value in env.items()]
        cmd = ["docker", "exec"]
        for key, value in (outer_env or {}).items():
            cmd += ["-e", f"{key}={value}"]
        cmd += [container] + argv
        return subprocess.run(cmd, capture_output=True, timeout=30)

    def test_telegram_setup_lifecycle(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self.assertTrue(gateway, "could not determine the container's docker bridge gateway")

        result, proc = run_mail_setup(
            container, self._setup_env(gateway, sink.port, test_flag=True), self.FAKE_TOKEN
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(result["telegram_configured"], "true")
        self.assertTrue(result["test_message_sent"])

        mode_owner = (
            docker("exec", container, "stat", "-c", "%a %U", "/etc/server-auto-upgrade/telegram.conf")
            .stdout.decode()
            .strip()
        )
        self.assertEqual(mode_owner, "600 root")

        hook_mode = (
            docker(
                "exec", container, "stat", "-c", "%a", "/usr/local/lib/server-auto-upgrade/telegram-notify.sh"
            )
            .stdout.decode()
            .strip()
        )
        self.assertEqual(hook_mode, "755")

        for path in (
            "/etc/systemd/system/sau-telegram-notify.service",
            "/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf",
        ):
            exists = docker("exec", container, "test", "-e", path)
            self.assertEqual(exists.returncode, 0, path)

        pkg_check = docker("exec", container, "dpkg-query", "-W", "-f=${Status}", "curl")
        self.assertIn(b"install ok installed", pkg_check.stdout)

        self.assertTrue(sink.requests, "expected the --test message to reach the fake sink")
        self.assertEqual(sink.requests[-1]["chat_id"], self.CHAT_ID)

        # Idempotent re-run: same inputs, nothing left to change.
        result2, proc2 = run_mail_setup(
            container, self._setup_env(gateway, sink.port), self.FAKE_TOKEN
        )
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"], "second telegram-setup must be a no-op")

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["telegram_configured"], "true")

        # telegram-test re-sends through the already-written config (no
        # secret handoff involved - it reads the token back off disk).
        sink.requests.clear()
        test_result, test_proc = run_agent(
            container,
            {
                "SAU_ACTION": "telegram-test",
                "SAU_TEST_MODE": "1",
                "SAU_TG_API_BASE": f"http://{gateway}:{sink.port}",
            },
        )
        self.assertIsNotNone(test_result, test_proc.stderr.decode(errors="replace"))
        self.assertTrue(test_result["ok"], test_result)
        self.assertTrue(sink.requests)
        self.assertEqual(sink.requests[-1]["chat_id"], self.CHAT_ID)

        # rollback restores the pre-telegram-setup state (every telegram
        # file removed, since none of them pre-existed).
        rollback_result, rollback_proc = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(rollback_result, rollback_proc.stderr.decode(errors="replace"))
        self.assertTrue(rollback_result["ok"], rollback_result)
        for path in (
            "/etc/server-auto-upgrade/telegram.conf",
            "/usr/local/lib/server-auto-upgrade/telegram-notify.sh",
            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh",
            "/etc/systemd/system/sau-telegram-notify.service",
            "/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf",
        ):
            exists = docker("exec", container, "test", "-e", path)
            self.assertNotEqual(exists.returncode, 0, f"{path} should have been removed by rollback")

        check_result2, check_proc2 = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result2, check_proc2.stderr.decode(errors="replace"))
        self.assertEqual(check_result2["telegram_configured"], "false")

    def test_token_never_in_argv_output_or_proc(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)

        (result, proc), hits = scan_proc_during(
            container,
            lambda: run_mail_setup(
                container, self._setup_env(gateway, sink.port, test_flag=True), self.FAKE_TOKEN
            ),
            [self.FAKE_TOKEN],
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(hits, [], "bot token must never appear in /proc/*/environ or /proc/*/cmdline")
        self.assertNotIn(self.FAKE_TOKEN, json.dumps(result))

    def test_hook_never_leaks_token_with_xtrace_and_exported_canary(self):
        """Defense in depth for the standalone hook: even with
        SHELLOPTS=xtrace inherited (which would otherwise enable bash's
        own command tracing from this process's very first line) and an
        exported TOKEN canary already present in the environment before
        the hook even starts, the REAL bot token (never supplied via the
        environment ourselves - this code only ever reads it from the
        conf file) must never appear in any process's /proc/*/environ or
        /proc/*/cmdline, and neither the real token nor the canary may
        appear in the hook's own stdout/stderr. Both SHELLOPTS and TOKEN
        are injected via `docker exec -e` (ambient environment), never
        into the env -i argv itself, so this exercises the unit's own
        `env -i` (see render_telegram_service()) actually stripping them
        before bash starts - if it didn't, xtrace would still be active
        past the point the token is read, or the canary would be
        echoed/re-exported, and it would show up here. The canary's OWN
        originating process necessarily shows it in ITS OWN /proc entry
        for the environment docker itself set up before this script ever
        ran - that is not something this code can or should prevent, so
        it is checked only against stdout/stderr, never /proc."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="always")
        self._snapshot_offsets(container)

        canary = "canary-token-should-never-leak-anywhere"
        proc, hits = scan_proc_during(
            container,
            lambda: self._run_hook(
                container, gateway, sink.port,
                outer_env={"SHELLOPTS": "xtrace", "TOKEN": canary},
            ),
            [self.FAKE_TOKEN],
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(hits, [], "the real bot token must never appear in any process's environ/cmdline")
        self.assertNotIn(self.FAKE_TOKEN, proc.stdout.decode(errors="replace"))
        self.assertNotIn(canary, proc.stdout.decode(errors="replace"))
        self.assertNotIn(self.FAKE_TOKEN, proc.stderr.decode(errors="replace"))
        self.assertNotIn(canary, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "the hook must still function normally with a scrubbed environment")

    def test_hook_never_leaks_token_with_malicious_bash_env(self):
        """The attack this unit-level `env -i` scrub (see
        render_telegram_service()/render_telegram_hook()'s own comments)
        specifically closes: a BASH_ENV pointed at a file that turns on
        xtrace and installs a DEBUG trap. Bash reads BASH_ENV (when
        present in its environment) and runs that file's contents as
        part of its OWN startup, before a single line of the hook script
        runs - so an in-script guard can never see or stop this, only
        never letting BASH_ENV reach bash in the first place can. Here
        BASH_ENV is injected via `docker exec -e` (ambient environment,
        exactly as a hostile parent process would set it), alongside an
        exported TELEGRAM_BOT_TOKEN canary; the file it points at does
        `set -x` plus `trap '... DEBUG' DEBUG`. If `env -i` is doing its
        job, bash never even opens this file, so neither trace output
        nor the canary nor the real token should ever appear, and the
        hook must still function normally."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="always")
        self._snapshot_offsets(container)

        canary = "canary-token-should-never-leak-anywhere"
        evil_bash_env = "/tmp/sau-evil-bash-env.sh"
        write_proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c", f"cat > {evil_bash_env}"],
            input=(
                b"set -x\n"
                b"trap 'echo DEBUG-TRAP-FIRED-$BASH_COMMAND >&2' DEBUG\n"
            ),
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))

        proc, hits = scan_proc_during(
            container,
            lambda: self._run_hook(
                container, gateway, sink.port,
                outer_env={"BASH_ENV": evil_bash_env, "TELEGRAM_BOT_TOKEN": canary},
            ),
            [self.FAKE_TOKEN],
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(hits, [], "the real bot token must never appear in any process's environ/cmdline")
        self.assertNotIn(self.FAKE_TOKEN, proc.stdout.decode(errors="replace"))
        self.assertNotIn(canary, proc.stdout.decode(errors="replace"))
        self.assertNotIn(b"DEBUG-TRAP-FIRED", proc.stderr)
        self.assertNotIn(self.FAKE_TOKEN, proc.stderr.decode(errors="replace"))
        self.assertNotIn(canary, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "a malicious BASH_ENV must not prevent the hook from functioning")

    def test_check_never_reads_conf_secret_with_xtrace_and_exported_canary(self):
        """detect_telegram_status() must verify the conf's header/keys
        without ever materializing its content into a shell variable -
        proven here by running `check` with SHELLOPTS=xtrace (which
        would otherwise trace every command, including one that touched
        such a variable) and an exported canary shaped like the conf's
        own TELEGRAM_BOT_TOKEN key already present in the environment:
        the real token must never appear in any process's /proc/*/environ
        or /proc/*/cmdline, and neither the real token nor the canary may
        appear in check's own stdout/stderr/JSON output. The canary's OWN
        originating process necessarily shows it in its own /proc entry
        (docker set it up before this script ran), so that is checked
        only against stdout/stderr, never /proc."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)

        canary = "canary-token-should-never-leak-anywhere"
        agent_src = AGENT_PATH.read_text()
        payload = ("export SAU_ACTION=check\n" + agent_src).encode()
        cmd = [
            "docker", "exec", "-i",
            "-e", f"TELEGRAM_BOT_TOKEN={canary}",
            "-e", "SHELLOPTS=xtrace",
            container, "bash", "-s",
        ]

        proc, hits = scan_proc_during(
            container,
            lambda: subprocess.run(cmd, input=payload, capture_output=True, timeout=60),
            [self.FAKE_TOKEN],
        )
        self.assertEqual(hits, [], "the real bot token must never appear in any process's environ/cmdline")
        stdout = proc.stdout.decode(errors="replace")
        stderr = proc.stderr.decode(errors="replace")
        self.assertNotIn(self.FAKE_TOKEN, stdout)
        self.assertNotIn(canary, stdout)
        self.assertNotIn(self.FAKE_TOKEN, stderr)
        self.assertNotIn(canary, stderr)
        result = None
        for line in reversed([l for l in stdout.splitlines() if l.strip()]):
            try:
                result = json.loads(line)
                break
            except ValueError:
                continue
        self.assertIsNotNone(result, stderr)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["telegram_configured"], "true")

    def test_send_failure_hint_never_contains_description(self):
        """Telegram's own JSON "description" field is NEVER surfaced,
        regardless of what it contains - only the numeric error_code and
        the HTTP status are ever returned. A prior version of this
        function tried to redact the description instead of dropping it
        entirely; this proves the token-bearing description text itself
        never reaches the hint at all, not merely that the literal token
        substring is absent from it."""
        container = self._start()
        sink = self._start_sink()
        sink.response = (
            400,
            (
                '{"ok":false,"error_code":400,"description":"Bad Request: chat not found, '
                f"token {self.FAKE_TOKEN} is invalid\"}}"
            ).encode(),
        )
        gateway = container_gateway(container)
        result, proc = run_mail_setup(
            container, self._setup_env(gateway, sink.port, test_flag=True), self.FAKE_TOKEN
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "TELEGRAM_SEND_FAILED")
        self.assertIn("error_code=400", result["error"]["message"])
        self.assertNotIn("chat not found", result["error"]["hint"])
        self.assertNotIn("Bad Request", result["error"]["hint"])
        self.assertNotIn("chat not found", result["error"]["message"])
        self.assertNotIn("Bad Request", result["error"]["message"])
        self.assertNotIn(self.FAKE_TOKEN, json.dumps(result))

    def test_telegram_test_without_prior_setup_fails_closed(self):
        container = self._start()
        result, proc = run_agent(container, {"SAU_ACTION": "telegram-test"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "TELEGRAM_NOT_CONFIGURED")

    def test_check_reports_incomplete_when_dropin_present_but_conf_missing(self):
        """detect_telegram_status() must not fold "drop-in present, conf
        missing" into either "true" or "false" - it is its own distinct
        state, and the hook's own guards already treat a missing/empty
        conf the same as unconfigured (exits silently), so this matches."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)
        # Remove only the conf, leaving the (managed-header-carrying)
        # drop-in in place - simulates a conf that failed to write, or was
        # deleted out of band, without going through telegram-remove.
        docker("exec", container, "rm", "-f", "/etc/server-auto-upgrade/telegram.conf")

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["telegram_configured"], "incomplete")

    def test_telegram_remove_lifecycle(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)
        self._snapshot_offsets(container)

        telegram_paths = (
            "/etc/server-auto-upgrade/telegram.conf",
            "/usr/local/lib/server-auto-upgrade/telegram-notify.sh",
            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh",
            "/etc/systemd/system/sau-telegram-notify.service",
            "/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf",
            "/var/lib/server-auto-upgrade/telegram-run-offsets",
        )
        for path in telegram_paths:
            exists = docker("exec", container, "test", "-e", path)
            self.assertEqual(exists.returncode, 0, f"{path} should exist before telegram-remove")

        remove_result, remove_proc = run_agent(container, {"SAU_ACTION": "telegram-remove"})
        self.assertIsNotNone(remove_result, remove_proc.stderr.decode(errors="replace"))
        self.assertTrue(remove_result["ok"], remove_result)
        self.assertTrue(remove_result["changed"])
        self.assertEqual(remove_result["telegram_configured"], "false")
        self.assertEqual(set(remove_result["removed"]), set(telegram_paths))

        for path in telegram_paths:
            exists = docker("exec", container, "test", "-e", path)
            self.assertNotEqual(exists.returncode, 0, f"{path} should have been removed by telegram-remove")

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["telegram_configured"], "false")

        # Idempotent: a second, redundant call changes nothing and
        # removes nothing further.
        remove_result2, remove_proc2 = run_agent(container, {"SAU_ACTION": "telegram-remove"})
        self.assertIsNotNone(remove_result2, remove_proc2.stderr.decode(errors="replace"))
        self.assertTrue(remove_result2["ok"], remove_result2)
        self.assertFalse(remove_result2["changed"], "second telegram-remove must be a no-op")
        self.assertEqual(remove_result2["removed"], [])

    def test_hook_first_run_on_a_fresh_server_with_no_logs_yet(self):
        """The real end-to-end first-run flow, with NO test-helper
        pre-touching of either log (`pretouch=False`): a brand-new server
        where neither unattended-upgrades log has ever been written,
        telegram-setup already ran, then the (ExecStartPre=-) snapshot
        fires with both logs genuinely absent - a valid baseline (size 0,
        sentinel inode "none"), never a failure - and only THEN does
        unattended-upgrades run for real and create both logs with an
        upgrade in them. on-change must still send, with the package."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        docker("exec", container, "rm", "-rf", "/var/log/unattended-upgrades")
        self._snapshot_offsets(container, pretouch=False)

        self._write_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: first-run-pkg\n",
        )
        self._write_log(
            container,
            "Preparing to unpack .../first-run-pkg_1.0-1_amd64.deb ...\n"
            "Unpacking first-run-pkg (1.0-1) over (0.9-1) ...\n"
            "Setting up first-run-pkg (1.0-1) ...\n",
            path="/var/log/unattended-upgrades/unattended-upgrades-dpkg.log",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "a first-ever run that upgraded a package must still send")
        text = sink.requests[-1]["text"]
        self.assertIn("first-run-pkg", text)
        self.assertNotIn("run-offset state was unavailable", text)

    def test_hook_sends_current_run_with_upgrades(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        # Pre-existing (stale) content from a PRIOR run - the snapshot
        # below records its byte size/inode as the offset to start
        # reading from, so it must never be attributed to the run below.
        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)

        # Appended AFTER the snapshot - this run's own output. The dpkg
        # log lines are real, standard apt/dpkg terminal-output wording
        # (what unattended-upgrades-dpkg.log captures via APT's own
        # status/log redirection for every package dpkg processes):
        # "Preparing to unpack .../<pkg>_<ver>_<arch>.deb ..." followed by
        # "Unpacking <pkg> (<new>) over (<old>) ..." for a genuine
        # upgrade (the "over (" form), vs plain "Unpacking <pkg> (<ver>)
        # ..." with no "over (" for a fresh install - see the next test.
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: foo-pkg bar-pkg\n",
        )
        self._append_log(
            container,
            "Preparing to unpack .../foo-pkg_1.2.3-1ubuntu1_amd64.deb ...\n"
            "Unpacking foo-pkg:amd64 (1.2.3-1ubuntu1) over (1.2.2-1ubuntu1) ...\n"
            "Preparing to unpack .../bar-pkg_4.5.6-1_amd64.deb ...\n"
            "Unpacking bar-pkg (4.5.6-1) over (4.5.5-1) ...\n"
            "Setting up foo-pkg:amd64 (1.2.3-1ubuntu1) ...\n"
            "Setting up bar-pkg (4.5.6-1) ...\n",
            path="/var/log/unattended-upgrades/unattended-upgrades-dpkg.log",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "expected a message for a run with upgraded packages")
        text = sink.requests[-1]["text"]
        self.assertIn("Status: OK", text)
        self.assertIn("Packages upgraded:", text)
        self.assertIn("foo-pkg", text)
        self.assertIn("bar-pkg", text)
        # Never relabeled as an unconfirmed "planned" candidate list -
        # these were confirmed by the dpkg log's own "Unpacking ... over ("
        # lines.
        self.assertNotIn("Packages planned:", text)

    def test_hook_distinguishes_fresh_install_from_upgrade(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n",
        )
        # No "over (" - a fresh install, never a confirmed upgrade of an
        # existing package.
        self._append_log(
            container,
            "Preparing to unpack .../new-pkg_1.0-1_amd64.deb ...\n"
            "Unpacking new-pkg (1.0-1) ...\n"
            "Setting up new-pkg (1.0-1) ...\n",
            path="/var/log/unattended-upgrades/unattended-upgrades-dpkg.log",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "expected a message for a run that installed a new package")
        text = sink.requests[-1]["text"]
        self.assertIn("Packages installed: new-pkg", text)
        self.assertNotIn("Packages upgraded:", text)

    def test_hook_reports_unpacked_not_configured_as_error(self):
        """An "Unpacking <pkg> (<new>) over (<old>) ..." line with NO
        later matching "Setting up <pkg> (<new>) ..." for the same
        package AND version means dpkg never finished configuring it
        (the run was interrupted, lost the lock, etc. strictly between
        the two steps) - this must never be reported as a completed
        "upgraded" package, and must itself imply an error even with no
        other failure signal in the log."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n",
        )
        # foo-pkg is unpacked but never configured; bar-pkg completes
        # normally, proving the two are reported separately rather than
        # one failure masking the other's success.
        self._append_log(
            container,
            "Preparing to unpack .../foo-pkg_2.0-1_amd64.deb ...\n"
            "Unpacking foo-pkg (2.0-1) over (1.0-1) ...\n"
            "Preparing to unpack .../bar-pkg_4.5.6-1_amd64.deb ...\n"
            "Unpacking bar-pkg (4.5.6-1) over (4.5.5-1) ...\n"
            "Setting up bar-pkg (4.5.6-1) ...\n",
            path="/var/log/unattended-upgrades/unattended-upgrades-dpkg.log",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests)
        text = sink.requests[-1]["text"]
        self.assertIn("Status: ERROR", text)
        self.assertIn("Packages unpacked, not configured: foo-pkg", text)
        self.assertIn("Packages upgraded: bar-pkg", text)
        self.assertNotIn("foo-pkg", text.split("Packages upgraded:")[1].split("\n")[0])

    def test_hook_detects_auto_removal_failure(self):
        """Verbatim upstream do_auto_remove() error wording (same source
        as the upgrade_normal() lines elsewhere in this suite):
        `logging.error(_("Auto-removing the packages failed!"))` and
        `logging.error(_("Error message: %s"), error)` - note the
        capital "Error message:" here, vs lowercase "error message:" in
        upgrade_normal(); both are matched case-insensitively."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="only-on-error")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:05,000 ERROR Auto-removing the packages failed!\n"
            "2024-01-01 03:30:05,000 ERROR Error message: dpkg exited with status 1\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port, result="exit-code")
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "expected a message for an auto-removal failure")
        text = sink.requests[-1]["text"]
        self.assertIn("Status: ERROR", text)
        self.assertIn("Error details:", text)
        self.assertIn("dpkg exited with status 1", text)

    def test_hook_reports_held_back_packages_only(self):
        """Verbatim upstream find_kept_packages()/kept_package_excuse()
        line, logged via `logging.info(self.kept_package_excuse(...))` in
        the UPGRADE path (run()), NOT do_auto_remove(): "Package %s is
        marked to be held back." This is unattended-upgrades' genuine
        upgrade-side "kept back" signal (an upgrade candidate held back,
        e.g. by a dpkg hold flag) - --report's on-change policy mirrors
        MailReport by treating this the same as an upgraded/removed
        package: a trigger on its own. See the next test for why
        do_auto_remove()'s OWN, differently-worded aggregate line must
        NOT trigger this same way."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:05,000 INFO Package held-pkg is marked to be held back.\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "an upgrade-side held-back package alone must trigger on-change")
        text = sink.requests[-1]["text"]
        self.assertIn("Packages kept back: held-pkg", text)

    def test_hook_auto_removal_kept_back_does_not_trigger_on_change(self):
        """do_auto_remove()'s own aggregate line - `logging.info(_(
        "Packages that are kept back: %s"), " ".join(sorted(
        pkgs_kept_installed)))` - lists auto-removal CANDIDATES that were
        kept INSTALLED (not upgrade candidates held back; a completely
        different condition, upstream's own naming collision
        notwithstanding). This must never be parsed as the upgrade-side
        held-back signal and must never trigger on-change by itself - the
        two are deliberately distinguished by format ("Package %s is ..."
        singular vs "Packages that are kept back: %s" aggregate)."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:05,000 INFO Packages that are kept back: auto-remove-candidate-pkg\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(
            sink.requests, [],
            "an auto-removal 'kept back' (kept installed) line alone must never trigger on-change",
        )

    def test_hook_reports_blacklisted_held_back_package_only(self):
        """Verbatim upstream kept_package_excuse() line (identical in
        unattended-upgrades 2.8 and 2.13): "Package %s is blacklisted."
        - a package excluded from upgrade by --blacklist, a distinct
        reason from a dpkg hold flag but logged through the exact same
        upgrade-path function, and must trigger on-change the same way."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:05,000 INFO Package blacklisted-pkg is blacklisted.\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "a blacklisted-only run must trigger on-change")
        text = sink.requests[-1]["text"]
        self.assertIn("Packages kept back: blacklisted-pkg", text)

    def test_hook_tracks_multi_arch_packages_independently(self):
        """The pairing key keeps a package's `:arch` qualifier intact, so
        two architecture variants of the same package name are never
        conflated: here amd64 is confirmed (its own "Setting up" line
        matches), while i386 - unpacked but never configured - must be
        reported separately, never silently counted as done just because
        its amd64 sibling was."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n",
        )
        self._append_log(
            container,
            "Preparing to unpack .../multiarch-pkg_2.0-1_amd64.deb ...\n"
            "Unpacking multiarch-pkg:amd64 (2.0-1) over (1.0-1) ...\n"
            "Preparing to unpack .../multiarch-pkg_2.0-1_i386.deb ...\n"
            "Unpacking multiarch-pkg:i386 (2.0-1) over (1.0-1) ...\n"
            "Setting up multiarch-pkg:amd64 (2.0-1) ...\n",
            path="/var/log/unattended-upgrades/unattended-upgrades-dpkg.log",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests)
        text = sink.requests[-1]["text"]
        self.assertIn("Packages upgraded: multiarch-pkg:amd64", text)
        self.assertIn("Packages unpacked, not configured: multiarch-pkg:i386", text)

    def test_hook_multi_arch_fresh_install_confirmed_by_setting_up(self):
        """A fresh (non-upgrade) install is counted as INSTALLED only once
        confirmed by its own matching "Setting up" line, keyed on the
        same `:arch`-qualified name as the "Unpacking" candidate - one
        arch variant installed, another of the SAME package name left
        unconfigured, tracked independently."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n",
        )
        self._append_log(
            container,
            "Preparing to unpack .../newarch-pkg_1.0-1_amd64.deb ...\n"
            "Unpacking newarch-pkg:amd64 (1.0-1) ...\n"
            "Preparing to unpack .../newarch-pkg_1.0-1_i386.deb ...\n"
            "Unpacking newarch-pkg:i386 (1.0-1) ...\n"
            "Setting up newarch-pkg:amd64 (1.0-1) ...\n",
            path="/var/log/unattended-upgrades/unattended-upgrades-dpkg.log",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests)
        text = sink.requests[-1]["text"]
        self.assertIn("Packages installed: newarch-pkg:amd64", text)
        self.assertIn("Packages unpacked, not configured: newarch-pkg:i386", text)

    def test_hook_reports_removed_packages_only(self):
        """Verbatim upstream do_auto_remove() line: `logging.info(_(
        "Packages that were successfully auto-removed: %s"), ...)`."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:05,000 INFO Packages that were successfully auto-removed: gone-pkg\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "removed packages alone must trigger on-change")
        text = sink.requests[-1]["text"]
        self.assertIn("Packages removed: gone-pkg", text)

    def test_hook_ignores_stale_previous_run_log(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        # Content already on disk BEFORE the snapshot - its byte size
        # becomes the offset, so none of it is ever re-read as "this
        # run's" own output even though it has a package list.
        self._write_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: stale-pkg\n",
        )
        self._snapshot_offsets(container)
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(sink.requests, [], "a stale prior run's log must not trigger on-change")

    def test_hook_includes_error_detail_on_failed_run(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="only-on-error")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        # Verbatim upstream error wording (same source as above,
        # upgrade_normal()): `logging.error(_("Installing the upgrades
        # failed!"))` and `logging.error(_("error message: %s"), ...)`.
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: broken-pkg\n"
            "2024-01-01 03:30:05,000 ERROR Installing the upgrades failed!\n"
            "2024-01-01 03:30:05,000 ERROR error message: broken-pkg failed to install\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port, result="exit-code")
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "expected a message for a failed run under only-on-error")
        text = sink.requests[-1]["text"]
        self.assertIn("Status: ERROR", text)
        self.assertIn("Error details:", text)
        self.assertIn("broken-pkg failed to install", text)

    def test_hook_unchanged_run_does_not_send_on_change(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        # A pre-existing reboot-required flag, from well before the
        # snapshot's own mtime, must not by itself count as a change
        # under on-change.
        self._set_reboot_required(container, present=True, mtime_ts="2023-01-01 00:00:00")

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(
            sink.requests,
            [],
            "no packages changed and a pre-existing reboot flag must not trigger on-change",
        )

    def test_hook_reboot_required_never_triggers_on_change(self):
        """Mirrors MailReport: on-change reports on package upgrades/
        installs/removals/held-backs only, never on the reboot-required
        flag by itself - a freshly-introduced reboot-required file, with
        no package data at all, must NOT send under on-change. Reboot
        state is reported purely as context inside a message some other
        signal already decided to send (see the next test)."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        self._set_reboot_required(container, present=True)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(
            sink.requests, [], "a reboot-required flag alone must never trigger on-change"
        )

    def test_hook_reboot_required_is_context_in_a_sent_message(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="always")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        self._set_reboot_required(container, present=True)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "always must send regardless of package/reboot state")
        self.assertIn("Reboot required: true", sink.requests[-1]["text"])

    def _assert_hook_truncates_boundary_safely(self, char):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        # A long run of ONE fixed-width multi-byte UTF-8 character, long
        # enough (even for a 2-byte character, the smallest tested width)
        # that the message exceeds MAX_LEN and the byte-budget cut is
        # virtually certain to land mid-character - proving the trim loop
        # correctly pops back to the nearest character boundary rather
        # than handing Telegram invalid UTF-8.
        long_pkg = (char + "-pkg-") * 700
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            f"2024-01-01 03:30:01,000 INFO Packages that will be upgraded: {long_pkg}\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests)
        raw = sink.requests[-1]["text_raw_bytes"]
        self.assertIsNotNone(raw)
        self.assertLessEqual(len(raw), 4096)
        # Must decode as strict UTF-8 - a byte-boundary truncation bug
        # would corrupt the trailing multi-byte sequence and raise here.
        decoded = raw.decode("utf-8")
        self.assertIn("... truncated", decoded)

    def test_hook_truncates_2byte_utf8_boundary_safely(self):
        self._assert_hook_truncates_boundary_safely("é")

    def test_hook_truncates_3byte_utf8_boundary_safely(self):
        self._assert_hook_truncates_boundary_safely("€")

    def test_hook_truncates_4byte_utf8_boundary_safely(self):
        self._assert_hook_truncates_boundary_safely("\U0001F600")

    def test_hook_truncation_preserves_status_and_error_details(self):
        """Status/hostname/reboot/error details must come BEFORE the
        package list and survive truncation intact - only the
        (unbounded-length) package list itself is ever cut."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="only-on-error")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        long_pkg = "pkg-" * 2000
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            f"2024-01-01 03:30:01,000 INFO Packages that will be upgraded: {long_pkg}\n"
            "2024-01-01 03:30:05,000 ERROR Installing the upgrades failed!\n"
            "2024-01-01 03:30:05,000 ERROR error message: disk full while installing\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port, result="exit-code")
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests)
        text = sink.requests[-1]["text"]
        self.assertIn("Status: ERROR", text)
        self.assertIn("Error details:", text)
        self.assertIn("disk full while installing", text)
        self.assertIn("... truncated", text)

    def test_hook_caps_hostname_and_error_details_within_overall_limit(self):
        """Even with an adversarially oversized hostname AND a huge
        single error-detail line, the final message sent to Telegram must
        still obey the 4096-byte cap, as valid UTF-8."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="only-on-error")

        self._write_log(container, "")
        self._snapshot_offsets(container)
        huge_error_line = "2024-01-01 03:30:05,000 ERROR error message: " + ("x" * 5000)
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: some-pkg\n"
            "2024-01-01 03:30:05,000 ERROR Installing the upgrades failed!\n"
            f"{huge_error_line}\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(
            container, gateway, sink.port, result="exit-code",
            extra_env={"SAU_TG_TEST_HOST": "h" * 1000},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests)
        raw = sink.requests[-1]["text_raw_bytes"]
        self.assertIsNotNone(raw)
        self.assertLessEqual(len(raw), 4096)
        raw.decode("utf-8")
        text = raw.decode("utf-8")
        self.assertIn("Status: ERROR", text)

    def test_hook_detects_log_rotation_by_inode(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        self._snapshot_offsets(container)

        # Simulate logrotate: move the current log to its ".1" rotation,
        # then start a brand-new file at the original path - the recorded
        # UU_INODE no longer matches the new file's inode (and the new
        # file is also smaller than the recorded byte offset), both of
        # which read_appended() must recognize as a rotation rather than
        # silently reading nothing or raising on a negative `tail -c`.
        docker(
            "exec", container, "mv",
            "/var/log/unattended-upgrades/unattended-upgrades.log",
            "/var/log/unattended-upgrades/unattended-upgrades.log.1",
        )
        self._write_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: rotated-pkg\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "expected a message after rotation")
        self.assertIn("rotated-pkg", sink.requests[-1]["text"])

    def test_hook_rotation_with_mismatched_dot_one_marks_data_partial(self):
        """Two rotations happened since the recorded offset: the
        generation the offset was measured against is gone entirely, and
        the CURRENT ".1" is a different, unrelated generation whose own
        inode does not match what was recorded. Reading it from the old
        offset anyway would misattribute whatever bytes land there to
        this run - instead, read_appended() must recognize the inode
        mismatch on ".1" itself and read ONLY the new active file from
        byte 0, surfacing neither the original nor the intermediate
        generation's content, and mark the run's data as partial."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="always")

        self._write_log(
            container,
            "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:00:01,000 INFO Packages that will be upgraded: original-pkg\n",
        )
        self._snapshot_offsets(container)

        # First rotation: the original (recorded) generation moves to
        # ".2" (out of the way, never read directly) and a new log - a
        # different inode - takes over the active path.
        docker(
            "exec", container, "mv",
            "/var/log/unattended-upgrades/unattended-upgrades.log",
            "/var/log/unattended-upgrades/unattended-upgrades.log.2",
        )
        self._write_log(
            container,
            "2024-01-01 03:15:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:15:01,000 INFO Packages that will be upgraded: intermediate-pkg\n",
        )
        # Second rotation: that intermediate generation becomes ".1" -
        # its inode does NOT match the one recorded at snapshot time.
        docker(
            "exec", container, "mv",
            "/var/log/unattended-upgrades/unattended-upgrades.log",
            "/var/log/unattended-upgrades/unattended-upgrades.log.1",
        )
        self._write_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: fresh-pkg\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests)
        text = sink.requests[-1]["text"]
        self.assertIn("fresh-pkg", text)
        self.assertNotIn("original-pkg", text)
        self.assertNotIn("intermediate-pkg", text)
        self.assertIn("could not be verified", text)

    def test_hook_missing_state_file_does_not_send_on_change_without_error(self):
        """With no run-offset state at all (e.g. apt-daily-upgrade.service
        ran once before this plugin's drop-in/ExecStartPre= existed, or
        the state file was removed out of band), no package/log data is
        ever parsed - "on-change" can then only mean the systemd unit
        itself reported failure, never a package signal this run never
        actually read."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")
        # Deliberately no _snapshot_offsets() call - the state file never
        # exists for this run.
        self._append_log(
            container,
            "2024-01-01 03:30:00,000 INFO Starting unattended upgrades script\n"
            "2024-01-01 03:30:01,000 INFO Packages that will be upgraded: ghost-pkg\n",
        )
        self._set_reboot_required(container, present=False)

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(
            sink.requests, [], "missing state + a successful run must not send under on-change"
        )

    def test_hook_missing_state_file_sends_under_always_with_data_note(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="always")

        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "always must send even with no run-offset state")
        text = sink.requests[-1]["text"]
        self.assertIn("run-offset state was unavailable", text)
        self.assertIn("Packages upgraded: none", text)

    def test_hook_missing_state_file_sends_on_systemd_failure(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="on-change")

        proc = self._run_hook(container, gateway, sink.port, result="exit-code")
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "a failing systemd Result must still send with missing state")
        text = sink.requests[-1]["text"]
        self.assertIn("Status: ERROR", text)
        self.assertIn("run-offset state was unavailable", text)

    def test_failed_snapshot_clears_stale_state_file(self):
        """A snapshot invocation that cannot write a fresh state file
        (here: the state directory's inode quota is exhausted, simulating
        an out-of-space/out-of-inodes write failure) must remove any
        EXISTING state file rather than leave it in place: a stale offset
        pair is strictly worse than none, since the hook would otherwise
        silently misattribute an earlier run's log content to a run that
        never actually got fresh state."""
        if not image_pullable("ubuntu:22.04"):
            self.skipTest("could not pull ubuntu:22.04")
        name = f"sau-test-{uuid.uuid4().hex[:10]}"
        # --cap-add SYS_ADMIN: needed only so THIS TEST can mount a tiny,
        # inode-starved tmpfs over /var/lib/server-auto-upgrade from
        # inside the container to simulate the write failure - never
        # required for any normal use of this plugin.
        proc = docker("run", "-d", "--cap-add", "SYS_ADMIN", "--name", name, "ubuntu:22.04", "sleep", "3600", timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.containers.append(name)
        docker("exec", name, "sh", "-c", "apt-get update -qq", timeout=300)

        sink = self._start_sink()
        gateway = container_gateway(name)
        self._configure_telegram(name, gateway, sink.port)

        docker("exec", name, "mkdir", "-p", "/var/lib/server-auto-upgrade")
        # nr_inodes=3: the directory itself plus the one seeded file below
        # already account for most of that budget, leaving no room for
        # mktemp's own new file - a real, kernel-enforced ENOSPC, not a
        # permission trick root could bypass.
        mount_proc = docker(
            "exec", name, "mount", "-t", "tmpfs", "-o", "size=1m,nr_inodes=3",
            "tmpfs", "/var/lib/server-auto-upgrade",
        )
        self.assertEqual(mount_proc.returncode, 0, mount_proc.stderr.decode(errors="replace"))

        write_proc = subprocess.run(
            ["docker", "exec", "-i", name, "sh", "-c",
             "cat > /var/lib/server-auto-upgrade/telegram-run-offsets"],
            input=b"UU_OFFSET=0\nUU_INODE=1\nDPKG_OFFSET=0\nDPKG_INODE=1\n",
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))
        exists_before = docker("exec", name, "test", "-e", "/var/lib/server-auto-upgrade/telegram-run-offsets")
        self.assertEqual(exists_before.returncode, 0)

        snap_proc = docker("exec", name, "bash",
                            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh")
        # ExecStartPre=- semantics (and this script's own `exit 0` on every
        # failure path) mean it never reports a failure exit code itself.
        self.assertEqual(snap_proc.returncode, 0, snap_proc.stderr.decode(errors="replace"))

        exists_after = docker("exec", name, "test", "-e", "/var/lib/server-auto-upgrade/telegram-run-offsets")
        self.assertNotEqual(
            exists_after.returncode, 0,
            "a failed snapshot must remove the stale state file, not leave it in place",
        )

    def test_snapshot_script_never_chmods_a_preexisting_state_dir(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)
        docker("exec", container, "mkdir", "-p", "/var/lib/server-auto-upgrade")
        docker("exec", container, "chmod", "0750", "/var/lib/server-auto-upgrade")
        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")

        self._snapshot_offsets(container)

        mode = (
            docker("exec", container, "stat", "-c", "%a", "/var/lib/server-auto-upgrade")
            .stdout.decode()
            .strip()
        )
        self.assertEqual(
            mode, "750", "the snapshot script must never chmod a pre-existing state directory"
        )

    def test_snapshot_writes_a_valid_baseline_when_logs_do_not_exist_yet(self):
        """A log that simply does not exist yet (e.g. the very first
        apt-daily-upgrade.service run after telegram-setup, before
        unattended-upgrades has ever written to it) is a VALID,
        deliberate baseline, not a failure: the snapshot still writes a
        state file, recording size 0 and the sentinel inode "none" for
        that log (see render_telegram_snapshot()'s own stat_log()) - so
        the hook correctly reads the log in full once it is actually
        created during a later run, rather than silently suppressing
        that run's own data (see test_hook_first_run_on_a_fresh_server_
        with_no_logs_yet for the end-to-end version of this)."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)
        # Deliberately no log content written - neither log exists yet.
        docker("exec", container, "rm", "-rf", "/var/log/unattended-upgrades")

        snap_proc = docker("exec", container, "bash",
                            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh")
        self.assertEqual(snap_proc.returncode, 0, snap_proc.stderr.decode(errors="replace"))

        state_path = "/var/lib/server-auto-upgrade/telegram-run-offsets"
        exists = docker("exec", container, "test", "-e", state_path)
        self.assertEqual(
            exists.returncode, 0,
            "a missing log is a valid baseline - the snapshot must still write a state file",
        )
        content = docker("exec", container, "cat", state_path).stdout.decode()
        self.assertIn("UU_OFFSET=0", content)
        self.assertIn("UU_INODE=none", content)
        self.assertIn("DPKG_OFFSET=0", content)
        self.assertIn("DPKG_INODE=none", content)

    def test_write_managed_file_never_chmods_a_preexisting_directory(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        docker("exec", container, "mkdir", "-p", "/etc/server-auto-upgrade")
        docker("exec", container, "chmod", "0700", "/etc/server-auto-upgrade")

        self._configure_telegram(container, gateway, sink.port)

        mode = (
            docker("exec", container, "stat", "-c", "%a", "/etc/server-auto-upgrade")
            .stdout.decode()
            .strip()
        )
        self.assertEqual(
            mode, "700", "write_managed_file must never chmod a directory it did not create"
        )

    def test_telegram_remove_skips_unowned_file(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)
        self._snapshot_offsets(container)

        # Overwrites the hook script with content carrying NO managed
        # header - stands in for an operator's own file placed at the
        # same path (or a pre-header-convention leftover), which
        # telegram-remove must leave alone rather than delete outright.
        write_proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c",
             "cat > /usr/local/lib/server-auto-upgrade/telegram-notify.sh"],
            input=b"#!/bin/sh\necho not-managed-by-us\n",
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))

        remove_result, remove_proc = run_agent(container, {"SAU_ACTION": "telegram-remove"})
        self.assertIsNotNone(remove_result, remove_proc.stderr.decode(errors="replace"))
        self.assertTrue(remove_result["ok"], remove_result)
        hook_path = "/usr/local/lib/server-auto-upgrade/telegram-notify.sh"
        self.assertIn(hook_path, remove_result["skipped"])
        self.assertNotIn(hook_path, remove_result["removed"])

        exists = docker("exec", container, "test", "-e", hook_path)
        self.assertEqual(exists.returncode, 0, "an unowned file must survive telegram-remove")

        for path in (
            "/etc/server-auto-upgrade/telegram.conf",
            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh",
            "/etc/systemd/system/sau-telegram-notify.service",
            "/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf",
        ):
            exists = docker("exec", container, "test", "-e", path)
            self.assertNotEqual(exists.returncode, 0, f"{path} should still have been removed")

    def test_telegram_remove_skips_file_mentioning_header_not_as_first_line(self):
        """Ownership requires the managed header to be the file's EXACT
        first line (or first line after a shebang) - a file that merely
        MENTIONS the header string somewhere else in its content (e.g. an
        operator's script with a comment quoting it, or a log excerpt
        embedded in a README) must still be treated as unowned and left
        alone, not deleted just because the marker string appears
        somewhere in it."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)
        self._snapshot_offsets(container)

        write_proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c",
             "cat > /usr/local/lib/server-auto-upgrade/telegram-notify.sh"],
            input=(
                b"#!/bin/sh\n"
                b"# this script was NOT written by server-auto-upgrade, it just\n"
                b"# mentions the string '# managed by server-auto-upgrade' here\n"
                b"echo hello\n"
            ),
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))

        remove_result, remove_proc = run_agent(container, {"SAU_ACTION": "telegram-remove"})
        self.assertIsNotNone(remove_result, remove_proc.stderr.decode(errors="replace"))
        self.assertTrue(remove_result["ok"], remove_result)
        hook_path = "/usr/local/lib/server-auto-upgrade/telegram-notify.sh"
        self.assertIn(hook_path, remove_result["skipped"])
        self.assertNotIn(hook_path, remove_result["removed"])

        exists = docker("exec", container, "test", "-e", hook_path)
        self.assertEqual(
            exists.returncode, 0,
            "a file only mentioning the header string (not as its first/second line) must survive",
        )

    def test_check_reports_incomplete_when_conf_present_but_dropin_missing(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)
        docker(
            "exec", container, "rm", "-f",
            "/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf",
        )

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["telegram_configured"], "incomplete")

    def test_check_reports_incomplete_for_unrelated_nonempty_conf(self):
        """`telegram_configured` must be "true" only when the conf is
        actually OURS and usable (managed header as its first line, plus
        non-empty TOKEN and CHAT_ID keys) - never merely because a
        non-empty file happens to exist at that path. An unrelated file
        (any content, no header, no recognizable keys) must report
        "incomplete", not "true"."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port)

        write_proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c",
             "cat > /etc/server-auto-upgrade/telegram.conf"],
            input=b"this file has nothing to do with this plugin\nSOME_OTHER_KEY=value\n",
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["telegram_configured"], "incomplete")

    def test_status_and_hook_agree_on_valid_then_empty_duplicate_token(self):
        """A hand-edited or corrupted conf with TELEGRAM_BOT_TOKEN set
        twice - a real value, then an empty one - must make `check` and
        the hook agree: both must treat this as NOT configured, since the
        hook's own read loop assigns each key in file order, so the LAST
        (empty) line wins and it refuses to send. detect_telegram_status()
        now checks the LAST matching line the same way, so it must report
        "incomplete" here rather than "true" (which an earlier version -
        checking only "does ANY line match" - incorrectly did, even
        though the hook itself would silently refuse to run)."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self._configure_telegram(container, gateway, sink.port, report="always")
        self._snapshot_offsets(container)

        write_proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c",
             "cat > /etc/server-auto-upgrade/telegram.conf"],
            input=(
                b"# managed by server-auto-upgrade\n"
                + f"TELEGRAM_BOT_TOKEN={self.FAKE_TOKEN}\n".encode()
                + b"TELEGRAM_CHAT_ID=" + self.CHAT_ID.encode() + b"\n"
                + b"TELEGRAM_BOT_TOKEN=\n"
            ),
            capture_output=True,
        )
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr.decode(errors="replace"))
        docker("exec", container, "chmod", "600", "/etc/server-auto-upgrade/telegram.conf")

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["telegram_configured"], "incomplete")

        self._write_log(container, "2024-01-01 03:00:00,000 INFO Starting unattended upgrades script\n")
        proc = self._run_hook(container, gateway, sink.port)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertEqual(
            sink.requests, [],
            "the hook's own last-assignment-wins read loop must refuse to send with an empty token",
        )

    def test_apply_then_telegram_setup_then_rollback_undoes_only_telegram(self):
        """The documented setup -> apply -> rollback ordering (apply
        FIRST, then telegram-setup): a single rollback right after
        telegram-setup must undo only telegram-setup, leaving apply's own
        earlier change intact - proving rollback's "undo the most recent
        command" semantics actually let Telegram be undone, which the
        OLD doc order (telegram-setup before apply) made impossible."""
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)

        apply_result, apply_proc = run_agent(
            container, {"SAU_ACTION": "apply", "SAU_BLACKLIST_B64": b64(["apply-marker-pkg$"])}
        )
        self.assertIsNotNone(apply_result, apply_proc.stderr.decode(errors="replace"))
        self.assertTrue(apply_result["ok"], apply_result)
        self.assertTrue(apply_result["changed"])

        setup_result, setup_proc = run_mail_setup(
            container, self._setup_env(gateway, sink.port), self.FAKE_TOKEN
        )
        self.assertIsNotNone(setup_result, setup_proc.stderr.decode(errors="replace"))
        self.assertTrue(setup_result["ok"], setup_result)
        self.assertTrue(setup_result["changed"])

        rollback_result, rollback_proc = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(rollback_result, rollback_proc.stderr.decode(errors="replace"))
        self.assertTrue(rollback_result["ok"], rollback_result)

        for path in (
            "/etc/server-auto-upgrade/telegram.conf",
            "/usr/local/lib/server-auto-upgrade/telegram-notify.sh",
            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh",
            "/etc/systemd/system/sau-telegram-notify.service",
            "/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf",
        ):
            exists = docker("exec", container, "test", "-e", path)
            self.assertNotEqual(exists.returncode, 0, f"{path} should have been removed by rollback")

        # apply's own, earlier change must survive untouched.
        content = docker("exec", container, "cat", OWNED_PATHS[1]).stdout
        self.assertIn(b'"apply-marker-pkg$"', content)

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertEqual(check_result["telegram_configured"], "false")


FEDORA_OWNED_PATHS = [
    "/etc/dnf/automatic.conf",
    "/etc/systemd/system/dnf5-automatic.timer.d/override.conf",
    "/etc/needrestart/conf.d/50-server-auto-upgrade.conf",
    "/usr/local/lib/server-auto-upgrade/dnf-mail-relay.sh",
]


def start_fedora_container(image, containers_registry, timeout=180):
    """start_container()'s own `apt-get update` warm-up is apt-specific;
    dnf5-plugin-automatic/msmtp/curl/needrestart are all installed fresh by
    the agent/tests themselves as each test needs them, so this container
    needs no package-manager warm-up at all beyond actually starting."""
    if not image_pullable(image):
        raise unittest.SkipTest(f"could not pull {image}; reporting explicitly instead of silently skipping")
    name = f"sau-test-{uuid.uuid4().hex[:10]}"
    proc = docker("run", "-d", "--name", name, image, "sleep", "3600", timeout=timeout)
    if proc.returncode != 0:
        raise AssertionError(f"failed to start container for {image}: {proc.stderr.decode(errors='replace')}")
    containers_registry.append(name)
    return name


@unittest.skipUnless(DOCKER_AVAILABLE and RUN_DOCKER_TESTS, SKIP_REASON or "")
class FedoraIntegrationTests(unittest.TestCase):
    """Fedora 42/43/44 (dnf5/dnf5-plugin-automatic backend): the same
    check/apply/verify/rollback and mail-setup/telegram-setup coverage as
    UbuntuIntegrationTests/DebianIntegrationTests/MailRelayIntegrationTests/
    TelegramIntegrationTests above, against the real dnf5 stack. The
    notification hook's own package/error parsing (render_telegram_hook_dnf())
    is exercised via the SAU_TEST_MODE-only SAU_TG_TEST_JOURNAL override
    (base64-encoded canned journal text) rather than a real journalctl
    invocation: these containers have no real systemd/journald PID 1
    either, the exact same reason TelegramIntegrationTests above feeds the
    apt-side hook canned log files instead of waiting for a real
    apt-daily-upgrade.service run."""

    containers = []
    FAKE_TOKEN = "123456789:" + "B" * 35
    CHAT_ID = "-1009876543210"
    FROM_ADDR = "server-updates@example.com"

    @classmethod
    def tearDownClass(cls):
        for name in cls.containers:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)

    def _start(self, image="fedora:42"):
        return start_fedora_container(image, self.containers)

    def _assert_lifecycle(self, image):
        container = self._start(image)

        baseline = snapshot_owned_paths(container, paths=FEDORA_OWNED_PATHS)
        self.assertTrue(all(v is None for v in baseline.values()), baseline)

        result, proc = run_agent(container, {"SAU_ACTION": "check"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["os"]["id"], "fedora")
        # check must never write anything.
        exists = docker("exec", container, "test", "-e", FEDORA_OWNED_PATHS[0])
        self.assertNotEqual(exists.returncode, 0, "check must not write /etc/dnf/automatic.conf")

        apply_env = {
            "SAU_ACTION": "apply",
            "SAU_INCLUDE_UPDATES": "1",
            "SAU_UPGRADE_TIME": "04:00",
            "SAU_NEEDRESTART": "list",
            "SAU_BLACKLIST_B64": b64(["sau-test-pkg$"]),
            "SAU_MAIL": "admin@example.com",
            "SAU_DL_LIMIT": "512",
        }
        result, proc = run_agent(container, apply_env, timeout=600)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])

        self.assertTrue(any("NO_MTA" in w for w in result["warnings"]), result["warnings"])
        self.assertTrue(
            any("BLACKLIST_UNSUPPORTED_ON_FEDORA" in w for w in result["warnings"]), result["warnings"]
        )

        conf = docker("exec", container, "cat", FEDORA_OWNED_PATHS[0]).stdout.decode()
        self.assertIn("upgrade_type = default", conf)
        self.assertIn("email_to = admin@example.com", conf)
        self.assertIn("throttle = 512k", conf)
        self.assertNotIn("sau-test-pkg$", conf, "--blacklist must never be applied on Fedora")

        self.assertEqual(result["verify"]["apt_config_missing"], [])
        self.assertEqual(result["verify"]["dry_run_upgrade"]["ok"], True)
        # No real systemd PID 1 in these containers either.
        self.assertEqual(result["verify"]["timers"]["enabled"]["apt_daily"], "unknown")
        self.assertEqual(result["verify"]["timers"]["active"]["apt_daily"], "unknown")
        self.assertTrue(any("systemd" in w for w in result["warnings"]), result["warnings"])

        pkg_check = docker("exec", container, "rpm", "-q", "dnf5-plugin-automatic")
        self.assertEqual(pkg_check.returncode, 0, pkg_check.stdout + pkg_check.stderr)

        # needrestart has no dnf5 integration at all (dnf5 never loads the
        # dnf4-only python plugin needrestart ships for Fedora - verified
        # directly against a real container): --needrestart must never
        # render a config on this backend, regardless of what is actually
        # installed, and must always warn instead.
        needrestart_exists = docker("exec", container, "test", "-e", OWNED_PATHS[3])
        self.assertNotEqual(needrestart_exists.returncode, 0, "needrestart conf must never render on Fedora")
        self.assertTrue(
            any("NEEDRESTART_UNSUPPORTED_ON_FEDORA" in w for w in result["warnings"]), result["warnings"]
        )

        timer_exists = docker("exec", container, "test", "-e", FEDORA_OWNED_PATHS[1])
        self.assertEqual(timer_exists.returncode, 0, "dnf5-automatic.timer override should have been written")

        relay_exists = docker("exec", container, "test", "-e", FEDORA_OWNED_PATHS[3])
        self.assertEqual(relay_exists.returncode, 0, "the mail relay wrapper should have been written")
        relay_mode = docker("exec", container, "stat", "-c", "%a", FEDORA_OWNED_PATHS[3]).stdout.decode().strip()
        self.assertEqual(relay_mode, "755")

        result2, proc2 = run_agent(container, apply_env, timeout=600)
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"], "second apply must be a no-op")

        result3, proc3 = run_agent(container, {"SAU_ACTION": "rollback"})
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)

        after_rollback = snapshot_owned_paths(container, paths=FEDORA_OWNED_PATHS)
        self.assertEqual(after_rollback, baseline)

    def test_fedora_42(self):
        self._assert_lifecycle("fedora:42")

    def test_fedora_43(self):
        self._assert_lifecycle("fedora:43")

    def test_fedora_44(self):
        self._assert_lifecycle("fedora:44")

    def test_needrestart_never_written_even_when_actually_installed(self):
        # needrestart's Fedora package ships only a dnf4 python plugin
        # (requires python3-dnf-plugins-core, not installed by default) -
        # dnf5 (a separate C++ plugin architecture) never loads it, even
        # once the package itself is present. Installing it for real here
        # proves the warning/no-op behavior holds regardless of install
        # state, not just in the common (not-installed) case above.
        container = self._start()
        install = docker("exec", container, "dnf5", "-y", "install", "needrestart", timeout=300)
        self.assertEqual(install.returncode, 0, install.stdout + install.stderr)

        result, proc = run_agent(container, {"SAU_ACTION": "apply", "SAU_NEEDRESTART": "auto"}, timeout=300)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        exists = docker("exec", container, "test", "-e", OWNED_PATHS[3])
        self.assertNotEqual(exists.returncode, 0, "needrestart conf must never render on Fedora")
        self.assertTrue(
            any("NEEDRESTART_UNSUPPORTED_ON_FEDORA" in w for w in result["warnings"]), result["warnings"]
        )

    def test_old_fedora_rejected_before_any_privileged_action(self):
        container = self._start("fedora:40")
        result, proc = run_agent(container, {"SAU_ACTION": "apply"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

    def _start_sink(self):
        sink = FakeSMTPServer()
        self.addCleanup(sink.stop)
        return sink

    def test_mail_setup_and_mail_test_lifecycle(self):
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self.assertTrue(gateway, "could not determine the container's docker bridge gateway")

        exists = docker("exec", container, "test", "-e", "/etc/msmtprc")
        self.assertNotEqual(exists.returncode, 0, "/etc/msmtprc must not pre-exist on a bare image")

        env = {
            "SAU_ACTION": "mail-setup",
            "SAU_MAIL_FROM": self.FROM_ADDR,
            "SAU_TEST_MODE": "1",
            "SAU_SMTP_TEST_HOST": gateway,
            "SAU_SMTP_TEST_PORT": str(sink.port),
            "SAU_MAIL_TEST_TO": "friend@example.com",
        }
        result, proc = run_mail_setup(container, env, "re_fake_test_api_key_never_real", timeout=300)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(result["mail_relay"], "msmtp-resend")
        self.assertTrue(result["verify"]["sendmail_is_msmtp"])
        self.assertEqual(result["verify"]["msmtprc_mode"], "600")
        self.assertEqual(result["verify"]["msmtprc_owner"], "root")

        # Fedora's own msmtp package wires itself into the "mta"
        # alternative automatically (no separate "-mta" subpackage the way
        # Debian splits msmtp/msmtp-mta) - verified here against the real
        # package, not assumed.
        pkg_check = docker("exec", container, "rpm", "-q", "msmtp")
        self.assertEqual(pkg_check.returncode, 0, pkg_check.stdout + pkg_check.stderr)
        self.assertTrue(sink.transactions, "expected at least one delivered message")
        self.assertEqual(sink.transactions[-1]["mail_from"], self.FROM_ADDR)

    def test_mail_report_only_on_error_sends_on_real_dnf5_failure(self):
        # Verified live (see dnf-mail-relay.sh's own comment) that
        # stdin_format="{body}" is bound to ONLY the "Resolved
        # transaction/Downloading packages" report section -
        # automatic.cpp's own short_message() failure sentence never
        # appears there, only in {subject}. This test reproduces a real
        # dnf5 failure end to end (never a canned string) the same way
        # that was verified: a local file:// repo serving one package
        # whose RPM is corrupted AFTER createrepo_c captured its correct
        # checksum, so dnf5's own download-time checksum verification
        # fails - a genuine "Failed to install upgrades." run, not a
        # simulated one - and proves the real mail relay still delivers
        # under --mail-report only-on-error.
        container = self._start()
        sink = self._start_sink()
        gateway = container_gateway(container)
        self.assertTrue(gateway, "could not determine the container's docker bridge gateway")

        mail_setup_env = {
            "SAU_ACTION": "mail-setup",
            "SAU_MAIL_FROM": self.FROM_ADDR,
            "SAU_TEST_MODE": "1",
            "SAU_SMTP_TEST_HOST": gateway,
            "SAU_SMTP_TEST_PORT": str(sink.port),
        }
        result, proc = run_mail_setup(container, mail_setup_env, "re_fake_test_api_key_never_real", timeout=300)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        del sink.transactions[:]  # clear the mail-setup verification send itself

        apply_result, apply_proc = run_agent(
            container,
            {
                "SAU_ACTION": "apply",
                # --include-updates (upgrade_type=default) so the fake
                # local-repo package below is actually considered: with
                # the default upgrade_type=security now genuinely
                # effective (see DNF_AUTOMATIC_CONF's own comment in
                # setup_paths()), dnf5 filters a package with no
                # security-advisory metadata out of the candidate list
                # entirely, regardless of --installupdates/
                # --downloadupdates on the later direct dnf5 call below.
                "SAU_INCLUDE_UPDATES": "1",
                "SAU_MAIL": "admin@example.com",
                "SAU_MAIL_REPORT": "only-on-error",
            },
            timeout=600,
        )
        self.assertIsNotNone(apply_result, apply_proc.stderr.decode(errors="replace"))
        self.assertTrue(apply_result["ok"], apply_result)

        install = docker("exec", container, "dnf5", "-y", "install", "rpm-build", "createrepo_c", timeout=300)
        self.assertEqual(install.returncode, 0, install.stdout + install.stderr)

        setup_repo = docker(
            "exec",
            container,
            "bash",
            "-c",
            """
set -e
mkdir -p /root/rpmbuild/SPECS /repo
# Epoch 999 (RPM's version comparison always orders by epoch first,
# ahead of version/release) guarantees this fake package is picked over
# whatever the real Fedora updates repo's own "setup" package has
# advanced to by the time this test runs - a fixed version number here
# (an earlier revision used Version: 2.15.1 with no epoch) silently stops
# exercising the intended failure at all once the real repo's own
# version catches up to or passes it: dnf5 then prefers the real,
# uncorrupted package instead and the whole run quietly succeeds.
cat > /root/rpmbuild/SPECS/setup.spec <<'EOS'
Name: setup
Epoch: 999
Version: 1
Release: 1
Summary: fake upgrade for test
License: MIT
BuildArch: noarch
%description
fake
%files
%changelog
EOS
rpmbuild -bb /root/rpmbuild/SPECS/setup.spec >/dev/null
cp /root/rpmbuild/RPMS/noarch/setup-1-1.noarch.rpm /repo/
createrepo_c /repo >/dev/null
echo CORRUPTED_PAYLOAD_GARBAGE >> /repo/setup-1-1.noarch.rpm
cat > /etc/yum.repos.d/sau-test-local.repo <<'EOR'
[sau-test-local]
name=sau test local
baseurl=file:///repo
enabled=1
gpgcheck=0
skip_if_unavailable=False
EOR
dnf5 makecache --refresh >/dev/null
""",
            timeout=120,
        )
        self.assertEqual(setup_repo.returncode, 0, setup_repo.stdout + setup_repo.stderr)

        run = docker("exec", container, "dnf5", "automatic", "--installupdates", "--downloadupdates", timeout=300)
        self.assertNotEqual(run.returncode, 0, "expected a genuine download/checksum failure")

        self.assertTrue(sink.transactions, "a real dnf5 failure under only-on-error must still deliver mail")
        message = sink.transactions[-1]
        self.assertEqual(message["mail_from"], self.FROM_ADDR)
        self.assertIn("Failed to install upgrades.", message["data"])

    def test_apply_verifies_hardened_config_via_sudo(self):
        # Regression for: dnf_automatic_conf_chain() used to filter with
        # a plain [ -r "$f" ] as the unprivileged SSH user before ever
        # reaching v_dnf_config()'s own sudo cat. A security-conscious
        # admin hardening /etc/dnf/automatic.conf itself to 0600 root:root
        # after it was written (this plugin's own managed file - not a
        # conf.d drop-in; dnf5 does not read automatic.conf.d at all, see
        # DNF_AUTOMATIC_CONF's own comment in setup_paths()) is exactly
        # the realistic case that filter broke: the file would vanish
        # from the chain BEFORE ever reaching sudo cat, so v_dnf_config()
        # would see an effectively EMPTY real config and misreport every
        # one of this plugin's own settings as missing - turning a
        # harmless permissions hardening step into a false VERIFY_FAILED
        # on the very next apply. This runs as a genuinely unprivileged,
        # passwordless-sudo user (never root directly) against the real
        # hardened file, so the whole privilege path is exercised, not
        # simulated.
        #
        # Exercised via a second `apply`, not `check`/`status`: those two
        # are deliberately read-only and never call check_privilege() at
        # all (see README.md's own Security section), so SUDO_CMD stays
        # empty for them regardless of this fix - by design. That does
        # NOT mean they are exempt from reading a hardened file
        # correctly: see dnf_conf_chain_read()'s own opportunistic,
        # best-effort `sudo -n` fallback for exactly that path (used only
        # when SUDO_CMD is empty), and
        # test_check_verifies_hardened_config_via_sudo_fallback/
        # test_check_without_sudo_reports_unreadable_hardened_config
        # below for it exercised against a real hardened file, with and
        # without passwordless sudo available. This test instead covers
        # `apply`, which DOES call check_privilege() first (populating
        # SUDO_CMD for the sudo user actually running it here), and whose
        # own post-write run_verification() call happens unconditionally,
        # even when nothing on disk needs to change.
        container = self._start()
        install_sudo = docker("exec", container, "dnf5", "-y", "install", "sudo", timeout=300)
        self.assertEqual(install_sudo.returncode, 0, install_sudo.stdout + install_sudo.stderr)

        username = "sauuser"
        useradd = docker("exec", container, "useradd", "-m", "-s", "/bin/bash", username)
        self.assertEqual(useradd.returncode, 0, useradd.stderr.decode(errors="replace"))
        sudoers = docker(
            "exec",
            container,
            "sh",
            "-c",
            f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/{username} "
            f"&& chmod 0440 /etc/sudoers.d/{username}",
        )
        self.assertEqual(sudoers.returncode, 0, sudoers.stderr.decode(errors="replace"))

        result, proc = run_agent(container, {"SAU_ACTION": "apply"}, user=username, timeout=600)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)

        harden = docker(
            "exec", container, "chmod", "0600", "/etc/dnf/automatic.conf",
        )
        self.assertEqual(harden.returncode, 0, harden.stderr.decode(errors="replace"))
        unreadable = docker(
            "exec", container, "sudo", "-u", username, "test", "-r", "/etc/dnf/automatic.conf",
        )
        self.assertNotEqual(unreadable.returncode, 0, "the hardened file must genuinely be unreadable as sauuser")

        # Nothing on disk needs to change (same profile as the first
        # apply), but run_verification() still runs unconditionally as
        # part of do_apply() - with SUDO_CMD already populated for this
        # sudo user by check_privilege() above. This must succeed,
        # reading the hardened file via sudo and finding its content
        # already matches - not fail closed just because this plugin's
        # own output was hardened after being written.
        apply2_result, apply2_proc = run_agent(container, {"SAU_ACTION": "apply"}, user=username, timeout=600)
        self.assertIsNotNone(apply2_result, apply2_proc.stderr.decode(errors="replace"))
        self.assertTrue(apply2_result["ok"], apply2_result)
        self.assertEqual(apply2_result["verify"]["apt_config_missing"], [], apply2_result)

    def test_check_verifies_hardened_config_via_sudo_fallback(self):
        # check/status never call check_privilege() (deliberately - see
        # README.md's own Security section), so SUDO_CMD stays empty for
        # them regardless of this fix. dnf_conf_chain_read()'s own
        # comment in sau-agent.sh documents the real bug this covers: an
        # earlier revision's `"${SUDO_CMD[@]}" cat ... || true` swallowed
        # a permission-denied read of a root-only hardened
        # /etc/dnf/automatic.conf, silently comparing against an
        # incomplete chain - this is the real-world instance of exactly
        # that: a genuinely unprivileged, passwordless-sudo SSH user
        # running `check` against a real hardened file, never root
        # directly, with a real sudoers entry, never a stub.
        container = self._start()
        install_sudo = docker("exec", container, "dnf5", "-y", "install", "sudo", timeout=300)
        self.assertEqual(install_sudo.returncode, 0, install_sudo.stdout + install_sudo.stderr)

        username = "sauchecker"
        useradd = docker("exec", container, "useradd", "-m", "-s", "/bin/bash", username)
        self.assertEqual(useradd.returncode, 0, useradd.stderr.decode(errors="replace"))
        sudoers = docker(
            "exec",
            container,
            "sh",
            "-c",
            f"echo '{username} ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/{username} "
            f"&& chmod 0440 /etc/sudoers.d/{username}",
        )
        self.assertEqual(sudoers.returncode, 0, sudoers.stderr.decode(errors="replace"))

        apply_result, apply_proc = run_agent(container, {"SAU_ACTION": "apply"}, timeout=600)
        self.assertIsNotNone(apply_result, apply_proc.stderr.decode(errors="replace"))
        self.assertTrue(apply_result["ok"], apply_result)

        harden = docker("exec", container, "chmod", "0600", "/etc/dnf/automatic.conf")
        self.assertEqual(harden.returncode, 0, harden.stderr.decode(errors="replace"))
        unreadable = docker(
            "exec", container, "sudo", "-u", username, "test", "-r", "/etc/dnf/automatic.conf",
        )
        self.assertNotEqual(unreadable.returncode, 0, "the hardened file must genuinely be unreadable as sauchecker")

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"}, user=username, timeout=120)
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertTrue(check_result["ok"], check_result)
        self.assertFalse(check_result["verify"]["apt_config_unreadable"], check_result["verify"])
        self.assertEqual(check_result["verify"]["apt_config_missing"], [], check_result["verify"])

    def test_check_without_sudo_reports_unreadable_hardened_config(self):
        # The other half of the same fix: a caller with NO passwordless
        # sudo configured at all (the realistic case for most SSH
        # automation users, and this plugin's own stated prerequisite is
        # root OR passwordless sudo - never assumed present) must get an
        # explicit, honest "this could not be verified" signal, never a
        # falsely clean apt_config_missing: [] that looks identical to a
        # config that was actually checked and found to match. check
        # itself must still stay read-only and report ok:true (it is
        # read-only by contract - it must never hard-fail just because
        # one file in the chain happens to be unreadable).
        container = self._start()

        username = "saunosudo"
        useradd = docker("exec", container, "useradd", "-m", "-s", "/bin/bash", username)
        self.assertEqual(useradd.returncode, 0, useradd.stderr.decode(errors="replace"))

        apply_result, apply_proc = run_agent(container, {"SAU_ACTION": "apply"}, timeout=600)
        self.assertIsNotNone(apply_result, apply_proc.stderr.decode(errors="replace"))
        self.assertTrue(apply_result["ok"], apply_result)

        harden = docker("exec", container, "chmod", "0600", "/etc/dnf/automatic.conf")
        self.assertEqual(harden.returncode, 0, harden.stderr.decode(errors="replace"))
        unreadable = docker(
            "exec", container, "sudo", "-u", username, "test", "-r", "/etc/dnf/automatic.conf",
        )
        self.assertNotEqual(unreadable.returncode, 0, "the hardened file must genuinely be unreadable as saunosudo")
        no_sudo = docker("exec", container, "sudo", "-u", username, "sudo", "-n", "true")
        self.assertNotEqual(no_sudo.returncode, 0, "saunosudo must genuinely have no passwordless sudo configured")

        check_result, check_proc = run_agent(container, {"SAU_ACTION": "check"}, user=username, timeout=120)
        self.assertIsNotNone(check_result, check_proc.stderr.decode(errors="replace"))
        self.assertTrue(check_result["ok"], check_result)
        self.assertTrue(check_result["verify"]["apt_config_unreadable"], check_result["verify"])
        self.assertEqual(check_result["verify"]["apt_config_missing"], [], check_result["verify"])

    def _telegram_setup_env(self, gateway, sink_port, test_flag=False):
        env = {
            "SAU_ACTION": "telegram-setup",
            "SAU_TEST_MODE": "1",
            "SAU_TG_API_BASE": f"http://{gateway}:{sink_port}",
            "SAU_TG_CHAT_ID": self.CHAT_ID,
        }
        if test_flag:
            env["SAU_TG_TEST"] = "1"
        return env

    def test_telegram_setup_lifecycle(self):
        container = self._start()
        sink = FakeTelegramServer()
        self.addCleanup(sink.stop)
        gateway = container_gateway(container)
        self.assertTrue(gateway, "could not determine the container's docker bridge gateway")

        result, proc = run_mail_setup(
            container, self._telegram_setup_env(gateway, sink.port, test_flag=True), self.FAKE_TOKEN, timeout=300
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(result["telegram_configured"], "true")
        self.assertTrue(result["test_message_sent"])

        # The dnf backend attaches its drop-in to dnf5-automatic.service.d,
        # never apt-daily-upgrade.service.d, and - like the apt backend -
        # DOES write the pre-run snapshot script via ExecStartPre=- (see
        # render_telegram_snapshot_dnf()'s own comment): a journal cursor
        # captured before dnf5-automatic.service itself starts is what
        # lets the very first run after telegram-setup still report
        # packages, instead of having nothing to diff against.
        for path in (
            "/etc/systemd/system/sau-telegram-notify.service",
            "/etc/systemd/system/dnf5-automatic.service.d/50-server-auto-upgrade-telegram.conf",
            "/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh",
        ):
            exists = docker("exec", container, "test", "-e", path)
            self.assertEqual(exists.returncode, 0, path)

        pkg_check = docker("exec", container, "rpm", "-q", "curl")
        self.assertEqual(pkg_check.returncode, 0, pkg_check.stdout + pkg_check.stderr)
        self.assertTrue(sink.requests, "expected the --test message to reach the fake sink")
        self.assertEqual(sink.requests[-1]["chat_id"], self.CHAT_ID)

        result2, proc2 = run_mail_setup(
            container, self._telegram_setup_env(gateway, sink.port), self.FAKE_TOKEN
        )
        self.assertIsNotNone(result2, proc2.stderr.decode(errors="replace"))
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["changed"], "second telegram-setup must be a no-op")

        result3, proc3 = run_agent(container, {"SAU_ACTION": "telegram-remove"})
        self.assertIsNotNone(result3, proc3.stderr.decode(errors="replace"))
        self.assertTrue(result3["ok"], result3)
        self.assertTrue(result3["changed"])
        self.assertEqual(result3["telegram_configured"], "false")

    def _notify_execstart_argv(self, container):
        proc = docker("exec", container, "cat", "/etc/systemd/system/sau-telegram-notify.service")
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        for line in proc.stdout.decode().splitlines():
            if line.startswith("ExecStart="):
                return shlex.split(line[len("ExecStart="):])
        self.fail("sau-telegram-notify.service has no ExecStart= line")

    def _run_hook(self, container, gateway, sink_port, journal_lines, result="success",
                  exit_status=None, state_missing=False):
        """Invokes the INSTALLED hook through the same env -i ExecStart=
        argv systemd itself would use (see TelegramIntegrationTests'
        identical _run_hook() for apt), feeding it canned journal content
        via SAU_TG_TEST_JOURNAL (base64-encoded) instead of a real
        journalctl call - see render_telegram_hook_dnf()'s own comment on
        that override."""
        argv = self._notify_execstart_argv(container)
        bash_idx = argv.index("/bin/bash")
        env = {
            "SAU_TEST_MODE": "1",
            "SAU_TG_API_BASE": f"http://{gateway}:{sink_port}",
            "SAU_TG_TEST_RESULT": result,
            "SAU_TG_TEST_JOURNAL": base64.b64encode("\n".join(journal_lines).encode()).decode(),
        }
        if exit_status is not None:
            env["SAU_TG_TEST_EXIT_STATUS"] = str(exit_status)
        if state_missing:
            env["SAU_TG_TEST_STATE_MISSING"] = "1"
        argv[bash_idx:bash_idx] = [f"{key}={value}" for key, value in env.items()]
        return subprocess.run(["docker", "exec", container] + argv, capture_output=True, timeout=30)

    @staticmethod
    def _fixture_lines(name):
        """Loads one of the genuine, committed dnf5 automatic output
        fixtures (scripts/tests/fixtures/dnf5_automatic/ - see that
        directory's own README.md for exactly how each was captured),
        never a fabricated inline string standing in for real output."""
        return (DNF5_FIXTURES_DIR / name).read_text().splitlines()

    def test_hook_reports_real_upgrade_and_cleanup_lines(self):
        # The full genuine capture: a real
        # `dnf5 automatic --installupdates --downloadupdates` run in a
        # fresh fedora:42 container that found 16 real package upgrades -
        # see render_telegram_hook_dnf()'s own top comment and
        # fixtures/dnf5_automatic/README.md.
        container = self._start()
        sink = FakeTelegramServer()
        self.addCleanup(sink.stop)
        gateway = container_gateway(container)
        self._assert_telegram_configured(container, gateway, sink.port)

        journal = self._fixture_lines("success_with_upgrades.txt")
        proc = self._run_hook(container, gateway, sink.port, journal)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "expected a message to reach the fake sink")
        text = sink.requests[-1]["text"]
        self.assertIn("glibc, glibc-common, glibc-minimal-langpack", text)
        self.assertIn("Status: OK", text)

    def test_hook_real_failure_sends_only_because_systemd_result_says_so(self):
        # This genuine capture (a real dnf5 metadata-load error, from
        # pointing a repo's baseurl at an unreachable host - see
        # fixtures/dnf5_automatic/README.md) contains NEITHER
        # "Failed to ... upgrades." NOR "Transaction failed: " - it
        # bypasses the stdio emitter's own short_message()/
        # AutomaticCommand::run() wording entirely. ERROR here can only
        # come from the systemd Result/exit-status override passed below,
        # never from matching this fixture's own text (there is nothing
        # in it to match) - this is the real-world case that pins down
        # why ERROR is decided independently of log content (see
        # render_telegram_hook_dnf()'s own comment).
        container = self._start()
        sink = FakeTelegramServer()
        self.addCleanup(sink.stop)
        gateway = container_gateway(container)
        self._assert_telegram_configured(container, gateway, sink.port)

        journal = self._fixture_lines("failure_transaction.txt")
        proc = self._run_hook(container, gateway, sink.port, journal, result="failed", exit_status=1)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "an error must always send regardless of --report policy")
        text = sink.requests[-1]["text"]
        self.assertIn("Status: ERROR", text)

    def test_hook_missing_state_sends_only_on_error(self):
        container = self._start()
        sink = FakeTelegramServer()
        self.addCleanup(sink.stop)
        gateway = container_gateway(container)
        self._assert_telegram_configured(container, gateway, sink.port)

        journal = self._fixture_lines("no_new_upgrades.txt")
        proc = self._run_hook(container, gateway, sink.port, journal, state_missing=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertFalse(sink.requests, "no trustworthy data and no error must never send under on-change")

        proc2 = self._run_hook(
            container, gateway, sink.port, [], result="failed", exit_status=1, state_missing=True
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr.decode(errors="replace"))
        self.assertTrue(sink.requests, "a systemd-reported failure must still send even with no journal data")
        self.assertIn("journal cursor state was unavailable", sink.requests[-1]["text"])

    def _assert_telegram_configured(self, container, gateway, sink_port):
        result, proc = run_mail_setup(
            container, self._telegram_setup_env(gateway, sink_port), self.FAKE_TOKEN, timeout=300
        )
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)


if __name__ == "__main__":
    unittest.main()
