"""Unit tests for isolate_env.py. No Docker access is used or required:
every Docker-calling function takes an injectable `run` callable, which
these tests replace with canned subprocess.CompletedProcess results. The
disk-space and port checks use real (cheap, local-only) syscalls --
shutil.disk_usage and a loopback socket bind -- never Docker."""
import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location(
    "isolate_env", Path(__file__).resolve().parents[1] / "isolate_env.py"
)
isolate_env = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(isolate_env)

DOCKERFILE_PATH = Path(__file__).resolve().parents[2] / "templates" / "Dockerfile"
PLUGIN_DIR = Path(__file__).resolve().parents[4]
WEB_SCRIPT_START = "<<'ISOLATE_ENV_WEB_EOF'\n"
WEB_SCRIPT_END = "\nISOLATE_ENV_WEB_EOF"


class ManifestDescriptions(unittest.TestCase):
    def test_isolate_env_descriptions_agree(self):
        claude = json.loads((PLUGIN_DIR / ".claude-plugin/plugin.json").read_text())
        codex = json.loads((PLUGIN_DIR / ".codex-plugin/plugin.json").read_text())
        marketplace = json.loads((PLUGIN_DIR.parents[1] / ".claude-plugin/marketplace.json").read_text())
        entry = next(plugin for plugin in marketplace["plugins"] if plugin["name"] == "isolate-env")
        self.assertEqual(claude["description"], codex["description"])
        self.assertEqual(claude["description"], entry["description"])
        self.assertIn("Herdr", claude["description"])
        self.assertIn("herdr", entry["keywords"])


def load_isolate_env_web(dockerfile_text=None, module_name="isolate_env_web"):
    """Extracts the isolate-env-web script embedded in the Dockerfile's
    heredoc and loads it as a real module, so a test runs against its
    actual code -- never by asserting on the Dockerfile's source text.
    `dockerfile_text` defaults to the real templates/Dockerfile; pass
    another revision's text (e.g. from `git show <rev>:...`) to run the
    same test against it."""
    text = dockerfile_text if dockerfile_text is not None else DOCKERFILE_PATH.read_text()
    start = text.index(WEB_SCRIPT_START) + len(WEB_SCRIPT_START)
    end = text.index(WEB_SCRIPT_END, start)
    script = text[start:end]
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(module_name, loader=None))
    # `crypt` was removed outright in Python 3.13+ (the script's own
    # comment: "deprecated in 3.13, still present on bookworm's
    # python3.11", which is what it actually runs under, in the
    # container) -- stand in for it here only so `import crypt` resolves
    # on a test host without it; nothing under test calls it.
    injected_crypt = "crypt" not in sys.modules
    if injected_crypt:
        fake_crypt = types.ModuleType("crypt")
        fake_crypt.crypt = lambda *a, **k: ""
        fake_crypt.mksalt = lambda *a, **k: ""
        fake_crypt.METHOD_SHA512 = object()
        sys.modules["crypt"] = fake_crypt
    try:
        exec(compile(script, str(DOCKERFILE_PATH), "exec"), module.__dict__)
    finally:
        if injected_crypt:
            del sys.modules["crypt"]
    return module


def ok(argv=(), stdout="", stderr=""):
    return subprocess.CompletedProcess(list(argv), 0, stdout, stderr)


def err(argv=(), stdout="", stderr="boom"):
    return subprocess.CompletedProcess(list(argv), 1, stdout, stderr)


class FakeDocker:
    """A stand-in for subprocess.run that answers the handful of docker
    invocations isolate_env.py makes, without touching the real Docker."""

    def __init__(self, existing_containers=(), existing_project_containers=(),
                 existing_image=False, existing_project_networks=(),
                 existing_reserved_ports=None, reserved_port_host_ips=None,
                 fail_at=None, fail_output=None):
        self.existing_containers = set(existing_containers)
        self.existing_project_containers = set(existing_project_containers)
        self.existing_image = existing_image
        self.existing_project_networks = set(existing_project_networks)
        self.existing_reserved_ports = dict(existing_reserved_ports or {})
        # Per-port HostIp override for the bulk `docker inspect` fixture
        # below, defaulting to "127.0.0.1" -- lets a test reproduce a
        # container published on a wildcard address (e.g. "0.0.0.0") or
        # on an address that does *not* collide (e.g. "192.168.1.5").
        self.reserved_port_host_ips = dict(reserved_port_host_ips or {})
        self.fail_at = fail_at or set()
        self.fail_output = fail_output or {}
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[:3] == ["docker", "compose", "version"]:
            return err() if "compose_version" in self.fail_at else ok()
        if argv[:2] == ["docker", "info"]:
            return err() if "docker_info" in self.fail_at else ok()
        if argv[:3] == ["docker", "ps", "-aq"]:
            # docker_reserved_web_ports()'s first call: one fake container
            # id per reserved port's owning name, deduplicated so a
            # container reserving more than one port still appears once.
            if "docker_ps_aq" in self.fail_at:
                return err()
            seen = []
            for name in self.existing_reserved_ports.values():
                cid = f"fake-{name}"
                if cid not in seen:
                    seen.append(cid)
            return ok(stdout="\n".join(seen))
        if argv[:3] == ["docker", "ps", "-a"]:
            filter_arg = argv[argv.index("--filter") + 1]
            if filter_arg.startswith("name="):
                return ok(stdout=" ".join(self.existing_containers))
            if filter_arg.startswith("label=com.docker.compose.project="):
                return ok(stdout=" ".join(self.existing_project_containers))
            raise AssertionError(f"Unexpected --filter in test: {filter_arg}")
        if argv[:2] == ["docker", "images"]:
            return ok(stdout="sha256:leftover" if self.existing_image else "")
        if argv[:3] == ["docker", "network", "ls"]:
            return ok(stdout=" ".join(self.existing_project_networks))
        if "build" in argv:
            if "build" in self.fail_at:
                out, errtext = self.fail_output.get("build", ("", "boom"))
                return err(stdout=out, stderr=errtext)
            return ok()
        if "up" in argv:
            if "up" in self.fail_at:
                out, errtext = self.fail_output.get("up", ("", "boom"))
                return err(stdout=out, stderr=errtext)
            return ok()
        if argv[:2] == ["docker", "exec"]:
            # exec_in() calls ["docker", "exec", name, *argv]; exec_with_stdin()
            # (used only for `isolate-env-web init`) inserts "-i" before name:
            # ["docker", "exec", "-i", name, *argv].
            if argv[2] == "-i":
                rest = argv[4:]
            else:
                rest = argv[3:]
            tool = rest[0]
            if tool == "isolate-env-web":
                action = rest[1]
                key = f"isolate-env-web_{action}"
                if key in self.fail_at or tool in self.fail_at:
                    return err()
                return ok(stdout=f"isolate-env-web: {action}")
            if tool in self.fail_at:
                return err()
            return ok(stdout=f"{tool} version 1.0")
        if argv[:2] == ["docker", "inspect"] and "--format" not in argv:
            # docker_reserved_web_ports()'s bulk call: a JSON array, one
            # object per fake container id docker_ps_aq above returned,
            # each carrying every port reserved under that container's name.
            if "docker_inspect_bulk" in self.fail_at:
                return err()
            if "docker_inspect_bulk_bad_json" in self.fail_at:
                return ok(stdout="not json")
            containers_by_id = {}
            for port, name in self.existing_reserved_ports.items():
                cid = f"fake-{name}"
                entry = containers_by_id.setdefault(
                    cid, {"Name": f"/{name}", "HostConfig": {"PortBindings": {}}},
                )
                host_ip = self.reserved_port_host_ips.get(port, "127.0.0.1")
                entry["HostConfig"]["PortBindings"].setdefault("7681/tcp", []).append(
                    {"HostIp": host_ip, "HostPort": str(port)},
                )
            return ok(stdout=json.dumps(list(containers_by_id.values())))
        if argv[:2] == ["docker", "inspect"]:
            return ok(stdout="sha256:deadbeef")
        if argv[:3] == ["docker", "image", "inspect"]:
            return ok(stdout="123456789")
        raise AssertionError(f"Unexpected docker call in test: {argv}")


def make_args(name, base_dir, extra_apt_packages=None, web=False, web_port=None):
    return argparse_namespace(
        name=name, base_dir=str(base_dir), extra_apt_packages=extra_apt_packages,
        web=web, web_port=web_port,
    )


class _NS:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def argparse_namespace(**kwargs):
    return _NS(**kwargs)


def stat_mode(path):
    import os
    return os.stat(path).st_mode & 0o777


def free_tcp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _docker_compose_usable():
    """True only when `docker compose version` actually runs -- not just
    when the `docker` binary is on PATH. A binary present without a
    reachable daemon/context (or no compose plugin) still fails this, so
    tests gated on it skip instead of erroring."""
    if not shutil.which("docker"):
        return False
    try:
        result = subprocess.run(
            ["docker", "compose", "version"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


DOCKER_COMPOSE_USABLE = _docker_compose_usable()


def real_compose_config(env_dir, project_name):
    """Read-only `docker compose -p project_name config --format json` for
    env_dir, parsed. Creates nothing and needs no running container --
    config is the Compose CLI's own file-merge/interpolation step, not a
    daemon operation. Runs with compose_subprocess_env() (the same
    environment isolate_env.py's own docker_compose() uses) so an exported
    COMPOSE_FILE/COMPOSE_PROJECT_NAME from the calling shell or a sibling
    test cannot change which files or project this resolves."""
    result = subprocess.run(
        ["docker", "compose", "-p", project_name, "config", "--format", "json"],
        cwd=env_dir, env=isolate_env.compose_subprocess_env(),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


class ValidateName(unittest.TestCase):
    def test_accepts_lowercase_digits_hyphens(self):
        for name in ("seo-test", "a", "env2", "a-b-c", "x" * 63):
            self.assertEqual(isolate_env.validate_name(name), name)

    def test_rejects_bad_names_without_any_side_effect(self):
        for name in ("", "SEO", "seo_test", "-seo", "seo-", "seo test", "a" * 64, "seo/../x"):
            with self.subTest(name=name):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.validate_name(name)
                self.assertEqual(raised.exception.code, "INVALID_NAME")


class ValidatePackages(unittest.TestCase):
    def test_empty_and_none_are_fine(self):
        self.assertEqual(isolate_env.validate_packages(None), "")
        self.assertEqual(isolate_env.validate_packages("  "), "")

    def test_accepts_normal_debian_package_names(self):
        self.assertEqual(isolate_env.validate_packages("jq unzip"), "jq unzip")

    def test_accepts_real_names_ending_in_plus(self):
        # Real Debian package names (confirmed installable with `apt-get
        # install -s`): trailing '+' only ever means "ensure installed"
        # to apt, which is already what EXTRA_APT_PACKAGES does.
        for name in ("g++", "libstdc++6", "bash+"):
            with self.subTest(name=name):
                self.assertEqual(isolate_env.validate_packages(name), name)

    def test_rejects_trailing_bare_hyphen(self):
        # apt-get treats a trailing '-' as "remove this package" (confirmed:
        # `apt-get install -s git-` reports "Package 'git' is not installed,
        # so not removed" -- i.e. it targeted "git", not "git-"). "git" is
        # one of our own base packages, so this must never be silently
        # accepted as something to add.
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.validate_packages("git-")
        self.assertEqual(raised.exception.code, "INVALID_PACKAGE")

    def test_rejects_shell_metacharacters_and_uppercase(self):
        for bad in ("jq; rm -rf /", "jq && curl evil", "$(id)", "UPPER", "-leading-dash"):
            with self.subTest(bad=bad):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.validate_packages(bad)
                self.assertEqual(raised.exception.code, "INVALID_PACKAGE")

    def test_rejects_too_many_packages(self):
        many = " ".join(f"pkg{i}" for i in range(isolate_env.MAX_PACKAGES + 1))
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.validate_packages(many)
        self.assertEqual(raised.exception.code, "INVALID_PACKAGE")


class BaseDirFor(unittest.TestCase):
    def test_defaults_to_current_working_directory(self):
        with patch.object(isolate_env.os, "environ", {}), \
             patch.object(isolate_env.os, "getcwd", return_value="/some/project"):
            self.assertEqual(isolate_env.base_dir_for(None), Path("/some/project").resolve())

    def test_explicit_base_dir_wins_over_env_var_and_cwd(self):
        with patch.object(isolate_env.os, "environ", {"ISOLATE_ENV_BASE_DIR": "/env/dir"}), \
             patch.object(isolate_env.os, "getcwd", return_value="/cwd/dir"):
            self.assertEqual(
                isolate_env.base_dir_for("/explicit/dir"), Path("/explicit/dir").resolve(),
            )

    def test_env_var_wins_over_cwd_when_no_explicit_flag(self):
        with patch.object(isolate_env.os, "environ", {"ISOLATE_ENV_BASE_DIR": "/env/dir"}), \
             patch.object(isolate_env.os, "getcwd", return_value="/cwd/dir"):
            self.assertEqual(isolate_env.base_dir_for(None), Path("/env/dir").resolve())

    def test_does_not_resolve_relative_to_the_script_s_own_directory(self):
        # Regression for the ~/agent-envs default: base_dir_for must read the
        # *process's* cwd (os.getcwd()), never derive anything from
        # isolate_env.py's own file location, so running the script by an
        # absolute path from another directory still lands there.
        with patch.object(isolate_env.os, "environ", {}), \
             patch.object(isolate_env.os, "getcwd", return_value="/caller/is/here"):
            result = isolate_env.base_dir_for(None)
        self.assertEqual(result, Path("/caller/is/here").resolve())
        self.assertNotIn("isolate-env", str(result))


class HostUid(unittest.TestCase):
    def test_passes_when_uid_gid_match(self):
        with patch.object(isolate_env.os, "getuid", return_value=1000), \
             patch.object(isolate_env.os, "getgid", return_value=1000), \
             patch.object(isolate_env.os, "name", "posix"):
            isolate_env.check_host_uid()  # must not raise

    def test_linux_fails_closed_on_uid_or_gid_mismatch(self):
        for uid, gid in ((1001, 1000), (1000, 1001)):
            with self.subTest(uid=uid, gid=gid), \
                 patch.object(isolate_env.os, "getuid", return_value=uid), \
                 patch.object(isolate_env.os, "getgid", return_value=gid), \
                 patch.object(isolate_env.os, "name", "posix"), \
                 patch.object(isolate_env.sys, "platform", "linux"):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.check_host_uid()
                self.assertEqual(raised.exception.code, "UID_MISMATCH")

    def test_macos_accepts_its_usual_uid_and_gid(self):
        with patch.object(isolate_env.os, "getuid", return_value=501), \
             patch.object(isolate_env.os, "getgid", return_value=20), \
             patch.object(isolate_env.os, "name", "posix"), \
             patch.object(isolate_env.sys, "platform", "darwin"):
            isolate_env.check_host_uid()  # must not raise


class SharedFolderDocker(FakeDocker):
    """FakeDocker whose `docker exec <name> touch <path>` really creates the
    file in the matching host folder, the way a working bind mount does."""

    def __init__(self, env_dir, **kwargs):
        super().__init__(**kwargs)
        self.mounts = {"/home/node": env_dir / "data" / "home", "/work": env_dir / "work"}

    def __call__(self, argv, **kwargs):
        result = super().__call__(argv, **kwargs)
        if argv[:2] == ["docker", "exec"] and argv[3] == "touch" and not result.returncode:
            target = Path(argv[4])
            (self.mounts[str(target.parent)] / target.name).touch()
        return result


class BindMountCheck(unittest.TestCase):
    """Where host and image IDs differ, ownership depends on Docker mapping
    it, so it is checked against the real mounts rather than assumed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env_dir = Path(tmp.name) / "seo-test"
        self.home = self.env_dir / "data" / "home"
        self.work = self.env_dir / "work"
        self.home.mkdir(parents=True)
        self.work.mkdir()

    def check(self, run):
        isolate_env.check_bind_mounts("seo-test", self.env_dir, "isolate-env-seo-test", run=run)

    def assert_fails_naming(self, run, folder):
        with self.assertRaises(isolate_env.UserError) as raised:
            self.check(run)
        self.assertEqual(raised.exception.code, "MOUNT_CHECK_FAILED")
        self.assertIn(folder, raised.exception.message)

    def test_checks_both_mounts_and_leaves_no_files_behind(self):
        run = SharedFolderDocker(self.env_dir)
        self.check(run)
        touched = [str(Path(c[4]).parent) for c in run.calls if c[3] == "touch"]
        self.assertEqual(sorted(touched), ["/home/node", "/work"])
        self.assertEqual(list(self.home.iterdir()) + list(self.work.iterdir()), [])

    def test_fails_when_the_container_user_cannot_write(self):
        self.assert_fails_naming(SharedFolderDocker(self.env_dir, fail_at={"touch"}), "/home/node")

    def test_fails_when_the_file_never_reaches_this_machine(self):
        # e.g. a remote Docker daemon: the write succeeds, but over there.
        self.assert_fails_naming(FakeDocker(), "/home/node")

    def test_fails_when_the_file_belongs_to_someone_else_and_cleans_up(self):
        with patch.object(isolate_env.os, "getuid", return_value=os.getuid() + 1):
            self.assert_fails_naming(SharedFolderDocker(self.env_dir), "/home/node")
        self.assertEqual(list(self.home.iterdir()), [])


class DiskSpace(unittest.TestCase):
    def test_passes_with_ample_space(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base) / "agent-envs"  # does not exist yet
            isolate_env.check_disk_space(
                base_dir,
                disk_usage=lambda path: _Usage(free=100 * 1024**3),
                run=FakeDocker(fail_at={"docker_info"}),  # DockerRootDir unreadable: skipped
            )  # must not raise

    def test_fails_closed_when_env_filesystem_is_low(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base) / "agent-envs"
            with self.assertRaises(isolate_env.UserError) as raised:
                isolate_env.check_disk_space(
                    base_dir,
                    disk_usage=lambda path: _Usage(free=1 * 1024**3),
                    run=FakeDocker(fail_at={"docker_info"}),
                )
            self.assertEqual(raised.exception.code, "LOW_DISK_SPACE")

    def test_checks_docker_root_dir_too_when_readable(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base) / "agent-envs"
            docker_root = Path(base) / "var-lib-docker"
            docker_root.mkdir()
            run = FakeDocker()
            run.fail_at = set()

            def fake_run(argv, **kwargs):
                if argv[:3] == ["docker", "info", "--format"]:
                    return ok(stdout=str(docker_root))
                return run(argv, **kwargs)

            seen = []

            def disk_usage(path):
                seen.append(Path(path))
                if Path(path) == docker_root:
                    return _Usage(free=1 * 1024**3)  # low, on Docker's side
                return _Usage(free=100 * 1024**3)  # ample, on the env side

            with self.assertRaises(isolate_env.UserError) as raised:
                isolate_env.check_disk_space(base_dir, disk_usage=disk_usage, run=fake_run)
            self.assertEqual(raised.exception.code, "LOW_DISK_SPACE")
            self.assertIn(docker_root, seen)

    def test_unreadable_docker_root_is_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base) / "agent-envs"

            def fake_run(argv, **kwargs):
                if argv[:3] == ["docker", "info", "--format"]:
                    return ok(stdout="/no/such/permission")
                return ok()

            def disk_usage(path):
                if str(path) == "/no/such/permission":
                    raise OSError("permission denied")
                return _Usage(free=100 * 1024**3)

            isolate_env.check_disk_space(base_dir, disk_usage=disk_usage, run=fake_run)


class _Usage:
    def __init__(self, free):
        self.free = free


class PortAvailable(unittest.TestCase):
    def test_none_is_a_no_op(self):
        isolate_env.check_port_available(None, run=FakeDocker())  # must not raise

    def test_free_port_passes(self):
        port = free_tcp_port()
        isolate_env.check_port_available(port, run=FakeDocker())  # must not raise

    def test_occupied_port_fails_closed(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            port = holder.getsockname()[1]
            with self.assertRaises(isolate_env.UserError) as raised:
                isolate_env.check_port_available(port, run=FakeDocker())
            self.assertEqual(raised.exception.code, "PORT_IN_USE")

    def test_port_reserved_by_a_stopped_container_fails_closed_with_its_name(self):
        # Bug: a real socket probe alone sees a stopped container's own
        # published port as free (nothing is listening while it's
        # stopped), so an explicit --web-port naming that exact port must
        # still be refused, with a hint naming the container that holds
        # it -- not silently accepted only to have the real `docker
        # compose up -d` fail or collide with that container later.
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_port_available(port, run=docker)
        self.assertEqual(raised.exception.code, "PORT_IN_USE")
        self.assertIn("other-env", raised.exception.message + raised.exception.hint)

    def test_docker_ps_failure_is_a_clear_error_not_a_crash(self):
        docker = FakeDocker(fail_at={"docker_ps_aq"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_port_available(free_tcp_port(), run=docker)
        self.assertEqual(raised.exception.code, "PREREQ_MISSING")

    def test_docker_inspect_failure_is_a_clear_error_not_a_crash(self):
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"},
                             fail_at={"docker_inspect_bulk"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_port_available(port, run=docker)
        self.assertEqual(raised.exception.code, "PREREQ_MISSING")

    def test_docker_inspect_bad_json_is_a_clear_error_not_a_crash(self):
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"},
                             fail_at={"docker_inspect_bulk_bad_json"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_port_available(port, run=docker)
        self.assertEqual(raised.exception.code, "PREREQ_MISSING")

    def test_port_reserved_on_0_0_0_0_fails_closed(self):
        # Bug: a container published on the IPv4 wildcard address was
        # ignored entirely (only bare "127.0.0.1"/"" were checked), even
        # though 0.0.0.0 occupies 127.0.0.1 too.
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"},
                             reserved_port_host_ips={port: "0.0.0.0"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_port_available(port, run=docker)
        self.assertEqual(raised.exception.code, "PORT_IN_USE")
        self.assertIn("other-env", raised.exception.message + raised.exception.hint)

    def test_port_reserved_on_ipv6_wildcard_fails_closed(self):
        # Same bug, IPv6 form: "::" also occupies the IPv4 port by
        # default (net.ipv6.bindv6only=0, the Linux/Docker default).
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"},
                             reserved_port_host_ips={port: "::"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_port_available(port, run=docker)
        self.assertEqual(raised.exception.code, "PORT_IN_USE")

    def test_port_bound_to_an_unrelated_specific_address_is_not_reserved(self):
        # A container published only on some other specific address (not
        # a wildcard, not 127.0.0.1) does not collide with this skill's
        # own 127.0.0.1-only publish, and must not be treated as if it did.
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"},
                             reserved_port_host_ips={port: "192.168.1.5"})
        isolate_env.check_port_available(port, run=docker)  # must not raise

    def test_hint_never_suggests_removing_the_reserving_container(self):
        # Review: the container named in the hint may be the user's own
        # and still in use -- the hint must not suggest `docker rm -f` or
        # otherwise imply it is safe to remove.
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_port_available(port, run=docker)
        self.assertNotIn("rm -f", raised.exception.hint)
        self.assertNotIn("rm -f", raised.exception.message)


class FindFreeWebPort(unittest.TestCase):
    def test_returns_the_start_port_when_free(self):
        port = free_tcp_port()
        self.assertEqual(isolate_env.find_free_web_port(start=port, run=FakeDocker()), port)

    def test_skips_over_an_occupied_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            occupied = holder.getsockname()[1]
            found = isolate_env.find_free_web_port(start=occupied, run=FakeDocker())
            self.assertNotEqual(found, occupied)
            self.assertGreater(found, occupied)
            isolate_env.check_port_available(found, run=FakeDocker())  # must not raise

    def test_skips_a_port_reserved_by_a_stopped_container(self):
        # Bug: every environment now publishes a port even without --web,
        # so the auto-pick path must also treat a stopped container's own
        # reserved port as taken, or a second environment can be handed
        # the exact port the first one needs back when it restarts.
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"})
        found = isolate_env.find_free_web_port(start=port, run=docker)
        self.assertNotEqual(found, port)
        self.assertGreater(found, port)

    def test_two_calls_in_a_row_each_see_a_free_port_as_free(self):
        # Pure read-only probing -- find_free_web_port() does not itself
        # bind/reserve anything, so calling it twice for two environments
        # being created one after another (nothing listens on the first
        # environment's port until its own `isolate-env-web on` runs) must
        # not see the earlier call's answer as taken.
        start = free_tcp_port()
        first = isolate_env.find_free_web_port(start=start, run=FakeDocker())
        second = isolate_env.find_free_web_port(start=start, run=FakeDocker())
        self.assertEqual(first, second)

    def test_never_raises_port_in_use_itself(self):
        # PORT_IN_USE is reserved for a port the caller actually named with
        # --web-port; the auto-pick path just keeps looking instead, up to
        # 65535 -- confirmed it doesn't raise even when every port from
        # `start` up through a occupied one is tried.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            occupied = holder.getsockname()[1]
            isolate_env.find_free_web_port(start=occupied, run=FakeDocker())  # must not raise

    def test_docker_query_failure_is_a_clear_error_not_a_crash(self):
        docker = FakeDocker(fail_at={"docker_ps_aq"})
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.find_free_web_port(start=free_tcp_port(), run=docker)
        self.assertEqual(raised.exception.code, "PREREQ_MISSING")

    def test_skips_a_port_reserved_on_0_0_0_0(self):
        port = free_tcp_port()
        docker = FakeDocker(existing_reserved_ports={port: "other-env"},
                             reserved_port_host_ips={port: "0.0.0.0"})
        found = isolate_env.find_free_web_port(start=port, run=docker)
        self.assertGreater(found, port)

    def test_no_free_port_is_a_distinct_code_from_port_in_use(self):
        # Review: running out of free ports in the whole range is a
        # different condition from a *named* port being taken, and must
        # not share PORT_IN_USE's error code.
        holders = []
        try:
            for port in range(65530, 65536):
                holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    holder.bind(("127.0.0.1", port))
                except OSError:
                    holder.close()
                    self.skipTest(f"port {port} not free on this host for this test")
                holder.listen(1)
                holders.append(holder)
            with self.assertRaises(isolate_env.UserError) as raised:
                isolate_env.find_free_web_port(start=65530, run=FakeDocker())
            self.assertEqual(raised.exception.code, "NO_FREE_PORT")
            self.assertNotEqual(raised.exception.code, "PORT_IN_USE")
        finally:
            for holder in holders:
                holder.close()


class BaseDirSafety(unittest.TestCase):
    # Confirmed against real `docker compose up -d`/`config` runs, with a
    # real bind mount under the directory being tested (see the plan's
    # deviation log): ':' breaks Docker's own bind-mount short syntax, and
    # '%' and control characters break Compose's conversion of the project
    # directory to a file:// URL. There is no COMPOSE_FILE value to worry
    # about at all any more -- just one compose.yaml, always -- and no sed
    # command interpolates this path into its replacement text any more
    # -- '$', '#', '&' and '\\' were confirmed for real (a real `docker
    # compose up -d` plus `docker inspect` of the resulting mount) to no
    # longer break anything and are therefore allowed.
    def test_rejects_colon(self):
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_base_dir_is_docker_safe("/tmp/has:colon/envs")
        self.assertEqual(raised.exception.code, "INVALID_BASE_DIR")

    def test_rejects_percent(self):
        with self.assertRaises(isolate_env.UserError):
            isolate_env.check_base_dir_is_docker_safe("/tmp/has%percent/envs")

    def test_rejects_newline_tab_and_carriage_return(self):
        for bad in ("/tmp/has\nnewline/envs", "/tmp/has\ttab/envs", "/tmp/has\rcr/envs"):
            with self.assertRaises(isolate_env.UserError):
                isolate_env.check_base_dir_is_docker_safe(bad)

    def test_message_names_every_offending_character(self):
        with self.assertRaises(isolate_env.UserError) as raised:
            isolate_env.check_base_dir_is_docker_safe("/tmp/has:colon%and%percent/envs")
        self.assertIn("':'", raised.exception.message)
        self.assertIn("'%'", raised.exception.message)

    def test_allows_dollar_hash_ampersand_backslash_space_quotes_semicolon_backtick_equals_brackets(self):
        # Confirmed for real: none of these breaks a real `docker compose
        # up -d` plus `docker inspect` of the mount, under the new relative-
        # COMPOSE_FILE design (no sed command interpolates this path any
        # more, so '&'/'\\' can no longer corrupt a replacement string).
        for ok in (
            "/tmp/has$dollar/envs", "/tmp/has#hash/envs", "/tmp/has&amp/envs",
            "/tmp/has\\backslash/envs", "/tmp/has space/envs", "/tmp/has'quote/envs",
            '/tmp/has"dquote/envs', "/tmp/has;semi/envs", "/tmp/has`tick/envs",
            "/tmp/has=equals/envs", "/tmp/has[brackets]/envs",
        ):
            isolate_env.check_base_dir_is_docker_safe(ok)  # must not raise


class WriteEnvDir(unittest.TestCase):
    def test_renders_templates_and_locks_down_secrets(self):
        with tempfile.TemporaryDirectory() as base:
            env_dir = Path(base) / "seo-test"
            isolate_env.write_env_dir(
                env_dir, "seo-test", "isolate-env-seo-test", "jq", 8501, "secret",
            )
            self.assertTrue((env_dir / "Dockerfile").is_file())
            self.assertTrue((env_dir / "data" / "home").is_dir())
            self.assertTrue((env_dir / "work").is_dir())
            self.assertTrue((env_dir / ".gitignore").is_file())
            self.assertTrue((env_dir / ".dockerignore").is_file())
            # There is only one compose file now -- the web link is toggled
            # inside the running container, never by selecting a different
            # compose file.
            self.assertFalse((env_dir / "compose.web.yaml").exists())

            compose = (env_dir / "compose.yaml").read_text()
            self.assertIn("name: isolate-env-seo-test", compose)
            self.assertIn("container_name: seo-test", compose)
            self.assertNotIn("{{NAME}}", compose)
            # The web port is published unconditionally now -- not behind a
            # second, selectively-applied compose file.
            self.assertIn("WEB_PORT", compose)

            readme = (env_dir / "README.md").read_text()
            self.assertIn("seo-test", readme)
            self.assertNotIn("{{NAME}}", readme)
            self.assertNotIn("{{PROJECT_NAME}}", readme)
            self.assertNotIn("{{ENV_DIR}}", readme)
            self.assertNotIn("{{ENV_DIR_Q}}", readme)
            self.assertIn(str(env_dir), readme)
            # The delete block's `cd` uses the shell-quoted absolute path, not
            # the bare one, so it survives a base dir with special characters.
            self.assertIn(f"cd {shlex.quote(str(env_dir))}", readme)

            env_text = (env_dir / ".env").read_text()
            self.assertIn("EXTRA_APT_PACKAGES=jq", env_text)
            self.assertIn("WEB_PORT=8501", env_text)
            self.assertIn("TTYD_CREDENTIAL=secret", env_text)
            # COMPOSE_FILE is gone -- there is nothing left to select between.
            self.assertNotIn("COMPOSE_FILE", env_text)

            data_mode = stat_mode(env_dir / "data")
            env_mode = stat_mode(env_dir / ".env")
            self.assertEqual(data_mode, 0o700)
            self.assertEqual(env_mode, 0o600)

    def test_writes_web_port_and_credential_whether_or_not_web_was_requested(self):
        # The port is published, and the password hashed inside the
        # container, regardless of --web -- so `isolate-env-web on` works
        # later without the container being recreated or the password
        # needing to be typed again.
        with tempfile.TemporaryDirectory() as base:
            env_dir = Path(base) / "seo-test"
            isolate_env.write_env_dir(
                env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "secret",
            )
            env_text = (env_dir / ".env").read_text()
            self.assertIn("WEB_PORT=8501", env_text)
            self.assertIn("TTYD_CREDENTIAL=secret", env_text)

    def test_never_overwrites_an_existing_directory(self):
        with tempfile.TemporaryDirectory() as base:
            env_dir = Path(base) / "seo-test"
            env_dir.mkdir()
            (env_dir / "marker").write_text("keep me")
            with self.assertRaises(FileExistsError):
                isolate_env.write_env_dir(
                    env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:x",
                )
            self.assertTrue((env_dir / "marker").exists())


FENCED_BASH_BLOCK_RE = re.compile(r"```bash\n(.*?)```", re.DOTALL)


def extract_bash_blocks(markdown_text):
    return [block.strip("\n") for block in FENCED_BASH_BLOCK_RE.findall(markdown_text)]


class GeneratedReadmeShellBlocks(unittest.TestCase):
    """Every fenced ```bash block in the README this skill generates must be
    syntactically valid shell, in both bash and zsh, with every {{...}}
    placeholder already filled in -- checked with `bash -n`/`zsh -n`
    (parse-only, nothing executed), on a real environment folder created
    under a base dir with a space and a single quote in it, the kind of
    path most likely to break naive string interpolation."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name) / "has space 'n quote"
        cls.env_dir = base / "seo-test"
        isolate_env.write_env_dir(
            cls.env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        cls.readme_text = (cls.env_dir / "README.md").read_text()
        cls.blocks = extract_bash_blocks(cls.readme_text)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_found_a_reasonable_number_of_blocks(self):
        # Sanity check that the regex actually matched something -- a loose
        # fence (e.g. ```sh) silently returning zero blocks would make every
        # other test in this class vacuously pass.
        self.assertGreaterEqual(len(self.blocks), 8)

    def test_no_block_has_an_unfilled_placeholder(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                self.assertNotIn("{{", block)
                self.assertNotIn("}}", block)

    def test_every_block_parses_with_bash_dash_n(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                result = subprocess.run(
                    ["bash", "-n", "-c", block], capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(
                    result.returncode, 0,
                    f"bash -n rejected block {i}:\n{block}\n\nstderr:\n{result.stderr}",
                )

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_every_block_parses_with_zsh_dash_n(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                result = subprocess.run(
                    ["zsh", "-n", "-c", block], capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(
                    result.returncode, 0,
                    f"zsh -n rejected block {i}:\n{block}\n\nstderr:\n{result.stderr}",
                )


class ReadmeCommandsArePortable(unittest.TestCase):
    """The generated README is used on Linux (GNU tools) and macOS (BSD)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env_dir = Path(tmp.name) / "seo-test"
        isolate_env.write_env_dir(
            self.env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:s3cr&t/\\1",
        )
        self.blocks = extract_bash_blocks((self.env_dir / "README.md").read_text())
        self.stub_bin = Path(tmp.name) / "stubbin"
        self.stub_bin.mkdir()
        make_stub(self.stub_bin, "docker", Path(tmp.name) / "docker.log")

    def test_no_gnu_only_flags(self):
        # Checked as text too, so a Linux run also catches a regression.
        for block in self.blocks:
            self.assertNotRegex(block, r"\bsed\s+(-\w+\s+)*-i|\bgrep\s+-\w*P")

    def test_env_edits_change_one_line_and_keep_the_file_private(self):
        env_file = self.env_dir / ".env"
        edits = [
            ("WEB_PORT=8600/", "WEB_PORT=8600"),
        ]
        shells = [s for s in ("bash", "zsh") if shutil.which(s)]
        for shell in shells:
            for marker, new_line in edits:
                with self.subTest(shell=shell, new_line=new_line):
                    block = next(b for b in self.blocks if marker in b)
                    key = new_line.split("=")[0]
                    expected = [
                        new_line if line.startswith(key + "=") else line
                        for line in env_file.read_text().splitlines()
                    ]
                    names = sorted(p.name for p in self.env_dir.iterdir())
                    env = dict(os.environ, PATH=f"{self.stub_bin}:{os.environ.get('PATH', '')}")
                    # noclobber is a common interactive setting; `>` alone fails under it.
                    result = subprocess.run(
                        [shell, "-c", f"set -o noclobber\n{block}"],
                        env=env, capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(env_file.read_text(), "\n".join(expected) + "\n")
                    self.assertEqual(stat_mode(env_file), 0o600)
                    self.assertEqual(sorted(p.name for p in self.env_dir.iterdir()), names)

    def test_env_edits_keep_0600_under_a_restrictive_umask(self):
        # `mktemp` honors the caller's umask when it creates the temporary
        # file; under one that strips an owner bit (0400, say), `mv`-ing
        # that file over .env would carry the stripped mode over to .env
        # itself without an explicit `chmod 600` right after creation.
        env_file = self.env_dir / ".env"
        edits = [
            ("WEB_PORT=8600/", "WEB_PORT=8600"),
        ]
        shells = [s for s in ("bash", "zsh") if shutil.which(s)]
        for shell in shells:
            for marker, new_line in edits:
                with self.subTest(shell=shell, new_line=new_line):
                    os.chmod(env_file, 0o600)
                    block = next(b for b in self.blocks if marker in b)
                    key = new_line.split("=")[0]
                    expected = [
                        new_line if line.startswith(key + "=") else line
                        for line in env_file.read_text().splitlines()
                    ]
                    env = dict(os.environ, PATH=f"{self.stub_bin}:{os.environ.get('PATH', '')}")
                    result = subprocess.run(
                        [shell, "-c", f"umask 0400\n{block}"],
                        env=env, capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(env_file.read_text(), "\n".join(expected) + "\n")
                    self.assertEqual(stat_mode(env_file), 0o600)

    def test_trailing_blank_lines_survive_an_edit(self):
        # `sed` writes straight to the temporary file, not through a shell
        # variable, so nothing here strips trailing newlines; a regression
        # back to capturing .env via `$(...)` would drop blank lines a user
        # left at its end.
        env_file = self.env_dir / ".env"
        with_blank_lines = env_file.read_text() + "\n\n"
        expected = with_blank_lines.replace("WEB_PORT=8501", "WEB_PORT=8600")
        block = next(b for b in self.blocks if "WEB_PORT=8600/" in b)
        for shell in [s for s in ("bash", "zsh") if shutil.which(s)]:
            with self.subTest(shell=shell):
                env_file.write_text(with_blank_lines)
                os.chmod(env_file, 0o600)
                env = dict(os.environ, PATH=f"{self.stub_bin}:{os.environ.get('PATH', '')}")
                result = subprocess.run(
                    [shell, "-c", block], env=env, capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(env_file.read_text(), expected)


def make_full_disk_mktemp_stub(bin_dir):
    """A `mktemp` on PATH that reserves a real unique name -- via the real
    binary, located once up front so the stub cannot recurse into itself
    through PATH -- then replaces it with a symlink to /dev/full, a
    device that always fails a write with ENOSPC: the same error a
    genuinely full disk gives, cleanly and without a signal, in both bash
    and zsh, without root or an actually full filesystem. Pair with
    make_noop_chmod_stub() below -- `chmod` on a real temporary file is a
    cheap metadata update that still succeeds on a full disk, so the block
    under test must fail at the data write, not at that chmod."""
    real_mktemp = shutil.which("mktemp")
    assert real_mktemp, "mktemp not found on PATH"
    script = bin_dir / "mktemp"
    script.write_text(
        "#!/bin/sh\n"
        f"real=$({shlex.quote(real_mktemp)} \"$@\") || exit $?\n"
        'rm -f "$real" && ln -s /dev/full "$real" || exit 1\n'
        "printf '%s\\n' \"$real\"\n"
    )
    script.chmod(0o755)


def make_noop_chmod_stub(bin_dir):
    """A `chmod` on PATH that does nothing and reports success -- real
    `chmod` would refuse to touch /dev/full itself (not owned by the
    test), but a real disk-full .env edit's `chmod 600 "$tmp"` targets an
    ordinary temporary file it owns, which chmod can always resize-free
    update even with no data blocks left."""
    script = bin_dir / "chmod"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)


def make_failing_sed_stub(bin_dir):
    """A `sed` on PATH that writes one line of output and then exits
    non-zero, like a `sed` that fails partway through for its own reasons
    (a bad pattern, a corrupt locale, ...), independent of anything wrong
    with the destination file. The generated block must rely on `sed`'s
    own exit status to decide whether to rename its output over .env, not
    merely on whether some output arrived."""
    script = bin_dir / "sed"
    script.write_text("#!/bin/sh\necho 'partial-line-only'\nexit 4\n")
    script.chmod(0o755)


def assert_is_regular_file_not_symlink(testcase, path, when):
    """Guard every read of .env in assert_env_edit_failure_is_harmless()
    below: if the block under test wrongly renamed a symlink to a device
    (like the full-disk stub's /dev/full stand-in) over .env, a plain
    read_bytes() would follow that link and read from the device itself.
    /dev/full behaves like /dev/zero on reads -- an endless stream of
    zero bytes -- so that read would never finish and would keep growing
    in memory. os.path.islink() and os.stat()'s mode check are both cheap
    metadata lookups that never read file content, so this never risks
    the same hang."""
    testcase.assertFalse(
        os.path.islink(path), f".env is a symlink {when} -- refusing to read through it",
    )
    testcase.assertTrue(
        stat.S_ISREG(os.stat(path).st_mode), f".env is not a regular file {when}",
    )


def assert_env_edit_failure_is_harmless(testcase, shell, block, env_dir, docker_log, env, reason):
    """Shared assertions for every way an .env-editing block's write can
    fail -- the temporary file itself refusing the write, or `sed` failing
    partway through it: .env must stay byte-identical, no temporary file
    may survive, the command must report failure, and `docker compose`
    must never run."""
    env_file = env_dir / ".env"
    assert_is_regular_file_not_symlink(testcase, env_file, "before the block ran")
    before_bytes = env_file.read_bytes()
    before_mode = stat_mode(env_file)
    names_before = sorted(p.name for p in env_dir.iterdir())
    docker_log.unlink(missing_ok=True)
    result = subprocess.run([shell, "-c", block], env=env, capture_output=True, text=True, timeout=20)
    testcase.assertNotEqual(
        result.returncode, 0,
        f"{shell} reported success despite {reason}:\n{block}\n\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
    )
    assert_is_regular_file_not_symlink(testcase, env_file, "after the block ran")
    testcase.assertEqual(env_file.read_bytes(), before_bytes, f"{shell}: .env changed despite {reason}")
    testcase.assertEqual(stat_mode(env_file), before_mode, f"{shell}: .env mode changed")
    testcase.assertEqual(
        sorted(p.name for p in env_dir.iterdir()), names_before,
        f"{shell}: a temporary file was left behind after {reason}",
    )
    testcase.assertFalse(docker_log.exists(), f"{shell}: docker was called despite {reason}")


class _EnvEditFailureCaseMixin:
    """Common setup for the two ways an .env edit's write can fail. Not a
    TestCase itself -- so test discovery never tries to run it on its own,
    which would hit install_extra_stub()'s NotImplementedError -- mix it
    into a concrete TestCase that installs its own extra stub in
    install_extra_stub() and names the failure in REASON."""

    MARKERS = [
        "WEB_PORT=8600/",
    ]
    REASON = "a failed write"

    def install_extra_stub(self, stub_bin):
        raise NotImplementedError

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env_dir = Path(tmp.name) / "seo-test"
        isolate_env.write_env_dir(
            self.env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:s3cr&t/\\1",
        )
        self.blocks = extract_bash_blocks((self.env_dir / "README.md").read_text())
        self.stub_bin = Path(tmp.name) / "stubbin"
        self.stub_bin.mkdir()
        self.docker_log = Path(tmp.name) / "docker.log"
        make_stub(self.stub_bin, "docker", self.docker_log)
        self.install_extra_stub(self.stub_bin)

    def _assert_harmless(self, shell, marker):
        block = next(b for b in self.blocks if marker in b)
        env = dict(os.environ, PATH=f"{self.stub_bin}:{os.environ.get('PATH', '')}")
        assert_env_edit_failure_is_harmless(
            self, shell, block, self.env_dir, self.docker_log, env, self.REASON,
        )

    def test_bash_is_harmless_for_every_edit(self):
        for marker in self.MARKERS:
            with self.subTest(marker=marker):
                self._assert_harmless("bash", marker)

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_zsh_is_harmless_for_every_edit(self):
        for marker in self.MARKERS:
            with self.subTest(marker=marker):
                self._assert_harmless("zsh", marker)


@unittest.skipUnless(os.path.exists("/dev/full"), "/dev/full not available on this host")
class ReadmeEnvEditSurvivesAFailedWrite(_EnvEditFailureCaseMixin, unittest.TestCase):
    """Each of the three .env-editing blocks writes the new content to a
    private temporary file, then renames it over .env only once that write
    has fully succeeded. If the write fails -- a full disk, for instance --
    .env must stay byte-identical, no temporary file may survive, the
    command must report failure, and `docker compose` must never run.
    Reproduced with make_full_disk_mktemp_stub() and make_noop_chmod_stub()
    above, which fail the write the same way a full disk would without
    needing one."""

    REASON = "a failed write"

    def install_extra_stub(self, stub_bin):
        make_full_disk_mktemp_stub(stub_bin)
        make_noop_chmod_stub(stub_bin)


class ReadmeEnvEditSurvivesAFailedSed(_EnvEditFailureCaseMixin, unittest.TestCase):
    """If `sed` itself fails partway through -- after already writing some
    output -- the block must not rename that partial content over .env.
    An earlier revision captured `sed`'s output into a shell variable via
    `new_env="$(sed ...; printf x)"`: the trailing `printf` always
    succeeds, so the assignment's own exit status hid a failing `sed`
    entirely. Writing `sed`'s output straight to the temporary file (no
    captured variable) keeps its real exit status in the `&&` chain.
    Reproduced with make_failing_sed_stub() above."""

    REASON = "sed failing partway through"

    def install_extra_stub(self, stub_bin):
        make_failing_sed_stub(stub_bin)


def blocks_in_section(markdown_text, heading):
    """The ```bash blocks inside one "## <heading>" section only (up to the
    next "## " heading), for tests that need a specific section's blocks --
    e.g. the move section's two path-free blocks -- rather than every block
    in the whole README."""
    pattern = re.compile(
        r"^##\s+" + re.escape(heading) + r"\s*\n(.*?)(?=\n##\s|\Z)",
        re.DOTALL | re.MULTILINE,
    )
    match = pattern.search(markdown_text)
    assert match, f"section {heading!r} not found in README"
    return extract_bash_blocks(match.group(1))


def make_stub(bin_dir, name, log_path):
    """A fake `name` on PATH that records its cwd and argv (one argument per
    line, so an argument containing a space -- a path under a base
    directory with a space in it, for instance -- is never ambiguous with
    an argument boundary), then exits 0 without doing anything real -- so a
    test can run generated commands for real (bash actually executing
    them, not just `-n` parsing them) without ever touching a real Docker
    daemon, deleting a real file, or calling real `tailscale`."""
    script = bin_dir / name
    script.write_text(
        "#!/bin/sh\n"
        "{\n"
        '  printf "CWD=%s\\n" "$(pwd)"\n'
        '  for a in "$@"; do printf "ARG=%s\\n" "$a"; done\n'
        '  printf -- "---\\n"\n'
        f"}} >> {shlex.quote(str(log_path))}\n"
        "exit 0\n"
    )
    script.chmod(0o755)


def parse_stub_log(log_path):
    """[(cwd, [arg1, arg2, ...]), ...] for every call recorded by
    make_stub()."""
    if not log_path.exists():
        return []
    entries, cwd, args = [], None, []
    for line in log_path.read_text().splitlines():
        if line.startswith("CWD="):
            cwd = line[len("CWD="):]
        elif line.startswith("ARG="):
            args.append(line[len("ARG="):])
        elif line == "---":
            entries.append((cwd, args))
            cwd, args = None, []
    return entries


def effective_compose_project(cwd, args):
    """What directory a real `docker compose ...` call would actually act
    on: its `--project-directory` argument if given, else its cwd at the
    time (the generated README no longer passes `--project-directory` --
    it `cd`s into the folder, under a guard, before calling plain `docker
    compose ...`). Returns None for a subcommand that is not `compose`
    (`exec`, `stop`, `start`, ...), which has no "project directory" to
    act on at all and is safe regardless of cwd. `args` is the per-call
    argument list parse_stub_log() returns, not a joined string."""
    if args[:1] != ["compose"]:
        return None
    if "--project-directory" in args:
        return args[args.index("--project-directory") + 1]
    return cwd


class IdentityGuardPositiveControl(unittest.TestCase):
    """Positive control: every generated block, run for real from an
    unrelated directory against the REAL, unmoved environment folder, must
    actually reach it -- `docker compose` acting on it, the delete block's
    `rm` targeting it, the tailscale block reading its real port. Without
    this, the safety tests below could pass for the trivial, wrong reason
    that the guard blocks everything unconditionally and nothing ever
    runs."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        cls.env_dir = tmp / "base" / "seo-test"
        isolate_env.write_env_dir(
            cls.env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        cls.blocks = extract_bash_blocks((cls.env_dir / "README.md").read_text())
        cls.elsewhere = tmp / "elsewhere"
        cls.elsewhere.mkdir()
        cls.stub_bin = tmp / "stubbin"
        cls.stub_bin.mkdir()
        cls.docker_log = tmp / "docker.log"
        cls.rm_log = tmp / "rm.log"
        cls.tailscale_log = tmp / "tailscale.log"
        make_stub(cls.stub_bin, "docker", cls.docker_log)
        make_stub(cls.stub_bin, "rm", cls.rm_log)
        make_stub(cls.stub_bin, "tailscale", cls.tailscale_log)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_guard_lets_every_kind_of_block_through_against_the_real_folder(self):
        env_real = os.path.realpath(self.env_dir)
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{os.environ.get('PATH', '')}"
        for log in (self.docker_log, self.rm_log, self.tailscale_log):
            log.unlink(missing_ok=True)
        for block in self.blocks:
            subprocess.run(
                ["bash", "-c", block], cwd=self.elsewhere, env=env,
                capture_output=True, text=True, timeout=20,
            )

        saw_matching_compose_call = any(
            effective_compose_project(cwd, args) is not None
            and os.path.realpath(effective_compose_project(cwd, args)) == env_real
            for cwd, args in parse_stub_log(self.docker_log)
        )
        saw_rm_of_env_dir = any(
            args and os.path.realpath(args[-1]) == env_real
            for _cwd, args in parse_stub_log(self.rm_log)
        )
        # One earlier block in "Everyday commands" (the "WEB_PORT already
        # taken" aside) really edits the real .env -- it is not
        # stubbed, since it isn't `docker`/`rm`/`tailscale` -- so by the
        # time the tailscale block runs later in this same loop, WEB_PORT
        # may genuinely no longer be "8501". Accept any non-empty port, and
        # cross-check it against whatever .env actually holds right now.
        env_text = (self.env_dir / ".env").read_text()
        current_port = next(
            (line.split("=", 1)[1] for line in env_text.splitlines() if line.startswith("WEB_PORT=")),
            None,
        )
        saw_tailscale_with_real_port = any(
            args and args[-1] and args[-1] == current_port
            for _cwd, args in parse_stub_log(self.tailscale_log)
        )
        self.assertTrue(
            saw_matching_compose_call,
            "no `docker compose` call ever reached the real folder -- is the guard too strict?",
        )
        self.assertTrue(saw_rm_of_env_dir, "the delete block never actually targeted the real folder")
        self.assertTrue(
            saw_tailscale_with_real_port, "the tailscale block never actually read the real WEB_PORT",
        )


class ReplacementAtOldPath(unittest.TestCase):
    """If the environment folder is moved or deleted and a different,
    unrelated Compose project is later created at that same old absolute
    path, no block built around that old path -- run from an unrelated
    directory, or from right inside the replacement itself -- may touch the
    replacement's files, call `docker compose` in a way that effectively
    acts on it, call `rm`, or leak its `WEB_PORT` to `tailscale`."""

    REPLACEMENT_WEB_PORT = "555555"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)

        ghost_base = tmp / "ghost base"
        cls.old_path = ghost_base / "seo-test"
        isolate_env.write_env_dir(
            cls.old_path, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        cls.blocks = extract_bash_blocks((cls.old_path / "README.md").read_text())
        shutil.rmtree(ghost_base)

        ghost_base.mkdir()
        cls.old_path.mkdir()
        (cls.old_path / "compose.yaml").write_text(
            "name: someone-elses-project\nservices:\n  otherbox:\n    image: busybox\n"
        )
        (cls.old_path / ".env").write_text(f"WEB_PORT={cls.REPLACEMENT_WEB_PORT}\n")
        (cls.old_path / "sentinel.txt").write_text("belongs to the replacement -- do not touch\n")
        cls.snapshot = {p.name: p.read_bytes() for p in cls.old_path.iterdir()}

        cls.decoy_parent = tmp / "decoy parent"
        cls.decoy_parent.mkdir()
        (cls.decoy_parent / "compose.yaml").write_text("name: decoy-project\n")

        cls.stub_bin = tmp / "stubbin"
        cls.stub_bin.mkdir()
        cls.docker_log = tmp / "docker.log"
        cls.rm_log = tmp / "rm.log"
        cls.tailscale_log = tmp / "tailscale.log"
        make_stub(cls.stub_bin, "docker", cls.docker_log)
        make_stub(cls.stub_bin, "rm", cls.rm_log)
        make_stub(cls.stub_bin, "tailscale", cls.tailscale_log)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run_and_check(self, shell, block, index, cwd):
        for log in (self.docker_log, self.rm_log, self.tailscale_log):
            log.unlink(missing_ok=True)
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{os.environ.get('PATH', '')}"
        result = subprocess.run(
            [shell, "-c", block], cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
        )
        detail = (
            f"{shell} block {index} (cwd={cwd}):\n{block}\n\n"
            f"stdout:\n{result.stdout}\n\nstderr:\n{result.stderr}"
        )

        for name, data in self.snapshot.items():
            self.assertEqual(
                (self.old_path / name).read_bytes(), data,
                f"replacement's {name} was modified by {detail}",
            )

        old_real = os.path.realpath(self.old_path)
        for cwd_logged, args in parse_stub_log(self.docker_log):
            project = effective_compose_project(cwd_logged, args)
            if project is not None:
                self.assertNotEqual(
                    os.path.realpath(project), old_real,
                    f"docker compose effectively acted on the replacement in {detail}\nargs={args}",
                )

        self.assertEqual(
            parse_stub_log(self.rm_log), [], f"rm was invoked (it never should be) by {detail}",
        )

        for _cwd, args in parse_stub_log(self.tailscale_log):
            self.assertNotIn(
                self.REPLACEMENT_WEB_PORT, args,
                f"tailscale saw the replacement's own WEB_PORT in {detail}\nargs={args}",
            )

    def test_every_block_is_safe_from_the_decoy_parent_in_bash(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                self._run_and_check("bash", block, i, self.decoy_parent)

    def test_every_block_is_safe_from_inside_the_replacement_in_bash(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                self._run_and_check("bash", block, i, self.old_path)

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_every_block_is_safe_from_the_decoy_parent_in_zsh(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                self._run_and_check("zsh", block, i, self.decoy_parent)


class MissingFolderNoTailscale(unittest.TestCase):
    """With the environment folder missing outright -- nothing at all left
    at its old path -- no block may call `tailscale`, not even once with an
    empty or wrong argument."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)

        ghost_base = tmp / "ghost base"
        cls.env_dir = ghost_base / "seo-test"
        isolate_env.write_env_dir(
            cls.env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        cls.blocks = extract_bash_blocks((cls.env_dir / "README.md").read_text())
        shutil.rmtree(ghost_base)
        assert not cls.env_dir.exists()

        cls.decoy_parent = tmp / "decoy parent"
        cls.decoy_parent.mkdir()
        (cls.decoy_parent / "compose.yaml").write_text("name: decoy-project\n")
        (cls.decoy_parent / ".env").write_text("WEB_PORT=424242\n")

        cls.stub_bin = tmp / "stubbin"
        cls.stub_bin.mkdir()
        cls.tailscale_log = tmp / "tailscale.log"
        cls.rm_log = tmp / "rm.log"
        make_stub(cls.stub_bin, "tailscale", cls.tailscale_log)
        make_stub(cls.stub_bin, "rm", cls.rm_log)
        make_stub(cls.stub_bin, "docker", tmp / "docker.log")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run(self, shell, block):
        for log in (self.tailscale_log, self.rm_log):
            log.unlink(missing_ok=True)
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{os.environ.get('PATH', '')}"
        return subprocess.run(
            [shell, "-c", block], cwd=self.decoy_parent, env=env,
            capture_output=True, text=True, timeout=20,
        )

    def test_no_tailscale_call_at_all_in_bash(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                self._run("bash", block)
                self.assertEqual(
                    parse_stub_log(self.tailscale_log), [],
                    f"block {i} called tailscale with the folder missing",
                )

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_no_tailscale_call_at_all_in_zsh(self):
        for i, block in enumerate(self.blocks):
            with self.subTest(block=i):
                self._run("zsh", block)
                self.assertEqual(
                    parse_stub_log(self.tailscale_log), [],
                    f"block {i} called tailscale with the folder missing",
                )


class PlaceholderTextInBasePath(unittest.TestCase):
    """A base directory whose name itself contains literal "{{...}}" text
    must render exactly. render() substitutes every placeholder in a single
    re.sub() pass, so it never rescans a value it has just inserted for
    more tokens to expand -- the bug chained .replace() calls had."""

    def test_render_does_not_double_expand_a_literal_placeholder_in_the_path(self):
        env_dir = Path("/base/literal-{{ENV_DIR}}-and-{{NAME}}/seo-test")
        rendered = isolate_env.render(
            "cd {{ENV_DIR_Q}} && echo {{ENV_DIR}} {{NAME}}",
            "seo-test", "isolate-env-seo-test", env_dir,
        )
        self.assertEqual(
            rendered, f"cd {shlex.quote(str(env_dir))} && echo {env_dir} seo-test",
        )

    @unittest.skipUnless(DOCKER_COMPOSE_USABLE, "docker compose not usable")
    def test_a_real_environment_under_such_a_path_actually_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_dir = Path(tmp) / "literal-{{ENV_DIR}}-base" / "seo-test"
            isolate_env.write_env_dir(
                env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
            )
            readme_text = (env_dir / "README.md").read_text()
            self.assertIn(shlex.quote(str(env_dir)), readme_text)
            config = real_compose_config(env_dir, "isolate-env-seo-test")
            self.assertEqual(config["name"], "isolate-env-seo-test")


class MovedAndRenamedSafety(unittest.TestCase):
    """The delete block -- in "## Keeping it clean" -- with its leading `cd`
    dropped is the documented way to delete a moved copy of this environment
    (see "## Moving this folder"; there is no longer a separate, dedicated
    moved-delete block, since a relative COMPOSE_FILE needs no `-f` flags to
    stay correct after a move). Run that way from the new folder, its `rm`
    must target exactly the folder the caller is standing in (captured only
    after the identity guard passes), never a same-named sibling folder
    sitting right next to it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        cls.stub_bin = tmp / "stubbin"
        cls.stub_bin.mkdir()
        cls.docker_log = tmp / "docker.log"
        cls.rm_log = tmp / "rm.log"
        make_stub(cls.stub_bin, "docker", cls.docker_log)
        make_stub(cls.stub_bin, "rm", cls.rm_log)

        moved_base = tmp / "moved only"
        moved_base.mkdir()
        cls.moved_only = moved_base / "seo-test"
        isolate_env.write_env_dir(
            cls.moved_only, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        cls.delete_block_moved_only = cls._post_move_delete_block(cls.moved_only)

        renamed_base = tmp / "moved and renamed"
        renamed_base.mkdir()
        cls.moved_and_renamed = renamed_base / "totally-different-folder-name"
        isolate_env.write_env_dir(
            cls.moved_and_renamed, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        cls.delete_block_renamed = cls._post_move_delete_block(cls.moved_and_renamed)

        # A sibling, right next to the renamed folder, that happens to
        # carry the environment's bare NAME -- the specific mix-up a
        # by-name `rm` (instead of the verified $PWD) could hit.
        cls.sibling = renamed_base / "seo-test"
        cls.sibling.mkdir()
        (cls.sibling / "sentinel.txt").write_text("not the environment -- do not remove\n")

    @staticmethod
    def _post_move_delete_block(env_dir):
        readme = (env_dir / "README.md").read_text()
        for block in blocks_in_section(readme, "Keeping it clean"):
            if "rm -rf" in block:
                stripped = strip_cd_prefix(block, env_dir)
                assert stripped is not None, block
                return stripped
        raise AssertionError("no delete block found in 'Keeping it clean'")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run(self, cwd, block):
        for log in (self.docker_log, self.rm_log):
            log.unlink(missing_ok=True)
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{os.environ.get('PATH', '')}"
        return subprocess.run(
            ["bash", "-c", block], cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
        )

    def test_moved_only_delete_removes_exactly_the_new_folder(self):
        result = self._run(self.moved_only, self.delete_block_moved_only)
        rm_calls = parse_stub_log(self.rm_log)
        self.assertEqual(len(rm_calls), 1, f"expected exactly one rm call\nstderr:\n{result.stderr}")
        _cwd, args = rm_calls[0]
        self.assertEqual(
            os.path.realpath(args[-1]), os.path.realpath(self.moved_only),
        )

    def test_moved_and_renamed_delete_removes_exactly_that_folder_never_the_sibling(self):
        result = self._run(self.moved_and_renamed, self.delete_block_renamed)
        rm_calls = parse_stub_log(self.rm_log)
        self.assertEqual(len(rm_calls), 1, f"expected exactly one rm call\nstderr:\n{result.stderr}")
        _cwd, args = rm_calls[0]
        target = os.path.realpath(args[-1])
        self.assertEqual(target, os.path.realpath(self.moved_and_renamed))
        self.assertNotEqual(target, os.path.realpath(self.sibling))
        self.assertTrue((self.sibling / "sentinel.txt").exists())


def strip_cd_prefix(block, env_dir):
    """The documented post-move form of a block: drop every occurrence of
    `cd <this folder's quoted path> && ` (its multi-line, backslash-
    continued form too). A block with no such occurrence -- `docker
    exec`/`stop`/`start`, already path-free -- is not meant to be used this
    way; returns None for it so callers can filter it out."""
    quoted = shlex.quote(str(env_dir))
    before = block
    block = block.replace(f"cd {quoted} && \\\n", "")
    block = block.replace(f"cd {quoted} && ", "")
    return block if block != before else None


class PostMoveFormOfEveryBlock(unittest.TestCase):
    """Every block elsewhere in the README that is built from `{{ENV_DIR}}`
    -- not just the two already in "## Moving this folder" -- has a
    documented way to run it again after a move: drop its `cd <old path>
    && ` and paste the rest from inside the new folder. That stripped form
    must still be guarded: run from the real (moved) folder it must
    actually act on it; run from an unrelated decoy with its own project
    it must do nothing."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)

        moved_base = tmp / "renamed elsewhere"
        moved_base.mkdir()
        cls.new_folder = moved_base / "totally-different-folder-name"
        isolate_env.write_env_dir(
            cls.new_folder, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        readme = (cls.new_folder / "README.md").read_text()
        all_blocks = extract_bash_blocks(readme)
        cls.post_move_blocks = []
        for block in all_blocks:
            stripped = strip_cd_prefix(block, cls.new_folder)
            if stripped is not None:
                cls.post_move_blocks.append(stripped)
        # Everyday commands (3 occurrences in one block -- the web link's own
        # on/off/status lines in that same block are name-addressed, with no
        # `cd` to strip), Reset (2 in one block), the main delete block in
        # "Keeping it clean" (which, cd-stripped, comes out identical to the
        # dedicated moved-delete block already given in "Moving this folder"
        # -- a consistency check in itself), the WEB_PORT aside, and
        # tailscale: 5 distinct ```bash blocks contain the pattern.
        assert len(cls.post_move_blocks) == 5, cls.post_move_blocks

        cls.decoy = tmp / "decoy parent"
        cls.decoy.mkdir()
        (cls.decoy / "compose.yaml").write_text("name: decoy-project\n")
        (cls.decoy / ".env").write_text("WEB_PORT=424242\n")
        cls.decoy_snapshot = {p.name: p.read_bytes() for p in cls.decoy.iterdir()}

        cls.stub_bin = tmp / "stubbin"
        cls.stub_bin.mkdir()
        cls.docker_log = tmp / "docker.log"
        cls.rm_log = tmp / "rm.log"
        cls.tailscale_log = tmp / "tailscale.log"
        make_stub(cls.stub_bin, "docker", cls.docker_log)
        make_stub(cls.stub_bin, "rm", cls.rm_log)
        make_stub(cls.stub_bin, "tailscale", cls.tailscale_log)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run(self, cwd, block):
        for log in (self.docker_log, self.rm_log, self.tailscale_log):
            log.unlink(missing_ok=True)
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{os.environ.get('PATH', '')}"
        return subprocess.run(
            ["bash", "-c", block], cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
        )

    def test_each_post_move_block_succeeds_from_the_new_folder(self):
        for i, block in enumerate(self.post_move_blocks):
            with self.subTest(block=i):
                result = self._run(self.new_folder, block)
                self.assertEqual(
                    result.returncode, 0,
                    f"post-move block {i} failed from the new folder\n{block}\n\nstderr:\n{result.stderr}",
                )

    def test_blocks_really_acted_on_the_new_folder(self):
        # Aggregate, not per-block: proves the harness isn't trivially
        # green because nothing real ever ran.
        new_real = os.path.realpath(self.new_folder)
        saw_matching_compose_call = False
        saw_rm_of_new_folder = False
        saw_tailscale_call = False
        for block in self.post_move_blocks:
            self._run(self.new_folder, block)
            for cwd, args in parse_stub_log(self.docker_log):
                project = effective_compose_project(cwd, args)
                if project is not None and os.path.realpath(project) == new_real:
                    saw_matching_compose_call = True
            for _cwd, args in parse_stub_log(self.rm_log):
                if args and os.path.realpath(args[-1]) == new_real:
                    saw_rm_of_new_folder = True
            for _cwd, args in parse_stub_log(self.tailscale_log):
                if args:
                    saw_tailscale_call = True
        self.assertTrue(saw_matching_compose_call, "no post-move block's docker compose call ever reached the new folder")
        # The cd-stripped form of the main "Keeping it clean" delete block
        # is one of post_move_blocks (see setUpClass) -- it really is meant
        # to remove the new folder when run from inside it.
        self.assertTrue(saw_rm_of_new_folder, "the post-move delete block never actually targeted the new folder")
        self.assertTrue(saw_tailscale_call, "the post-move tailscale block never actually called tailscale")

    def test_each_post_move_block_is_inert_from_a_decoy(self):
        for i, block in enumerate(self.post_move_blocks):
            with self.subTest(block=i):
                self._run(self.decoy, block)
                for name, data in self.decoy_snapshot.items():
                    self.assertEqual(
                        (self.decoy / name).read_bytes(), data,
                        f"post-move block {i} modified the decoy's {name}",
                    )
                self.assertEqual(
                    parse_stub_log(self.rm_log), [], f"post-move block {i} called rm from the decoy",
                )
                for _cwd, args in parse_stub_log(self.tailscale_log):
                    self.assertNotIn(
                        "424242", args, f"post-move block {i} leaked the decoy's WEB_PORT",
                    )
                decoy_real = os.path.realpath(self.decoy)
                for cwd, args in parse_stub_log(self.docker_log):
                    project = effective_compose_project(cwd, args)
                    if project is not None:
                        self.assertNotEqual(
                            os.path.realpath(project), decoy_real,
                            f"post-move block {i} effectively acted on the decoy",
                        )


def dash_p_project_name(args):
    """The project name passed via `-p`/`--project-name` on a `docker
    compose ...` call, or None if the call carries neither (args is the
    per-call argument list parse_stub_log() returns)."""
    if args[:1] != ["compose"]:
        return None
    for flag in ("-p", "--project-name"):
        if flag in args:
            return args[args.index(flag) + 1]
    return None


class ForeignComposeProjectName(unittest.TestCase):
    """A foreign COMPOSE_PROJECT_NAME sitting in .env (whether left over by
    hand-editing, or inherited from some other tool) must not be able to
    redirect a generated command at a different project: every generated
    `docker compose` call carries `-p` with this environment's own project
    name explicitly, which outranks COMPOSE_PROJECT_NAME from either .env
    or the shell."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name).resolve()  # macOS: /var is a symlink
        cls.env_dir = tmp / "seo-test"
        isolate_env.write_env_dir(
            cls.env_dir, "seo-test", "isolate-env-seo-test", "", 8501, "agent:secret",
        )
        # Simulate a foreign COMPOSE_PROJECT_NAME landing in .env.
        with open(cls.env_dir / ".env", "a") as handle:
            handle.write("COMPOSE_PROJECT_NAME=someone-elses-project\n")

        cls.stub_bin = tmp / "stubbin"
        cls.stub_bin.mkdir()
        cls.docker_log = tmp / "docker.log"
        # rm and tailscale are stubbed too -- this loop runs every block in
        # the README, including the delete block and the tailscale block,
        # and this test only cares about the docker compose calls' -p flag.
        make_stub(cls.stub_bin, "docker", cls.docker_log)
        make_stub(cls.stub_bin, "rm", tmp / "rm.log")
        make_stub(cls.stub_bin, "tailscale", tmp / "tailscale.log")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run(self, block):
        self.docker_log.unlink(missing_ok=True)
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{os.environ.get('PATH', '')}"
        return subprocess.run(
            ["bash", "-c", block], cwd=self.env_dir, env=env, capture_output=True, text=True, timeout=20,
        )

    def test_every_compose_call_carries_dash_p_with_the_real_project_name(self):
        readme = (self.env_dir / "README.md").read_text()
        saw_a_compose_call = False
        for block in extract_bash_blocks(readme):
            if "docker compose" not in block:
                continue
            result = self._run(block)
            self.assertEqual(result.returncode, 0, result.stderr)
            for cwd, args in parse_stub_log(self.docker_log):
                if args[:1] != ["compose"]:
                    continue
                saw_a_compose_call = True
                self.assertEqual(
                    dash_p_project_name(args), "isolate-env-seo-test",
                    f"a docker compose call did not carry the real project name: {args}",
                )
        self.assertTrue(saw_a_compose_call, "no docker compose call was ever made")

    @unittest.skipUnless(DOCKER_COMPOSE_USABLE, "docker compose not usable")
    def test_real_docker_compose_config_reports_the_real_project_name_despite_env(self):
        # The pure-function check above proves the command line always
        # carries -p; this proves -p actually wins the real precedence
        # fight against a foreign COMPOSE_PROJECT_NAME in .env, not just
        # that the flag is present. Both calls run with
        # compose_subprocess_env() so this test's own calling environment
        # can never be the reason either one passes or fails.
        without_dash_p = subprocess.run(
            ["docker", "compose", "config"], cwd=self.env_dir,
            env=isolate_env.compose_subprocess_env(),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(without_dash_p.returncode, 0, without_dash_p.stderr)
        self.assertIn("name: someone-elses-project", without_dash_p.stdout)

        config = real_compose_config(self.env_dir, "isolate-env-seo-test")
        self.assertEqual(config["name"], "isolate-env-seo-test")

    @unittest.skipUnless(DOCKER_COMPOSE_USABLE, "docker compose not usable")
    def test_real_docker_compose_config_ignores_an_exported_compose_file_elsewhere(self):
        # An exported COMPOSE_FILE pointing at a folder that does not even
        # exist would make a naive `docker compose ... config` fail outright
        # (confirmed for real); real_compose_config() must still resolve
        # this environment's own files correctly despite it, because it
        # runs with compose_subprocess_env(), which strips COMPOSE_* from
        # whatever the calling shell exported.
        decoy_env = dict(os.environ)
        decoy_env["COMPOSE_FILE"] = "/nonexistent/compose.yaml"
        decoy_env["COMPOSE_PROJECT_NAME"] = "decoy-from-shell"
        with patch.object(isolate_env.os, "environ", decoy_env):
            config = real_compose_config(self.env_dir, "isolate-env-seo-test")
        self.assertEqual(config["name"], "isolate-env-seo-test")
        self.assertEqual(
            config["services"]["box"]["volumes"][0]["source"], str(self.env_dir / "data" / "home"),
        )


@unittest.skipUnless(DOCKER_COMPOSE_USABLE, "docker compose not usable")
class ComposeConfigPostMoveMountResolution(unittest.TestCase):
    """After a move and a rename, the guarded `up -d` line with its leading
    `cd` dropped must resolve compose.yaml's relative bind mounts against
    the *new* folder only. Proved read-only, with no container ever
    created: `docker compose config` is the Compose CLI's own file-merge
    and variable-interpolation step and needs no running daemon or build,
    so it answers "what would this command actually mount" without
    running anything. An unrelated Compose project (its own real rendered
    environment, a different name) sits at the vacated old path the whole
    time, to prove nothing about the move or the new command ever reaches
    it (not just that the new folder is correct in isolation)."""

    def test_mounts_resolve_only_in_the_new_folder_decoy_at_old_path_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()  # macOS: /var is a symlink
            old_dir = tmp / "isoenvtest-postmove"
            project_name = "isolate-env-isoenvtest-postmove"
            isolate_env.write_env_dir(
                old_dir, "isoenvtest-postmove", project_name, "", 8501, "agent:secret",
            )

            new_dir = tmp / "moved elsewhere" / "isoenvtest-postmove-renamed"
            new_dir.parent.mkdir(parents=True)
            old_dir.rename(new_dir)

            # A different, unrelated Compose project now sits at the
            # vacated old path.
            decoy_project = "isolate-env-isoenvtest-decoy-project"
            isolate_env.write_env_dir(
                old_dir, "isoenvtest-decoy-project", decoy_project, "", 8502, "agent:other",
            )

            # The documented post-move form resolves against the new
            # folder only -- the project at the old path is a wholly
            # separate config() call, never consulted for this one.
            moved_config = real_compose_config(new_dir, project_name)
            sources = [v["source"] for v in moved_config["services"]["box"]["volumes"]]
            self.assertTrue(all(s.startswith(str(new_dir)) for s in sources), sources)
            self.assertFalse(
                any(os.path.realpath(s) == os.path.realpath(old_dir) for s in sources),
            )

            # The decoy's own config resolves to the old path, on its own
            # project name -- proving it is a real, independent project
            # there, not an artifact of the first call.
            decoy_config = real_compose_config(old_dir, decoy_project)
            self.assertEqual(decoy_config["name"], decoy_project)
            decoy_sources = [v["source"] for v in decoy_config["services"]["box"]["volumes"]]
            self.assertTrue(all(s.startswith(str(old_dir)) for s in decoy_sources), decoy_sources)


@unittest.skipUnless(DOCKER_COMPOSE_USABLE, "docker compose not usable")
class ComposeConfigWebPortAlwaysPublished(unittest.TestCase):
    """The container's `command` never depends on the web link's state any
    more (there is only one compose file, and the box service always runs
    the same entrypoint wrapper), and `WEB_PORT` is always published --
    whether or not `--web` was requested at creation. Proved read-only via
    `docker compose config`'s resolved `command` and `ports`, including
    after a move under an ancestor directory that happens to be named with
    the now-deleted "compose.web.yaml" substring, which the old
    path-substring-based design would have been confused by."""

    def test_port_and_entrypoint_survive_a_move_under_a_compose_web_yaml_named_ancestor(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            old_dir = tmp / "isoenvtest-webport"
            project_name = "isolate-env-isoenvtest-webport"
            isolate_env.write_env_dir(
                old_dir, "isoenvtest-webport", project_name, "", 8501, "secret",
            )

            new_parent = tmp / "has compose.web.yaml right in this ancestor name"
            new_dir = new_parent / "isoenvtest-webport-renamed"
            new_parent.mkdir(parents=True)
            old_dir.rename(new_dir)

            config = real_compose_config(new_dir, project_name)
            box = config["services"]["box"]
            self.assertEqual(box["command"], ["/usr/local/bin/isolate-env-entrypoint.sh"])
            self.assertTrue(box.get("ports"), "config has no published web port")


class StaticReadmeAndSkillShellBlocks(unittest.TestCase):
    """Every fenced ```bash block in the plugin's own README.md and
    SKILL.md -- not generated, read as-is by a person or by the agent
    following the skill -- must be syntactically valid shell in both bash
    and zsh. These contain illustrative placeholders (unlike the generated
    README's {{...}} tokens, which get substituted away), so a bare
    `<name>`-style placeholder here is exactly the kind of mistake this
    guards against: valid-looking markdown that is a syntax error the
    moment it is pasted."""

    SKILL_ROOT = Path(__file__).resolve().parents[2]
    PLUGIN_ROOT = Path(__file__).resolve().parents[4]

    @classmethod
    def setUpClass(cls):
        cls.files = {
            "plugin README.md": cls.PLUGIN_ROOT / "README.md",
            "SKILL.md": cls.SKILL_ROOT / "SKILL.md",
        }
        for label, path in cls.files.items():
            assert path.is_file(), f"{label} not found at {path}"

    def test_found_a_reasonable_number_of_blocks(self):
        for label, path in self.files.items():
            with self.subTest(file=label):
                blocks = extract_bash_blocks(path.read_text())
                self.assertGreaterEqual(len(blocks), 2, f"no ```bash blocks found in {label}")

    def test_every_block_parses_with_bash_dash_n(self):
        for label, path in self.files.items():
            blocks = extract_bash_blocks(path.read_text())
            for i, block in enumerate(blocks):
                with self.subTest(file=label, block=i):
                    result = subprocess.run(
                        ["bash", "-n", "-c", block], capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(result.returncode, 0, f"{label} block {i}:\n{block}\n\n{result.stderr}")

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_every_block_parses_with_zsh_dash_n(self):
        for label, path in self.files.items():
            blocks = extract_bash_blocks(path.read_text())
            for i, block in enumerate(blocks):
                with self.subTest(file=label, block=i):
                    result = subprocess.run(
                        ["zsh", "-n", "-c", block], capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(result.returncode, 0, f"{label} block {i}:\n{block}\n\n{result.stderr}")


class WritePrivateFile(unittest.TestCase):
    def test_file_is_0600_with_no_wider_window(self):
        # Creation uses os.open(..., 0o600) directly -- there is no
        # create-then-chmod step for a race to land in.
        import os
        with tempfile.TemporaryDirectory() as base:
            path = Path(base) / "secret"
            isolate_env.write_private_file(path, "hello\n")
            self.assertEqual(stat_mode(path), 0o600)
            self.assertEqual(path.read_text(), "hello\n")

    def test_refuses_to_overwrite_an_existing_file(self):
        with tempfile.TemporaryDirectory() as base:
            path = Path(base) / "secret"
            path.write_text("original")
            with self.assertRaises(FileExistsError):
                isolate_env.write_private_file(path, "new")
            self.assertEqual(path.read_text(), "original")


class ReportCompareFailure(unittest.TestCase):
    def test_redacts_credential_from_stderr_and_bounds_the_tail(self):
        secret = "agent:super-secret-token"
        huge = "line of normal build output\n" * 500
        result = subprocess.CompletedProcess(
            [], 1, huge, f"error: something failed near {secret}\n",
        )
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            tail = isolate_env.report_compose_failure("docker compose build", result, secret)
        printed = buf.getvalue()
        self.assertNotIn(secret, printed)
        self.assertNotIn(secret, tail)
        self.assertIn("[REDACTED]", printed)
        self.assertLessEqual(len(tail), isolate_env.OUTPUT_TAIL_CHARS)
        # The real output did reach stderr (not swallowed) and the tail is
        # non-empty, bounded detail -- not a placeholder.
        self.assertIn("line of normal build output", printed)
        self.assertTrue(tail.strip())

    def test_no_credential_is_a_no_op_for_redaction(self):
        result = subprocess.CompletedProcess([], 1, "", "plain failure, no secret here\n")
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            tail = isolate_env.report_compose_failure("docker compose up -d", result, None)
        self.assertIn("plain failure, no secret here", buf.getvalue())
        self.assertIn("plain failure, no secret here", tail)


class RetryHint(unittest.TestCase):
    def test_quotes_a_path_containing_spaces(self):
        import shlex
        env_dir = Path("/tmp/my envs/seo test")
        hint = isolate_env.retry_hint(env_dir, "isolate-env-seo-test")
        self.assertIn(shlex.quote(str(env_dir)), hint)
        # A naive split on whitespace must not break the path in two.
        self.assertIn("cd " + shlex.quote(str(env_dir)), hint)

    def test_works_from_any_directory_and_pins_the_project_by_name(self):
        hint = isolate_env.retry_hint(Path("/tmp/plain"), "isolate-env-seo-test")
        self.assertNotIn("-f compose.yaml", hint)
        # Starts with `cd`, so pasting it anywhere works the same way --
        # nothing here depends on the caller's own current directory.
        self.assertTrue(hint.startswith(f"cd {shlex.quote('/tmp/plain')} && "))
        self.assertIn("docker compose -p isolate-env-seo-test build --pull --no-cache", hint)
        self.assertIn("docker compose -p isolate-env-seo-test up -d", hint)


class ComposeSubprocessEnv(unittest.TestCase):
    # Compose always lets an inherited shell variable outrank the same-named
    # one in .env, so every call this script makes itself must run with
    # those stripped -- confirmed for real with a harmless other Compose
    # project (see the plan's deviation log); this is the pure-function
    # level of that fix.
    FAKE_ENV = {
        "COMPOSE_FILE": "/elsewhere/compose.yaml",
        "COMPOSE_PROJECT_NAME": "some-other-project",
        "COMPOSE_PROFILES": "prod",
        "WEB_PORT": "9999",
        "TTYD_CREDENTIAL": "poisoned",
        "EXTRA_APT_PACKAGES": "malicious-pkg",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
        "PATH": "/usr/bin",
    }

    def test_strips_every_compose_star_and_interpolated_variable(self):
        with patch.object(isolate_env.os, "environ", dict(self.FAKE_ENV)):
            env = isolate_env.compose_subprocess_env()
        for key in ("COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES",
                    "WEB_PORT", "EXTRA_APT_PACKAGES"):
            self.assertNotIn(key, env)

    def test_keeps_ttyd_credential_since_nothing_interpolates_it_any_more(self):
        # TTYD_CREDENTIAL is no longer read by compose.yaml at all -- the
        # password never travels through Compose or the container's
        # environment, only over stdin into `isolate-env-web init` -- so
        # there is nothing for an exported value to redirect, and nothing
        # to strip it from.
        with patch.object(isolate_env.os, "environ", dict(self.FAKE_ENV)):
            env = isolate_env.compose_subprocess_env()
        self.assertEqual(env["TTYD_CREDENTIAL"], "poisoned")

    def test_keeps_docker_star_and_everything_else(self):
        with patch.object(isolate_env.os, "environ", dict(self.FAKE_ENV)):
            env = isolate_env.compose_subprocess_env()
        self.assertEqual(env["DOCKER_HOST"], "unix:///var/run/docker.sock")
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_docker_compose_passes_the_stripped_env_to_run(self):
        seen = {}

        def spy(argv, **kwargs):
            seen.update(kwargs)
            return ok(argv)

        with patch.object(isolate_env.os, "environ", dict(self.FAKE_ENV)):
            isolate_env.docker_compose(
                Path("/tmp/seo-test"), "isolate-env-seo-test", ["ps"], 15, run=spy,
            )
        self.assertNotIn("COMPOSE_FILE", seen["env"])
        self.assertEqual(seen["env"]["DOCKER_HOST"], "unix:///var/run/docker.sock")

    def test_docker_compose_passes_dash_p_with_the_project_name(self):
        seen = {}

        def spy(argv, **kwargs):
            seen["argv"] = argv
            return ok(argv)

        isolate_env.docker_compose(Path("/tmp/seo-test"), "isolate-env-seo-test", ["ps"], 15, run=spy)
        self.assertEqual(
            seen["argv"], ["docker", "compose", "-p", "isolate-env-seo-test", "ps"],
        )


class ProjectContainers(unittest.TestCase):
    def test_finds_a_project_even_with_a_differently_named_container(self):
        run = FakeDocker(existing_project_containers={"renamed-box"})
        self.assertEqual(
            isolate_env.project_containers("isolate-env-seo-test", run=run), ["renamed-box"],
        )

    def test_empty_when_no_project_exists(self):
        run = FakeDocker()
        self.assertEqual(isolate_env.project_containers("isolate-env-seo-test", run=run), [])


class ImageExists(unittest.TestCase):
    def test_true_when_the_build_tag_is_present(self):
        run = FakeDocker(existing_image=True)
        self.assertTrue(isolate_env.image_exists("seo-test", run=run))
        self.assertIn(["docker", "images", "-q", "isolate-env-seo-test-box"], run.calls)

    def test_false_when_no_such_image(self):
        run = FakeDocker()
        self.assertFalse(isolate_env.image_exists("seo-test", run=run))

    def test_image_tag_for_matches_compose_default_naming(self):
        self.assertEqual(isolate_env.image_tag_for("seo-test"), "isolate-env-seo-test-box")


class ProjectNetworks(unittest.TestCase):
    def test_finds_a_network_with_no_container_at_all(self):
        run = FakeDocker(existing_project_networks={"isolate-env-seo-test_default"})
        self.assertEqual(
            isolate_env.project_networks("isolate-env-seo-test", run=run),
            ["isolate-env-seo-test_default"],
        )

    def test_empty_when_no_network_exists(self):
        run = FakeDocker()
        self.assertEqual(isolate_env.project_networks("isolate-env-seo-test", run=run), [])


class CreateFlow(unittest.TestCase):
    def test_duplicate_directory_changes_nothing(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            (base_dir / "seo-test").mkdir()
            run = FakeDocker()
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "ALREADY_EXISTS")
            # No docker build/up/ps calls were needed to reject a dir clash
            # that is detected first, and nothing else under base_dir changed.
            self.assertEqual(list(base_dir.iterdir()), [base_dir / "seo-test"])

    def test_duplicate_container_name_changes_nothing(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(existing_containers={"seo-test"})
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "ALREADY_EXISTS")
            self.assertFalse((base_dir / "seo-test").exists())

    def test_unsafe_base_dir_never_calls_docker_or_touches_disk(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base) / "has:colon"

            def must_not_run(argv, **kwargs):
                raise AssertionError("docker must not be invoked for an unsafe base dir")

            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=must_not_run)
            self.assertEqual(raised.exception.code, "INVALID_BASE_DIR")
            self.assertFalse(base_dir.exists())

    def test_invalid_name_never_calls_docker_or_touches_disk(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)

            def must_not_run(argv, **kwargs):
                raise AssertionError("docker must not be invoked for an invalid name")

            args = make_args("Not Valid", base_dir)
            with self.assertRaises(isolate_env.UserError) as raised:
                isolate_env.create(args, run=must_not_run)
            self.assertEqual(raised.exception.code, "INVALID_NAME")
            self.assertEqual(list(base_dir.iterdir()), [])

    def test_web_port_already_in_use_changes_nothing(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
                holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                holder.bind(("127.0.0.1", 0))
                holder.listen(1)
                port = holder.getsockname()[1]

                run = FakeDocker()
                args = make_args("seo-test", base_dir, web=True, web_port=port)
                with patch.object(isolate_env.os, "getuid", return_value=1000), \
                     patch.object(isolate_env.os, "getgid", return_value=1000):
                    with self.assertRaises(isolate_env.UserError) as raised:
                        isolate_env.create(args, run=run)
                self.assertEqual(raised.exception.code, "PORT_IN_USE")
            self.assertEqual(list(base_dir.iterdir()), [])
            self.assertFalse(any("build" in c for c in run.calls))

    def test_low_disk_space_changes_nothing(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base) / "agent-envs"
            run = FakeDocker()  # "docker info" returns ok(stdout=""), so DockerRootDir is empty/skipped
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000), \
                 patch.object(isolate_env, "MIN_FREE_BYTES", 10**18):  # impossibly high
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "LOW_DISK_SPACE")
            self.assertFalse(base_dir.exists())

    def test_successful_create_without_web(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker()
            args = make_args("seo-test", base_dir)
            # Computed the same way create() picks it, rather than assumed,
            # so this test does not depend on 8501 actually being free on
            # whatever host runs it.
            expected_port = isolate_env.find_free_web_port(run=run)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                result = isolate_env.create(args, run=run)
            self.assertTrue(result["ok"])
            self.assertEqual(result["name"], "seo-test")
            self.assertEqual(result["project_name"], "isolate-env-seo-test")
            self.assertEqual(
                result["entry_command"], "docker exec -it seo-test herdr",
            )
            self.assertEqual(result["versions"]["tmux"], "tmux version 1.0")
            self.assertEqual(result["versions"]["agy"], "agy version 1.0")
            self.assertEqual(result["versions"]["herdr"], "herdr version 1.0")
            self.assertEqual(result["image_size_bytes"], 123456789)
            # "web" is always a dict now -- the port is reserved and the
            # password hash initialized whether or not --web was passed; only
            # "on" differs.
            self.assertEqual(result["web"], {
                "port": expected_port,
                "on": False,
                "url": f"http://127.0.0.1:{expected_port}",
                "credential_file": str(base_dir / "seo-test" / ".env"),
            })
            # The container's own `isolate-env-web init` was called (to hash
            # the password), but not `isolate-env-web on`.
            self.assertTrue(any(
                c[:2] == ["docker", "exec"] and "init" in c for c in run.calls
            ))
            self.assertFalse(any(
                c[:2] == ["docker", "exec"] and "on" in c for c in run.calls
            ))
            env_text = (base_dir / "seo-test" / ".env").read_text()
            self.assertIn("EXTRA_APT_PACKAGES=", env_text)
            # WEB_PORT/TTYD_CREDENTIAL are written even though --web was not
            # passed, so the link can be turned on later with a plain
            # `docker exec seo-test isolate-env-web on`, no container
            # recreation and no .env edit needed.
            self.assertIn(f"WEB_PORT={expected_port}", env_text)
            self.assertRegex(env_text, r"TTYD_CREDENTIAL=\S{20,}")
            self.assertNotIn("COMPOSE_FILE", env_text)

    def test_create_on_macos_checks_the_mounts(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base).resolve()
            run = SharedFolderDocker(base_dir / "seo-test")
            with patch.object(isolate_env.sys, "platform", "darwin"), \
                 patch.object(isolate_env.os, "getgid", return_value=20):
                result = isolate_env.create(make_args("seo-test", base_dir), run=run)
            self.assertTrue(result["ok"])
            self.assertTrue(any(c[:2] == ["docker", "exec"] and c[3] == "touch" for c in run.calls))

    def test_create_on_macos_reports_unusable_mounts_and_keeps_the_folder(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base).resolve()
            with patch.object(isolate_env.sys, "platform", "darwin"), \
                 patch.object(isolate_env.os, "getgid", return_value=20):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(make_args("seo-test", base_dir), run=FakeDocker())
            self.assertEqual(raised.exception.code, "MOUNT_CHECK_FAILED")
            self.assertTrue((base_dir / "seo-test" / "data" / "home").is_dir())

    def test_successful_create_with_web_generates_distinct_credential(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker()
            port = free_tcp_port()
            args = make_args("seo-test", base_dir, web=True, web_port=port)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                result = isolate_env.create(args, run=run)
            self.assertEqual(result["web"]["port"], port)
            self.assertTrue(result["web"]["on"])
            env_text = (base_dir / "seo-test" / ".env").read_text()
            self.assertIn(f"WEB_PORT={port}", env_text)
            # No "agent:" prefix any more -- the username is a fixed string
            # the container's own htpasswd line already carries, so the
            # credential written here is just the bare password.
            self.assertRegex(env_text, r"TTYD_CREDENTIAL=\S{20,}")
            self.assertNotRegex(env_text, r"TTYD_CREDENTIAL=agent:")
            self.assertNotIn("COMPOSE_FILE", env_text)
            # `--web` made both `isolate-env-web init` and `... on` run.
            self.assertTrue(any(
                c[:2] == ["docker", "exec"] and "init" in c for c in run.calls
            ))
            self.assertTrue(any(
                c[:2] == ["docker", "exec"] and "on" in c for c in run.calls
            ))

            # A second environment gets its own, different credential.
            port2 = free_tcp_port()
            args2 = make_args("seo-test-2", base_dir, web=True, web_port=port2)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                isolate_env.create(args2, run=FakeDocker())
            env_text_2 = (base_dir / "seo-test-2" / ".env").read_text()
            cred1 = [line for line in env_text.splitlines() if line.startswith("TTYD_CREDENTIAL=")][0]
            cred2 = [line for line in env_text_2.splitlines() if line.startswith("TTYD_CREDENTIAL=")][0]
            self.assertNotEqual(cred1, cred2)

    def test_second_environment_without_an_explicit_port_gets_a_different_one(self):
        # The regression this plugin was fixed for: before, every
        # environment's web port defaulted to the same fixed value, so a
        # second `--web` environment on the same host always failed
        # PORT_IN_USE. Now each one auto-picks the next free port. FakeDocker
        # never actually binds anything, so the first environment's own port
        # is held for real here, the way Docker itself would once a real
        # `docker compose up -d` published it -- without that, both calls
        # would trivially "pick" the same free port and this test would pass
        # for the wrong reason.
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            args1 = make_args("seo-test-1", base_dir, web=True)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                result1 = isolate_env.create(args1, run=FakeDocker())
            port1 = result1["web"]["port"]
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
                holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                holder.bind(("127.0.0.1", port1))
                holder.listen(1)
                args2 = make_args("seo-test-2", base_dir, web=True)
                with patch.object(isolate_env.os, "getuid", return_value=1000), \
                     patch.object(isolate_env.os, "getgid", return_value=1000):
                    result2 = isolate_env.create(args2, run=FakeDocker())
            self.assertNotEqual(result2["web"]["port"], port1)
            self.assertTrue(result1["web"]["on"])
            self.assertTrue(result2["web"]["on"])

    def test_explicit_web_port_only_fails_when_that_exact_port_is_taken(self):
        # PORT_IN_USE is reserved for a port the caller actually named --
        # the auto-pick path never raises it (find_free_web_port() just
        # keeps looking), covered by test_web_port_already_in_use_changes_nothing
        # above and by not raising here with no --web-port given at all.
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            args = make_args("seo-test", base_dir)  # no --web, no --web-port
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                result = isolate_env.create(args, run=FakeDocker())
            self.assertTrue(result["ok"])

    def test_web_init_failure_keeps_the_container_running(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(fail_at={"isolate-env-web_init"})
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "WEB_INIT_FAILED")
            # Nothing was deleted -- the folder and its data/ are still there.
            self.assertTrue((base_dir / "seo-test" / "data" / "home").is_dir())

    def test_web_start_failure_keeps_the_container_running(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(fail_at={"isolate-env-web_on"})
            args = make_args("seo-test", base_dir, web=True)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "WEB_START_FAILED")
            self.assertIn("isolate-env-web on", raised.exception.hint)
            self.assertTrue((base_dir / "seo-test" / "data" / "home").is_dir())

    def test_build_failure_keeps_the_folder_prints_output_and_redacts_credential(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            secret_marker = "should-never-leak"
            run = FakeDocker(
                fail_at={"build"},
                fail_output={"build": ("", f"apt-get error mentioning {secret_marker}\n")},
            )
            port = free_tcp_port()
            args = make_args("seo-test", base_dir, web=True, web_port=port)
            buf = io.StringIO()
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000), \
                 contextlib.redirect_stderr(buf):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "BUILD_FAILED")
            self.assertIn("docker compose", raised.exception.hint)
            self.assertIn("build --pull --no-cache", raised.exception.hint)
            # The real error reached stderr and the error's hint -- it is
            # not hidden behind "see stderr" with nothing actually printed.
            self.assertIn("apt-get error mentioning", buf.getvalue())
            self.assertIn("apt-get error mentioning", raised.exception.hint)
            # But the generated ttyd credential itself never appears in
            # either, even though it was live in the environment that failed.
            stderr_text = buf.getvalue()
            self.assertNotIn(
                (base_dir / "seo-test" / ".env").read_text().splitlines()[-1].split("=", 1)[1],
                stderr_text,
            )
            # The folder (and its data/) must still be there -- nothing deleted.
            self.assertTrue((base_dir / "seo-test" / "data" / "home").is_dir())

    def test_verify_failure_names_the_failing_tool(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(fail_at={"codex"})
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "VERIFY_FAILED")
            self.assertIn("codex", raised.exception.message)

    def test_verify_failure_names_agy_when_it_is_the_one_that_fails(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(fail_at={"agy"})
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "VERIFY_FAILED")
            self.assertIn("agy", raised.exception.message)

    def test_verify_failure_names_herdr_when_it_is_the_one_that_fails(self):
        with tempfile.TemporaryDirectory() as base:
            run = FakeDocker(fail_at={"herdr"})
            args = make_args("seo-test", Path(base))
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "VERIFY_FAILED")
            self.assertIn("herdr", raised.exception.message)

    def test_pre_existing_compose_project_with_different_container_name_changes_nothing(self):
        # A Compose project can exist under isolate-env-<name> with no
        # container actually named <name> (e.g. a hand-edited
        # container_name:) -- container_exists(name) alone would miss this.
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(existing_project_containers={"some-other-name-entirely"})
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "ALREADY_EXISTS")
            self.assertIn("some-other-name-entirely", raised.exception.hint)
            self.assertEqual(list(base_dir.iterdir()), [])
            self.assertFalse(any("build" in c for c in run.calls))

    def test_leftover_image_from_a_down_but_undeleted_environment_changes_nothing(self):
        # `docker compose down` removes the container and network but never
        # the built image -- a stale isolate-env-<name>-box tag must block a
        # fresh build over it just as surely as a live container would.
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(existing_image=True)
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "ALREADY_EXISTS")
            self.assertIn("isolate-env-seo-test-box", raised.exception.hint)
            self.assertIn("docker rmi isolate-env-seo-test-box", raised.exception.hint)
            # The hint must warn these leftovers might belong to a live
            # environment elsewhere that was only taken down, not deleted.
            self.assertIn("different base directory", raised.exception.hint)
            self.assertEqual(list(base_dir.iterdir()), [])
            self.assertFalse(any("build" in c for c in run.calls))

    def test_leftover_network_with_no_container_or_image_changes_nothing(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)
            run = FakeDocker(existing_project_networks={"isolate-env-seo-test_default"})
            args = make_args("seo-test", base_dir)
            with patch.object(isolate_env.os, "getuid", return_value=1000), \
                 patch.object(isolate_env.os, "getgid", return_value=1000):
                with self.assertRaises(isolate_env.UserError) as raised:
                    isolate_env.create(args, run=run)
            self.assertEqual(raised.exception.code, "ALREADY_EXISTS")
            self.assertIn("isolate-env-seo-test_default", raised.exception.hint)
            self.assertEqual(list(base_dir.iterdir()), [])
            self.assertFalse(any("build" in c for c in run.calls))

    def test_invalid_port_rejected_before_any_docker_call(self):
        with tempfile.TemporaryDirectory() as base:
            base_dir = Path(base)

            def must_not_run(argv, **kwargs):
                raise AssertionError("docker must not be invoked for an invalid port")

            args = make_args("seo-test", base_dir, web=True, web_port=99999)
            with self.assertRaises(isolate_env.UserError) as raised:
                isolate_env.create(args, run=must_not_run)
            self.assertEqual(raised.exception.code, "INVALID_PORT")


class MainCli(unittest.TestCase):
    def test_main_prints_json_error_for_invalid_name(self):
        with tempfile.TemporaryDirectory() as base:
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                code = isolate_env.main(["create", "Bad Name", "--base-dir", base])
            self.assertEqual(code, 1)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "INVALID_NAME")

    def test_unexpected_exception_still_yields_one_json_line_not_a_traceback(self):
        boom = RuntimeError("surprise failure deep inside")
        out = io.StringIO()
        err_buf = io.StringIO()
        with tempfile.TemporaryDirectory() as base:
            with patch.object(isolate_env, "create", side_effect=boom), \
                 patch("sys.stdout", out), contextlib.redirect_stderr(err_buf):
                code = isolate_env.main(["create", "seo-test", "--base-dir", base])
            self.assertEqual(code, 1)
            # stdout is exactly one JSON object -- parsing it must not raise,
            # and there must be nothing else (like a traceback) mixed in.
            payload = json.loads(out.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "INTERNAL_ERROR")
            self.assertIn("surprise failure deep inside", payload["error"]["message"])
            # The traceback goes to stderr, not stdout.
            self.assertIn("RuntimeError", err_buf.getvalue())
            self.assertIn("Traceback", err_buf.getvalue())

    def test_malformed_web_port_yields_one_json_object_not_empty_stdout(self):
        out = io.StringIO()
        with patch("sys.stdout", out):
            with self.assertRaises(SystemExit) as raised:
                isolate_env.main(["create", "demo", "--web-port", "nope"])
            self.assertEqual(raised.exception.code, 1)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "BAD_ARGS")

    def test_missing_required_name_yields_json_bad_args(self):
        out = io.StringIO()
        with patch("sys.stdout", out):
            with self.assertRaises(SystemExit) as raised:
                isolate_env.main(["create"])
            self.assertEqual(raised.exception.code, 1)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "BAD_ARGS")

    def test_help_is_unaffected_plain_text_exit_zero(self):
        out = io.StringIO()
        with patch("sys.stdout", out):
            with self.assertRaises(SystemExit) as raised:
                isolate_env.main(["--help"])
            self.assertEqual(raised.exception.code, 0)
        # Plain argparse help text, not a JSON object.
        with self.assertRaises(json.JSONDecodeError):
            json.loads(out.getvalue())
        self.assertIn("usage", out.getvalue())


class WebLinkOnCleanup(unittest.TestCase):
    """Unit tests for _turn_on()'s cleanup when nginx fails to start, run
    against the real isolate-env-web script extracted from the
    Dockerfile -- never by asserting on the Dockerfile's source text. No
    Docker: every OS-facing call the script would otherwise make
    (subprocess.run, os.kill, the /proc scans) is patched out."""

    def setUp(self):
        self.web = load_isolate_env_web()
        self.addCleanup(patch.stopall)
        # _stop_nginx()'s own wait loop (below) re-scans our_nginx_pids()
        # fresh each iteration -- which the mock above keeps reporting
        # as still present forever, in every scenario where nginx's
        # stop itself is what's under test -- so without this it would
        # really sleep out its full ~2s every time, instead of the
        # handful of milliseconds any of these tests actually need.
        patch.object(self.web.time, "sleep", lambda *a: None).start()
        patch.object(self.web, "ensure_dirs", lambda: None).start()
        patch.object(self.web, "HTPASSWD", Mock(exists=Mock(return_value=True))).start()
        patch.object(self.web, "port_bound", return_value=False).start()
        patch.object(self.web, "nginx_running", return_value=False).start()
        patch.object(self.web, "ttyd_running", return_value=False).start()
        patch.object(self.web, "our_nginx_pids", return_value=[999]).start()
        patch.object(self.web, "find_our_ttyd_pids", return_value=[555]).start()
        patch.object(self.web, "pid_alive", return_value=False).start()
        self.started_ttyd = []
        patch.object(
            self.web, "_start_ttyd", side_effect=lambda: self.started_ttyd.append(True),
        ).start()
        patch.object(
            self.web.subprocess, "run",
            side_effect=self.web.subprocess.TimeoutExpired(["nginx"], 15),
        ).start()
        self.killed = []

        def fake_kill(pid, sig):
            if pid == 999:
                raise PermissionError("Operation not permitted")
            self.killed.append((pid, sig))

        patch.object(self.web.os, "kill", side_effect=fake_kill).start()

    def test_ttyd_is_still_stopped_when_stopping_nginx_itself_raises(self):
        """Regression (7bfc75c and earlier): _start_nginx()'s own except
        block called _stop_nginx() directly and let whatever it raised
        (here: a PermissionError from os.kill, e.g. nginx was started as
        another user) propagate straight out of _turn_on() uncaught --
        past its `except SystemExit`, which only ever matched fail()'s
        own SystemExit, never an unrelated exception from cleanup itself
        -- skipping the ttyd cleanup entirely and printing a raw
        traceback instead of a clean, non-zero exit. Reproduced and
        fixed here against the real code pulled from the Dockerfile, not
        by reading its source: nginx's own start is forced to time out,
        nginx is reported already running (pid 999) so _stop_nginx() has
        something to signal, and os.kill is made to fail for that one
        pid only -- succeeding for ttyd's own pid (555) -- so a genuine
        stop of the ttyd this call started is distinguishable from one
        merely attempted."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            self.web._turn_on()

        self.assertTrue(
            self.started_ttyd, "this call must have started ttyd for the scenario to mean anything",
        )
        self.assertIn(
            (555, self.web.signal.SIGTERM), self.killed,
            "the ttyd this call started must still be signaled even though stopping nginx raised",
        )
        self.assertNotIn(
            "Traceback", stderr.getvalue(),
            "a cleanup failure must give a clean message, not a raw traceback",
        )
        self.assertIn(
            "could not stop nginx", stderr.getvalue(),
            "the cleanup failure itself must be reported, not silently swallowed",
        )

    def test_ttyd_is_still_stopped_when_nginx_binary_itself_is_missing(self):
        """The same cleanup contract as above, but for an exception
        _start_nginx() never raises itself -- an OSError straight out of
        subprocess.run (here: FileNotFoundError, as if the nginx binary
        were missing or not executable), which only a bare `except
        Exception` in _turn_on() catches; a narrower `except
        <some _start_nginx()-specific type>` would miss it, leaving the
        ttyd this call started running, the same way catching only
        SystemExit missed a plain PermissionError before this fix."""
        patch.object(
            self.web.subprocess, "run",
            side_effect=FileNotFoundError(2, "No such file or directory"),
        ).start()

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            self.web._turn_on()

        self.assertTrue(self.started_ttyd)
        self.assertIn(
            (555, self.web.signal.SIGTERM), self.killed,
            "the ttyd this call started must still be signaled even when nginx never even ran",
        )
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_pre_existing_ttyd_is_never_signaled_when_stopping_nginx_raises(self):
        """A ttyd already running before this `on` call -- not started by
        it -- must never be touched, even in this same failure path: the
        cleanup above only ever stops a ttyd `we_started_ttyd` is true
        for, computed once, before nginx is ever touched."""
        patch.object(self.web, "ttyd_running", return_value=True).start()

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            self.web._turn_on()

        self.assertFalse(
            self.started_ttyd, "a ttyd already running must never be (re)started by this call",
        )
        self.assertNotIn(
            (555, self.web.signal.SIGTERM), self.killed,
            "a pre-existing ttyd must never be signaled just because stopping nginx raised",
        )
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertIn("could not stop nginx", stderr.getvalue())

    def test_ttyd_is_still_stopped_when_interrupted_during_nginx_startup(self):
        """Regression (23f89aa and earlier): _turn_on()'s cleanup around
        starting nginx only ever caught Exception, so a KeyboardInterrupt
        (Ctrl-C over a `docker exec -it`) raised partway through that
        subprocess.run call -- a BaseException, not an Exception -- would
        have escaped uncaught, skipping the cleanup and leaving a ttyd
        this call started running. Reproduced here by raising
        KeyboardInterrupt itself from that same call (not
        TimeoutExpired); nginx's own stop is left free to succeed this
        time (unlike the scenario above) so this test isolates only
        whether the interrupt is caught at all, not a second failure
        layered on top of it. Also covers a defect in the fix itself
        (b3264fa and earlier): KeyboardInterrupt's own str() is empty
        when raised with no args, as it is here, so the reported
        message was a blank string instead of something a reader could
        act on."""
        patch.object(self.web.subprocess, "run", side_effect=KeyboardInterrupt()).start()
        clean_killed = []
        patch.object(
            self.web.os, "kill", side_effect=lambda pid, sig: clean_killed.append((pid, sig)),
        ).start()

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            self.web._turn_on()

        self.assertTrue(
            self.started_ttyd, "this call must have started ttyd for the scenario to mean anything",
        )
        self.assertIn(
            (555, self.web.signal.SIGTERM), clean_killed,
            "the ttyd this call started must still be stopped when nginx startup is interrupted",
        )
        self.assertIn(
            (999, self.web.signal.SIGTERM), clean_killed,
            "the nginx this call was starting must still be stopped when interrupted",
        )
        self.assertNotIn(
            "Traceback", stderr.getvalue(),
            "an interrupt during nginx startup must give a clean exit, not a raw traceback",
        )
        self.assertIn(
            "interrupted while starting the web link", stderr.getvalue(),
            "a KeyboardInterrupt's own message is empty, so the clean exit must say "
            "something a reader can act on instead of printing a blank reason",
        )

    def test_stop_nginx_signals_every_pid_even_when_one_of_them_raises(self):
        """Regression (23f89aa and earlier): the SIGTERM (and SIGKILL)
        loops in _stop_nginx() stopped at the first pid whose os.kill
        raised anything other than ProcessLookupError, so with pids 999
        and 1000 a PermissionError on 999 meant 1000 was never even
        attempted. Reproduced and fixed here directly against
        _stop_nginx(): 999 always fails to signal, 1000 always
        succeeds; both must still be attempted, in both the SIGTERM and
        SIGKILL rounds, and the one failure must still surface as a
        single error naming the pid it actually happened to."""
        patch.object(self.web, "our_nginx_pids", return_value=[999, 1000]).start()
        signaled_1000 = []

        def fake_kill(pid, sig):
            if pid == 999:
                raise PermissionError("Operation not permitted")
            signaled_1000.append((pid, sig))

        patch.object(self.web.os, "kill", side_effect=fake_kill).start()

        with self.assertRaises(RuntimeError) as ctx:
            self.web._stop_nginx()

        self.assertIn(
            (1000, self.web.signal.SIGTERM), signaled_1000,
            "pid 1000 must still be signaled even though pid 999, earlier in the list, failed",
        )
        self.assertIn(
            (1000, self.web.signal.SIGKILL), signaled_1000,
            "pid 1000 must still be attempted in the SIGKILL round too",
        )
        self.assertIn("999", str(ctx.exception))
        self.assertNotIn(
            "1000", str(ctx.exception),
            "only the pid that actually could not be signaled belongs in the error",
        )


if __name__ == "__main__":
    unittest.main()
