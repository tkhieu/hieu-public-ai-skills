"""Real Docker and pseudo-terminal checks for the Herdr entry and web link.

Skipped unless ISOLATE_ENV_E2E=1. Each run creates and removes only its own
randomly named environment and image.
"""
import base64
import fcntl
import json
import os
import pty
import re
import secrets
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from pathlib import Path

from test_e2e_docker import WebSocketProbe

SCRIPT = Path(__file__).resolve().parents[1] / "isolate_env.py"
DEFAULT_CONFIG = ('onboarding = false\n[terminal]\ndefault_shell = "/bin/bash"\n'
                  'new_cwd = "/work"\n[update]\nversion_check = false\n'
                  'manifest_check = false\n')


def run(argv, *, cwd=None, timeout=120):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("COMPOSE_") and key not in ("WEB_PORT", "EXTRA_APT_PACKAGES")}
    return subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=timeout)


class TerminalClient:
    def __init__(self, name, rows=30, cols=100):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.process = subprocess.Popen(
            ["docker", "exec", "-it", name, "herdr"], stdin=slave, stdout=slave,
            stderr=slave, start_new_session=True, cwd="/tmp",
            env={key: value for key, value in os.environ.items()
                 if not key.startswith("HERDR_") and not key.startswith("COMPOSE_")
                 and key not in ("TMUX", "TMUX_PANE")},
        )
        os.close(slave)

    def drain(self, seconds=0.5):
        deadline = time.monotonic() + seconds
        output = bytearray()
        while time.monotonic() < deadline:
            if select.select([self.master], [], [], 0.1)[0]:
                try:
                    output.extend(os.read(self.master, 65536))
                except OSError:
                    break
        return bytes(output)

    def send(self, data):
        os.write(self.master, data)

    def detach(self):
        self.send(b"\x02q")
        self.drain(1)
        try:
            return self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return None

    def close(self):
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(timeout=10)
        os.close(self.master)


@unittest.skipUnless(os.environ.get("ISOLATE_ENV_E2E") == "1", "set ISOLATE_ENV_E2E=1 to run")
class HerdrEndToEnd(unittest.TestCase):
    def setUp(self):
        self.name = f"isolate-herdr-e2e-{secrets.token_hex(4)}"
        self.project = f"isolate-env-{self.name}"
        self.base = Path(tempfile.mkdtemp(prefix="isolate herdr e2e "))
        self.env_dir = self.base / self.name
        self.clients = []
        self.extra_containers = []
        self.addCleanup(self.cleanup_env)

    def cleanup_env(self):
        for client in self.clients:
            client.close()
        for name in self.extra_containers:
            run(["docker", "rm", "-f", name])
        run(["docker", "rm", "-f", self.name])
        run(["docker", "network", "rm", f"{self.project}_default"])
        run(["docker", "rmi", f"{self.project}-box"])
        shutil.rmtree(self.base, ignore_errors=True)

    def box(self, *argv):
        result = run(["docker", "exec", self.name, *argv])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def command(self, argv, cwd=None, timeout=120):
        result = run(argv, cwd=cwd, timeout=timeout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def wait_for(self, predicate, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.2)
        return predicate()

    def client(self, rows=30, cols=100):
        client = TerminalClient(self.name, rows, cols)
        self.clients.append(client)
        self.assertTrue(self.wait_for(lambda: client.process.poll() is None and
                                     self.server_running()))
        self.assertTrue(client.drain(1), "Herdr rendered nothing in the pseudo-terminal")
        return client

    def panes(self):
        return json.loads(self.box("herdr", "pane", "list"))["result"]["panes"]

    def process_info(self, pane):
        return json.loads(self.box("herdr", "pane", "process-info", "--pane", pane))[
            "result"]["process_info"]

    def web(self, action):
        return self.box("isolate-env-web", action)

    def server_running(self):
        return "status: running" in self.box("herdr", "status", "server").splitlines()

    def server_stopped(self):
        return "status: not running" in self.box("herdr", "status", "server").splitlines()

    def boot_finished(self, name=None):
        result = run(["docker", "exec", name or self.name, "sh", "-c",
                      "for p in /proc/[0-9]*; do "
                      "[ -r \"$p/cmdline\" ] || continue; "
                      "[ \"$(tr '\\0' ' ' < \"$p/cmdline\")\" = 'sleep infinity ' ] "
                      "&& echo ready; done; true"])
        return result.returncode == 0 and result.stdout.strip() == "ready"

    def test_stalled_seed_does_not_block_web_boot_or_container(self):
        created = self.command(
            ["python3", "-B", str(SCRIPT), "create", self.name, "--base-dir", str(self.base)],
            timeout=1200,
        )
        self.assertTrue(json.loads(created.stdout)["ok"])
        stalled_name = f"{self.name}-seedstall"
        self.extra_containers.append(stalled_name)
        home = self.base / "stalled-home"
        work = self.base / "stalled-work"
        template = self.base / "stalled-template"
        for directory in (home, work, template):
            directory.mkdir()
        fifo = template / "config.toml"
        os.mkfifo(fifo)
        config_dir = home / ".config/herdr"
        config_dir.mkdir(parents=True)
        user_file = config_dir / "keep-user-file"
        user_file.write_text("untouched")
        user_link = config_dir / ".config.toml.seed-isolate-env-user-link"
        user_link.symlink_to(user_file.name)
        self.command(["docker", "run", "-d", "--init", "--name", stalled_name,
                      "-v", f"{home}:/home/node", "-v", f"{work}:/work",
                      "-v", f"{template}:/etc/herdr:ro", f"{self.project}-box"])
        config = config_dir / "config.toml"
        def seed_temporary_exists():
            return any(not entry.is_symlink() for entry in
                       config_dir.glob(".config.toml.seed-isolate-env-*"))

        self.assertTrue(self.wait_for(seed_temporary_exists,
                                      seconds=5), "seed never reached its temporary file")
        self.assertTrue(self.wait_for(lambda: self.boot_finished(stalled_name), seconds=15),
                        "a stalled seed blocked the container's main process")
        log = run(["docker", "exec", stalled_name, "cat", "/run/isolate-env-web/boot.log"])
        self.assertEqual(log.returncode, 0, log.stderr)
        self.assertIn("could not seed Herdr config", log.stdout)
        self.assertTrue((home / ".isolate-env-web/run_marker").exists(),
                        "the web boot step did not run")
        self.assertFalse(config.exists(), "interrupted seed left a partial config")
        self.assertEqual(list(config_dir.glob(".config.toml.seed-isolate-env-*")), [user_link],
                         "interrupted seed left a temporary file")
        self.assertEqual(user_file.read_text(), "untouched")

        fifo.unlink()
        fifo.write_text(DEFAULT_CONFIG)
        self.command(["docker", "restart", stalled_name])
        self.assertTrue(self.wait_for(lambda: self.boot_finished(stalled_name), seconds=15))
        self.assertEqual(config.read_text(), DEFAULT_CONFIG)
        self.assertEqual(list(config_dir.glob(".config.toml.seed-isolate-env-*")), [user_link])
        self.assertEqual(user_file.read_text(), "untouched")

    def pane_prompt_ready(self, pane):
        return "node@" in self.box("herdr", "pane", "read", pane, "--lines", "10")

    def browser(self, port, credential):
        auth = base64.b64encode(f"agent:{credential}".encode()).decode()
        probe = WebSocketProbe("127.0.0.1", port, timeout=15)
        status = probe.handshake(extra_headers={
            "Authorization": f"Basic {auth}",
            "Origin": f"http://127.0.0.1:{port}",
        })
        self.assertEqual(status, 101)
        probe.send_text(json.dumps({"AuthToken": "", "columns": 80, "rows": 24}))
        rendered = probe.collect_text_until(lambda output: "node@" in output, timeout=15)
        self.assertIn("node@", rendered, "Herdr did not render a shell in the browser terminal")
        return probe

    def test_entry_web_and_lifecycle(self):
        print(f"Herdr E2E container: {self.name}", flush=True)
        created = self.command(
            ["python3", "-B", str(SCRIPT), "create", self.name, "--base-dir", str(self.base)],
            timeout=1200,
        )
        payload = json.loads(created.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["entry_command"], f"docker exec -it {self.name} herdr")
        self.assertEqual(payload["versions"]["herdr"], "herdr 0.9.5")
        self.assertEqual(self.box("sh", "-c", "stat -c '%U %G %a' /usr/local/bin/herdr"),
                         "root root 755")
        self.assertEqual(self.box("sh", "-c", "printf '%s' \"$HERDR_SOCKET_PATH\""),
                         "/run/herdr/herdr.sock")
        self.assertEqual(self.box("sh", "-c", "printf '%s' \"${HERDR_CONFIG_PATH-unset}\""),
                         "unset")
        config = self.env_dir / "data/home/.config/herdr/config.toml"
        self.assertEqual(config.read_text(), DEFAULT_CONFIG)
        self.assertEqual((config.stat().st_uid, config.stat().st_mode & 0o777), (1000, 0o600))
        self.assertEqual((config.parent.stat().st_uid, config.parent.parent.stat().st_uid),
                         (1000, 1000))
        env_text = (self.env_dir / ".env").read_text()
        port = int(re.search(r"^WEB_PORT=(\d+)$", env_text, re.M).group(1))
        credential = re.search(r"^TTYD_CREDENTIAL=(.*)$", env_text, re.M).group(1)

        # A web client can be first to open a completely new Herdr session.
        self.assertTrue(self.server_stopped())
        self.web("on")
        self.assertTrue(self.server_stopped())
        first_browser = self.browser(port, credential)
        try:
            self.assertTrue(self.wait_for(self.server_running))
            self.assertTrue(self.wait_for(lambda: any(
                proc["name"] == "bash"
                for proc in self.process_info("w1:p1")["foreground_processes"]
            )), "the first web pane did not start bash")
            self.assertTrue(self.wait_for(lambda: self.pane_prompt_ready("w1:p1")))
            first_browser.send_text("0echo WEB_FIRST_OK > /work/web-first\r")
            self.assertTrue(
                self.wait_for(lambda: (self.env_dir / "work/web-first").exists()),
                self.box("herdr", "pane", "read", "w1:p1", "--lines", "10"),
            )
        finally:
            first_browser.close()
        self.assertTrue(self.server_running())
        self.web("off")
        self.box("herdr", "server", "stop")

        first = self.client()
        self.assertEqual([pane["pane_id"] for pane in self.panes()], ["w1:p1"])
        self.assertEqual(self.panes()[0]["cwd"], "/work")
        self.assertTrue(self.wait_for(lambda: self.pane_prompt_ready("w1:p1")))
        first.send(b'printf "%s" "$$" > /work/herdr-pid; exec sleep 1800\r')
        pid_path = self.env_dir / "work/herdr-pid"
        self.assertTrue(self.wait_for(pid_path.exists), "typed command did not run in Herdr")
        pane_pid = int(pid_path.read_text())
        self.assertEqual(self.process_info("w1:p1")["foreground_processes"][0]["pid"], pane_pid)
        self.assertEqual(self.box("sh", "-c", f"cat /proc/{pane_pid}/comm"), "sleep")
        first.close()  # abrupt terminal death, without Herdr's detach binding
        self.clients.remove(first)
        self.assertEqual(self.process_info("w1:p1")["foreground_processes"][0]["pid"], pane_pid)

        first = self.client(rows=30, cols=100)
        initial_rows = self.panes()[0]["scroll"]["viewport_rows"]
        second = self.client(rows=40, cols=120)
        self.assertEqual(self.process_info("w1:p1")["foreground_processes"][0]["pid"], pane_pid)
        self.assertGreater(self.panes()[0]["scroll"]["viewport_rows"], initial_rows)
        self.assertEqual(second.detach(), 0)
        self.assertIsNone(first.process.poll())
        self.assertEqual(first.detach(), 0)
        self.assertEqual(self.process_info("w1:p1")["foreground_processes"][0]["pid"], pane_pid)

        # A newly opened pane has the shell, working directory and toolchain
        # users receive in the actual Herdr session.
        split = json.loads(self.box("herdr", "pane", "split", "w1:p1", "--direction", "right"))
        second_pane = split["result"]["pane"]["pane_id"]
        self.assertEqual(split["result"]["pane"]["cwd"], "/work")
        self.assertEqual(self.process_info(second_pane)["foreground_processes"][0]["name"], "bash")
        self.box("herdr", "pane", "run", second_pane,
                 'printf "cwd=%s shell=%s lang=%s term=%s colors=" "$PWD" "$SHELL" "$LANG" "$TERM" > /work/pane-env; tput colors >> /work/pane-env; claude --version >> /work/pane-env; codex --version >> /work/pane-env; agy --version >> /work/pane-env')
        pane_env = self.env_dir / "work/pane-env"
        self.assertTrue(self.wait_for(lambda: pane_env.exists() and "1.6.7" in pane_env.read_text()))
        self.assertIn("cwd=/work shell=/bin/bash lang=C.UTF-8 term=xterm-256color colors=256",
                      pane_env.read_text())
        entry = self.client()
        self.box("herdr", "pane", "focus", "--pane", "w1:p1", "--direction", "right")
        self.assertTrue(any(pane["pane_id"] == second_pane and pane["focused"]
                            for pane in self.panes()))
        self.web("on")
        browser = self.browser(port, credential)
        try:
            self.assertTrue(self.wait_for(lambda: any(
                proc["name"] == "bash"
                for proc in self.process_info(second_pane)["foreground_processes"]
            )))
            self.assertTrue(self.wait_for(lambda: self.pane_prompt_ready(second_pane)))
            browser.send_text("0echo WEB_SHARED_OK > /work/web-shared\r")
            self.assertTrue(
                self.wait_for(lambda: (self.env_dir / "work/web-shared").exists()),
                self.box("herdr", "pane", "read", second_pane, "--lines", "10"),
            )
            self.assertEqual(self.process_info("w1:p1")["foreground_processes"][0]["pid"], pane_pid)
        finally:
            browser.close()
        self.assertIsNone(entry.process.poll())
        self.web("off")
        self.assertIsNone(entry.process.poll())
        self.web("on")
        self.assertIsNone(entry.process.poll())
        self.assertEqual(self.process_info("w1:p1")["foreground_processes"][0]["pid"], pane_pid)
        self.assertEqual(entry.detach(), 0)

        expected_panes = [pane["pane_id"] for pane in self.panes()]
        saved_session = self.env_dir / "data/home/.config/herdr/session.json"
        def saved_two_panes():
            if not saved_session.exists():
                return False
            try:
                state = json.loads(saved_session.read_text())
                return len(state["workspaces"][0]["tabs"][0]["panes"]) == 2
            except (ValueError, IndexError, KeyError):
                return False

        self.assertTrue(self.wait_for(saved_two_panes, seconds=30),
                        "Herdr did not save the second pane before restart")
        for commands in (
            [["docker", "restart", self.name]],
            [["docker", "compose", "-p", self.project, "stop"],
             ["docker", "compose", "-p", self.project, "start"]],
            [["docker", "compose", "-p", self.project, "down"],
             ["docker", "compose", "-p", self.project, "up", "-d"]],
            [["docker", "kill", self.name], ["docker", "start", self.name]],
        ):
            for argv in commands:
                self.command(argv, cwd=self.env_dir)
            self.assertTrue(self.wait_for(lambda: run(
                ["docker", "exec", self.name, "isolate-env-web", "status"], timeout=10,
            ).stdout.strip() == "isolate-env-web: on", seconds=30))
            reopened = self.client()
            self.assertEqual([pane["pane_id"] for pane in self.panes()], expected_panes,
                             f"layout after {commands!r}")
            self.assertFalse(any(proc["name"] == "sleep" for proc in
                                 self.process_info("w1:p1")["foreground_processes"]))
            self.assertEqual(reopened.detach(), 0)

        # The old client can remain connected when the server dies; a new
        # entry still starts a server and restores the saved layout.
        self.web("off")
        attached = self.client()
        self.box("tmux", "new", "-d", "-s", "e2e")
        self.box("tmux", "send-keys", "-t", "e2e",
                 'printf "%s" "$HERDR_SOCKET_PATH" > /work/tmux-herdr-socket', "Enter")
        tmux_socket = self.env_dir / "work/tmux-herdr-socket"
        self.assertTrue(self.wait_for(tmux_socket.exists))
        self.assertEqual(tmux_socket.read_text(), "/run/herdr/herdr.sock")
        self.box("tmux", "send-keys", "-t", "e2e", "herdr", "Enter")
        self.assertTrue(self.wait_for(lambda: self.box(
            "tmux", "list-panes", "-t", "e2e", "-F", "#{pane_current_command}",
        ) == "herdr"), "Herdr did not attach from the tmux shell")
        self.box("tmux", "has-session", "-t", "e2e")
        server_pid = self.box("sh", "-c", "for p in /proc/[0-9]*; do "
                              "[ \"$(cat \"$p/comm\" 2>/dev/null)\" = herdr ] || continue; "
                              "[ \"$(tr '\\0' ' ' < \"$p/cmdline\")\" = '/usr/local/bin/herdr server ' ] "
                              "&& echo \"${p##*/}\"; done")
        self.assertTrue(server_pid.isdigit())
        self.box("sh", "-c", f"kill -9 {server_pid}")
        self.assertTrue(self.wait_for(self.server_stopped))
        recovered = self.client()
        self.assertEqual([pane["pane_id"] for pane in self.panes()], expected_panes)
        servers = self.box("sh", "-c", "for p in /proc/[0-9]*; do "
                           "[ \"$(cat \"$p/comm\" 2>/dev/null)\" = herdr ] || continue; "
                           "[ \"$(tr '\\0' ' ' < \"$p/cmdline\")\" = '/usr/local/bin/herdr server ' ] "
                           "&& echo \"${p##*/}\"; done")
        self.assertEqual(len(servers.splitlines()), 1, "duplicate Herdr servers remain")
        self.box("tmux", "has-session", "-t", "e2e")
        self.assertEqual(recovered.detach(), 0)
        attached.close()
        self.clients.remove(attached)
        self.box("tmux", "kill-session", "-t", "e2e")
        self.assertNotEqual(run(["docker", "exec", self.name, "tmux", "has-session", "-t", "e2e"])
                            .returncode, 0)
        def remaining_herdr():
            return self.box("sh", "-c", "for p in /proc/[0-9]*; do "
                            "[ \"$(cat \"$p/comm\" 2>/dev/null)\" = herdr ] "
                            "&& echo \"${p##*/}\"; done; true")

        self.assertTrue(self.wait_for(lambda: remaining_herdr() == servers),
                        "orphaned Herdr client remains")
        ttyd = self.box("sh", "-c", "for p in /proc/[0-9]*; do "
                        "[ \"$(cat \"$p/comm\" 2>/dev/null)\" = ttyd ] "
                        "&& echo \"${p##*/}\"; done; true")
        self.assertEqual(ttyd, "", "orphaned ttyd process remains after web off")
        zombies = self.box("sh", "-c", "for p in /proc/[0-9]*; do "
                           "[ -r \"$p/stat\" ] || continue; "
                           "[ \"$(awk '{print $3}' \"$p/stat\" 2>/dev/null)\" = Z ] "
                           "&& echo \"${p##*/}\"; done; true")
        self.assertEqual(zombies, "", f"zombie processes remain: {zombies}")

        edited = config.read_text().replace('new_cwd = "/work"', 'new_cwd = "/tmp"')
        config.write_text(edited)
        reload_result = json.loads(self.box("herdr", "server", "reload-config"))
        self.assertEqual(reload_result["result"]["status"], "applied")
        new_pane = json.loads(self.box("herdr", "pane", "split", "w1:p1", "--direction", "right"))
        self.assertEqual(new_pane["result"]["pane"]["cwd"], "/tmp")
        edited_bytes = config.read_bytes()
        self.command(["docker", "restart", self.name])
        self.assertTrue(self.wait_for(self.boot_finished, seconds=30))
        self.assertEqual(config.read_bytes(), edited_bytes)
        self.command(["docker", "compose", "-p", self.project, "down"], cwd=self.env_dir)
        self.command(["docker", "compose", "-p", self.project, "up", "-d"], cwd=self.env_dir)
        self.assertTrue(self.wait_for(self.boot_finished, seconds=30))
        self.assertEqual(config.read_bytes(), edited_bytes)

        self.command(["docker", "compose", "-p", self.project, "down"], cwd=self.env_dir)
        target = config.with_name("custom-config.toml")
        config.rename(target)
        config.symlink_to(target.name)
        self.command(["docker", "compose", "-p", self.project, "up", "-d"], cwd=self.env_dir)
        self.assertTrue(self.wait_for(self.boot_finished, seconds=30))
        self.assertTrue(config.is_symlink())
        self.assertEqual(os.readlink(config), target.name)
        self.assertEqual(target.read_bytes(), edited_bytes)
        self.command(["docker", "restart", self.name])
        self.assertTrue(self.wait_for(self.boot_finished, seconds=30))
        self.assertTrue(config.is_symlink())
        self.assertEqual(target.read_bytes(), edited_bytes)
        self.command(["docker", "compose", "-p", self.project, "down"], cwd=self.env_dir)
        config.unlink()
        self.command(["docker", "compose", "-p", self.project, "up", "-d"], cwd=self.env_dir)
        self.assertTrue(self.wait_for(self.boot_finished, seconds=30))
        self.assertEqual(config.read_text(), DEFAULT_CONFIG)
        self.assertEqual((config.stat().st_uid, config.stat().st_mode & 0o777), (1000, 0o600))

        readonly_name = f"{self.name}-seedfail"
        self.extra_containers.append(readonly_name)
        readonly_home = self.base / "readonly-home"
        readonly_work = self.base / "readonly-work"
        readonly_home.mkdir()
        readonly_work.mkdir()
        self.command(["docker", "run", "-d", "--init", "--name", readonly_name,
                      "-v", f"{readonly_home}:/home/node:ro", "-v", f"{readonly_work}:/work",
                      f"{self.project}-box"])
        self.assertTrue(self.wait_for(lambda: run(
            ["docker", "inspect", "-f", "{{.State.Running}}", readonly_name],
        ).stdout.strip() == "true"))
        self.assertTrue(self.wait_for(lambda: "could not seed Herdr config" in run(
            ["docker", "exec", readonly_name, "sh", "-c",
             "cat /run/isolate-env-web/boot.log"],
        ).stdout))
        self.assertFalse((readonly_home / ".config/herdr/config.toml").exists())
        readonly_client = TerminalClient(readonly_name)
        try:
            self.assertTrue(self.wait_for(lambda: readonly_client.process.poll() is None and
                                         "status: running" in run(
                                             ["docker", "exec", readonly_name, "herdr", "status", "server"],
                                         ).stdout.splitlines()))
            readonly_panes = json.loads(run(
                ["docker", "exec", readonly_name, "herdr", "pane", "list"],
            ).stdout)["result"]["panes"]
            self.assertEqual(readonly_panes[0]["cwd"], "/work")
            command = run(["docker", "exec", readonly_name, "herdr", "pane", "run", "w1:p1",
                           "printf ready > /work/seedfail-ready"])
            self.assertEqual(command.returncode, 0, command.stderr)
            self.assertTrue(self.wait_for(lambda: (readonly_work / "seedfail-ready").exists()))
        finally:
            readonly_client.close()
