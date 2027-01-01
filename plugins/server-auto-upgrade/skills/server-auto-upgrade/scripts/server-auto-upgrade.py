#!/usr/bin/env python3
"""Local CLI for the server-auto-upgrade plugin.

Builds an SAU_* environment preamble plus the remote agent script
(scripts/remote/sau-agent.sh), ships them to the target over
`ssh ... 'bash -s'`, and prints the agent's single JSON result line.
Python 3 stdlib only; no network or shell=True use beyond the ssh/transport
subprocess itself.
"""
import argparse
import base64
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

TARGET_RE = re.compile(r"^[A-Za-z0-9._@:\[\]-]+$")
TIME_RE = re.compile(r"^([0-1][0-9]|2[0-3]):[0-5][0-9]$")
MAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
KBPS_RE = re.compile(r"^[1-9][0-9]*$")
KEY_REF_RE = re.compile(r"^op://")
# Bounds what `op read` is allowed to hand back before it ever reaches a
# `<<<` here-string or a config file: short, and letters/digits/underscore/
# dash only, matching the shape of a real Resend key. 256 is well under
# bash's here-string pipe-vs-tempfile threshold (~64KB, verified
# empirically), and the charset rules out shell/apt.conf/msmtp
# metacharacters outright. Re-checked independently on the target in
# do_mail_setup().
SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
# A Telegram bot token looks like `<numeric bot id>:<35-char secret>`
# (letters/digits/underscore/dash). Bounds applied the same way as SECRET_RE
# and re-checked independently on the target in do_telegram_setup().
TELEGRAM_TOKEN_RE = re.compile(r"^[0-9]{5,15}:[A-Za-z0-9_-]{30,50}$")
TELEGRAM_TOKEN_HINT = (
    "Expected a Telegram bot token: digits, a colon, then 30-50 "
    "letters/digits/underscore/dash characters."
)
# A numeric chat id (users and basic groups), optionally negative, or the
# -100-prefixed form Telegram uses for supergroups/channels; or an
# @channelname per Telegram's own username rules (5-32 chars, must start
# with a letter). `[1-9][0-9]*` (never a bare `0`) rules out "0", "-0"
# and any leading-zero form (e.g. "007") at the syntax level, before the
# bounds in CHAT_ID_IN_RANGE() are even checked. The digit count is ALSO
# capped at 16 (`{0,15}` after the first digit) - generous above the 13
# digits any real id (max magnitude 1997852516352) ever needs, but still
# bounded: without this, a value with thousands of digits reaches
# `int(value)` in chat_id_in_range() unrejected, and CPython 3.11+ raises
# ValueError there ("Exceeds the limit (4300) for integer string
# conversion") rather than simply returning False - an uncaught exception
# that would otherwise crash this CLI instead of returning one clean
# BAD_ARGS JSON result. (run() also catches ValueError defensively, as a
# second line of defense - see its own comment.)
TELEGRAM_CHAT_ID_RE = re.compile(r"^-?[1-9][0-9]{0,15}$")
TELEGRAM_CHANNEL_RE = re.compile(r"^@[A-Za-z][A-Za-z0-9_]{4,31}$")
# Telegram's own numeric id ranges (core.telegram.org/api/bots/ids):
# user ids 1..0xffffffffff (1099511627775); a basic group's Bot-API id is
# the negative of its MTProto id, 1..999999999999, giving -1..-999999999999;
# a supergroup/channel's Bot-API id additionally prepends "-100" to its
# MTProto id (1..997852516352), giving -1000000000001..-1997852516352 -
# note the gap between -999999999999 and -1000000000001: nothing in
# between (e.g. exactly -1000000000000) is a valid id of any kind.
TELEGRAM_USER_ID_MAX = 1099511627775
TELEGRAM_BASIC_GROUP_ID_MIN = -999999999999
TELEGRAM_SUPERGROUP_ID_MAX = -1000000000001
TELEGRAM_SUPERGROUP_ID_MIN = -1997852516352


def chat_id_in_range(value):
    n = int(value)
    if 1 <= n <= TELEGRAM_USER_ID_MAX:
        return True
    if TELEGRAM_BASIC_GROUP_ID_MIN <= n <= -1:
        return True
    if TELEGRAM_SUPERGROUP_ID_MIN <= n <= TELEGRAM_SUPERGROUP_ID_MAX:
        return True
    return False

AGENT_PATH = Path(__file__).resolve().parent / "remote" / "sau-agent.sh"

TIMEOUTS = {
    "apply": 900,
    "check": 120,
    "status": 120,
    "rollback": 120,
    "mail-setup": 300,
    "mail-test": 60,
    "telegram-setup": 180,
    "telegram-test": 60,
    "telegram-remove": 120,
}


class BadArgs(Exception):
    """Raised for any locally-detected invalid argument. Maps to BAD_ARGS."""


def validate_target(value):
    if not value or value.startswith("-") or not TARGET_RE.match(value):
        raise BadArgs(
            f"Invalid target {value!r}: expected an ssh alias or user@host "
            "matching ^[A-Za-z0-9._@:\\[\\]-]+$, not starting with '-'."
        )
    return value


def validate_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise BadArgs(f"Invalid port {value!r}: must be an integer.")
    if not 1 <= port <= 65535:
        raise BadArgs(f"Invalid port {value!r}: must be between 1 and 65535.")
    return port


def validate_key(value):
    if not Path(value).is_file():
        raise BadArgs(f"Key file not found: {value}")
    return value


def validate_time(value, label="time"):
    if not TIME_RE.match(value):
        raise BadArgs(f"Invalid {label} {value!r}: expected HH:MM.")
    return value


def validate_mail(value):
    if not MAIL_RE.match(value):
        raise BadArgs(f"Invalid mail address {value!r}.")
    return value


def validate_blacklist_item(value):
    # Entries are rendered into an apt.conf quoted string
    # (`Key:: "VALUE";`). A literal `"` lets an entry close that string
    # early and inject new apt.conf statements; apt.conf's own `\` escape
    # character can instead swallow the closing quote. Control characters
    # (including newline/CR) are rejected outright. The remote agent
    # re-validates the same way independently of this CLI.
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        raise BadArgs("Blacklist entries must not contain control characters (including newlines).")
    if '"' in value:
        raise BadArgs(f"Invalid blacklist entry {value!r}: must not contain a double quote (\").")
    if "\\" in value:
        raise BadArgs(f"Invalid blacklist entry {value!r}: must not contain a backslash.")
    try:
        re.compile(value)
    except re.error as exc:
        raise BadArgs(f"Invalid blacklist regex {value!r}: {exc}")
    return value


def validate_kbps(value):
    if not KBPS_RE.match(value):
        raise BadArgs(f"Invalid --dl-limit {value!r}: must be a positive integer.")
    return value


def validate_key_ref(value, flag="--key-ref"):
    if not value or not KEY_REF_RE.match(value):
        raise BadArgs(f"Invalid {flag} {value!r}: must start with 'op://'.")
    return value


def validate_chat_id(value):
    if not value:
        raise BadArgs("Invalid --chat-id '': expected a Telegram chat id or an @channelname.")
    if TELEGRAM_CHANNEL_RE.match(value):
        return value
    if TELEGRAM_CHAT_ID_RE.match(value) and chat_id_in_range(value):
        return value
    raise BadArgs(
        f"Invalid --chat-id {value!r}: expected a Telegram user id "
        f"(1..{TELEGRAM_USER_ID_MAX}), a basic group id "
        f"({TELEGRAM_BASIC_GROUP_ID_MIN}..-1), a supergroup/channel id "
        f"({TELEGRAM_SUPERGROUP_ID_MIN}..{TELEGRAM_SUPERGROUP_ID_MAX}), "
        "or an @channelname."
    )


def validate_args(args):
    validate_target(args.target)
    if args.port is not None:
        validate_port(args.port)
    if args.identity_file is not None:
        validate_key(args.identity_file)

    reboot = getattr(args, "reboot", None)
    if reboot:
        validate_time(reboot, "--reboot")
    if getattr(args, "reboot_with_users", False) and not reboot:
        raise BadArgs("--reboot-with-users requires --reboot HH:MM.")

    mail = getattr(args, "mail", None)
    if mail:
        validate_mail(mail)
    if getattr(args, "mail_report", None) and not mail:
        raise BadArgs("--mail-report requires --mail ADDR.")

    for item in getattr(args, "blacklist", None) or []:
        validate_blacklist_item(item)

    upgrade_time = getattr(args, "upgrade_time", None)
    if upgrade_time:
        validate_time(upgrade_time, "--upgrade-time")

    dl_limit = getattr(args, "dl_limit", None)
    if dl_limit:
        validate_kbps(dl_limit)

    mail_from = getattr(args, "mail_from", None)
    if mail_from is not None:
        validate_mail(mail_from)

    key_ref = getattr(args, "key_ref", None)
    if key_ref is not None:
        validate_key_ref(key_ref)

    test_to = getattr(args, "test_to", None)
    if test_to:
        validate_mail(test_to)

    mail_to = getattr(args, "to", None)
    if mail_to is not None:
        validate_mail(mail_to)

    if args.action == "telegram-setup":
        validate_chat_id(args.chat_id)
        validate_key_ref(args.token_ref, flag="--token-ref")


def build_env(args):
    reboot = getattr(args, "reboot", None) or ""
    mail = getattr(args, "mail", None) or ""
    blacklist = getattr(args, "blacklist", None) or []
    blacklist_b64 = (
        base64.b64encode("\n".join(blacklist).encode()).decode() if blacklist else ""
    )
    return {
        "SAU_ACTION": args.action,
        "SAU_DRY_RUN": "1" if getattr(args, "dry_run", False) else "0",
        "SAU_INCLUDE_UPDATES": "1" if getattr(args, "include_updates", False) else "0",
        "SAU_REBOOT_TIME": reboot,
        "SAU_REBOOT_WITH_USERS": "1" if getattr(args, "reboot_with_users", False) else "0",
        "SAU_MAIL": mail,
        "SAU_MAIL_REPORT": getattr(args, "mail_report", None) or "on-change",
        "SAU_BLACKLIST_B64": blacklist_b64,
        "SAU_UPGRADE_TIME": getattr(args, "upgrade_time", None) or "",
        "SAU_NEEDRESTART": getattr(args, "needrestart", None) or "",
        "SAU_DL_LIMIT": getattr(args, "dl_limit", None) or "",
        "SAU_ALLOW_EOL": "1" if getattr(args, "allow_eol", False) else "0",
        "SAU_MAIL_FROM": getattr(args, "mail_from", None) or "",
        "SAU_MAIL_TEST_TO": getattr(args, "test_to", None) or "",
        "SAU_MAIL_TO": getattr(args, "to", None) or "",
        "SAU_TG_CHAT_ID": getattr(args, "chat_id", None) or "",
        "SAU_TG_REPORT": getattr(args, "report", None) or "on-change",
        "SAU_TG_TEST": "1" if getattr(args, "test", False) else "0",
    }


def build_preamble(env):
    """Pure function of `env`: never reads the calling process's own
    environment. An earlier version forwarded SAU_TEST_MODE/SAU_ROOT/
    SAU_SMTP_TEST_HOST/SAU_SMTP_TEST_PORT straight from os.environ here,
    which meant anyone invoking this CLI with those variables already set
    in their shell - not just the test suite - could silently redirect
    the mail relay and disable TLS, or sandbox every file path, on a real
    `apply`/`mail-setup` run. Test code that needs those now passes them
    explicitly to run() via `_test_env_overrides`, in-process, never
    through the ambient environment."""
    return "".join(f"export {key}={shlex.quote(value)}\n" for key, value in env.items())


# mail-setup's remote command: a plain `read` of the API key's first stdin
# line, handed off to the agent on file descriptor 3 (`exec 3<<<"$k" bash
# -s`) rather than an environment variable - an exported var would sit in
# this process's own /proc/<pid>/environ for as long as the process lives,
# readable by anything with access to /proc even if sau-agent.sh later
# unsets it from its own environment; a here-string on fd 3 never touches
# the environment at all. `exec` replaces the process image but keeps
# open file descriptors (including fd 0, already positioned right after
# the consumed first line, and the new fd 3), so the same process
# continues on as the agent with both available.
#
# `bash -s` alone, with the key appended after the script on the SAME
# stdin, was tried first and found unsafe: bash reads a piped script
# source in look-ahead chunks, so a `read` *inside* that script can
# consume bytes past the intended line - verified by feeding
# `IFS= read -r line` plus trailing data straight into `bash -s` and
# observing the trailing data get parsed (and executed) as more script
# rather than reaching the `read`. Doing the one read *before* handing off
# to `bash -s` avoids that: the hand-off shell's `read` is a single simple
# command, not a multi-line script bash needs to look ahead through - and
# fd 3 additionally keeps the value out of the environment entirely.
#
# `set +x` first, before anything else: if the remote login shell has
# xtrace on with a PS4 that expands a variable named `k` (e.g.
# PS4='$k ') - inherited from a profile, BASH_ENV, or SHELLOPTS - bash
# prints the *expanded* PS4 ahead of every traced command, including the
# `exec 3<<<"$k" bash -s` line itself; verified directly: with xtrace on
# and such a PS4, that line's own trace printed the key in plaintext
# before the command even ran. Nothing before this point ever touches
# `k`, so there is nothing to leak in the one "+ set +x" trace line this
# itself still produces (PS4 expands `$k` to empty, since `k` is unset at
# that point).
#
# `set +a` next: if the remote login shell has allexport (`set -a`) on
# - inherited from a profile, BASH_ENV, or SHELLOPTS - every subsequent
# plain assignment is auto-exported regardless of `unset` beforehand;
# verified: `set -a; unset k; read -r k <<<x; declare -p k` still shows
# `declare -x`. Turning it off closes that class entirely, for every
# assignment this command and the agent script that follows ever make,
# not just this one.
#
# `unset k` next: if the remote login shell already has an exported
# variable named `k` (inherited the same way), `read -r k` only
# overwrites its *value* - the exported attribute survives a plain
# reassignment in bash even with allexport off (verified: `export k=x;
# read -r k <<<y; declare -p k` still shows `declare -x k=y`), which
# would put the key straight into this process's own environment despite
# never calling `export` ourselves. `unset` first guarantees a fresh,
# unexported variable for `read` to populate.
MAIL_SETUP_REMOTE_CMD = 'set +x; set +a; unset k; IFS= read -r k && exec 3<<<"$k" bash -s'

# telegram-setup's bot token crosses the same way, for the same reasons -
# the remote command itself is action-agnostic (just "read one secret line
# off stdin, hand it to the agent on fd 3"), so it is the exact same
# string, reused rather than duplicated.
TELEGRAM_SETUP_REMOTE_CMD = MAIL_SETUP_REMOTE_CMD

# Actions whose secret crosses the SSH boundary only via stdin + fd 3,
# never argv or an environment variable (see MAIL_SETUP_REMOTE_CMD above).
SECRET_HANDOFF_ACTIONS = ("mail-setup", "telegram-setup")


def build_ssh_argv(args):
    argv = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "ServerAliveInterval=15",
    ]
    if getattr(args, "accept_new_hostkey", False):
        argv += ["-o", "StrictHostKeyChecking=accept-new"]
    if args.port is not None:
        argv += ["-p", str(args.port)]
    if args.identity_file is not None:
        argv += ["-i", args.identity_file]
    remote_cmd = MAIL_SETUP_REMOTE_CMD if args.action in SECRET_HANDOFF_ACTIONS else "bash -s"
    argv += ["--", args.target, remote_cmd]
    return argv


def build_argv(args):
    """Build the transport argv. --transport-cmd is a hidden test hook that
    fully replaces the ssh invocation (target/port/key are then unused for
    transport, but still validated and reported in the result)."""
    if getattr(args, "transport_cmd", None):
        return shlex.split(args.transport_cmd)
    return build_ssh_argv(args)


def fail_result(code, message, hint=""):
    return {"ok": False, "error": {"code": code, "message": message, "hint": hint}}


def read_secret(
    key_ref,
    shape_re=SECRET_RE,
    shape_hint="Expected 256 characters or fewer, letters/digits/underscore/dash only.",
    label="API key",
    flag="--key-ref",
):
    """Reads a secret (the Resend API key, or a Telegram bot token) locally
    with `op read <key_ref>`. Returns (secret, None) on success or
    (None, fail_result(...)) on failure. `op`'s stderr is captured and
    always discarded - never logged, never put in a hint - since on a
    failure it could in principle echo back something sensitive; only a
    fixed, generic hint is returned instead. `shape_re`/`shape_hint` let
    callers bound the retrieved value to the shape of their own secret
    (Resend key vs. Telegram token) without duplicating the op-read logic;
    `label`/`flag` do the same for the wording of the returned messages, so
    a telegram-setup failure says "bot token"/"--token-ref" rather than
    mail-setup's "API key"/"--key-ref"."""
    try:
        proc = subprocess.run(
            ["op", "read", key_ref],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
    except FileNotFoundError:
        return None, fail_result(
            "SECRET_UNAVAILABLE",
            "The 'op' CLI was not found on PATH.",
            "Install the 1Password CLI and sign in before running this command.",
        )
    except subprocess.TimeoutExpired:
        return None, fail_result(
            "SECRET_UNAVAILABLE",
            "'op read' timed out.",
            "Check that the 1Password CLI is signed in.",
        )
    except OSError:
        return None, fail_result(
            "SECRET_UNAVAILABLE",
            "Could not start the 'op' CLI.",
            "Check that 'op' is installed and executable.",
        )
    if proc.returncode != 0:
        return None, fail_result(
            "SECRET_UNAVAILABLE",
            f"'op read' failed to retrieve the {label}.",
            f"Check 1Password sign-in and that {flag} points at a readable item.",
        )
    secret = proc.stdout.decode("utf-8", errors="replace").rstrip("\r\n")
    if not secret:
        return None, fail_result(
            "SECRET_UNAVAILABLE",
            "'op read' returned an empty value.",
            "Check the 1Password item reference.",
        )
    if not shape_re.match(secret):
        # Never include the value itself here - only its shape failed,
        # which says nothing about what the value actually was.
        return None, fail_result(
            "SECRET_UNAVAILABLE",
            f"The retrieved {label} has an unexpected shape.",
            shape_hint,
        )
    return secret, None


def parse_result(stdout_bytes):
    text = stdout_bytes.decode("utf-8", errors="replace")
    for line in reversed([line for line in text.splitlines() if line.strip()]):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


HOSTKEY_MARKERS = (
    "Host key verification failed",
    "REMOTE HOST IDENTIFICATION HAS CHANGED",
    "no matching host key",
    "is not known",
    "fingerprint",
)


def classify_failure(returncode, stderr_bytes):
    stderr_text = stderr_bytes.decode("utf-8", errors="replace")
    hint = stderr_text.strip()[-500:]
    if returncode == 255 and any(marker in stderr_text for marker in HOSTKEY_MARKERS):
        return fail_result(
            "HOSTKEY_UNKNOWN",
            "SSH host key could not be verified.",
            hint,
        )
    return fail_result("SSH_FAILED", "SSH command failed or produced no result.", hint)


def run(args, _test_env_overrides=None):
    """`_test_env_overrides` is an in-process-only hook for the test suite
    (e.g. SAU_TEST_MODE/SAU_ROOT to sandbox file paths, or
    SAU_SMTP_TEST_HOST/SAU_SMTP_TEST_PORT to point mail-setup at a local
    fake SMTP sink): it is never read from the calling process's own
    environment and has no argparse flag, so nothing a real CLI invocation
    passes - including its ambient environment variables - can set it.
    Test code calls run(args, _test_env_overrides={...}) directly."""
    try:
        validate_args(args)
    except BadArgs as exc:
        return fail_result("BAD_ARGS", str(exc))
    except ValueError as exc:
        # Defensive: TELEGRAM_CHAT_ID_RE already bounds the digit count
        # before chat_id_in_range() ever calls int(), so this should be
        # unreachable in practice - but if any validator ever calls
        # int()/float() on unexpectedly-shaped input (now or in a future
        # change), the failure must still come back as the one clean
        # BAD_ARGS JSON result this CLI always promises, never an
        # uncaught traceback.
        return fail_result("BAD_ARGS", f"Invalid argument: {exc}")

    secret = None
    if args.action == "mail-setup":
        secret, err = read_secret(args.key_ref)
        if err is not None:
            return err
    elif args.action == "telegram-setup":
        secret, err = read_secret(
            args.token_ref,
            shape_re=TELEGRAM_TOKEN_RE,
            shape_hint=TELEGRAM_TOKEN_HINT,
            label="bot token",
            flag="--token-ref",
        )
        if err is not None:
            return err

    env = build_env(args)
    if _test_env_overrides:
        env = {**env, **_test_env_overrides}
    preamble = build_preamble(env)
    agent_src = AGENT_PATH.read_text()
    payload_text = preamble + agent_src
    if secret is not None:
        # The key crosses the SSH boundary only as the first line of
        # stdin - consumed by the remote command's own `read`
        # (MAIL_SETUP_REMOTE_CMD) before the agent script ever starts
        # parsing - never in argv, never in a JSON/log-visible place.
        # base64-encoded so embedded newlines/control bytes in the secret
        # can't be misread as extra stdin lines.
        secret_b64 = base64.b64encode(secret.encode()).decode()
        payload_text = secret_b64 + "\n" + payload_text
    payload = payload_text.encode()
    argv = build_argv(args)
    timeout = TIMEOUTS.get(args.action, 120)

    try:
        proc = subprocess.run(
            argv,
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return fail_result("SSH_FAILED", "Command timed out.", f"timed out after {timeout}s")
    except OSError as exc:
        return fail_result("SSH_FAILED", "Could not start transport command.", str(exc))

    result = parse_result(proc.stdout)
    if result is None:
        return classify_failure(proc.returncode, proc.stderr)

    result["target"] = args.target
    return result


def add_common_args(parser):
    parser.add_argument("target", help="ssh alias or user@host")
    parser.add_argument("-p", "--port", type=int, default=None)
    parser.add_argument("-i", "--identity-file", default=None)
    parser.add_argument("--accept-new-hostkey", action="store_true")
    parser.add_argument("--allow-eol", action="store_true")
    parser.add_argument("--transport-cmd", default=None, help=argparse.SUPPRESS)


def add_profile_args(parser):
    parser.add_argument("--include-updates", action="store_true")
    parser.add_argument("--reboot", metavar="HH:MM", default=None)
    parser.add_argument("--reboot-with-users", action="store_true")
    parser.add_argument("--mail", metavar="ADDR", default=None)
    parser.add_argument(
        "--mail-report", choices=["on-change", "only-on-error", "always"], default=None
    )
    parser.add_argument("--blacklist", metavar="REGEX", action="append", default=None)
    parser.add_argument("--upgrade-time", metavar="HH:MM", default=None)
    parser.add_argument("--needrestart", choices=["list", "auto"], default=None)
    parser.add_argument("--dl-limit", metavar="KBPS", default=None)


class JsonArgumentParser(argparse.ArgumentParser):
    """Argparse normally prints usage text to stderr and exits 2 on any
    parse error (missing argument, bad choice, ...), which breaks the "one
    JSON object, exit 0/1/130" contract every other failure path honors.
    Subparsers created via add_subparsers() default to this same class, so
    overriding error() here covers both the top-level and action parsers."""

    def error(self, message):
        print(json.dumps(fail_result("BAD_ARGS", message)))
        sys.exit(1)


def build_parser():
    parser = JsonArgumentParser(prog="server-auto-upgrade.py")
    subparsers = parser.add_subparsers(dest="action", required=True)

    check_p = subparsers.add_parser("check", help="Preflight; makes no changes.")
    add_common_args(check_p)
    add_profile_args(check_p)

    apply_p = subparsers.add_parser("apply", help="Install and configure unattended-upgrades.")
    add_common_args(apply_p)
    add_profile_args(apply_p)
    apply_p.add_argument("--dry-run", action="store_true")

    status_p = subparsers.add_parser("status", help="Read-only status report.")
    add_common_args(status_p)

    rollback_p = subparsers.add_parser("rollback", help="Restore the latest backup.")
    add_common_args(rollback_p)

    mail_setup_p = subparsers.add_parser(
        "mail-setup", help="Install msmtp and configure the Resend mail relay."
    )
    add_common_args(mail_setup_p)
    mail_setup_p.add_argument("--from", dest="mail_from", metavar="ADDR", required=True)
    mail_setup_p.add_argument("--key-ref", metavar="op://...", required=True)
    mail_setup_p.add_argument("--test-to", metavar="ADDR", default=None)

    mail_test_p = subparsers.add_parser(
        "mail-test", help="Send one test message through the configured relay."
    )
    add_common_args(mail_test_p)
    mail_test_p.add_argument("--to", metavar="ADDR", required=True)

    telegram_setup_p = subparsers.add_parser(
        "telegram-setup", help="Configure Telegram notifications for unattended-upgrades runs."
    )
    add_common_args(telegram_setup_p)
    telegram_setup_p.add_argument("--chat-id", metavar="ID", required=True)
    telegram_setup_p.add_argument("--token-ref", metavar="op://...", required=True)
    telegram_setup_p.add_argument(
        "--report", choices=["on-change", "only-on-error", "always"], default=None
    )
    telegram_setup_p.add_argument("--test", action="store_true")

    telegram_test_p = subparsers.add_parser(
        "telegram-test", help="Send one test Telegram message using the configured bot/chat."
    )
    add_common_args(telegram_test_p)

    telegram_remove_p = subparsers.add_parser(
        "telegram-remove",
        help="Remove Telegram notification configuration (idempotent; undoes telegram-setup anytime).",
    )
    add_common_args(telegram_remove_p)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = run(args)
    except KeyboardInterrupt:
        sys.exit(130)
    print(json.dumps(result))
    sys.exit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    main()
