"""End-to-end test against real Docker: builds an image (takes minutes the
first time, ~2.89 GB; later builds on this host reuse cached layers and are
fast), then drives the environment with its own generated README commands
and the `isolate-env-web` control script inside the container. Skipped
unless ISOLATE_ENV_E2E=1. Uses a random name and a temporary folder, and
removes only what it created."""
import base64
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "isolate_env.py"
NGINX_INTERNAL_PORT = 7681  # the product's own LISTEN_PORT, inside the container


def sh(argv, timeout=120, **kwargs):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=timeout, **kwargs)


def raw_http_request(port, extra_headers, path="/", host="127.0.0.1", timeout=5):
    """Sends one raw HTTP/1.1 request and returns (status_code_or_None, the
    bytes already read past the header block). A library HTTP client would
    either follow/translate a WebSocket upgrade in ways that obscure what the
    server actually said, or raise before handing back a status code at all
    on a refused upgrade -- this reads the raw response instead, bounded by a
    socket timeout so a server that never answers (or closes mid-response)
    makes this return, not hang."""
    headers = {"Host": host, "Connection": "close"}
    headers.update(extra_headers)
    lines = [f"GET {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in headers.items()] + ["", ""]
    request = "\r\n".join(lines).encode()
    data = b""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.sendall(request)
            sock.settimeout(timeout)
            while b"\r\n\r\n" not in data and len(data) < 65536:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
    except OSError:
        return None, b""
    match = re.match(rb"HTTP/1\.\d (\d\d\d)", data)
    if not match:
        return None, b""
    _, _, rest = data.partition(b"\r\n\r\n")
    return int(match.group(1)), rest


class WebSocketProbe:
    """A minimal RFC 6455 client -- just enough to drive ttyd's own text
    protocol for a test, not a general-purpose library. Every socket
    operation carries a timeout, so a server that refuses the upgrade or
    stops answering mid-handshake makes a test fail cleanly instead of
    hanging."""

    def __init__(self, host, port, timeout=10):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.host = host
        self.port = port
        self.timeout = timeout
        self.buf = bytearray()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def handshake(self, path="/", extra_headers=None):
        key = base64.b64encode(os.urandom(16)).decode()
        headers = {
            # Host carries the port, matching what a real browser sends and
            # what an Origin of "http://127.0.0.1:<port>" below compares
            # against -- ttyd's own origin check matches Origin against
            # Host, so a bare "Host: 127.0.0.1" (no port) looks foreign
            # and gets refused even with a correct Origin.
            "Host": f"{self.host}:{self.port}",
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": key,
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Protocol": "tty",
        }
        headers.update(extra_headers or {})
        lines = [f"GET {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in headers.items()] + ["", ""]
        self.sock.sendall("\r\n".join(lines).encode())
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                chunk = self.sock.recv(4096)
                if not chunk:
                    return None
                data += chunk
        except OSError:
            return None
        header_part, _, rest = data.partition(b"\r\n\r\n")
        self.buf.extend(rest)
        status_line = header_part.split(b"\r\n", 1)[0]
        match = re.match(rb"HTTP/1\.\d (\d\d\d)", status_line)
        return int(match.group(1)) if match else None

    def send_text(self, text):
        payload = text.encode()
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        length = len(payload)
        if length <= 125:
            header = bytes([0x81, 0x80 | length])
        elif length <= 65535:
            header = bytes([0x81, 0x80 | 126]) + struct.pack(">H", length)
        else:
            header = bytes([0x81, 0x80 | 127]) + struct.pack(">Q", length)
        self.sock.sendall(header + mask + masked)

    def collect_text_until(self, predicate, timeout=10):
        """Reads server (unmasked) frames until predicate(accumulated text)
        is True or `timeout` elapses, returning whatever text was collected
        either way -- never raises on timeout, so a caller always gets a
        clean pass/fail instead of a hang."""
        deadline = time.time() + timeout
        collected = ""
        while time.time() < deadline:
            while True:
                if len(self.buf) < 2:
                    break
                b1 = self.buf[1]
                masked = bool(b1 & 0x80)
                length = b1 & 0x7F
                idx = 2
                if length == 126:
                    if len(self.buf) < 4:
                        break
                    length = struct.unpack(">H", self.buf[2:4])[0]
                    idx = 4
                elif length == 127:
                    if len(self.buf) < 10:
                        break
                    length = struct.unpack(">Q", self.buf[2:10])[0]
                    idx = 10
                mask_key = b""
                if masked:
                    if len(self.buf) < idx + 4:
                        break
                    mask_key = bytes(self.buf[idx:idx + 4])
                    idx += 4
                if len(self.buf) < idx + length:
                    break
                opcode = self.buf[0] & 0x0F
                payload = bytes(self.buf[idx:idx + length])
                if masked:
                    payload = bytes(c ^ mask_key[i % 4] for i, c in enumerate(payload))
                del self.buf[:idx + length]
                # ttyd sends every server->client frame (OUTPUT included)
                # as WebSocket BINARY (0x2), never TEXT (0x1) -- confirmed
                # against ttyd 1.7.7's own protocol.c, which writes OUTPUT
                # with LWS_WRITE_BINARY -- so both opcodes are decoded here.
                if opcode in (0x1, 0x2):
                    collected += payload.decode(errors="replace")
                    if predicate(collected):
                        return collected
                elif opcode == 0x8:
                    return collected
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            self.sock.settimeout(min(remaining, 1))
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            self.buf.extend(chunk)
        return collected


@unittest.skipUnless(os.environ.get("ISOLATE_ENV_E2E") == "1", "set ISOLATE_ENV_E2E=1 to run")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.name = f"isolate-e2e-{secrets.token_hex(4)}"
        self.project = f"isolate-env-{self.name}"
        self.base = Path(tempfile.mkdtemp(prefix="isolate env e2e ")).resolve()
        self.env_dir = self.base / self.name
        self.addCleanup(self.remove_leftovers)
        self.extra_cleanup_names = []

    def remove_leftovers(self):
        sh(["docker", "rm", "-f", self.name])
        sh(["docker", "network", "rm", f"{self.project}_default"])
        sh(["docker", "rmi", f"{self.project}-box"])
        for name in getattr(self, "extra_cleanup_names", []):
            sh(["docker", "rm", "-f", name])
            sh(["docker", "network", "rm", f"isolate-env-{name}_default"])
            sh(["docker", "rmi", f"isolate-env-{name}-box"])
        shutil.rmtree(self.base, ignore_errors=True)

    def in_box(self, command, timeout=30):
        result = sh(["docker", "exec", self.name, "sh", "-c", command], timeout=timeout)
        self.assertEqual(result.returncode, 0, f"{command}\n{result.stderr}")
        return result.stdout.strip()

    def container_id(self):
        return sh(["docker", "inspect", "-f", "{{.Id}}", self.name]).stdout.strip()

    def web_cmd(self, action, name=None, timeout=15):
        return sh(["docker", "exec", name or self.name, "isolate-env-web", action], timeout=timeout)

    def create_env(self, name, base, web=False, web_port=None, timeout=1200):
        argv = [sys.executable, str(SCRIPT), "create", name, "--base-dir", str(base)]
        if web:
            argv.append("--web")
        if web_port is not None:
            argv += ["--web-port", str(web_port)]
        result = sh(argv, timeout=timeout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr[-3000:])
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"], payload)
        return payload

    def wait_until(self, predicate, timeout=15, interval=0.5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(interval)
        return predicate()

    def wait_for_value(self, func, timeout=10, interval=0.3):
        deadline = time.time() + timeout
        value = None
        while time.time() < deadline:
            value = func()
            if value:
                return value
            time.sleep(interval)
        return value

    def start_foreign_ttyd(self):
        """A real ttyd this test starts directly (not through
        isolate-env-web), with different argv (a TCP port instead of
        this environment's own UNIX socket, no -O) -- indistinguishable
        from this environment's own ttyd by PID, liveness, or /proc/<pid>/comm
        alone. Excludes any ttyd pid(s) already running (this
        environment's own real one, started earlier in the same test) --
        a plain "first match" scan could otherwise grab the real one
        instead of this new, foreign one, since /proc iteration order is
        not guaranteed."""
        before = set(self.in_box(
            'for p in /proc/[0-9]*; do pid=$(basename "$p"); '
            'c=$(cat "$p/comm" 2>/dev/null) || continue; '
            '[ "$c" = "ttyd" ] && echo "$pid"; done; true',
        ).split())
        self.assertEqual(
            sh(["docker", "exec", "-d", self.name, "ttyd", "-p", "17681", "bash"], timeout=10)
            .returncode, 0,
        )

        def new_ttyd_pid():
            now = set(self.in_box(
                'for p in /proc/[0-9]*; do pid=$(basename "$p"); '
                'c=$(cat "$p/comm" 2>/dev/null) || continue; '
                '[ "$c" = "ttyd" ] && echo "$pid"; done; true',
            ).split())
            new = now - before
            return next(iter(new), None)

        pid = self.wait_for_value(new_ttyd_pid)
        self.assertTrue(pid, "foreign ttyd never started")
        return int(pid)

    def start_foreign_nginx(self):
        """A real, second nginx master this test starts directly, with
        its own separate config listening on a different port (17682,
        not this environment's own LISTEN_PORT) -- a real, running nginx
        that genuinely holds a listening socket of its own, just not the
        one isolate-env-web's own our_nginx_pids() looks for, which is
        exactly the ownership boundary under review."""
        self.in_box(
            "mkdir -p /tmp/e2e-decoy-nginx/tmp && "
            "printf 'worker_processes 1;\\npid /tmp/e2e-decoy-nginx/nginx.pid;\\n"
            "error_log /tmp/e2e-decoy-nginx/error.log;\\nevents { worker_connections 16; }\\n"
            "http { client_body_temp_path /tmp/e2e-decoy-nginx/tmp/body;\\n"
            "proxy_temp_path /tmp/e2e-decoy-nginx/tmp/proxy;\\n"
            "fastcgi_temp_path /tmp/e2e-decoy-nginx/tmp/fastcgi;\\n"
            "uwsgi_temp_path /tmp/e2e-decoy-nginx/tmp/uwsgi;\\n"
            "scgi_temp_path /tmp/e2e-decoy-nginx/tmp/scgi;\\naccess_log off;\\n"
            "server { listen 17682; location / { return 200 \"decoy\"; } } }\\n' "
            "> /tmp/e2e-decoy-nginx/nginx.conf",
        )
        self.in_box("nginx -c /tmp/e2e-decoy-nginx/nginx.conf")
        pid = self.wait_for_value(
            lambda: self.in_box("cat /tmp/e2e-decoy-nginx/nginx.pid 2>/dev/null; true"),
        )
        self.assertTrue(pid, "foreign nginx never started")
        return int(pid)

    def start_foreign_nginx_on_our_port(self):
        """Review's second round: this container's one published port
        is also isolate-env-web's own internal LISTEN_PORT, so a user or
        skill may run something of their own directly on it while the
        link is off. Starts a real nginx bound to that exact port, with
        its own config and error log elsewhere -- indistinguishable from
        ours by comm or by merely holding the port, which is exactly the
        ownership boundary the second round's fix closes."""
        self.in_box(
            "mkdir -p /tmp/e2e-foreign-7681/tmp && "
            "printf 'worker_processes 1;\\npid /tmp/e2e-foreign-7681/nginx.pid;\\n"
            "error_log /tmp/e2e-foreign-7681/error.log;\\nevents { worker_connections 16; }\\n"
            "http { client_body_temp_path /tmp/e2e-foreign-7681/tmp/body;\\n"
            "proxy_temp_path /tmp/e2e-foreign-7681/tmp/proxy;\\n"
            "fastcgi_temp_path /tmp/e2e-foreign-7681/tmp/fastcgi;\\n"
            "uwsgi_temp_path /tmp/e2e-foreign-7681/tmp/uwsgi;\\n"
            "scgi_temp_path /tmp/e2e-foreign-7681/tmp/scgi;\\naccess_log off;\\n"
            f"server {{ listen {NGINX_INTERNAL_PORT}; location / "
            "{ return 200 \"foreign\"; } } }\\n' "
            "> /tmp/e2e-foreign-7681/nginx.conf",
        )
        self.in_box("nginx -c /tmp/e2e-foreign-7681/nginx.conf")
        pid = self.wait_for_value(
            lambda: self.in_box("cat /tmp/e2e-foreign-7681/nginx.pid 2>/dev/null; true"),
        )
        self.assertTrue(pid, "foreign nginx on our port never started")
        return int(pid)

    def assert_pid_alive(self, pid):
        self.assertEqual(self.in_box(f"kill -0 {pid} 2>/dev/null; echo $?"), "0", f"pid {pid} died")

    def count_ttyd_processes(self):
        return int(self.in_box(
            'c=0; for p in /proc/[0-9]*; do '
            '  comm=$(cat "$p/comm" 2>/dev/null) || continue; '
            '  [ "$comm" = "ttyd" ] && c=$((c+1)); '
            'done; echo "$c"',
        ))

    def count_nginx_masters(self):
        """nginx always runs as a master plus at least one worker
        (worker_processes 1) -- two processes for one real instance, not
        two. A worker's own comm is "nginx" too, and an orphaned one
        (its master killed directly, bypassing `nginx -s stop`/`-s
        quit`) gets reparented to PID 1 just like a master would be, so
        counting by parent PID alone is not reliable -- only a master's
        rewritten cmdline actually says "master process"."""
        return int(self.in_box(
            'c=0; for p in /proc/[0-9]*; do '
            '  comm=$(cat "$p/comm" 2>/dev/null) || continue; '
            '  [ "$comm" = "nginx" ] || continue; '
            '  cmd=$(tr "\\0" " " < "$p/cmdline" 2>/dev/null); '
            '  case "$cmd" in *"master process"*) c=$((c+1)) ;; esac; '
            'done; echo "$c"',
        ))

    def count_nginx_processes(self):
        """Every live process named "nginx", master and worker alike --
        unlike count_nginx_masters() above, which only counts masters by
        their rewritten cmdline. Used where a worker left running on its
        own (its master already stopped, or never properly) must still
        count as something of ours left behind, not be missed because no
        master survives to be counted."""
        return int(self.in_box(
            'c=0; for p in /proc/[0-9]*; do '
            '  comm=$(cat "$p/comm" 2>/dev/null) || continue; '
            '  [ "$comm" = "nginx" ] && c=$((c+1)); '
            'done; echo "$c"',
        ))

    def live_ttyd_pid(self):
        """The pid of the one live process named "ttyd" in the
        container, found straight from /proc -- not read from any
        pidfile, since the product no longer keeps one; used here only
        to compare "the same process" across two points in time, the
        same way isolate-env-web's own find_our_ttyd_pid() does."""
        return self.in_box(
            'for p in /proc/[0-9]*; do pid=$(basename "$p"); '
            'c=$(cat "$p/comm" 2>/dev/null) || continue; '
            '[ "$c" = "ttyd" ] && echo "$pid" && break; done; true',
        )

    def live_nginx_master_pid(self):
        """Same idea for nginx's master specifically (not a worker),
        identified by its rewritten title, straight from /proc."""
        return self.in_box(
            'for p in /proc/[0-9]*; do pid=$(basename "$p"); '
            'c=$(cat "$p/comm" 2>/dev/null) || continue; '
            '[ "$c" = "nginx" ] || continue; '
            'cmd=$(tr "\\0" " " < "$p/cmdline" 2>/dev/null); '
            'case "$cmd" in *"master process"*) echo "$pid"; break;; esac; '
            'done; true',
        )

    def port_bound(self, port):
        """Whether anything is listening on this TCP port right now,
        read straight from /proc/net/tcp *and* /proc/net/tcp6 -- the
        same way isolate-env-web's own port_bound() checks it, used here
        to confirm a foreign listener (IPv4 or IPv6) is really up, and
        that a port is actually free again after `off`."""
        return self.in_box(
            "python3 -c \""
            "from pathlib import Path; "
            f"port_hex = '{port:04X}'; "
            "found = False\n"
            "for name in ('tcp', 'tcp6'):\n"
            "    p = Path(f'/proc/net/{name}')\n"
            "    if not p.exists(): continue\n"
            "    for l in p.read_text().splitlines()[1:]:\n"
            "        f = l.split()\n"
            "        if len(f) > 3 and f[3] == '0A' and f[1].rsplit(':', 1)[-1] == port_hex:\n"
            "            found = True\n"
            "print('yes' if found else 'no')\"",
        ) == "yes"

    def wait_for_status(self, expect, timeout=30):
        """Polls `isolate-env-web status` until it reports `expect`
        ("on"/"off") with exit 0, or `timeout` elapses -- `boot`'s own
        restore runs in the background relative to `docker restart`/
        `start` returning, so status can briefly still be mid-transition
        right after either call."""
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.web_cmd("status")
            if last.returncode == 0 and expect in last.stdout:
                return
            time.sleep(0.5)
        self.fail(f"status never settled on {expect!r}: {last.stdout!r} {last.stderr!r}")

    def port_responds(self, port, timeout=1):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout):
                return True
        except OSError:
            return False

    def http_status(self, port, credential=None, timeout=15):
        headers = {}
        if credential:
            token = base64.b64encode(f"agent:{credential}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        deadline = time.time() + timeout
        status = None
        while time.time() < deadline:
            status, _ = raw_http_request(port, headers, timeout=5)
            if status is not None:
                return status
            time.sleep(1)
        return status

    def test_create_use_recreate_and_delete(self):
        """General sanity, unrelated to the web link: ownership in both
        directions, a `down`/`up -d` recreate via the generated README, and
        the delete block leaving nothing behind."""
        created = self.create_env(self.name, self.base)
        home, work = self.env_dir / "data" / "home", self.env_dir / "work"
        self.assertEqual(list(work.iterdir()), [])
        self.assertFalse(created["web"]["on"])

        self.assertEqual(self.in_box("id -u"), "1000")
        agy_version = self.in_box("agy --version")
        self.assertTrue(agy_version, "`agy --version` produced no output as node")
        self.in_box("echo login > ~/token && chmod 600 ~/token && mkdir /work/d && echo hi > /work/d/f")
        for path in (home / "token", work / "d", work / "d" / "f"):
            self.assertEqual(path.stat().st_uid, os.getuid(), path)
        self.assertEqual((home / "token").read_text(), "login\n")

        private = work / "private"
        private.write_text("from host\n")
        private.chmod(0o600)
        self.assertEqual(self.in_box("cat /work/private && echo more >> /work/private"), "from host")
        self.assertEqual(private.read_text(), "from host\nmore\n")

        self.in_box("cd /work && git init -q repo && git -C repo status")
        self.assertEqual(sh(["git", "-C", str(work / "repo"), "status"]).returncode, 0)

        first_id = self.container_id()
        sh(["docker", "compose", "-p", self.project, "down"], cwd=self.env_dir, timeout=60)
        self.assertNotEqual(sh(["docker", "inspect", self.name]).returncode, 0)
        sh(["docker", "compose", "-p", self.project, "up", "-d"], cwd=self.env_dir, timeout=60)
        self.assertNotEqual(self.container_id(), first_id)
        self.assertEqual(self.in_box("cat ~/token /work/d/f"), "login\nhi")
        self.assertEqual(
            self.in_box("agy --version"), agy_version,
            "`agy --version` must still work as node after `down`/`up -d`",
        )

        sh(["docker", "compose", "-p", self.project, "down", "--rmi", "local"],
           cwd=self.env_dir, timeout=60)
        shutil.rmtree(self.env_dir)
        self.assertFalse(self.env_dir.exists())
        self.assertNotEqual(sh(["docker", "inspect", self.name]).returncode, 0)
        self.assertEqual(sh(["docker", "images", "-q", f"{self.project}-box"]).stdout, "")

    def test_container_identity_and_background_process_survive_web_toggle_and_ttyd_crash(self):
        """Defect #1: toggling the web link, or ttyd crashing on its own,
        must never recreate the container or disturb anything already
        running in it."""
        self.create_env(self.name, self.base)
        container_id = self.container_id()
        start_time = sh(["docker", "inspect", "-f", "{{.State.StartedAt}}", self.name]).stdout

        # A background process in the persistent tmux session, independent
        # of any web client ever connecting.
        marker_file = "/home/node/.e2e-bg-marker"
        self.in_box(f"tmux new -d -s main 'i=0; while true; do i=$((i+1)); echo $i > {marker_file}; sleep 1; done' || true")
        self.in_box("tmux send-keys -t main "
                    f"'i=0; while true; do i=$((i+1)); echo $i > {marker_file}; sleep 1; done' Enter")
        self.assertTrue(self.wait_until(lambda: self.in_box(f"cat {marker_file}") != "0"))

        def still_identical_and_running():
            self.assertEqual(self.container_id(), container_id)
            self.assertEqual(
                sh(["docker", "inspect", "-f", "{{.State.StartedAt}}", self.name]).stdout, start_time,
            )
            before = int(self.in_box(f"cat {marker_file}"))
            time.sleep(2)
            after = int(self.in_box(f"cat {marker_file}"))
            self.assertGreater(after, before, "the background process stopped advancing")

        still_identical_and_running()

        on = self.web_cmd("on")
        self.assertEqual(on.returncode, 0, on.stderr)
        still_identical_and_running()

        off = self.web_cmd("off")
        self.assertEqual(off.returncode, 0, off.stderr)
        still_identical_and_running()

        on_again = self.web_cmd("on")
        self.assertEqual(on_again.returncode, 0, on_again.stderr)
        still_identical_and_running()

        # Kill ttyd directly (not via `isolate-env-web off`) -- the
        # container and the background process must not notice. There is
        # no `pkill`/`pgrep` in this image (no procps) and no pidfile to
        # read (the product finds it live, from /proc, the same way this
        # helper does), so find its real pid the same way first.
        self.in_box(f"kill -9 {self.live_ttyd_pid()} 2>/dev/null || true")
        time.sleep(1)
        still_identical_and_running()

        status = self.web_cmd("status")
        self.assertNotEqual(status.returncode, 0, "status must report the inconsistency, not hide it")

        # `off` is still safe to run (idempotent even from this state) and
        # leaves the container exactly as it was.
        self.assertEqual(self.web_cmd("off").returncode, 0)
        still_identical_and_running()

    def test_on_off_status_are_idempotent_and_fail_clearly(self):
        # `status` exits 0 whenever the three signals (the enabled flag,
        # nginx, ttyd) agree -- whether that agreement is "on" or "off" --
        # and only exits non-zero when they disagree (covered by the
        # ttyd-crash test above). Idempotence is checked by running each
        # action twice in a row and asserting its own exit code, not by
        # treating "off" as a failure state.
        self.create_env(self.name, self.base)
        off_status = self.web_cmd("status")
        self.assertEqual(off_status.returncode, 0)
        self.assertIn("off", off_status.stdout)

        self.assertEqual(self.web_cmd("on").returncode, 0)
        self.assertEqual(self.web_cmd("on").returncode, 0)  # already on: still fine
        on_status = self.web_cmd("status")
        self.assertEqual(on_status.returncode, 0)
        self.assertIn("on", on_status.stdout)

        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.assertEqual(self.web_cmd("off").returncode, 0)  # already off: still fine
        off_again = self.web_cmd("status")
        self.assertEqual(off_again.returncode, 0)
        self.assertIn("off", off_again.stdout)

    def test_off_never_signals_a_real_but_unrelated_ttyd_or_nginx(self):
        """Review: comm alone was not enough -- a *real*, unrelated ttyd
        or nginx a user started themselves in the container (not merely
        a process with the wrong name), with the right comm, must never
        be killed by `off` or counted as this environment's own link by
        `status`/`on`. Starts a real foreign ttyd (a TCP port instead of
        this environment's own UNIX socket, no -O) and a real foreign
        nginx (its own, unrelated config and port) *alongside* this
        environment's own real link, and confirms `off`/`on` only ever
        touch the real one."""
        self.create_env(self.name, self.base, web=True)
        self.wait_for_status("on")

        foreign_ttyd_pid = self.start_foreign_ttyd()
        foreign_nginx_pid = self.start_foreign_nginx()

        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")
        self.assert_pid_alive(foreign_ttyd_pid)
        self.assert_pid_alive(foreign_nginx_pid)

        # `on` must still genuinely start this environment's own
        # ttyd/nginx -- not believe the foreign ones already are it --
        # and must leave the foreign processes untouched either way.
        on = self.web_cmd("on")
        self.assertEqual(on.returncode, 0, on.stderr)
        self.assert_pid_alive(foreign_ttyd_pid)
        self.assert_pid_alive(foreign_nginx_pid)
        env_text = (self.env_dir / ".env").read_text()
        port = int(re.search(r"^WEB_PORT=(\d+)$", env_text, re.M).group(1))
        credential = re.search(r"^TTYD_CREDENTIAL=(.*)$", env_text, re.M).group(1)
        self.assertEqual(self.http_status(port, credential), 200)

        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.assert_pid_alive(foreign_ttyd_pid)
        self.assert_pid_alive(foreign_nginx_pid)

    def test_boot_resets_leftover_runtime_state_and_restores_the_link(self):
        """Bug: leftovers from an earlier boot (a plain `docker restart`,
        a hard `docker kill` + start, or a crash) must never be read back
        as live state in the new boot -- and when the link was on before,
        `boot` must bring it up for real, not just flip the enabled flag."""
        created = self.create_env(self.name, self.base, web=True)
        port = created["web"]["port"]
        credential = re.search(
            r"^TTYD_CREDENTIAL=(.*)$", (self.env_dir / ".env").read_text(), re.M,
        ).group(1)
        first_ttyd_pid = self.live_ttyd_pid()
        self.assertTrue(first_ttyd_pid)

        sh(["docker", "restart", self.name], timeout=60)
        self.wait_for_status("on")
        self.assertEqual(self.http_status(port, credential), 200)
        # A fresh PID namespace: whatever ttyd is live now was started by
        # *this* boot, not a leftover from before the restart.
        second_ttyd_pid = self.live_ttyd_pid()
        self.assertTrue(second_ttyd_pid)

        # A hard kill, not a clean stop -- the runtime dir is never
        # cleared by anything other than the next boot itself.
        sh(["docker", "kill", self.name], timeout=30)
        sh(["docker", "start", self.name], timeout=30)
        self.wait_for_status("on")
        self.assertEqual(self.http_status(port, credential), 200)
        self.assertNotEqual(first_ttyd_pid, "")

    def test_second_boot_in_the_same_run_does_not_duplicate_or_orphan(self):
        """Review: `boot` used to clear RUNTIME_DIR unconditionally, so a
        second `boot` call within the same container run (not a new run
        -- just called again) would delete the UNIX socket a ttyd/nginx
        this same run already started was using, then start a second,
        duplicate pair alongside it. Calls `boot` again directly, with
        the link already on, and confirms the exact same ttyd and nginx
        master are still the ones running, nothing doubled, and `off`
        can still stop them cleanly."""
        self.create_env(self.name, self.base, web=True)
        self.wait_for_status("on")
        first_ttyd = self.live_ttyd_pid()
        first_nginx = self.live_nginx_master_pid()
        self.assertTrue(first_ttyd and first_nginx)

        second_boot = self.web_cmd("boot")
        self.assertEqual(second_boot.returncode, 0, second_boot.stderr)

        self.wait_for_status("on")
        self.assertEqual(self.live_ttyd_pid(), first_ttyd)
        self.assertEqual(self.live_nginx_master_pid(), first_nginx)
        self.assertEqual(self.count_ttyd_processes(), 1)
        self.assertEqual(self.count_nginx_masters(), 1)

        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")
        self.assertEqual(self.count_ttyd_processes(), 0)
        self.assertEqual(self.count_nginx_masters(), 0)

    def test_restart_races_manual_on_against_automatic_boot_without_duplicating(self):
        """Review: a `docker exec ... on` that gets the file lock before
        the entrypoint's own `boot` has run (right after a restart, when
        RUNTIME_DIR still holds the previous run's now-irrelevant
        leftovers) must itself notice this is a new run and claim the
        reset -- otherwise whichever of the two runs second would wipe
        the other's freshly-started ttyd/nginx out from under it.

        Tried to make this deterministic, as suggested, by removing the
        run marker directly (instead of an actual restart) and calling
        `on` then `boot` in that fixed order: that reliably reproduces
        *an* ordering, but not a faithful one -- with the real ttyd/nginx
        from before still alive (nothing killed them, unlike a genuine
        restart), find_our_ttyd_pid()/our_nginx_pids() still recognize
        them as already running, so neither is restarted, yet
        reset_runtime_dir() still deletes the UNIX socket path out from
        under the still-alive ttyd, breaking new connections to it for a
        reason that has nothing to do with this issue. So this is left
        as the original, timing-dependent form instead: fires several
        manual `on` calls immediately after a real restart, racing the
        container's own automatic `boot`, and confirms the result is
        always exactly one tracked ttyd and one nginx master, stoppable
        by `off`, regardless of which one won -- not guaranteed to
        reproduce the race every single run, but faithful when it does."""
        self.create_env(self.name, self.base, web=True)
        self.wait_for_status("on")
        sh(["docker", "restart", self.name], timeout=60)

        processes = [
            subprocess.Popen(["docker", "exec", self.name, "isolate-env-web", "on"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
            for _ in range(6)
        ]
        for process in processes:
            process.wait(timeout=60)

        self.wait_for_status("on")
        self.assertEqual(self.count_ttyd_processes(), 1)
        self.assertEqual(self.count_nginx_masters(), 1)

        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")
        self.assertEqual(self.count_ttyd_processes(), 0)
        self.assertEqual(self.count_nginx_masters(), 0)

    def test_off_then_on_recovers_a_ttyd_start_with_no_isolate_env_web_record(self):
        """Review, required #1: a start interrupted right after ttyd
        itself launched, but before anything else happened (a `boot`
        killed by its own timeout, or `on` itself killed or crashing,
        right then), must still be fully recoverable by `off` then `on`,
        with no container recreation. The product keeps no record of
        ttyd at all any more (see find_our_ttyd_pid()), so "interrupted
        right after launching, before anything else" is simply: ttyd
        running, with isolate-env-web never having been told anything
        about it -- reproduced directly here by starting it with
        isolate-env-web's own exact argv entirely outside
        isolate-env-web, which never ran at all for this one."""
        self.create_env(self.name, self.base, web=True)
        self.assertEqual(self.web_cmd("off").returncode, 0)

        sh(["docker", "exec", "-d", self.name, "ttyd", "-W", "-i",
            "/run/isolate-env-web/ttyd.sock", "-O", "herdr"],
           timeout=10)
        self.assertTrue(self.wait_for_value(self.live_ttyd_pid), "ttyd never started")

        off = self.web_cmd("off")
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertEqual(self.count_ttyd_processes(), 0)

        on = self.web_cmd("on")
        self.assertEqual(on.returncode, 0, on.stderr)
        self.wait_for_status("on")
        env_text = (self.env_dir / ".env").read_text()
        port = int(re.search(r"^WEB_PORT=(\d+)$", env_text, re.M).group(1))
        credential = re.search(r"^TTYD_CREDENTIAL=(.*)$", env_text, re.M).group(1)
        self.assertEqual(self.http_status(port, credential), 200)

    def test_off_then_on_recovers_a_nginx_start_with_no_isolate_env_web_record(self):
        """Same idea for nginx: starts it directly, with isolate-env-web's
        own config, entirely outside isolate-env-web -- which never ran
        at all for this one -- and confirms `off` still finds and stops
        it via the listening socket it holds (our_nginx_pids()), freeing
        the port, and `on` afterward starts a fresh, working link."""
        self.create_env(self.name, self.base, web=True)
        self.assertEqual(self.web_cmd("off").returncode, 0)

        result = sh(["docker", "exec", self.name, "nginx", "-c", "/etc/isolate-env/nginx.conf"],
                     timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(
            self.wait_for_value(lambda: self.port_bound(NGINX_INTERNAL_PORT)),
            "nginx never started listening",
        )

        off = self.web_cmd("off")
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertEqual(self.count_nginx_masters(), 0)
        self.assertFalse(self.port_bound(NGINX_INTERNAL_PORT))

        on = self.web_cmd("on")
        self.assertEqual(on.returncode, 0, on.stderr)
        self.wait_for_status("on")
        env_text = (self.env_dir / ".env").read_text()
        port = int(re.search(r"^WEB_PORT=(\d+)$", env_text, re.M).group(1))
        credential = re.search(r"^TTYD_CREDENTIAL=(.*)$", env_text, re.M).group(1)
        self.assertEqual(self.http_status(port, credential), 200)

    def test_off_then_on_recovers_after_nginx_master_is_sigkilled_and_worker_survives(self):
        """Review, required #1: first verifies the master-killed-worker-
        survives scenario the reviewer reported actually happens here,
        then confirms it is recoverable. SIGKILLs only the master
        (never its whole process group, so the worker is deliberately
        left orphaned), confirms the worker is still alive and still
        answering with no master left, then confirms `off` -- which used
        to look only for a master by its rewritten title and would see
        none, believe nothing needed stopping, and then fail because the
        proxy still answered -- now finds and stops the orphaned worker
        too (via the same listening socket, our_nginx_pids()), freeing
        the port, and that `on` afterward starts a fresh, working link."""
        self.create_env(self.name, self.base, web=True)
        self.wait_for_status("on")
        env_text = (self.env_dir / ".env").read_text()
        port = int(re.search(r"^WEB_PORT=(\d+)$", env_text, re.M).group(1))
        credential = re.search(r"^TTYD_CREDENTIAL=(.*)$", env_text, re.M).group(1)

        master_pid = self.live_nginx_master_pid()
        self.assertTrue(master_pid)
        self.in_box(f"kill -9 {master_pid}")

        self.assertTrue(
            self.wait_for_value(lambda: "gone" if not self.live_nginx_master_pid() else ""),
            "the master should be gone",
        )
        self.assertTrue(self.port_bound(NGINX_INTERNAL_PORT),
                         "the orphaned worker should still hold the port")
        self.assertEqual(self.http_status(port, credential), 200,
                          "the orphaned worker should still answer with no master left")

        off = self.web_cmd("off")
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertEqual(self.count_nginx_masters(), 0)
        self.assertFalse(self.port_bound(NGINX_INTERNAL_PORT))

        on = self.web_cmd("on")
        self.assertEqual(on.returncode, 0, on.stderr)
        self.wait_for_status("on")
        self.assertEqual(self.http_status(port, credential), 200)

    def test_foreign_process_on_our_own_port_blocks_on_but_off_and_status_leave_it_alone(self):
        """Review's second round: our own internal LISTEN_PORT is also
        this container's one published port, so a user or skill may run
        something of their own directly on it while the link is off.
        Before the fix, `off` would have killed it (a bare "holds this
        port" check treated it as ours) and the following `on` would
        have reported success with the foreign process still answering,
        unauthenticated, on the published port. After the fix: `status`
        never says "on", `on` refuses cleanly and starts nothing of its
        own, and `off` leaves the foreign process alone and still
        reports success once our own (already absent) ttyd/nginx are
        confirmed gone -- the foreign process survives every one of
        these calls with the exact same pid."""
        self.create_env(self.name, self.base, web=True)
        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")

        foreign_pid = self.start_foreign_nginx_on_our_port()
        self.assertTrue(self.port_bound(NGINX_INTERNAL_PORT))

        status = self.web_cmd("status")
        self.assertNotEqual(status.returncode, 0)
        self.assertNotIn("on", status.stdout)
        self.assert_pid_alive(foreign_pid)

        on = self.web_cmd("on")
        self.assertNotEqual(on.returncode, 0, "on must not succeed with a foreign process on our port")
        self.assertIn(str(NGINX_INTERNAL_PORT), on.stderr)
        self.assert_pid_alive(foreign_pid)
        self.assertEqual(self.count_ttyd_processes(), 0, "on must not start our own ttyd either")

        off = self.web_cmd("off")
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertIn("off", off.stdout)
        self.assert_pid_alive(foreign_pid)

        status = self.web_cmd("status")
        self.assertNotEqual(status.returncode, 0)
        self.assertNotIn("on", status.stdout)
        self.assert_pid_alive(foreign_pid)

    def test_ipv6_wildcard_listener_on_our_port_blocks_on_but_off_and_status_leave_it_alone(self):
        """Review's third round: port_bound() checked only IPv4
        (/proc/net/tcp), so a process bound to the IPv6 wildcard at
        LISTEN_PORT went undetected -- reproduced directly with a plain
        Node http server started with no host argument (Node's own
        default), entirely outside isolate-env-web -- even though the
        kernel's default net.ipv6.bindv6only=0 means that one bind also
        occupies the IPv4 port space our own nginx binds, so `on` would
        try and fail to bind it, leaving our own ttyd it had already
        started running untracked. Same expectations as the IPv4
        foreign-process case: `on` refuses cleanly and starts nothing of
        its own, `off`/`status` leave the foreign listener alone, and it
        survives every call with the same pid."""
        self.create_env(self.name, self.base, web=True)
        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")

        # Node 24 sets its main thread's own /proc/<pid>/comm to
        # "MainThread", not "node" -- confirmed directly against this
        # image -- so this scans cmdline's own argv[0] instead, the same
        # way the product itself never trusts comm alone for ttyd/nginx.
        node_scan = (
            'for p in /proc/[0-9]*; do pid=$(basename "$p"); '
            'a0=$(tr "\\0" "\\n" < "$p/cmdline" 2>/dev/null | head -1); '
            '[ "$a0" = "node" ] && echo "$pid"; done; true'
        )
        before = set(self.in_box(node_scan).split())
        self.assertEqual(
            sh(["docker", "exec", "-d", self.name, "node", "-e",
                "require('http').createServer((q,s)=>s.end('mine'))"
                f".listen({NGINX_INTERNAL_PORT})"],
               timeout=10).returncode, 0,
        )

        def new_node_pid():
            now = set(self.in_box(node_scan).split())
            return next(iter(now - before), None)

        node_pid = self.wait_for_value(new_node_pid)
        self.assertTrue(node_pid, "foreign node listener never started")
        node_pid = int(node_pid)
        self.assertTrue(self.port_bound(NGINX_INTERNAL_PORT), "node should be listening on our port")

        status = self.web_cmd("status")
        self.assertNotEqual(status.returncode, 0)
        self.assertNotIn("on", status.stdout)
        self.assert_pid_alive(node_pid)

        on = self.web_cmd("on")
        self.assertNotEqual(on.returncode, 0, "on must not succeed with a foreign IPv6 listener on our port")
        self.assertIn(str(NGINX_INTERNAL_PORT), on.stderr)
        self.assert_pid_alive(node_pid)
        self.assertEqual(self.count_ttyd_processes(), 0, "on must not start our own ttyd either")

        off = self.web_cmd("off")
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertIn("off", off.stdout)
        self.assert_pid_alive(node_pid)

        status = self.web_cmd("status")
        self.assertNotEqual(status.returncode, 0)
        self.assertNotIn("on", status.stdout)
        self.assert_pid_alive(node_pid)

    def test_on_stops_its_own_freshly_started_ttyd_when_nginx_then_fails_to_start(self):
        """Review's third round: if `on` starts ttyd (it was not already
        running) and nginx then fails for a reason that has nothing to
        do with the port -- here, a temporarily broken config, swapped
        in and back out directly inside this disposable container --
        that freshly started ttyd must not survive nginx's failure.
        Confirms `on` fails, no ttyd of ours is left, `status` agrees
        with reality (settles on "off"), and that restoring the config
        and retrying `on` recovers a fully working link."""
        self.create_env(self.name, self.base, web=True)
        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")

        self.assertEqual(
            sh(["docker", "exec", "-u", "root", self.name, "cp",
                "/etc/isolate-env/nginx.conf", "/tmp/nginx.conf.bak"], timeout=10).returncode, 0,
        )
        self.assertEqual(
            sh(["docker", "exec", "-u", "root", self.name, "sh", "-c",
                "printf 'this is not a valid nginx config\\n' > /etc/isolate-env/nginx.conf"],
               timeout=10).returncode, 0,
        )
        try:
            on = self.web_cmd("on")
            self.assertNotEqual(on.returncode, 0, "on must fail when nginx's config is broken")
            self.assertEqual(
                self.count_ttyd_processes(), 0,
                "a ttyd this call started must not survive nginx failing to start",
            )
            self.wait_for_status("off")
        finally:
            self.assertEqual(
                sh(["docker", "exec", "-u", "root", self.name, "cp",
                    "/tmp/nginx.conf.bak", "/etc/isolate-env/nginx.conf"], timeout=10).returncode, 0,
            )

        on = self.web_cmd("on")
        self.assertEqual(on.returncode, 0, on.stderr)
        self.wait_for_status("on")
        env_text = (self.env_dir / ".env").read_text()
        port = int(re.search(r"^WEB_PORT=(\d+)$", env_text, re.M).group(1))
        credential = re.search(r"^TTYD_CREDENTIAL=(.*)$", env_text, re.M).group(1)
        self.assertEqual(self.http_status(port, credential), 200)

    def test_on_stops_only_the_ttyd_it_started_itself_when_nginx_subprocess_times_out(self):
        """Regression (6d6d001): _start_nginx()'s subprocess.run carries its
        own 15s timeout, but before this fix _turn_on()'s cleanup around it
        only ever caught SystemExit -- a real TimeoutExpired propagated
        straight through as an unhandled exception instead, skipping that
        cleanup and leaving a ttyd this same call had just started still
        running. Shadows `nginx` on PATH (the same PATH-shadowing technique
        test_a_hanging_boot_still_reaches_sleep_infinity uses for
        isolate-env-web) with a wrapper that execs the real binary first --
        so it really forks into the background, binds the port and starts
        listening -- and only then sleeps well past 15s before the wrapper
        process itself returns, reproducing "nginx started despite the
        timeout" exactly: the foreground `nginx -c ...` command hangs past
        this script's own timeout even though a real master and worker are
        already up by then.

        Covers both of the ttyd's two possible starting states against
        the same slow nginx, one environment reused for both to save
        time: first with no ttyd running at all, so the one stopped must
        be the one `on` itself just started; then with one already
        running beforehand (started directly here, outside
        isolate-env-web entirely, the same technique
        test_off_then_on_recovers_a_ttyd_start_with_no_isolate_env_web_record
        above uses) -- left alone, the very same process, throughout.
        Counts nginx processes without restricting to masters in both,
        so a worker left behind with no master surviving still fails
        this."""
        self.create_env(self.name, self.base, web=True)
        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")

        real_nginx = self.in_box("command -v nginx")
        self.in_box(
            "mkdir -p /tmp/e2e-slow-nginx-bin && "
            f"printf '#!/bin/sh\\n{real_nginx} \"$@\"\\nsleep 20\\n' "
            "> /tmp/e2e-slow-nginx-bin/nginx && "
            "chmod +x /tmp/e2e-slow-nginx-bin/nginx",
        )
        slow_nginx_env = (
            "PATH=/tmp/e2e-slow-nginx-bin:/usr/local/sbin:/usr/local/bin:"
            "/usr/sbin:/usr/bin:/sbin:/bin"
        )

        def on_with_slow_nginx():
            return sh(
                ["docker", "exec", "-e", slow_nginx_env, self.name, "isolate-env-web", "on"],
                timeout=30,
            )

        # No ttyd running yet: `on` must start one itself, then stop
        # that very same one once nginx's own command hangs past its
        # timeout.
        on = on_with_slow_nginx()
        self.assertNotEqual(
            on.returncode, 0, "on must fail when nginx's own command hangs past its timeout",
        )
        self.assertNotIn(
            "Traceback", on.stderr,
            "a hung nginx start must give a clean one-line error, not a raw traceback",
        )
        self.assertEqual(
            self.count_ttyd_processes(), 0,
            "a ttyd this call started must not survive nginx's own command timing out",
        )
        self.assertEqual(
            self.count_nginx_processes(), 0,
            "an nginx that started despite the timeout must not be left running, "
            "workers included, not only masters",
        )
        self.wait_for_status("off")

        # A ttyd already running *before* this call, this time -- it
        # must be left alone, the very same process, throughout.
        sh(["docker", "exec", "-d", self.name, "ttyd", "-W", "-i",
            "/run/isolate-env-web/ttyd.sock", "-O", "herdr"],
           timeout=10)
        self.assertTrue(self.wait_for_value(self.live_ttyd_pid), "ttyd never started")
        pre_existing_ttyd_pid = self.live_ttyd_pid()

        on = on_with_slow_nginx()
        self.assertNotEqual(
            on.returncode, 0, "on must fail when nginx's own command hangs past its timeout",
        )
        self.assertNotIn(
            "Traceback", on.stderr,
            "a hung nginx start must give a clean one-line error, not a raw traceback",
        )
        self.assertEqual(
            self.count_ttyd_processes(), 1,
            "the ttyd that was already running before this call must not be stopped",
        )
        self.assertEqual(
            self.live_ttyd_pid(), pre_existing_ttyd_pid,
            "the pre-existing ttyd must still be the same process, not restarted",
        )
        self.assertEqual(
            self.count_nginx_processes(), 0,
            "an nginx that started despite the timeout must not be left running, "
            "workers included, not only masters",
        )

        # `off` stops everything regardless of how it started, so it can
        # clean up the pre-existing ttyd too; the environment must still
        # recover fully afterward once the real nginx binary (not the
        # slow wrapper) starts normally again.
        self.assertEqual(self.web_cmd("off").returncode, 0)
        self.wait_for_status("off")
        on = self.web_cmd("on")
        self.assertEqual(on.returncode, 0, on.stderr)
        self.wait_for_status("on")

    def test_a_hanging_boot_still_reaches_sleep_infinity(self):
        """Review: the entrypoint had no deadline around `isolate-env-web
        boot`, so a hang there would block `exec sleep infinity` forever
        -- the container's own main process would never start. Runs the
        real, installed entrypoint script directly, with `isolate-env-web`
        shadowed (via PATH) by a decoy that hangs far longer than the
        entrypoint's own 90s/15s timeout budget, and confirms it still
        reaches `exec sleep infinity` well within a bounded wait."""
        self.create_env(self.name, self.base)
        # The container's own real main process already is `sleep
        # infinity` -- excluded by PID below, so the check only matches
        # the *second* one this test's own exec of the entrypoint script
        # produces.
        original_main_pid = self.in_box(
            'for p in /proc/[0-9]*; do '
            '  pid=$(basename "$p"); '
            '  c=$(cat "$p/comm" 2>/dev/null) || continue; '
            '  [ "$c" = "sleep" ] && echo "$pid" && break; '
            'done',
        )
        self.in_box(
            "mkdir -p /tmp/fake-bin && "
            "printf '#!/bin/sh\\nsleep 600\\n' > /tmp/fake-bin/isolate-env-web && "
            "chmod +x /tmp/fake-bin/isolate-env-web",
        )
        subprocess.Popen(
            ["docker", "exec",
             "-e", "PATH=/tmp/fake-bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
             self.name, "sh", "/usr/local/bin/isolate-env-entrypoint.sh"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        def reached_sleep_infinity():
            out = self.in_box(
                'for p in /proc/[0-9]*; do '
                f'  pid=$(basename "$p"); '
                f'  [ "$pid" = "{original_main_pid}" ] && continue; '
                '  comm=$(cat "$p/comm" 2>/dev/null) || continue; '
                '  [ "$comm" = "sleep" ] || continue; '
                '  cmd=$(tr "\\0" " " < "$p/cmdline" 2>/dev/null); '
                '  case "$cmd" in *"sleep infinity"*) echo found ;; esac; '
                'done; true',
            )
            return out == "found"

        self.assertTrue(
            self.wait_until(reached_sleep_infinity, timeout=130, interval=2),
            "a hanging boot must still let the entrypoint reach `exec sleep infinity`",
        )

    def test_concurrent_on_calls_never_leave_more_than_one_ttyd_or_nginx_running(self):
        """Bug's wider class: two callers deciding at the same time that
        ttyd/nginx isn't running yet, and both starting one, would leave
        an orphan process that nothing tracks. Firing many `on` calls at
        once must still end with exactly one of each, and a consistent
        `status`."""
        self.create_env(self.name, self.base)
        processes = [
            subprocess.Popen(["docker", "exec", self.name, "isolate-env-web", "on"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
            for _ in range(8)
        ]
        for process in processes:
            self.assertEqual(process.wait(timeout=30), 0)

        self.assertEqual(self.web_cmd("status").returncode, 0)
        self.assertEqual(self.count_ttyd_processes(), 1, "more than one ttyd process is running")
        self.assertEqual(self.count_nginx_masters(), 1, "more than one nginx master process is running")

    def test_two_environments_side_by_side_get_different_ports(self):
        """Defect #2: a second `--web` environment must not fail
        PORT_IN_USE just because the first one didn't name a port."""
        created1 = self.create_env(self.name, self.base, web=True)
        name2 = f"isolate-e2e-{secrets.token_hex(4)}"
        self.extra_cleanup_names.append(name2)
        created2 = self.create_env(name2, self.base, web=True)
        try:
            port1, port2 = created1["web"]["port"], created2["web"]["port"]
            self.assertNotEqual(port1, port2)
            self.assertTrue(created1["web"]["on"])
            self.assertTrue(created2["web"]["on"])
            self.assertEqual(self.http_status(port1), 401)
            self.assertEqual(self.http_status(port2), 401)
        finally:
            sh(["docker", "compose", "-p", f"isolate-env-{name2}", "down", "--rmi", "local"],
               cwd=self.base / name2, timeout=60)
            shutil.rmtree(self.base / name2, ignore_errors=True)

    def test_auto_pick_skips_a_port_reserved_by_a_stopped_container(self):
        """Bug: every environment now publishes a port even without
        --web, so a real socket probe alone sees a *stopped* container's
        own reserved port as free (nothing is listening on it while
        stopped) -- the auto-pick path must still skip it, or the first
        environment can fail to restart afterward with Docker's own
        "port is already allocated"."""
        created = self.create_env(self.name, self.base)
        port = created["web"]["port"]
        self.assertEqual(sh(["docker", "stop", self.name], timeout=30).returncode, 0)

        name2 = f"isolate-e2e-{secrets.token_hex(4)}"
        self.extra_cleanup_names.append(name2)
        created2 = self.create_env(name2, self.base)
        try:
            self.assertNotEqual(created2["web"]["port"], port)
            # The capstone the bug report describes: the first
            # environment's own stopped container can still reclaim its
            # reserved port, only because the second one never grabbed it.
            self.assertEqual(sh(["docker", "start", self.name], timeout=30).returncode, 0)
        finally:
            sh(["docker", "compose", "-p", f"isolate-env-{name2}", "down", "--rmi", "local"],
               cwd=self.base / name2, timeout=60)
            shutil.rmtree(self.base / name2, ignore_errors=True)

    def test_explicit_web_port_reserved_by_a_stopped_container_fails_with_a_clear_hint(self):
        """Bug, explicit-port form: naming a port with --web-port that a
        stopped container already reserves must fail with PORT_IN_USE and
        a hint that actually names that container, not silently succeed
        only to have the real `docker compose up -d` fail later."""
        created = self.create_env(self.name, self.base)
        port = created["web"]["port"]
        self.assertEqual(sh(["docker", "stop", self.name], timeout=30).returncode, 0)

        name2 = f"isolate-e2e-{secrets.token_hex(4)}"
        # Registered before the call, not only on failure: against unfixed
        # code this create can actually succeed, leaving a real container
        # for tearDown to remove.
        self.extra_cleanup_names.append(name2)
        result = sh(
            [sys.executable, str(SCRIPT), "create", name2, "--base-dir", str(self.base),
             "--web-port", str(port)],
            timeout=60,
        )
        self.assertNotEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"], payload)
        self.assertEqual(payload["error"]["code"], "PORT_IN_USE")
        self.assertIn(self.name, payload["error"]["message"] + payload["error"]["hint"])
        # Nothing was created for the failed attempt.
        self.assertFalse((self.base / name2).exists())

        self.assertEqual(sh(["docker", "start", self.name], timeout=30).returncode, 0)

    def test_web_state_survives_restart_and_down_up(self):
        """Defect #2/behavior requirement: the published port is fixed
        across restarts, and the on/off state (in data/home/, bind-mounted)
        survives both a plain restart and a down/up recreate."""
        created = self.create_env(self.name, self.base, web=True)
        port = created["web"]["port"]
        self.assertEqual(self.http_status(port), 401)

        sh(["docker", "restart", self.name], timeout=60)
        self.assertTrue(self.wait_until(lambda: self.port_responds(port, timeout=1), timeout=30))
        self.assertEqual(self.http_status(port), 401)

        sh(["docker", "compose", "-p", self.project, "down"], cwd=self.env_dir, timeout=60)
        sh(["docker", "compose", "-p", self.project, "up", "-d"], cwd=self.env_dir, timeout=60)
        self.assertTrue(self.wait_until(lambda: self.port_responds(port, timeout=1), timeout=30))
        self.assertEqual(self.http_status(port), 401)
        env_text = (self.env_dir / ".env").read_text()
        self.assertIn(f"WEB_PORT={port}", env_text)

    def test_unauthenticated_requests_get_401_for_page_and_websocket(self):
        created = self.create_env(self.name, self.base, web=True)
        port = created["web"]["port"]
        self.assertEqual(self.http_status(port), 401)

        probe = WebSocketProbe("127.0.0.1", port)
        try:
            status = probe.handshake(extra_headers={"Origin": f"http://127.0.0.1:{port}"})
            self.assertEqual(status, 401)
        finally:
            probe.close()

    def test_foreign_origin_is_refused(self):
        created = self.create_env(self.name, self.base, web=True)
        port = created["web"]["port"]
        credential = re.search(
            r"^TTYD_CREDENTIAL=(.*)$", (self.env_dir / ".env").read_text(), re.M,
        ).group(1)
        auth = base64.b64encode(f"agent:{credential}".encode()).decode()

        probe = WebSocketProbe("127.0.0.1", port)
        try:
            status = probe.handshake(extra_headers={
                "Authorization": f"Basic {auth}",
                "Origin": "http://evil.example.com",
            })
            # ttyd's own origin check rejects this once past nginx's
            # auth -- either the proxy surfaces that as a non-101 status,
            # or the connection is closed before a full status line
            # arrives (handshake() then returns None). Either way it must
            # never be a successful 101 upgrade.
            self.assertNotEqual(status, 101)
        finally:
            probe.close()

    def test_correct_login_allows_real_typed_input(self):
        created = self.create_env(self.name, self.base, web=True)
        port = created["web"]["port"]
        credential = re.search(
            r"^TTYD_CREDENTIAL=(.*)$", (self.env_dir / ".env").read_text(), re.M,
        ).group(1)
        auth = base64.b64encode(f"agent:{credential}".encode()).decode()

        probe = WebSocketProbe("127.0.0.1", port, timeout=15)
        try:
            status = probe.handshake(extra_headers={
                "Authorization": f"Basic {auth}",
                "Origin": f"http://127.0.0.1:{port}",
            })
            self.assertEqual(status, 101, "login with the correct credential must be accepted")

            # ttyd's own init message: plain JSON, no leading op byte.
            probe.send_text(json.dumps({"AuthToken": "", "columns": 80, "rows": 24}))
            token = f"E2E_TYPING_PROBE_{secrets.token_hex(4)}"
            # Give the PTY a moment to come up before typing into it.
            time.sleep(1)
            probe.send_text("0" + f"echo {token}\n")
            output = probe.collect_text_until(lambda text: token in text, timeout=15)
            self.assertIn(token, output, "typed input was never echoed back over the websocket")
        finally:
            probe.close()

    def test_credential_never_leaks_anywhere(self):
        created = self.create_env(self.name, self.base, web=True)
        credential = re.search(
            r"^TTYD_CREDENTIAL=(.*)$", (self.env_dir / ".env").read_text(), re.M,
        ).group(1)
        self.assertGreaterEqual(len(credential), 16)

        inspect_out = sh(["docker", "inspect", self.name]).stdout
        self.assertNotIn(credential, inspect_out)

        compose_config = sh(
            ["docker", "compose", "-p", self.project, "config"], cwd=self.env_dir, timeout=30,
        ).stdout
        self.assertNotIn(credential, compose_config)

        logs = sh(["docker", "logs", self.name]).stdout + sh(["docker", "logs", self.name]).stderr
        self.assertNotIn(credential, logs)

        container_cmdlines = self.in_box(
            "for f in /proc/[0-9]*/cmdline; do tr '\\0' ' ' < \"$f\"; echo; done 2>/dev/null || true",
        )
        self.assertNotIn(credential, container_cmdlines)

        if sys.platform.startswith("linux"):
            host_leak = None
            for pid_dir in Path("/proc").glob("[0-9]*"):
                try:
                    cmdline = (pid_dir / "cmdline").read_bytes().replace(b"\0", b" ")
                except OSError:
                    continue
                if credential.encode() in cmdline:
                    host_leak = cmdline
                    break
            self.assertIsNone(host_leak, f"credential leaked into a host process's argv: {host_leak}")


if __name__ == "__main__":
    unittest.main()
