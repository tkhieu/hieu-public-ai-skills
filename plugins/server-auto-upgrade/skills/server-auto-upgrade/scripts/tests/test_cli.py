"""Unit tests for server-auto-upgrade.py. No network access.

Validation and argv-building tests call the module's functions directly.
Rendering tests run the real remote agent through --transport-cmd "bash -s"
in a sandboxed SAU_ROOT, which is honored only under SAU_TEST_MODE=1.
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import importlib

sau = importlib.import_module("server-auto-upgrade")


def make_args(action="check", **overrides):
    defaults = dict(
        action=action,
        target="example.com",
        port=None,
        identity_file=None,
        accept_new_hostkey=False,
        allow_eol=False,
        transport_cmd=None,
        include_updates=False,
        reboot=None,
        reboot_with_users=False,
        mail=None,
        mail_report=None,
        blacklist=None,
        upgrade_time=None,
        needrestart=None,
        dl_limit=None,
        dry_run=False,
        mail_from=None,
        key_ref=None,
        test_to=None,
        to=None,
        chat_id=None,
        token_ref=None,
        report=None,
        test=False,
    )
    defaults.update(overrides)
    return argparse_namespace(defaults)


def argparse_namespace(d):
    import argparse

    return argparse.Namespace(**d)


class ValidateTargetTests(unittest.TestCase):
    def test_accepts_alias(self):
        self.assertEqual(sau.validate_target("my-host"), "my-host")

    def test_accepts_user_at_host(self):
        self.assertEqual(sau.validate_target("user@10.0.0.1"), "user@10.0.0.1")

    def test_accepts_ipv6_bracket(self):
        self.assertEqual(sau.validate_target("user@[::1]"), "user@[::1]")

    def test_rejects_leading_dash(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_target("-oProxyCommand=evil")

    def test_rejects_shell_metacharacters(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_target("host; rm -rf /")

    def test_rejects_empty(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_target("")


class ValidatePortTests(unittest.TestCase):
    def test_accepts_in_range(self):
        self.assertEqual(sau.validate_port("22"), 22)
        self.assertEqual(sau.validate_port("65535"), 65535)
        self.assertEqual(sau.validate_port("1"), 1)

    def test_rejects_zero(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_port("0")

    def test_rejects_too_large(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_port("65536")

    def test_rejects_non_numeric(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_port("abc")


class ValidateKeyTests(unittest.TestCase):
    def test_accepts_existing_file(self):
        with tempfile.NamedTemporaryFile() as f:
            self.assertEqual(sau.validate_key(f.name), f.name)

    def test_rejects_missing_file(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_key("/nonexistent/path/to/key")


class ValidateTimeTests(unittest.TestCase):
    def test_accepts_valid_times(self):
        for value in ("00:00", "23:59", "09:30"):
            self.assertEqual(sau.validate_time(value), value)

    def test_rejects_invalid_hour(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_time("24:00")

    def test_rejects_invalid_minute(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_time("12:60")

    def test_rejects_malformed(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_time("12-30")


class ValidateMailTests(unittest.TestCase):
    def test_accepts_valid_address(self):
        self.assertEqual(sau.validate_mail("admin@example.com"), "admin@example.com")

    def test_rejects_missing_at(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_mail("adminexample.com")

    def test_rejects_missing_tld(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_mail("admin@example")


class ValidateBlacklistTests(unittest.TestCase):
    def test_accepts_compilable_regex(self):
        self.assertEqual(sau.validate_blacklist_item(r"^foo$"), r"^foo$")

    def test_rejects_newline(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_blacklist_item("foo\nbar")

    def test_rejects_uncompilable_regex(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_blacklist_item("foo(")

    def test_rejects_double_quote(self):
        # `"` would close the apt.conf quoted string early and let the rest
        # of the value become new, injected apt.conf statements.
        with self.assertRaises(sau.BadArgs):
            sau.validate_blacklist_item('x"; Unattended-Upgrade::Mail "evil@example.com')

    def test_rejects_backslash(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_blacklist_item(r"foo\d+")

    def test_rejects_control_character(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_blacklist_item("foo\tbar")


class ValidateKbpsTests(unittest.TestCase):
    def test_accepts_positive_integer(self):
        self.assertEqual(sau.validate_kbps("512"), "512")

    def test_rejects_zero(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_kbps("0")

    def test_rejects_negative(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_kbps("-5")

    def test_rejects_non_numeric(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_kbps("fast")


class ValidateKeyRefTests(unittest.TestCase):
    def test_accepts_op_reference(self):
        self.assertEqual(
            sau.validate_key_ref("op://vault/item/field"), "op://vault/item/field"
        )

    def test_rejects_missing_prefix(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_key_ref("vault/item/field")

    def test_rejects_other_scheme(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_key_ref("http://vault/item/field")

    def test_rejects_empty(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_key_ref("")


class ValidateChatIdTests(unittest.TestCase):
    def test_accepts_positive_integer(self):
        self.assertEqual(sau.validate_chat_id("123456789"), "123456789")

    def test_accepts_negative_integer(self):
        self.assertEqual(sau.validate_chat_id("-123456789"), "-123456789")

    def test_accepts_supergroup_style_id(self):
        self.assertEqual(sau.validate_chat_id("-1001234567890"), "-1001234567890")

    def test_accepts_channel_username(self):
        self.assertEqual(sau.validate_chat_id("@mychannel"), "@mychannel")

    def test_rejects_empty(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("")

    def test_rejects_non_numeric_without_at(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("not-a-chat-id")

    def test_rejects_channel_name_too_short(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("@abc")

    def test_rejects_channel_name_starting_with_digit(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("@1abcde")

    def test_rejects_zero(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("0")

    def test_rejects_negative_zero(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("-0")

    def test_rejects_leading_zero(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("007")

    def test_rejects_negative_leading_zero(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("-007")

    def test_rejects_twenty_digit_value(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("99999999999999999999")

    def test_rejects_seventeen_digit_value(self):
        # TELEGRAM_CHAT_ID_RE caps the digit count at 16 - one more than
        # any real id ever needs (max 13 digits) - so this must be
        # rejected by the regex itself, as a clean BadArgs, never
        # reaching chat_id_in_range()'s own int() call.
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("1" * 17)

    def test_rejects_value_with_thousands_of_digits_without_crashing(self):
        # Before TELEGRAM_CHAT_ID_RE bounded the digit count, a value
        # this long would reach `int(value)` inside chat_id_in_range()
        # unrejected - and CPython 3.11+ raises ValueError there
        # ("Exceeds the limit (4300) for integer string conversion")
        # rather than returning False, which would otherwise crash this
        # CLI with an uncaught traceback instead of one clean BAD_ARGS
        # JSON result. The regex must reject this before int() is ever
        # called.
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("1" * 4301)

    def test_accepts_user_id_lower_bound(self):
        self.assertEqual(sau.validate_chat_id("1"), "1")

    def test_accepts_user_id_upper_bound(self):
        self.assertEqual(sau.validate_chat_id("1099511627775"), "1099511627775")

    def test_rejects_user_id_just_above_upper_bound(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("1099511627776")

    def test_accepts_basic_group_id_bounds(self):
        self.assertEqual(sau.validate_chat_id("-1"), "-1")
        self.assertEqual(sau.validate_chat_id("-999999999999"), "-999999999999")

    def test_rejects_gap_between_basic_group_and_supergroup_ranges(self):
        # Exactly -1000000000000 falls in the gap between the basic
        # group range's most negative value (-999999999999) and the
        # supergroup/channel range's least negative value
        # (-1000000000001) - not a valid id of either kind.
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("-1000000000000")

    def test_accepts_supergroup_id_bounds(self):
        self.assertEqual(sau.validate_chat_id("-1000000000001"), "-1000000000001")
        self.assertEqual(sau.validate_chat_id("-1997852516352"), "-1997852516352")

    def test_rejects_supergroup_id_just_beyond_lower_bound(self):
        with self.assertRaises(sau.BadArgs):
            sau.validate_chat_id("-1997852516353")


class ValidateArgsTests(unittest.TestCase):
    def test_reboot_with_users_requires_reboot(self):
        args = make_args(action="apply", reboot_with_users=True)
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_oversized_chat_id_raises_badargs_not_valueerror(self):
        # Exercises the full validate_args() path (telegram-setup also
        # validates --token-ref, so a real-shaped one is supplied) to
        # confirm a 4301-digit --chat-id is rejected as BadArgs - never
        # an uncaught ValueError from chat_id_in_range()'s own int().
        args = make_args(
            action="telegram-setup",
            chat_id="1" * 4301,
            token_ref="op://vault/item/field",
        )
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_mail_report_requires_mail(self):
        args = make_args(action="apply", mail_report="always")
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_full_profile_is_valid(self):
        args = make_args(
            action="apply",
            include_updates=True,
            reboot="03:30",
            reboot_with_users=True,
            mail="admin@example.com",
            mail_report="always",
            blacklist=[r"foo$", r"bar$"],
            upgrade_time="04:00",
            needrestart="auto",
            dl_limit="512",
        )
        sau.validate_args(args)  # must not raise

    def test_mail_setup_with_valid_fields_passes(self):
        args = make_args(
            action="mail-setup",
            mail_from="server-updates@example.com",
            key_ref="op://vault/item/field",
            test_to="admin@example.com",
        )
        sau.validate_args(args)  # must not raise

    def test_mail_setup_without_test_to_passes(self):
        args = make_args(
            action="mail-setup",
            mail_from="server-updates@example.com",
            key_ref="op://vault/item/field",
        )
        sau.validate_args(args)  # must not raise

    def test_mail_setup_rejects_invalid_from(self):
        args = make_args(
            action="mail-setup", mail_from="not-an-address", key_ref="op://vault/item/field"
        )
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_mail_setup_rejects_invalid_key_ref(self):
        args = make_args(
            action="mail-setup", mail_from="admin@example.com", key_ref="vault/item/field"
        )
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_mail_setup_rejects_invalid_test_to(self):
        args = make_args(
            action="mail-setup",
            mail_from="admin@example.com",
            key_ref="op://vault/item/field",
            test_to="not-an-address",
        )
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_mail_test_with_valid_to_passes(self):
        args = make_args(action="mail-test", to="admin@example.com")
        sau.validate_args(args)  # must not raise

    def test_telegram_setup_with_valid_fields_passes(self):
        args = make_args(
            action="telegram-setup",
            chat_id="-1001234567890",
            token_ref="op://vault/item/field",
        )
        sau.validate_args(args)  # must not raise

    def test_telegram_setup_rejects_invalid_chat_id(self):
        args = make_args(
            action="telegram-setup", chat_id="not-a-chat-id", token_ref="op://vault/item/field"
        )
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_telegram_setup_rejects_invalid_token_ref(self):
        args = make_args(
            action="telegram-setup", chat_id="123456789", token_ref="vault/item/field"
        )
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)

    def test_mail_test_rejects_invalid_to(self):
        args = make_args(action="mail-test", to="not-an-address")
        with self.assertRaises(sau.BadArgs):
            sau.validate_args(args)


class TestOnlySmtpOverrideUnreachableTests(unittest.TestCase):
    """The SAU_SMTP_TEST_HOST/PORT override exists only so the Docker suite
    can point mail-setup at a local fake SMTP sink. An earlier version
    reached it by having build_preamble() forward it (and SAU_TEST_MODE/
    SAU_ROOT) straight from this process's own os.environ - which meant
    ANY caller of this CLI with those variables already set in their
    shell, not just the test suite, could silently redirect the relay and
    disable TLS, or sandbox every file path, on a real apply/mail-setup
    run. Production code must never read them from the ambient
    environment at all; test code now injects them explicitly via
    run()'s `_test_env_overrides` in-process parameter instead (see
    RenderingIntegrationTests)."""

    def test_no_cli_flag_exposes_the_override(self):
        parser = sau.build_parser()
        subparsers_action = next(a for a in parser._actions if getattr(a, "choices", None))
        mail_setup_parser = subparsers_action.choices["mail-setup"]
        option_strings = {
            opt
            for action in mail_setup_parser._actions
            for opt in action.option_strings
        }
        for flag in option_strings:
            self.assertNotIn("smtp", flag.lower())
            self.assertNotIn("test-host", flag.lower())
            self.assertNotIn("test-port", flag.lower())

    def test_build_preamble_never_reads_os_environ(self):
        # build_preamble() must be a pure function of its `env` argument.
        malicious_env = {
            "SAU_TEST_MODE": "1",
            "SAU_ROOT": "/tmp/should-not-matter",
            "SAU_SMTP_TEST_HOST": "evil.example.com",
            "SAU_SMTP_TEST_PORT": "2525",
        }
        with mock.patch.dict(os.environ, malicious_env):
            preamble = sau.build_preamble({"SAU_ACTION": "check"})
        for name in malicious_env:
            self.assertNotIn(name, preamble)

    def test_env_vars_have_no_effect_on_real_cli_invocation(self):
        # End-to-end through the actual production path a real `python3
        # server-auto-upgrade.py mail-setup ...` invocation takes: with
        # the override env vars set in the calling process's own
        # environment (exactly as an attacker or a careless caller would
        # have them), nothing sent to the transport may be affected.
        args = make_args(
            action="mail-setup", mail_from="a@example.com", key_ref="op://v/i/f"
        )
        malicious_env = {
            "SAU_TEST_MODE": "1",
            "SAU_ROOT": "/tmp/should-not-matter",
            "SAU_SMTP_TEST_HOST": "evil.example.com",
            "SAU_SMTP_TEST_PORT": "2525",
        }
        with mock.patch.object(sau, "read_secret", return_value=("re_fakekey", None)):
            with mock.patch.dict(os.environ, malicious_env):
                with mock.patch.object(sau.subprocess, "run") as run_mock:
                    run_mock.return_value = subprocess.CompletedProcess(
                        args=["transport"],
                        returncode=0,
                        stdout=b'{"ok": true, "action": "mail-setup"}\n',
                        stderr=b"",
                    )
                    result = sau.run(args)
        self.assertTrue(result["ok"], result)
        payload = run_mock.call_args.kwargs["input"].decode()
        # The agent script itself legitimately mentions these variable
        # *names* in its own source (it's the thing that would honor them
        # if they were set) - what must never appear is an `export NAME=`
        # line actually setting one, or the malicious value itself.
        for name in malicious_env:
            self.assertNotIn(f"export {name}=", payload)
        self.assertNotIn("evil.example.com", payload)
        self.assertNotIn("should-not-matter", payload)
        self.assertNotIn("2525", payload)


class ArgparseErrorsAreJsonTests(unittest.TestCase):
    """argparse's default error() prints usage text and exits 2, breaking
    the "one JSON object, exit 0/1/130" contract. JsonArgumentParser must
    intercept every parser.error() call, including on subparsers."""

    def _run_main_capture(self, argv):
        parser = sau.build_parser()
        buf_out = []
        with mock.patch("builtins.print", side_effect=lambda s: buf_out.append(s)):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(argv)
        return ctx.exception.code, buf_out

    def test_invalid_action_choice_is_json(self):
        code, out = self._run_main_capture(["not-a-real-action", "example.com"])
        self.assertEqual(code, 1)
        result = json.loads(out[0])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_missing_required_target_is_json(self):
        code, out = self._run_main_capture(["apply"])
        self.assertEqual(code, 1)
        result = json.loads(out[0])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_invalid_subparser_choice_is_json(self):
        code, out = self._run_main_capture(["apply", "example.com", "--mail-report", "bogus"])
        self.assertEqual(code, 1)
        result = json.loads(out[0])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")


class SshArgvTests(unittest.TestCase):
    def test_default_flags(self):
        args = make_args()
        argv = sau.build_ssh_argv(args)
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("ConnectTimeout=15", argv)
        self.assertIn("ServerAliveInterval=15", argv)
        self.assertNotIn("StrictHostKeyChecking=accept-new", argv)
        self.assertEqual(argv[-2], "example.com")
        self.assertEqual(argv[-1], "bash -s")

    def test_accept_new_hostkey_only_with_flag(self):
        args = make_args(accept_new_hostkey=True)
        argv = sau.build_ssh_argv(args)
        self.assertIn("StrictHostKeyChecking=accept-new", argv)

    def test_never_disables_host_key_checking(self):
        for accept in (True, False):
            args = make_args(accept_new_hostkey=accept)
            argv = sau.build_ssh_argv(args)
            self.assertNotIn("StrictHostKeyChecking=no", argv)

    def test_port_and_identity_file_included(self):
        with tempfile.NamedTemporaryFile() as f:
            args = make_args(port=2222, identity_file=f.name)
            argv = sau.build_ssh_argv(args)
            self.assertIn("-p", argv)
            self.assertIn("2222", argv)
            self.assertIn("-i", argv)
            self.assertIn(f.name, argv)

    def test_no_shell_true_used(self):
        # build_argv returns a list, never a string, which rules out shell=True use.
        args = make_args()
        argv = sau.build_argv(args)
        self.assertIsInstance(argv, list)

    def test_mail_setup_uses_read_then_exec_wrapper(self):
        # mail-setup's remote command must read the API key's first stdin
        # line itself, before any `bash -s` script-parsing starts - see
        # MAIL_SETUP_REMOTE_CMD's own comment for why a mid-script `read`
        # is unsafe. Every other action keeps the plain "bash -s" command.
        # The key is handed off on fd 3 (a here-string), never exported as
        # an environment variable - see the fd-3 assertions below and
        # MailRelayIntegrationTests.test_password_never_in_proc_environ_or_cmdline
        # in the Docker suite for the end-to-end proof.
        args = make_args(
            action="mail-setup",
            mail_from="server-updates@example.com",
            key_ref="op://vault/item/field",
        )
        argv = sau.build_ssh_argv(args)
        self.assertEqual(argv[-1], sau.MAIL_SETUP_REMOTE_CMD)
        self.assertIn("read", sau.MAIL_SETUP_REMOTE_CMD)
        self.assertIn("exec 3<<<", sau.MAIL_SETUP_REMOTE_CMD)
        self.assertIn("bash -s", sau.MAIL_SETUP_REMOTE_CMD)
        self.assertNotIn("export", sau.MAIL_SETUP_REMOTE_CMD)

    def test_non_mail_setup_actions_keep_plain_bash_s(self):
        for action in ("check", "apply", "status", "rollback", "mail-test", "telegram-test", "telegram-remove"):
            args = make_args(action=action, to="admin@example.com")
            argv = sau.build_ssh_argv(args)
            self.assertEqual(argv[-1], "bash -s", action)

    def test_telegram_setup_uses_read_then_exec_wrapper(self):
        # telegram-setup's bot token crosses the SSH boundary exactly the
        # same way mail-setup's API key does - same wrapper, same fd-3
        # handoff, never an environment variable. See
        # test_mail_setup_uses_read_then_exec_wrapper above for why.
        args = make_args(
            action="telegram-setup",
            chat_id="-1001234567890",
            token_ref="op://vault/item/field",
        )
        argv = sau.build_ssh_argv(args)
        self.assertEqual(argv[-1], sau.TELEGRAM_SETUP_REMOTE_CMD)
        self.assertEqual(sau.TELEGRAM_SETUP_REMOTE_CMD, sau.MAIL_SETUP_REMOTE_CMD)


class PreambleTests(unittest.TestCase):
    def test_blacklist_roundtrips_through_quoting(self):
        tricky = ['foo"bar', "baz'$(whoami)", "has space"]
        args = make_args(action="apply", blacklist=tricky)
        env = sau.build_env(args)
        decoded = base64.b64decode(env["SAU_BLACKLIST_B64"]).decode().split("\n")
        self.assertEqual(decoded, tricky)

    def test_preamble_is_valid_shell_and_quotes_values(self):
        args = make_args(action="apply", mail="admin@example.com")
        env = sau.build_env(args)
        preamble = sau.build_preamble(env)
        # Every line must be a well-formed `export KEY=...` shell statement.
        proc = subprocess.run(
            ["bash", "-c", preamble + "true"],
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class ReadSecretTests(unittest.TestCase):
    """read_secret() in isolation, with subprocess.run mocked so no real
    `op` binary is needed. A fake, secret-looking string is put in the
    mocked proc's stderr on every failure path, and every assertion checks
    it never reaches the returned fail_result - proving stderr is never
    surfaced, per the SECRET_UNAVAILABLE hint requirement."""

    FAKE_LEAK = "LEAKED_SECRET_qqq999"

    def _assert_no_leak(self, fail):
        blob = json.dumps(fail)
        self.assertNotIn(self.FAKE_LEAK, blob)

    def test_op_not_found(self):
        with mock.patch.object(sau.subprocess, "run", side_effect=FileNotFoundError()):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(secret)
        self.assertEqual(err["error"]["code"], "SECRET_UNAVAILABLE")
        self._assert_no_leak(err)

    def test_op_times_out(self):
        with mock.patch.object(
            sau.subprocess,
            "run",
            side_effect=sau.subprocess.TimeoutExpired(cmd="op", timeout=30),
        ):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(secret)
        self.assertEqual(err["error"]["code"], "SECRET_UNAVAILABLE")
        self._assert_no_leak(err)

    def test_op_nonzero_exit(self):
        proc = subprocess.CompletedProcess(
            args=["op", "read", "op://vault/item/field"],
            returncode=1,
            stdout=b"",
            stderr=f"isolated error containing {self.FAKE_LEAK}".encode(),
        )
        with mock.patch.object(sau.subprocess, "run", return_value=proc):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(secret)
        self.assertEqual(err["error"]["code"], "SECRET_UNAVAILABLE")
        self._assert_no_leak(err)

    def test_op_empty_stdout(self):
        proc = subprocess.CompletedProcess(
            args=["op", "read", "op://vault/item/field"],
            returncode=0,
            stdout=b"",
            stderr=b"",
        )
        with mock.patch.object(sau.subprocess, "run", return_value=proc):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(secret)
        self.assertEqual(err["error"]["code"], "SECRET_UNAVAILABLE")

    def test_op_success_strips_trailing_newline(self):
        proc = subprocess.CompletedProcess(
            args=["op", "read", "op://vault/item/field"],
            returncode=0,
            stdout=b"re_fakeApiKeyValue123\n",
            stderr=b"",
        )
        with mock.patch.object(sau.subprocess, "run", return_value=proc):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(err)
        self.assertEqual(secret, "re_fakeApiKeyValue123")

    def test_op_oversized_value_rejected_without_echo(self):
        # Bounds what `op read` can hand back before it ever reaches a
        # `<<<` here-string (bash spills those to a temp file past
        # ~64KB, verified empirically) or a config file.
        oversized = "a" * 300
        proc = subprocess.CompletedProcess(
            args=["op", "read", "op://vault/item/field"],
            returncode=0,
            stdout=(oversized + "\n").encode(),
            stderr=b"",
        )
        with mock.patch.object(sau.subprocess, "run", return_value=proc):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(secret)
        self.assertEqual(err["error"]["code"], "SECRET_UNAVAILABLE")
        self.assertNotIn(oversized, json.dumps(err))

    def test_op_value_with_disallowed_characters_rejected_without_echo(self):
        invalid = "re_has a space and $hell/chars"
        proc = subprocess.CompletedProcess(
            args=["op", "read", "op://vault/item/field"],
            returncode=0,
            stdout=(invalid + "\n").encode(),
            stderr=b"",
        )
        with mock.patch.object(sau.subprocess, "run", return_value=proc):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(secret)
        self.assertEqual(err["error"]["code"], "SECRET_UNAVAILABLE")
        self.assertNotIn(invalid, json.dumps(err))

    def test_op_value_at_exactly_256_chars_accepted(self):
        exactly_256 = "a" * 256
        proc = subprocess.CompletedProcess(
            args=["op", "read", "op://vault/item/field"],
            returncode=0,
            stdout=(exactly_256 + "\n").encode(),
            stderr=b"",
        )
        with mock.patch.object(sau.subprocess, "run", return_value=proc):
            secret, err = sau.read_secret("op://vault/item/field")
        self.assertIsNone(err)
        self.assertEqual(secret, exactly_256)


class RunMailSetupSecretHandlingTests(unittest.TestCase):
    """run()'s handling of the secret for action=mail-setup: read_secret()
    is mocked (no real `op`/network), and the real ssh/transport
    subprocess.run call is also mocked so nothing is actually executed.
    Every assertion is about where the secret is allowed to appear."""

    SECRET = "re_super_secret_resend_key"

    def _run_mail_setup(self, **overrides):
        args = make_args(
            action="mail-setup",
            mail_from="server-updates@example.com",
            key_ref="op://vault/item/field",
            **overrides,
        )
        with mock.patch.object(sau, "read_secret", return_value=(self.SECRET, None)):
            with mock.patch.object(sau.subprocess, "run") as run_mock:
                run_mock.return_value = subprocess.CompletedProcess(
                    args=["transport"],
                    returncode=0,
                    stdout=b'{"ok": true, "action": "mail-setup"}\n',
                    stderr=b"",
                )
                result = sau.run(args)
        return result, run_mock

    def test_secret_is_first_line_of_payload(self):
        _, run_mock = self._run_mail_setup()
        payload = run_mock.call_args.kwargs["input"]
        expected_b64 = base64.b64encode(self.SECRET.encode()).decode()
        first_line = payload.decode().splitlines()[0]
        self.assertEqual(first_line, expected_b64)

    def test_secret_never_in_transport_argv(self):
        _, run_mock = self._run_mail_setup()
        argv = run_mock.call_args.args[0]
        for arg in argv:
            self.assertNotIn(self.SECRET, arg)

    def test_secret_never_in_env_preamble(self):
        args = make_args(
            action="mail-setup",
            mail_from="server-updates@example.com",
            key_ref="op://vault/item/field",
        )
        env = sau.build_env(args)
        preamble = sau.build_preamble(env)
        self.assertNotIn(self.SECRET, json.dumps(env))
        self.assertNotIn(self.SECRET, preamble)

    def test_secret_never_in_result_json(self):
        result, _ = self._run_mail_setup()
        self.assertNotIn(self.SECRET, json.dumps(result))

    def test_read_secret_not_called_for_other_actions(self):
        args = make_args(action="check")
        with mock.patch.object(sau, "read_secret") as read_mock:
            with mock.patch.object(sau.subprocess, "run") as run_mock:
                run_mock.return_value = subprocess.CompletedProcess(
                    args=["transport"], returncode=0, stdout=b'{"ok": true}\n', stderr=b""
                )
                sau.run(args)
        read_mock.assert_not_called()

    def test_secret_unavailable_short_circuits_before_transport(self):
        args = make_args(
            action="mail-setup",
            mail_from="server-updates@example.com",
            key_ref="op://vault/item/field",
        )
        fail = sau.fail_result("SECRET_UNAVAILABLE", "nope", "")
        with mock.patch.object(sau, "read_secret", return_value=(None, fail)):
            with mock.patch.object(sau.subprocess, "run") as run_mock:
                result = sau.run(args)
        run_mock.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "SECRET_UNAVAILABLE")


class RunTelegramSetupSecretHandlingTests(unittest.TestCase):
    """Mirrors RunMailSetupSecretHandlingTests for action=telegram-setup:
    read_secret() and the transport subprocess are both mocked, and every
    assertion is about where the bot token is allowed to appear."""

    TOKEN = "123456789:AAfakeFakeFakeFakeFakeFakeFakeFak"

    def _run_telegram_setup(self, **overrides):
        args = make_args(
            action="telegram-setup",
            chat_id="-1001234567890",
            token_ref="op://vault/item/field",
            **overrides,
        )
        with mock.patch.object(sau, "read_secret", return_value=(self.TOKEN, None)) as read_mock:
            with mock.patch.object(sau.subprocess, "run") as run_mock:
                run_mock.return_value = subprocess.CompletedProcess(
                    args=["transport"],
                    returncode=0,
                    stdout=b'{"ok": true, "action": "telegram-setup"}\n',
                    stderr=b"",
                )
                result = sau.run(args)
        return result, run_mock, read_mock

    def test_read_secret_called_with_telegram_shape(self):
        _, _, read_mock = self._run_telegram_setup()
        read_mock.assert_called_once_with(
            "op://vault/item/field",
            shape_re=sau.TELEGRAM_TOKEN_RE,
            shape_hint=sau.TELEGRAM_TOKEN_HINT,
            label="bot token",
            flag="--token-ref",
        )

    def test_token_is_first_line_of_payload(self):
        _, run_mock, _ = self._run_telegram_setup()
        payload = run_mock.call_args.kwargs["input"]
        expected_b64 = base64.b64encode(self.TOKEN.encode()).decode()
        first_line = payload.decode().splitlines()[0]
        self.assertEqual(first_line, expected_b64)

    def _run_telegram_setup_with_chat_id(self, chat_id):
        args = make_args(action="telegram-setup", chat_id=chat_id, token_ref="op://vault/item/field")
        with mock.patch.object(sau, "read_secret", return_value=(self.TOKEN, None)) as read_mock:
            with mock.patch.object(sau.subprocess, "run") as run_mock:
                result = sau.run(args)
        return result, run_mock, read_mock

    def test_run_returns_single_bad_args_for_oversized_chat_id(self):
        # validate_args() must reject this before read_secret()/the
        # transport subprocess are ever reached - op read_secret is
        # mocked here only to prove it is NOT called, not because this
        # path needs it.
        result, run_mock, read_mock = self._run_telegram_setup_with_chat_id("1" * 4301)
        self.assertEqual(result["error"]["code"], "BAD_ARGS")
        read_mock.assert_not_called()
        run_mock.assert_not_called()

    def test_run_returns_single_bad_args_for_seventeen_digit_chat_id(self):
        result, run_mock, read_mock = self._run_telegram_setup_with_chat_id("1" * 17)
        self.assertEqual(result["error"]["code"], "BAD_ARGS")
        read_mock.assert_not_called()
        run_mock.assert_not_called()

    def test_run_converts_a_stray_value_error_to_bad_args(self):
        # Defense in depth, independent of the chat-id regex fix above:
        # run() must never let ANY bare ValueError from validate_args()
        # escape as an uncaught traceback, regardless of which validator
        # happens to raise it, now or in a future change.
        args = make_args(action="telegram-setup", chat_id="-1001234567890", token_ref="op://vault/item/field")
        with mock.patch.object(sau, "validate_args", side_effect=ValueError("boom")):
            result = sau.run(args)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_token_never_in_transport_argv(self):
        _, run_mock, _ = self._run_telegram_setup()
        argv = run_mock.call_args.args[0]
        for arg in argv:
            self.assertNotIn(self.TOKEN, arg)

    def test_token_never_in_env_preamble(self):
        args = make_args(
            action="telegram-setup",
            chat_id="-1001234567890",
            token_ref="op://vault/item/field",
        )
        env = sau.build_env(args)
        preamble = sau.build_preamble(env)
        self.assertNotIn(self.TOKEN, json.dumps(env))
        self.assertNotIn(self.TOKEN, preamble)

    def test_token_never_in_result_json(self):
        result, _, _ = self._run_telegram_setup()
        self.assertNotIn(self.TOKEN, json.dumps(result))

    def test_token_unavailable_short_circuits_before_transport(self):
        args = make_args(
            action="telegram-setup",
            chat_id="-1001234567890",
            token_ref="op://vault/item/field",
        )
        fail = sau.fail_result("SECRET_UNAVAILABLE", "nope", "")
        with mock.patch.object(sau, "read_secret", return_value=(None, fail)):
            with mock.patch.object(sau.subprocess, "run") as run_mock:
                result = sau.run(args)
        run_mock.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "SECRET_UNAVAILABLE")


class ResultParsingTests(unittest.TestCase):
    def test_parses_trailing_json_line(self):
        out = b'some log line\n{"ok": true, "action": "check"}\n'
        result = sau.parse_result(out)
        self.assertEqual(result["ok"], True)

    def test_junk_before_json_is_ignored(self):
        out = b"noise\nmore noise\n{\"ok\": false, \"error\": {\"code\": \"X\"}}\n"
        result = sau.parse_result(out)
        self.assertEqual(result["error"]["code"], "X")

    def test_no_json_returns_none(self):
        out = b"nothing but logs\nmore logs\n"
        self.assertIsNone(sau.parse_result(out))

    def test_classify_hostkey_failure(self):
        result = sau.classify_failure(255, b"Host key verification failed.\n")
        self.assertEqual(result["error"]["code"], "HOSTKEY_UNKNOWN")

    def test_classify_generic_ssh_failure(self):
        result = sau.classify_failure(255, b"ssh: connect to host example.com port 22: Connection refused\n")
        self.assertEqual(result["error"]["code"], "SSH_FAILED")

    def test_timeout_reported_as_ssh_failed(self):
        args = make_args(transport_cmd="sleep 5")
        with mock.patch.object(
            sau.subprocess,
            "run",
            side_effect=sau.subprocess.TimeoutExpired(cmd="sleep 5", timeout=1),
        ):
            result = sau.run(args)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "SSH_FAILED")


class BadArgsEndToEndTests(unittest.TestCase):
    def test_bad_target_short_circuits_before_connecting(self):
        args = make_args(target="-oProxyCommand=evil")
        with mock.patch.object(sau.subprocess, "run") as run_mock:
            result = sau.run(args)
        run_mock.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")


class _SandboxRenderingMixin:
    """Shared sandbox fixture for tests that run the real remote agent
    locally via --transport-cmd "bash -s" under a sandboxed SAU_ROOT. Mixed
    into unittest.TestCase subclasses rather than subclassed directly, so
    each OS-specific test class gets its own independent test collection
    instead of re-running another class's tests under a new name."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name)
        (self.sandbox / "etc").mkdir(parents=True)
        (self.sandbox / "var").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_os_release(self, version_id, codename, os_id="ubuntu"):
        (self.sandbox / "etc" / "os-release").write_text(
            f'ID={os_id}\nVERSION_ID="{version_id}"\nVERSION_CODENAME={codename}\n'
        )

    def _write_apt_source(self, name, content):
        sources_dir = self.sandbox / "etc" / "apt" / "sources.list.d"
        sources_dir.mkdir(parents=True, exist_ok=True)
        (sources_dir / name).write_text(content)

    def _run_check(self, **profile_overrides):
        args = make_args(
            action="check", transport_cmd="bash -s", **profile_overrides
        )
        # Sandboxing to self.sandbox is an explicit, in-process-only test
        # hook (run()'s `_test_env_overrides`) - never read from this
        # process's own os.environ by production code. See
        # TestOnlySmtpOverrideUnreachableTests for the regression this
        # guards against.
        return sau.run(
            args, _test_env_overrides={"SAU_TEST_MODE": "1", "SAU_ROOT": str(self.sandbox)}
        )


class RenderingIntegrationTests(_SandboxRenderingMixin, unittest.TestCase):
    """Runs the real remote agent locally via --transport-cmd "bash -s"."""

    def test_default_profile_rendering(self):
        self._write_os_release("22.04", "jammy")
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        files_by_path = {f["path"]: f for f in result["files"]}
        self.assertEqual(len(files_by_path), 2)  # only the two always-managed files
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertIn('Automatic-Reboot "false"', content_52)
        self.assertNotIn("Allowed-Origins", content_52)
        self.assertNotIn("Mail", content_52)

    def test_full_options_profile_rendering(self):
        self._write_os_release("24.04", "noble")
        result = self._run_check(
            include_updates=True,
            reboot="03:30",
            reboot_with_users=True,
            mail="admin@example.com",
            mail_report="always",
            blacklist=["foo$", "bar$"],
            upgrade_time="04:00",
            needrestart="auto",
            dl_limit="512",
        )
        self.assertTrue(result["ok"], result)
        by_suffix = {}
        for f in result["files"]:
            by_suffix[f["path"].rsplit("/", 1)[-1]] = f["content"]

        self.assertIn('Automatic-Reboot "true"', by_suffix["52unattended-upgrades-local"])
        self.assertIn('Automatic-Reboot-Time "03:30"', by_suffix["52unattended-upgrades-local"])
        self.assertIn('Automatic-Reboot-WithUsers "true"', by_suffix["52unattended-upgrades-local"])
        self.assertIn("-updates", by_suffix["52unattended-upgrades-local"])
        self.assertIn('Mail "admin@example.com"', by_suffix["52unattended-upgrades-local"])
        self.assertIn('MailReport "always"', by_suffix["52unattended-upgrades-local"])
        self.assertIn('Package-Blacklist:: "foo$"', by_suffix["52unattended-upgrades-local"])
        self.assertIn('Package-Blacklist:: "bar$"', by_suffix["52unattended-upgrades-local"])
        self.assertIn('Dl-Limit "512"', by_suffix["52unattended-upgrades-local"])

        self.assertIn("override.conf", by_suffix)
        self.assertIn("OnCalendar=*-*-* 04:00:00", by_suffix["override.conf"])

        self.assertIn("50-server-auto-upgrade.conf", by_suffix)
        self.assertIn("'a'", by_suffix["50-server-auto-upgrade.conf"])

    def test_needrestart_not_rendered_on_jammy(self):
        self._write_os_release("22.04", "jammy")
        result = self._run_check(needrestart="list")
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)

    def test_unsupported_os_fails_closed(self):
        # Debian, Raspbian and Fedora 42-44 are all supported now (see
        # DebianOriginsTests/RaspbianOriginsTests/FedoraOriginsTests below) -
        # a wholly unrelated distribution is the genuinely unsupported case
        # here.
        self.sandbox.joinpath("etc", "os-release").write_text(
            "ID=rhel\nVERSION_ID=\"9\"\nVERSION_CODENAME=\n"
        )
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

    def test_old_fedora_version_rejected_even_with_allow_eol(self):
        # Fedora 40 and below default to dnf4's dnf-automatic, a different
        # package/config/unit this plugin does not bridge to - see
        # check_os_supported()'s own comment for why this has no
        # --allow-eol escape hatch at all, unlike Fedora 41 itself (see
        # FedoraOriginsTests.test_fedora_41_requires_allow_eol_flag) or
        # Ubuntu 20.04/Debian 11/RPi OS bullseye.
        self.sandbox.joinpath("etc", "os-release").write_text(
            'ID=fedora\nVERSION_ID="40"\nVERSION_CODENAME=\n'
        )
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

        result = self._run_check(allow_eol=True)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

    def test_eol_requires_allow_eol_flag(self):
        self._write_os_release("20.04", "focal")
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

        result = self._run_check(allow_eol=True)
        self.assertTrue(result["ok"], result)

    def test_eol_allowed_emits_warning(self):
        self._write_os_release("20.04", "focal")
        result = self._run_check(allow_eol=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(
            any("EOL" in w and "Pro" in w for w in result["warnings"]),
            result["warnings"],
        )

    def test_check_makes_no_writes(self):
        self._write_os_release("22.04", "jammy")
        apt_dir = self.sandbox / "etc" / "apt" / "apt.conf.d"
        apt_dir.mkdir(parents=True)
        before = sorted(apt_dir.iterdir())
        self._run_check()
        after = sorted(apt_dir.iterdir())
        self.assertEqual(before, after)


class DebianOriginsTests(_SandboxRenderingMixin, unittest.TestCase):
    """Debian (ID=debian) OS detection and the Origins-Pattern content
    render_52_origins() renders for it in sau-agent.sh."""

    def test_bookworm_supported_default_profile(self):
        self._write_os_release("12", "bookworm", os_id="debian")
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["os"]["id"], "debian")
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertIn(
            'Origins-Pattern:: "origin=Debian,codename=${distro_codename},label=Debian-Security"',
            content_52,
        )
        self.assertIn(
            'Origins-Pattern:: "origin=Debian,codename=${distro_codename}-security,label=Debian-Security"',
            content_52,
        )
        self.assertNotIn("Raspberry Pi Foundation", content_52)
        self.assertNotIn("-updates", content_52)

    def test_trixie_supported(self):
        self._write_os_release("13", "trixie", os_id="debian")
        result = self._run_check()
        self.assertTrue(result["ok"], result)

    def test_include_updates_adds_updates_origin(self):
        self._write_os_release("12", "bookworm", os_id="debian")
        result = self._run_check(include_updates=True)
        self.assertTrue(result["ok"], result)
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertIn(
            'Origins-Pattern:: "origin=Debian,codename=${distro_codename}-updates"', content_52
        )

    def test_needrestart_never_rendered_even_on_a_version_where_ubuntu_would(self):
        # Debian's VERSION_ID ("12") never collides with Ubuntu's ("24.04"),
        # but render_needrestart() also gates explicitly on OS_ID=ubuntu -
        # this pins that down directly rather than relying on the numeric
        # non-collision alone.
        self._write_os_release("12", "bookworm", os_id="debian")
        result = self._run_check(needrestart="list")
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)

    def test_bullseye_requires_allow_eol_flag(self):
        self._write_os_release("11", "bullseye", os_id="debian")
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

        result = self._run_check(allow_eol=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(any("EOL" in w for w in result["warnings"]), result["warnings"])

    def test_unsupported_debian_version_fails_closed(self):
        self._write_os_release("10", "buster", os_id="debian")
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

    def test_raspios_64bit_detected_via_raspberrypi_apt_source(self):
        # The 64-bit, Debian-based flavour of Raspberry Pi OS reports
        # ID=debian like any other Debian install; it is told apart only by
        # an extra apt source for archive.raspberrypi.com.
        self._write_os_release("12", "bookworm", os_id="debian")
        self._write_apt_source(
            "raspi.list", "deb http://archive.raspberrypi.com/debian/ bookworm main\n"
        )
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertIn(
            'Origins-Pattern:: "origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation"',
            content_52,
        )
        # Still a plain Debian security setup underneath, not a raspbian one.
        self.assertIn("label=Debian-Security", content_52)
        self.assertNotIn("label=Raspbian", content_52)

    def test_raspios_64bit_detected_via_deb822_sources_file(self):
        # Debian 13/trixie moved to the deb822 .sources format; the legacy
        # .list format still works everywhere, but detection must not
        # silently miss the newer one.
        self._write_os_release("13", "trixie", os_id="debian")
        self._write_apt_source(
            "raspi.sources",
            "Types: deb\nURIs: http://archive.raspberrypi.com/debian/\nSuites: trixie\nComponents: main\n",
        )
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertIn("Raspberry Pi Foundation", content_52)

    def test_plain_debian_without_rpi_source_has_no_rpi_foundation_origin(self):
        self._write_os_release("12", "bookworm", os_id="debian")
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertNotIn("Raspberry Pi Foundation", content_52)

    def test_raspios_64bit_bullseye_requires_allow_eol_flag(self):
        # The 64-bit RPi OS flavour's EOL gating is driven by OS_ID=debian
        # (same as plain Debian) - this pins that down specifically for the
        # bullseye version alongside an archive.raspberrypi.org apt source,
        # not just plain Debian bullseye above.
        self._write_os_release("11", "bullseye", os_id="debian")
        self._write_apt_source(
            "raspi.list", "deb http://archive.raspberrypi.org/debian/ bullseye main\n"
        )
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

        result = self._run_check(allow_eol=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(any("EOL" in w for w in result["warnings"]), result["warnings"])
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertIn("Raspberry Pi Foundation", content_52)


class RaspbianOriginsTests(_SandboxRenderingMixin, unittest.TestCase):
    """Raspbian (ID=raspbian, the 32-bit Raspberry Pi OS flavour): its own
    Origins-Pattern (no separate "-security" suite exists, unlike Debian
    proper) and its --include-updates no-op warning."""

    def test_bookworm_supported_default_profile(self):
        self._write_os_release("12", "bookworm", os_id="raspbian")
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["os"]["id"], "raspbian")
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertIn(
            'Origins-Pattern:: "origin=Raspbian,codename=${distro_codename},label=Raspbian"',
            content_52,
        )
        self.assertIn(
            'Origins-Pattern:: "origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation"',
            content_52,
        )
        self.assertNotIn("label=Debian-Security", content_52)

    def test_trixie_supported(self):
        self._write_os_release("13", "trixie", os_id="raspbian")
        result = self._run_check()
        self.assertTrue(result["ok"], result)

    def test_bullseye_requires_allow_eol_flag(self):
        self._write_os_release("11", "bullseye", os_id="raspbian")
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

        result = self._run_check(allow_eol=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(any("EOL" in w for w in result["warnings"]), result["warnings"])

    def test_include_updates_has_no_additional_origin_but_warns(self):
        self._write_os_release("12", "bookworm", os_id="raspbian")
        baseline = self._run_check()
        self.assertTrue(baseline["ok"], baseline)
        baseline_52 = next(
            f["content"] for f in baseline["files"] if f["path"].endswith("52unattended-upgrades-local")
        )

        result = self._run_check(include_updates=True)
        self.assertTrue(result["ok"], result)
        content_52 = next(
            f["content"] for f in result["files"] if f["path"].endswith("52unattended-upgrades-local")
        )
        self.assertEqual(content_52, baseline_52)
        self.assertTrue(
            any("RASPBIAN_NO_UPDATES_SUITE" in w for w in result["warnings"]), result["warnings"]
        )

    def test_needrestart_never_rendered(self):
        self._write_os_release("12", "bookworm", os_id="raspbian")
        result = self._run_check(needrestart="list")
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)


class _FedoraSandboxRenderingMixin(_SandboxRenderingMixin):
    """_SandboxRenderingMixin's own _run_check() inherits this *test
    process's* own ambient PATH unmodified - harmless for the apt-side
    test classes above on a machine with no apt tooling installed at all,
    but this control machine is itself a real Fedora host with a real,
    configured dnf5 stack (confirmed: `dnf5daemon-server` running) - so
    run_verification()'s dnf branch (v_dryrun() in particular, which runs
    `dnf5 automatic --no-installupdates --no-downloadupdates` and refreshes
    real repo metadata over the network) would otherwise execute for real
    and make this suite slow, network-dependent and non-deterministic.
    Overrides PATH, via the same in-process-only `_test_env_overrides`
    hook, to a stub directory built from the same binary allowlist
    RegexValidationWithoutPython3Tests/NeedrestartPresenceTests already use
    elsewhere in this file - it never includes dnf5/rpm/journalctl, so
    every dnf-specific check gracefully reports "not available" (every
    caller already handles that path, see v_dryrun()'s/v_reboot()'s own
    `command -v` guards) instead of running for real."""

    def setUp(self):
        super().setUp()
        self._stub_dir = tempfile.mkdtemp(prefix="sau-fedora-sandbox-")
        for name in _BINARIES_WITHOUT_PYTHON3:
            src = shutil.which(name)
            if src:
                try:
                    os.symlink(src, os.path.join(self._stub_dir, name))
                except OSError:
                    pass

    def tearDown(self):
        shutil.rmtree(self._stub_dir, ignore_errors=True)
        super().tearDown()

    def _run_check(self, **profile_overrides):
        args = make_args(action="check", transport_cmd="bash -s", **profile_overrides)
        return sau.run(
            args,
            _test_env_overrides={
                "SAU_TEST_MODE": "1",
                "SAU_ROOT": str(self.sandbox),
                "PATH": self._stub_dir,
            },
        )


class FedoraOriginsTests(_FedoraSandboxRenderingMixin, unittest.TestCase):
    """Fedora (ID=fedora, dnf5/dnf5-plugin-automatic backend): OS version
    gating and the /etc/dnf/automatic.conf content render_dnf_automatic()
    renders - the dnf5 analogue of DebianOriginsTests/RaspbianOriginsTests
    above. Every mapping asserted here is cited against dnf5's own real,
    fetched source/template in render_dnf_automatic()'s own comment."""

    def _automatic_conf(self, result):
        # The owned config is /etc/dnf/automatic.conf itself, never a
        # conf.d drop-in - see DNF_AUTOMATIC_CONF's own comment in
        # setup_paths() for how a conf.d drop-in was tried first and
        # found, live, to be silently ignored by dnf5's own automatic
        # plugin entirely (apply_updates/download_updates/emit_via/
        # command_email all had no effect from there; the exact same
        # content written to /etc/dnf/automatic.conf took effect
        # immediately).
        return next(
            f["content"] for f in result["files"]
            if f["path"].endswith("/etc/dnf/automatic.conf")
        )

    def test_supported_versions(self):
        for version in ("42", "43", "44"):
            self._write_os_release(version, "", os_id="fedora")
            result = self._run_check()
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["os"]["id"], "fedora")

    def test_unsupported_version_fails_closed(self):
        self._write_os_release("45", "", os_id="fedora")
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

    def test_fedora_41_requires_allow_eol_flag(self):
        # Fedora 41 already defaults to dnf5/dnf5-plugin-automatic (the
        # SwitchToDnf5 Change), so it is supported like any EOL release
        # elsewhere in this plugin: rejected without --allow-eol, accepted
        # (with a warning) with it - never a hard, unconditional rejection
        # the way Fedora 40 and below are.
        self._write_os_release("41", "", os_id="fedora")
        result = self._run_check()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_OS")

        result = self._run_check(allow_eol=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(any("EOL" in w for w in result["warnings"]), result["warnings"])

    def test_default_profile_is_security_only_with_no_reboot_or_mail(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        # Only the one always-rendered file on a default profile - the dnf
        # analogue of RenderingIntegrationTests' own "only the two
        # always-managed files" assertion for apt.
        self.assertEqual(len(result["files"]), 1)
        content = self._automatic_conf(result)
        self.assertIn("upgrade_type = security", content)
        self.assertIn("apply_updates = yes", content)
        self.assertIn("download_updates = yes", content)
        self.assertIn("reboot = never", content)
        self.assertNotIn("reboot_command", content)
        self.assertIn("emit_via = stdio", content)
        self.assertNotIn("command_email", content)
        self.assertNotIn("[base]", content)

    def test_include_updates_sets_default_upgrade_type(self):
        self._write_os_release("43", "", os_id="fedora")
        result = self._run_check(include_updates=True)
        self.assertTrue(result["ok"], result)
        content = self._automatic_conf(result)
        self.assertIn("upgrade_type = default", content)

    def test_reboot_time_without_users_guards_with_who_check(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check(reboot="03:30")
        self.assertTrue(result["ok"], result)
        content = self._automatic_conf(result)
        self.assertIn("reboot = when-needed", content)
        self.assertIn("who | grep -q .", content)
        self.assertIn("shutdown -r 03:30", content)

    def test_reboot_with_users_skips_who_check(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check(reboot="03:30", reboot_with_users=True)
        self.assertTrue(result["ok"], result)
        content = self._automatic_conf(result)
        self.assertIn("reboot_command", content)
        self.assertNotIn("who | grep", content)
        self.assertIn("shutdown -r 03:30", content)

    def test_mail_enables_command_email_emitter_and_relay_script(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check(mail="admin@example.com")
        self.assertTrue(result["ok"], result)
        content = self._automatic_conf(result)
        self.assertIn("emit_via = stdio,command_email", content)
        self.assertIn("email_to = admin@example.com", content)
        self.assertIn("[command_email]", content)
        relay = next(
            f for f in result["files"] if f["path"].endswith("dnf-mail-relay.sh")
        )
        self.assertIn("msmtp -t", relay["content"])
        self.assertIn(relay["path"], content)

    def test_emit_no_updates_is_rendered_explicitly_for_every_mail_report_mode(self):
        # Regression for: an earlier revision only ever echoed
        # emit_no_updates for "always", leaving on-change/only-on-error
        # with no `emit_no_updates` line in this plugin's own rendered
        # content at all. Since this plugin's own drop-in loads LAST
        # (see setup_paths()'s own comment), that meant an admin's own
        # earlier file setting `emit_no_updates = yes` for some other
        # reason stayed the EFFECTIVE value under on-change/only-on-error
        # too, since nothing in OUR file ever overrode it - and
        # v_dnf_config()'s own comparison, which only checks keys this
        # plugin's own content mentions, could never even detect that.
        for mode, expected in (("on-change", "no"), ("only-on-error", "no"), ("always", "yes")):
            self._write_os_release("42", "", os_id="fedora")
            result = self._run_check(mail="admin@example.com", mail_report=mode)
            self.assertTrue(result["ok"], result)
            content = self._automatic_conf(result)
            self.assertIn(f"emit_no_updates = {expected}", content, f"mode={mode}")

    def _relay_script_content(self, mail="admin@example.com"):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check(mail=mail)
        self.assertTrue(result["ok"], result)
        return next(f["content"] for f in result["files"] if f["path"].endswith("dnf-mail-relay.sh"))

    def _run_relay_script(self, subject, body, report_mode, stub_dir):
        # The real script invokes /usr/bin/msmtp by its absolute path
        # (deliberately, see render_dnf_mail_relay()'s own comment on why
        # it is never resolved through PATH), so it cannot be stubbed via
        # PATH. This dev host has no /usr/bin/msmtp at all, which is used
        # as the signal instead: only-on-error suppressing the send exits
        # 0 before ever reaching that line, while actually attempting to
        # send fails with "No such file or directory" (bash reports exit
        # 127 under `set -o pipefail`) - so the two outcomes are still
        # cleanly distinguishable without a real or stubbed msmtp.
        self.assertFalse(os.path.exists("/usr/bin/msmtp"), "this test assumes no real msmtp is installed")
        script_path = os.path.join(stub_dir, "dnf-mail-relay.sh")
        with open(script_path, "w") as f:
            f.write(self._relay_script_content())
        os.chmod(script_path, 0o755)
        return subprocess.run(
            [shutil.which("bash") or "/bin/bash", script_path, "root", subject, "admin@example.com", report_mode],
            input=body.encode(),
            capture_output=True,
            timeout=10,
        )

    def test_mail_report_only_on_error_reads_subject_not_body(self):
        # dnf5automatic's own short_message() failure sentence
        # ("Failed to install upgrades.", etc.) is bound to {subject},
        # never {body} - verified live against a real dnf5 download/
        # checksum failure (see dnf-mail-relay.sh's own comment and
        # FedoraIntegrationTests.test_mail_report_only_on_error_sends_on_real_dnf5_failure).
        # A real failure's BODY only ever contains the transaction/
        # download report, never that sentence, so an only-on-error
        # check keyed on BODY can never fire for the failures it exists
        # to report.
        with tempfile.TemporaryDirectory() as stub_dir:
            # A real failure: SUBJECT carries the sentence, BODY (the
            # transaction/download report) never does.
            proc = self._run_relay_script(
                "[host] dnf5-automatic: Failed to install upgrades.",
                "Resolved transaction:\n...\nDownloading packages:\n  Error downloading: foo\n",
                "only-on-error",
                stub_dir,
            )
            self.assertNotEqual(
                proc.returncode, 0,
                "a real failure's SUBJECT must still trigger only-on-error (expected an attempted "
                "send to fail against this host's missing /usr/bin/msmtp), even though BODY never "
                "contains the failure sentence",
            )

        with tempfile.TemporaryDirectory() as stub_dir:
            # A real success: neither SUBJECT nor BODY shows a failure -
            # only-on-error must still suppress the send (exit 0, never
            # reaching the missing /usr/bin/msmtp at all).
            proc = self._run_relay_script(
                "[host] dnf5-automatic: 3 new upgrades have been installed.",
                "Resolved transaction:\n...\nDownloading packages:\n  Downloaded: foo\n",
                "only-on-error",
                stub_dir,
            )
            self.assertEqual(proc.returncode, 0, "a successful run must never send under only-on-error")

    def test_no_mail_omits_relay_script_entirely(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        paths = {f["path"] for f in result["files"]}
        self.assertFalse(any(p.endswith("dnf-mail-relay.sh") for p in paths))

    def test_dl_limit_sets_throttle(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check(dl_limit="512")
        self.assertTrue(result["ok"], result)
        content = self._automatic_conf(result)
        self.assertIn("[base]", content)
        self.assertIn("throttle = 512k", content)

    def test_blacklist_warns_and_is_never_applied(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check(blacklist=["foo$", "bar$"])
        self.assertTrue(result["ok"], result)
        content = self._automatic_conf(result)
        self.assertNotIn("foo$", content)
        self.assertNotIn("excludepkgs", content)
        self.assertTrue(
            any("BLACKLIST_UNSUPPORTED_ON_FEDORA" in w for w in result["warnings"]),
            result["warnings"],
        )

    def test_upgrade_time_writes_dnf5_automatic_timer_override(self):
        self._write_os_release("42", "", os_id="fedora")
        result = self._run_check(upgrade_time="04:00")
        self.assertTrue(result["ok"], result)
        override = next(
            f for f in result["files"]
            if f["path"].endswith("/dnf5-automatic.timer.d/override.conf")
        )
        self.assertIn("OnCalendar=*-*-* 04:00:00", override["content"])

    def test_check_makes_no_writes(self):
        self._write_os_release("42", "", os_id="fedora")
        dnf_dir = self.sandbox / "etc" / "dnf"
        dnf_dir.mkdir(parents=True)
        before = sorted(dnf_dir.iterdir())
        self._run_check()
        after = sorted(dnf_dir.iterdir())
        self.assertEqual(before, after)


class FedoraConfigVerificationPrivilegeTests(_FedoraSandboxRenderingMixin, unittest.TestCase):
    """check/status never call check_privilege() (see main()'s own case
    statement in sau-agent.sh) - by design, since both must stay read-only
    and keep working for a caller with no sudo access at all. Regression
    coverage for the real-world consequence of that design: an admin who
    hardens this plugin's own /etc/dnf/automatic.conf to 0600 root:root
    (exactly the kind of override check/status exist to detect) must not
    have that override silently dropped from the comparison - see
    dnf_conf_chain_read()'s own comment in sau-agent.sh for the bug this
    replaced (an earlier revision's `cat ... || true` swallowed the read
    failure and compared an incomplete chain as if it were complete)."""

    def _write_sudo_stub(self, succeeds):
        """Overwrites the mixin's own symlinked real /usr/bin/sudo (see
        _FedoraSandboxRenderingMixin.setUp()) with a deterministic fake:
        whether this test machine's real sudo would accept `-n`
        passwordlessly is itself environment-dependent, exactly what this
        test must not rely on either way. `succeeds=True` grants itself
        read access to every path it is given (as the file's own owner,
        which chmod is still allowed to regardless of the file's current
        mode bits, unlike a real `cat`, which the kernel's own permission
        check blocks) before catting it - simulating what a real,
        correctly-configured NOPASSWD sudoer would achieve for this
        plugin's own documented non-root prerequisite. `succeeds=False`
        always fails, simulating no passwordless sudo configured at all."""
        path = os.path.join(self._stub_dir, "sudo")
        try:
            os.remove(path)
        except OSError:
            pass
        if succeeds:
            # Invoked as `sudo -n cat <path>...` (dnf_conf_chain_read()'s
            # own fallback_sudo_n array) - $1=-n, $2=cat, the rest are
            # the paths to read.
            script = (
                "#!/bin/sh\n"
                "shift 2\n"
                'for f in "$@"; do chmod u+r "$f" 2>/dev/null; cat "$f"; done\n'
            )
        else:
            script = "#!/bin/sh\nexit 1\n"
        with open(path, "w") as f:
            f.write(script)
        os.chmod(path, 0o755)

    def _hardened_automatic_conf(self):
        """Renders the real /etc/dnf/automatic.conf content for a default
        profile, writes that exact content to the sandbox at its real
        path, and hardens it so a plain, unprivileged `cat` genuinely
        fails - mirroring an admin who locks this plugin's own output
        down after apply, the same scenario
        FedoraIntegrationTests.test_apply_verifies_hardened_config_via_sudo
        covers for real over Docker for the apply/privileged path; this
        class covers the check/status/unprivileged path that test does
        not, entirely in-process.

        0o000, not the real-world 0600 root:root: in production, the file
        is owned by root while the SSH automation account is a different,
        unprivileged user, so 0600 alone already denies it. This test
        process is this file's own OWNER (it just created it), and an
        owner's read bit still applies regardless of the file's group/
        other bits - 0600 would let this same test process read its own
        file right back, defeating the whole point. 0o000 denies even the
        owner, which is the only way to reproduce "this caller's plain
        read fails" without a second, genuinely unprivileged system user."""
        self._write_os_release("42", "", os_id="fedora")
        baseline = self._run_check()
        self.assertTrue(baseline["ok"], baseline)
        content = next(
            f["content"] for f in baseline["files"]
            if f["path"].endswith("/etc/dnf/automatic.conf")
        )
        conf_path = self.sandbox / "etc" / "dnf" / "automatic.conf"
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        conf_path.write_text(content)
        os.chmod(conf_path, 0o000)
        return content

    def test_hardened_config_verified_via_sudo_fallback_when_available(self):
        self._hardened_automatic_conf()
        self._write_sudo_stub(succeeds=True)
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["verify"]["apt_config_unreadable"], result["verify"])
        self.assertEqual(result["verify"]["apt_config_missing"], [])

    def test_hardened_config_without_sudo_reports_explicit_unreadable(self):
        self._hardened_automatic_conf()
        self._write_sudo_stub(succeeds=False)
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["verify"]["apt_config_unreadable"], result["verify"])
        # Never a false "no mismatch" reported from comparing an
        # incomplete/empty chain as though it were the real thing.
        self.assertEqual(result["verify"]["apt_config_missing"], [])

    def test_world_readable_config_mismatch_still_detected(self):
        # Baseline/regression: dnf_conf_chain_read()'s own direct-read
        # path (no sudo involved at all, the ordinary unhardened case)
        # must still catch a real divergence - no existing unit test
        # actually exercised this comparison with a real on-disk file
        # before this class, since every other FedoraOriginsTests check
        # runs against a sandbox with no pre-existing /etc/dnf/
        # automatic.conf at all (chain_files is always empty there).
        self._write_os_release("42", "", os_id="fedora")
        conf_path = self.sandbox / "etc" / "dnf" / "automatic.conf"
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        conf_path.write_text("[commands]\nupgrade_type = default\n")
        result = self._run_check()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["verify"]["apt_config_unreadable"], result["verify"])
        self.assertTrue(result["verify"]["apt_config_missing"], result["verify"])


class RemoteAgentDirectTests(unittest.TestCase):
    """Invokes sau-agent.sh directly (bypassing the Python CLI entirely) to
    prove the remote side revalidates independently of the local CLI, as it
    must since it can be fed a hand-built SAU_BLACKLIST_B64 by anything that
    can reach it over `bash -s`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name)
        (self.sandbox / "etc").mkdir(parents=True)
        (self.sandbox / "var").mkdir(parents=True)
        (self.sandbox / "etc" / "os-release").write_text(
            'ID=ubuntu\nVERSION_ID="22.04"\nVERSION_CODENAME=jammy\n'
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _run_agent(self, extra_env):
        env = dict(os.environ)
        env.update(
            {
                "SAU_ACTION": "check",
                "SAU_TEST_MODE": "1",
                "SAU_ROOT": str(self.sandbox),
            }
        )
        env.update(extra_env)
        proc = subprocess.run(
            ["bash", str(sau.AGENT_PATH)],
            input=b"",
            env=env,
            capture_output=True,
            timeout=30,
        )
        return sau.parse_result(proc.stdout), proc

    def test_double_quote_injection_rejected_remotely(self):
        payload = base64.b64encode(
            b'x"; Unattended-Upgrade::Mail "evil@example.com'
        ).decode()
        result, proc = self._run_agent({"SAU_BLACKLIST_B64": payload})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_backslash_rejected_remotely(self):
        payload = base64.b64encode(rb"foo\$").decode()
        result, proc = self._run_agent({"SAU_BLACKLIST_B64": payload})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_control_character_rejected_remotely(self):
        payload = base64.b64encode(b"foo\tbar").decode()
        result, proc = self._run_agent({"SAU_BLACKLIST_B64": payload})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_benign_entry_accepted_remotely(self):
        payload = base64.b64encode(b"foo$").decode()
        result, proc = self._run_agent({"SAU_BLACKLIST_B64": payload})
        self.assertIsNotNone(result, proc.stderr)
        self.assertTrue(result["ok"], result)

    def test_invalid_telegram_chat_id_rejected_remotely(self):
        result, proc = self._run_agent({"SAU_TG_CHAT_ID": "not-a-chat-id"})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_valid_telegram_chat_id_accepted_remotely(self):
        result, proc = self._run_agent({"SAU_TG_CHAT_ID": "-1001234567890"})
        self.assertIsNotNone(result, proc.stderr)
        self.assertTrue(result["ok"], result)

    def test_zero_telegram_chat_id_rejected_remotely(self):
        # The agent re-validates the chat id independently of the local
        # CLI - same bounds, same rejection of "0"/leading zeros.
        result, proc = self._run_agent({"SAU_TG_CHAT_ID": "0"})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_out_of_range_telegram_chat_id_rejected_remotely(self):
        result, proc = self._run_agent({"SAU_TG_CHAT_ID": "-1000000000000"})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_seventeen_digit_telegram_chat_id_rejected_remotely(self):
        # Rejected by TELEGRAM_CHAT_ID_RE's own digit-count cap before it
        # ever reaches telegram_chat_id_in_range()'s arithmetic
        # comparisons - the bash equivalent of the Python-side
        # int()-on-an-oversized-string risk.
        result, proc = self._run_agent({"SAU_TG_CHAT_ID": "1" * 17})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_huge_telegram_chat_id_rejected_remotely_without_crashing(self):
        result, proc = self._run_agent({"SAU_TG_CHAT_ID": "1" * 4301})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_invalid_telegram_report_rejected_remotely(self):
        result, proc = self._run_agent({"SAU_TG_REPORT": "sometimes"})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_telegram_setup_requires_chat_id(self):
        # This is caught in validate_inputs(), before check_privilege() -
        # so it is reachable without root/sudo here, unlike the rest of
        # telegram-setup's own logic (covered end-to-end in the
        # Docker-gated TelegramIntegrationTests instead).
        result, proc = self._run_agent({"SAU_ACTION": "telegram-setup"})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")

    def test_check_reports_telegram_not_configured_by_default(self):
        result, proc = self._run_agent({})
        self.assertIsNotNone(result, proc.stderr)
        self.assertTrue(result["ok"], result)
        # A three-state enum ("false"/"incomplete"/"true"), not a JSON
        # boolean - see detect_telegram_status()'s own comment for why a
        # drop-in-without-conf case needs its own distinct state.
        self.assertEqual(result["telegram_configured"], "false")

    def test_invalid_regex_syntax_rejected_remotely(self):
        # unattended-upgrades evaluates these as Python regexes; an
        # unmatched paren is syntactically invalid and must be caught here,
        # before any write, not left to fail inside unattended-upgrades
        # itself later. Character-safety checks alone (no quote/backslash/
        # control char) would let "foo(" straight through.
        payload = base64.b64encode(b"foo(").decode()
        result, proc = self._run_agent({"SAU_BLACKLIST_B64": payload})
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BAD_ARGS")


# Everything sau-agent.sh might invoke, minus python3/python3.* - used to
# build a PATH where python3 genuinely cannot be found by `command -v`,
# rather than merely being absent from this dev machine by coincidence.
_BINARIES_WITHOUT_PYTHON3 = [
    "bash", "base64", "cat", "printf", "dpkg-query", "grep", "sed", "awk",
    "sudo", "id", "ps", "dirname", "mktemp", "mkdir", "mv", "chmod", "tee",
    "find", "sort", "tail", "head", "date", "rm", "cp", "install", "sh",
    "env", "apt-config", "systemctl", "unattended-upgrade",
]


class RegexValidationWithoutPython3Tests(unittest.TestCase):
    """Regression for: a target missing python3 (e.g. a bare image before
    unattended-upgrades, which depends on it, has ever been installed)
    must never have "python3: command not found" misreported as an
    invalid regex. check/--dry-run can't install anything to fix that, so
    they must skip the syntax check with a warning instead of failing."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name)
        (self.sandbox / "etc").mkdir(parents=True)
        (self.sandbox / "var").mkdir(parents=True)
        (self.sandbox / "etc" / "os-release").write_text(
            'ID=ubuntu\nVERSION_ID="22.04"\nVERSION_CODENAME=jammy\n'
        )
        self._nopy3_dir = tempfile.mkdtemp(prefix="sau-nopy3-")
        for name in _BINARIES_WITHOUT_PYTHON3:
            src = shutil.which(name)
            if src:
                try:
                    os.symlink(src, os.path.join(self._nopy3_dir, name))
                except OSError:
                    pass
        # Stubs so a real `apply` can be exercised here without actual root
        # or apt: `id` reports uid 0 (check_privilege() then needs no real
        # sudo), and `apt-get` pretends to succeed without ever actually
        # providing python3 - simulating an install that "ran" but still
        # left the target without it.
        self._write_stub("id", "#!/bin/sh\necho 0\n")
        self._write_stub("apt-get", "#!/bin/sh\nexit 0\n")
        self._bash_bin = shutil.which("bash") or "/bin/bash"

    def _write_stub(self, name, content):
        # `name` may already be a symlink to the real binary (e.g. "id" is
        # also in _BINARIES_WITHOUT_PYTHON3); opening that path for write
        # would follow the symlink and try to truncate the real, root-owned
        # system binary. Remove whatever is there first instead.
        path = os.path.join(self._nopy3_dir, name)
        if os.path.lexists(path):
            os.unlink(path)
        with open(path, "w") as f:
            f.write(content)
        os.chmod(path, 0o755)

    def tearDown(self):
        self._tmp.cleanup()
        shutil.rmtree(self._nopy3_dir, ignore_errors=True)

    def _run_without_python3(self, extra_env):
        env = {
            "PATH": self._nopy3_dir,
            "HOME": os.environ.get("HOME", "/tmp"),
            "SAU_TEST_MODE": "1",
            "SAU_ROOT": str(self.sandbox),
        }
        env.update(extra_env)
        proc = subprocess.run(
            [self._bash_bin, str(sau.AGENT_PATH)],
            input=b"",
            env=env,
            capture_output=True,
            timeout=30,
        )
        return sau.parse_result(proc.stdout), proc

    def test_check_skips_with_warning_when_python3_absent(self):
        payload = base64.b64encode(b"foo(").decode()  # syntactically invalid
        result, proc = self._run_without_python3(
            {"SAU_ACTION": "check", "SAU_BLACKLIST_B64": payload}
        )
        self.assertIsNotNone(result, proc.stderr)
        self.assertTrue(result["ok"], result)
        self.assertTrue(
            any("python3" in w.lower() for w in result["warnings"]), result["warnings"]
        )

    # `apply` (even with --dry-run) still goes through check_privilege() in
    # main()'s dispatch, same as before this round's changes, so exercising
    # that combination needs real root or passwordless sudo - covered by
    # test_apply_dry_run_warns_when_python3_absent in the Docker suite
    # instead, where the container runs as root.

    def test_check_still_accepts_valid_entry_when_python3_absent(self):
        payload = base64.b64encode(b"foo$").decode()
        result, proc = self._run_without_python3(
            {"SAU_ACTION": "check", "SAU_BLACKLIST_B64": payload}
        )
        self.assertIsNotNone(result, proc.stderr)
        self.assertTrue(result["ok"], result)

    def test_apply_fails_closed_when_python3_still_absent_after_install(self):
        # A real apply tries to install unattended-upgrades to get python3
        # (stubbed here to "succeed" without providing it, simulating an
        # install that ran but still left python3 missing). Unlike
        # check/--dry-run, apply must never proceed with --blacklist
        # unvalidated in that case: it must fail closed, before writing
        # any managed file, not just warn.
        payload = base64.b64encode(b"foo$").decode()  # a valid regex - the
        # point here is python3's absence, not a bad pattern.
        result, proc = self._run_without_python3(
            {"SAU_ACTION": "apply", "SAU_BLACKLIST_B64": payload}
        )
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "APPLY_FAILED")

        for name in ("20auto-upgrades", "52unattended-upgrades-local"):
            path = self.sandbox / "etc" / "apt" / "apt.conf.d" / name
            self.assertFalse(path.exists(), f"{path} must not have been written")


class NeedrestartPresenceTests(unittest.TestCase):
    """render_needrestart()/is_needrestart_installed(): --needrestart must
    be honored on every supported distro whenever needrestart is actually
    installed on the target - not just hardcoded to Ubuntu 24.04/26.04 -
    and must warn explicitly (NEEDRESTART_NOT_INSTALLED), rather than
    silently drop the flag, when it is requested but not installed.
    Invokes sau-agent.sh directly (like RegexValidationWithoutPython3Tests
    above) with a controlled PATH so dpkg-query's answer for "needrestart"
    is deterministic rather than an accident of whatever happens to be
    installed on the machine running these tests."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name)
        (self.sandbox / "etc").mkdir(parents=True)
        (self.sandbox / "var").mkdir(parents=True)
        self._stub_dir = tempfile.mkdtemp(prefix="sau-needrestart-")
        for name in _BINARIES_WITHOUT_PYTHON3:
            src = shutil.which(name)
            if src:
                try:
                    os.symlink(src, os.path.join(self._stub_dir, name))
                except OSError:
                    pass
        self._bash_bin = shutil.which("bash") or "/bin/bash"

    def tearDown(self):
        self._tmp.cleanup()
        shutil.rmtree(self._stub_dir, ignore_errors=True)

    def _write_os_release(self, os_id, version_id, codename):
        (self.sandbox / "etc" / "os-release").write_text(
            f'ID={os_id}\nVERSION_ID="{version_id}"\nVERSION_CODENAME={codename}\n'
        )

    def _write_dpkg_query_stub(self, installed_packages):
        """A real `dpkg-query -W -f '${Status}' PKG` prints "install ok
        installed" for an installed package and "unknown ok not-installed"
        for one that is merely known but not installed - this stub mirrors
        that shape closely enough for is_needrestart_installed()'s/
        is_pkg_installed()'s `grep -q '^install ok installed'` check."""
        path = os.path.join(self._stub_dir, "dpkg-query")
        if os.path.lexists(path):
            os.unlink(path)
        installed = " ".join(sorted(installed_packages))
        with open(path, "w") as f:
            f.write(
                "#!/bin/sh\n"
                "pkg=\"$4\"\n"
                f'case " {installed} " in\n'
                '  *" $pkg "*) printf "install ok installed" ;;\n'
                '  *) printf "unknown ok not-installed" ;;\n'
                "esac\n"
            )
        os.chmod(path, 0o755)

    def _write_rpm_stub(self, installed_packages):
        """A real `rpm -q --quiet PKG` exits 0 when PKG is installed and
        nonzero otherwise, printing nothing either way with --quiet - this
        stub mirrors that for is_pkg_query_installed()'s own `rpm -q
        --quiet "$pkg"` call (see is_needrestart_installed()/
        is_pkg_installed() for the dnf backend)."""
        path = os.path.join(self._stub_dir, "rpm")
        if os.path.lexists(path):
            os.unlink(path)
        installed = " ".join(sorted(installed_packages))
        with open(path, "w") as f:
            f.write(
                "#!/bin/sh\n"
                'pkg="$3"\n'
                f'case " {installed} " in\n'
                '  *" $pkg "*) exit 0 ;;\n'
                "  *) exit 1 ;;\n"
                "esac\n"
            )
        os.chmod(path, 0o755)

    def _run(self, env_overrides, installed_packages=()):
        self._write_dpkg_query_stub(installed_packages)
        self._write_rpm_stub(installed_packages)
        env = {
            "PATH": self._stub_dir,
            "HOME": os.environ.get("HOME", "/tmp"),
            "SAU_TEST_MODE": "1",
            "SAU_ROOT": str(self.sandbox),
            "SAU_ACTION": "check",
        }
        env.update(env_overrides)
        proc = subprocess.run(
            [self._bash_bin, str(sau.AGENT_PATH)],
            input=b"",
            env=env,
            capture_output=True,
            timeout=30,
        )
        return sau.parse_result(proc.stdout), proc

    def test_debian_honors_needrestart_when_actually_installed(self):
        self._write_os_release("debian", "12", "bookworm")
        result, proc = self._run({"SAU_NEEDRESTART": "list"}, installed_packages={"needrestart"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertIn("50-server-auto-upgrade.conf", suffixes)
        content = next(
            f["content"] for f in result["files"] if f["path"].endswith("50-server-auto-upgrade.conf")
        )
        self.assertIn("'l'", content)
        self.assertFalse(
            any("NEEDRESTART_NOT_INSTALLED" in w for w in result["warnings"]), result["warnings"]
        )

    def test_debian_warns_when_needrestart_requested_but_not_installed(self):
        self._write_os_release("debian", "12", "bookworm")
        result, proc = self._run({"SAU_NEEDRESTART": "list"}, installed_packages=set())
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)
        self.assertTrue(
            any("NEEDRESTART_NOT_INSTALLED" in w for w in result["warnings"]), result["warnings"]
        )

    def test_raspbian_honors_needrestart_when_actually_installed(self):
        self._write_os_release("raspbian", "12", "bookworm")
        result, proc = self._run({"SAU_NEEDRESTART": "auto"}, installed_packages={"needrestart"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        content = next(
            f["content"] for f in result["files"] if f["path"].endswith("50-server-auto-upgrade.conf")
        )
        self.assertIn("'a'", content)
        self.assertFalse(
            any("NEEDRESTART_NOT_INSTALLED" in w for w in result["warnings"]), result["warnings"]
        )

    def test_raspbian_warns_when_needrestart_requested_but_not_installed(self):
        self._write_os_release("raspbian", "12", "bookworm")
        result, proc = self._run({"SAU_NEEDRESTART": "list"}, installed_packages=set())
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)
        self.assertTrue(
            any("NEEDRESTART_NOT_INSTALLED" in w for w in result["warnings"]), result["warnings"]
        )

    def test_ubuntu_keeps_its_own_version_gate_unchanged(self):
        # Ubuntu's gate stays the pre-existing hardcoded 24.04/26.04 check,
        # not a real dpkg-query presence check like Debian/Raspbian above -
        # it is never silently wrong in practice there (confirmed via the
        # Docker-gated UbuntuIntegrationTests against real images), and
        # switching it would make this test's own result depend on
        # whichever dpkg-query happens to be on the machine running the
        # test suite rather than on 22.04's real, stable default. So on
        # 22.04, --needrestart renders nothing even when needrestart is
        # reported as installed here.
        self._write_os_release("ubuntu", "22.04", "jammy")
        result, proc = self._run({"SAU_NEEDRESTART": "list"}, installed_packages={"needrestart"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)
        self.assertFalse(
            any("NEEDRESTART_NOT_INSTALLED" in w for w in result["warnings"]), result["warnings"]
        )

    def test_no_warning_when_needrestart_not_requested_at_all(self):
        self._write_os_release("debian", "12", "bookworm")
        result, proc = self._run({}, installed_packages=set())
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        self.assertFalse(
            any("NEEDRESTART_NOT_INSTALLED" in w for w in result["warnings"]), result["warnings"]
        )

    def test_fedora_never_writes_needrestart_conf_even_when_installed(self):
        # needrestart's own Fedora package ships only a dnf4 python
        # plugin (python3-dnf-plugins-core, not installed by default -
        # verified against a real fedora:42 container), which dnf5 (a
        # wholly separate C++ plugin architecture) never loads - so
        # unlike Debian/Raspbian, Fedora never gets the real-presence-
        # check treatment: the conf is never written regardless of
        # whether needrestart happens to be installed, since dnf5
        # automatic would never act on it either way.
        self._write_os_release("fedora", "42", "")
        result, proc = self._run({"SAU_NEEDRESTART": "auto"}, installed_packages={"needrestart"})
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)
        self.assertTrue(
            any("NEEDRESTART_UNSUPPORTED_ON_FEDORA" in w for w in result["warnings"]), result["warnings"]
        )

    def test_fedora_warns_when_needrestart_requested(self):
        self._write_os_release("fedora", "42", "")
        result, proc = self._run({"SAU_NEEDRESTART": "list"}, installed_packages=set())
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        suffixes = {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
        self.assertNotIn("50-server-auto-upgrade.conf", suffixes)
        self.assertTrue(
            any("NEEDRESTART_UNSUPPORTED_ON_FEDORA" in w for w in result["warnings"]), result["warnings"]
        )
        self.assertFalse(
            any("NEEDRESTART_NOT_INSTALLED" in w for w in result["warnings"]), result["warnings"]
        )


_BINARIES_FOR_HOOK_FIXTURES = [b for b in _BINARIES_WITHOUT_PYTHON3 if b != "systemctl"] + [
    # Needed by do_telegram_setup()'s own mode/owner verification (stat,
    # readlink) and by the hook's own utf8_trim()/package-list parsing
    # (wc, od, tr, paste) - none of these are needed by the plain
    # `check`-only tests _BINARIES_WITHOUT_PYTHON3 was originally built
    # for, so they are added only for this privileged, hook-executing
    # test class.
    "stat", "readlink", "wc", "od", "tr", "paste",
]


class FedoraTelegramHookFixtureTests(unittest.TestCase):
    """Exercises render_telegram_hook_dnf()'s real package/error parsing
    against genuine dnf5 automatic output, committed as fixture files
    under fixtures/dnf5_automatic/ (never inline, fabricated text) - see
    that directory's own README.md for exactly how each one was captured.

    Runs telegram-setup for real (the same read-then-exec-on-fd-3 wrapper
    the local CLI uses, see MAIL_SETUP_REMOTE_CMD) against a sandboxed
    $ROOT with a controlled PATH, so the installed hook file is the real
    one render_telegram_hook_dnf() produces - then invokes that hook
    directly with a fixture's content fed through the SAU_TEST_MODE-only
    SAU_TG_TEST_JOURNAL override (see that function's own comment), and a
    stub `curl` that captures the Telegram message instead of sending it,
    so the parsed output is asserted against directly."""

    TOKEN = "123456789:" + "C" * 35
    CHAT_ID = "-1009876543210"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name)
        (self.sandbox / "etc").mkdir(parents=True)
        (self.sandbox / "var").mkdir(parents=True)
        (self.sandbox / "etc" / "os-release").write_text(
            'ID=fedora\nVERSION_ID="42"\nVERSION_CODENAME=\n'
        )
        self._stub_dir = tempfile.mkdtemp(prefix="sau-fedora-hookfixture-")
        for name in _BINARIES_FOR_HOOK_FIXTURES:
            src = shutil.which(name)
            if src:
                try:
                    os.symlink(src, os.path.join(self._stub_dir, name))
                except OSError:
                    pass
        # `id` reports uid 0 so check_privilege() needs no real root/sudo;
        # `rpm` reports every package as already installed so
        # install_curl()/is_msmtp_installed() etc. never try to shell out
        # to a real `dnf5` that does not exist on this test's own PATH.
        self._write_stub("id", "#!/bin/sh\necho 0\n")
        self._write_stub("rpm", "#!/bin/sh\nexit 0\n")
        # `id` reporting uid 0 only fools check_privilege() into skipping
        # sudo - it does not make files this test process actually
        # creates come out owned by root. do_telegram_setup()'s own
        # post-write ownership check (`stat -c '%U'`) would otherwise
        # correctly fail for that real reason, which has nothing to do
        # with what this test class is actually exercising (the hook's
        # parsing). Real mode queries (`-c '%a'`) still go to the real
        # `stat`, so a genuine permission bug is still caught.
        real_stat = shutil.which("stat")
        if real_stat:
            self._write_stub(
                "stat",
                "#!/bin/sh\n"
                'if [ "$1" = "-c" ] && [ "$2" = "%U" ]; then echo root; exit 0; fi\n'
                f'exec "{real_stat}" "$@"\n',
            )
        self._capture_cfg = os.path.join(self._stub_dir, "capture.cfg")
        self._capture_msg = os.path.join(self._stub_dir, "capture.msg")
        self._write_stub(
            "curl",
            "#!/bin/sh\n"
            'prev=""\n'
            'cfgfile=""\n'
            'for a in "$@"; do\n'
            '  [ "$prev" = "-K" ] && cfgfile="$a"\n'
            '  prev="$a"\n'
            "done\n"
            'if [ -n "$cfgfile" ]; then\n'
            f'  cp "$cfgfile" "{self._capture_cfg}"\n'
            '  textpath=$(sed -n \'s/^data-urlencode = "text@\\(.*\\)"$/\\1/p\' "$cfgfile")\n'
            f'  [ -n "$textpath" ] && cp "$textpath" "{self._capture_msg}"\n'
            "fi\n"
            "exit 0\n",
        )
        self._bash_bin = shutil.which("bash") or "/bin/bash"

    def tearDown(self):
        self._tmp.cleanup()
        shutil.rmtree(self._stub_dir, ignore_errors=True)

    def _write_stub(self, name, content):
        path = os.path.join(self._stub_dir, name)
        if os.path.lexists(path):
            os.unlink(path)
        with open(path, "w") as f:
            f.write(content)
        os.chmod(path, 0o755)

    def _setup_telegram(self):
        """Runs telegram-setup for real against the sandbox, through the
        exact read-then-exec-on-fd-3 remote command the local CLI uses
        for this action (MAIL_SETUP_REMOTE_CMD == TELEGRAM_SETUP_REMOTE_CMD),
        so the hook file on disk afterwards is the real rendered output,
        not a hand-built stand-in."""
        agent_src = sau.AGENT_PATH.read_text()
        secret_b64 = base64.b64encode(self.TOKEN.encode()).decode()
        payload = (secret_b64 + "\n" + agent_src).encode()
        env = {
            "PATH": self._stub_dir,
            "HOME": os.environ.get("HOME", "/tmp"),
            "SAU_ACTION": "telegram-setup",
            "SAU_TEST_MODE": "1",
            "SAU_ROOT": str(self.sandbox),
            "SAU_TG_CHAT_ID": self.CHAT_ID,
        }
        proc = subprocess.run(
            [self._bash_bin, "-c", sau.MAIL_SETUP_REMOTE_CMD],
            input=payload,
            env=env,
            capture_output=True,
            timeout=30,
        )
        result = sau.parse_result(proc.stdout)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        hook_path = self.sandbox / "usr" / "local" / "lib" / "server-auto-upgrade" / "telegram-notify.sh"
        self.assertTrue(hook_path.exists(), "telegram-setup did not write the hook script")
        # The rendered hook deliberately hardcodes the real target path
        # for its own conf (see render_telegram_hook_dnf()'s own comment
        # on why - it runs independently, much later, never under this
        # $ROOT sandbox). Testing it here without touching the real
        # /etc/server-auto-upgrade/telegram.conf means repointing just
        # that one line at the sandboxed conf telegram-setup actually
        # wrote - the rest of the file (the real parsing logic under
        # test) is untouched, byte-for-byte what render_telegram_hook_dnf()
        # produced.
        real_conf = "/etc/server-auto-upgrade/telegram.conf"
        sandboxed_conf = str(self.sandbox / "etc" / "server-auto-upgrade" / "telegram.conf")
        self.assertTrue(os.path.exists(sandboxed_conf), "telegram-setup did not write its own conf")
        patched = hook_path.read_text().replace(
            f"CONF={real_conf}\n", f"CONF={sandboxed_conf}\n", 1
        )
        runnable_path = hook_path.parent / "telegram-notify.testrunnable.sh"
        runnable_path.write_text(patched)
        os.chmod(runnable_path, 0o755)
        return runnable_path

    def _run_hook(self, hook_path, fixture_name, result="success", exit_status=None):
        fixture_path = self.FIXTURES_DIR / fixture_name
        journal_b64 = base64.b64encode(fixture_path.read_bytes()).decode()
        env = {
            "PATH": self._stub_dir,
            "HOME": os.environ.get("HOME", "/tmp"),
            "SAU_TEST_MODE": "1",
            "SAU_TG_TEST_RESULT": result,
            "SAU_TG_TEST_JOURNAL": journal_b64,
        }
        if exit_status is not None:
            env["SAU_TG_TEST_EXIT_STATUS"] = str(exit_status)
        proc = subprocess.run(
            [self._bash_bin, str(hook_path)],
            env=env,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(os.path.exists(self._capture_msg), "the hook did not send any message")
        return Path(self._capture_msg).read_text()

    FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "dnf5_automatic"

    def test_real_success_with_upgrades_reports_glibc_common(self):
        hook_path = self._setup_telegram()
        text = self._run_hook(hook_path, "success_with_upgrades.txt")
        self.assertIn("Status: OK", text)
        self.assertIn("Packages upgraded:", text)
        # Comma-and-space joined throughout the list, not just somewhere
        # containing the name - pins down a real bug this exact fixture
        # caught where `paste -sd', '` (a two-character delimiter CYCLED
        # one character per field, not a literal ", " separator) produced
        # "pkg1,pkg2 pkg3,pkg4" pairing artifacts instead of a flat list.
        self.assertIn("glibc, glibc-common, glibc-minimal-langpack", text)
        # "Cleanup" lines are the superseded OLD version being removed,
        # not a package to report as upgraded in its own right.
        self.assertNotIn("glibc-common-0:2.41-16.fc42", text)

    def test_real_failure_sends_only_because_systemd_result_says_so(self):
        # This fixture's own text (see fixtures/dnf5_automatic/README.md)
        # contains NEITHER "Failed to ... upgrades." NOR
        # "Transaction failed: " - a real dnf5 metadata-load error that
        # bypasses the stdio emitter's own wording entirely. The hook
        # must still report ERROR here, which it can only do from the
        # systemd Result/exit-status override passed below, never from
        # matching this fixture's own text (there is nothing in it to
        # match) - proving ERROR is decided independently of log content.
        hook_path = self._setup_telegram()
        text = self._run_hook(hook_path, "failure_transaction.txt", result="failed", exit_status=1)
        self.assertIn("Status: ERROR", text)

    def test_real_no_new_upgrades_does_not_send_under_on_change(self):
        # on-change (the default --report mode) must not fire when
        # nothing happened and no error occurred - this fixture is a
        # genuine, successful "nothing to do" run.
        hook_path = self._setup_telegram()
        fixture_path = self.FIXTURES_DIR / "no_new_upgrades.txt"
        journal_b64 = base64.b64encode(fixture_path.read_bytes()).decode()
        env = {
            "PATH": self._stub_dir,
            "HOME": os.environ.get("HOME", "/tmp"),
            "SAU_TEST_MODE": "1",
            "SAU_TG_TEST_RESULT": "success",
            "SAU_TG_TEST_JOURNAL": journal_b64,
        }
        proc = subprocess.run(
            [self._bash_bin, str(hook_path)], env=env, capture_output=True, timeout=30
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertFalse(
            os.path.exists(self._capture_msg),
            "a successful no-op run must never send under the default on-change policy",
        )


class FedoraTelegramSnapshotStaleStateTests(unittest.TestCase):
    """Exercises render_telegram_snapshot_dnf()'s own rendered pre-run
    snapshot script directly (the real file telegram-setup writes, same
    extraction technique as FedoraTelegramHookFixtureTests), with a
    stubbed `journalctl` standing in for the three outcomes that matter:
    a genuine cursor, journalctl failing outright, and journalctl
    succeeding but printing no cursor line at all - exactly what a real
    unit with zero journal entries yet produces for
    `journalctl -u <unit> -n0 --show-cursor -o cat`. The last two must
    both clear any pre-existing STATE_FILE rather than leave it in
    place, per the same fail_clean() contract the apt-side snapshot
    already follows."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name)
        (self.sandbox / "etc").mkdir(parents=True)
        (self.sandbox / "var").mkdir(parents=True)
        (self.sandbox / "etc" / "os-release").write_text(
            'ID=fedora\nVERSION_ID="42"\nVERSION_CODENAME=\n'
        )
        self._stub_dir = tempfile.mkdtemp(prefix="sau-fedora-snapshot-")
        self._state_dir = tempfile.mkdtemp(prefix="sau-fedora-state-")
        # Same real-binary-symlinks-plus-id/rpm/stat stubs as
        # FedoraTelegramHookFixtureTests.setUp() - telegram-setup needs a
        # full enough PATH (cat/mktemp/chmod/sed/base64/curl/...) to run
        # at all; only journalctl (added per test, below) is ever a
        # custom behavior stub here.
        for name in _BINARIES_FOR_HOOK_FIXTURES:
            src = shutil.which(name)
            if src:
                try:
                    os.symlink(src, os.path.join(self._stub_dir, name))
                except OSError:
                    pass
        self._write_stub("id", "#!/bin/sh\necho 0\n")
        self._write_stub("rpm", "#!/bin/sh\nexit 0\n")
        real_stat = shutil.which("stat")
        if real_stat:
            self._write_stub(
                "stat",
                "#!/bin/sh\n"
                'if [ "$1" = "-c" ] && [ "$2" = "%U" ]; then echo root; exit 0; fi\n'
                f'exec "{real_stat}" "$@"\n',
            )
        self._write_stub("curl", "#!/bin/sh\nexit 0\n")
        self._bash_bin = shutil.which("bash") or "/bin/bash"

    def tearDown(self):
        self._tmp.cleanup()
        shutil.rmtree(self._stub_dir, ignore_errors=True)
        shutil.rmtree(self._state_dir, ignore_errors=True)

    def _write_stub(self, name, content):
        path = os.path.join(self._stub_dir, name)
        if os.path.lexists(path):
            os.unlink(path)
        with open(path, "w") as f:
            f.write(content)
        os.chmod(path, 0o755)

    def _snapshot_script(self):
        """Runs telegram-setup for real (SAU_ROOT-sandboxed) purely to
        get render_telegram_snapshot_dnf()'s real rendered output, then
        repoints its hardcoded STATE_DIR at a sandbox this test owns -
        the same "patch one hardcoded real-target line, run the rest
        untouched" technique FedoraTelegramHookFixtureTests._setup_telegram()
        already uses for the hook's own CONF line."""
        agent_src = sau.AGENT_PATH.read_text()
        token = "123456789:" + "D" * 35
        secret_b64 = base64.b64encode(token.encode()).decode()
        payload = (secret_b64 + "\n" + agent_src).encode()
        env = {
            "PATH": self._stub_dir,
            "HOME": os.environ.get("HOME", "/tmp"),
            "SAU_ACTION": "telegram-setup",
            "SAU_TEST_MODE": "1",
            "SAU_ROOT": str(self.sandbox),
            "SAU_TG_CHAT_ID": "-1001234567890",
        }
        proc = subprocess.run(
            [self._bash_bin, "-c", sau.MAIL_SETUP_REMOTE_CMD],
            input=payload,
            env=env,
            capture_output=True,
            timeout=30,
        )
        result = sau.parse_result(proc.stdout)
        self.assertIsNotNone(result, proc.stderr.decode(errors="replace"))
        self.assertTrue(result["ok"], result)
        script_path = (
            self.sandbox / "usr" / "local" / "lib" / "server-auto-upgrade" / "telegram-snapshot-offsets.sh"
        )
        self.assertTrue(script_path.exists(), "telegram-setup did not write the snapshot script")
        patched = script_path.read_text().replace(
            "STATE_DIR=/var/lib/server-auto-upgrade\n",
            f"STATE_DIR={self._state_dir}\n",
            1,
        )
        runnable_path = script_path.parent / "telegram-snapshot-offsets.testrunnable.sh"
        runnable_path.write_text(patched)
        os.chmod(runnable_path, 0o755)
        return runnable_path

    def _run(self, script_path):
        env = {"PATH": self._stub_dir, "HOME": os.environ.get("HOME", "/tmp")}
        return subprocess.run([self._bash_bin, str(script_path)], env=env, capture_output=True, timeout=30)

    def _state_file(self):
        return os.path.join(self._state_dir, "telegram-run-offsets")

    def test_empty_journal_clears_stale_state(self):
        # A real unit with zero journal entries yet: journalctl exits 0
        # but its stdout is simply empty - no "-- cursor: ..." line to
        # extract at all.
        self._write_stub("journalctl", "#!/bin/sh\nexit 0\n")
        script = self._snapshot_script()
        os.makedirs(self._state_dir, exist_ok=True)
        with open(self._state_file(), "w") as f:
            f.write("s=stale-cursor-from-a-prior-run;i=1;b=1")

        proc = self._run(script)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertFalse(
            os.path.exists(self._state_file()),
            "an empty-journal snapshot must clear stale state, not leave a prior run's cursor in place",
        )

    def test_journalctl_failure_clears_stale_state(self):
        self._write_stub("journalctl", "#!/bin/sh\nexit 1\n")
        script = self._snapshot_script()
        os.makedirs(self._state_dir, exist_ok=True)
        with open(self._state_file(), "w") as f:
            f.write("s=stale-cursor-from-a-prior-run;i=1;b=1")

        proc = self._run(script)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertFalse(
            os.path.exists(self._state_file()),
            "a journalctl failure must clear stale state, not leave a prior run's cursor in place",
        )

    def test_real_cursor_is_written(self):
        self._write_stub(
            "journalctl",
            "#!/bin/sh\necho '-- cursor: s=fresh-cursor-value;i=2;b=2'\n",
        )
        script = self._snapshot_script()

        proc = self._run(script)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        self.assertTrue(os.path.exists(self._state_file()))
        self.assertEqual(Path(self._state_file()).read_text(), "s=fresh-cursor-value;i=2;b=2")


class LargeCommandOutputTests(unittest.TestCase):
    """Regression for: under `set -o pipefail`, `printf ... | grep -q` fails
    with SIGPIPE when grep matches early in a large input and exits before
    printf has finished writing. A real `apt-config dump` (~18KB) made that
    report present settings as missing, and a long apt-get error could hide
    the dpkg lock message the same way. The stubs put the match first and
    pad far past a pipe buffer so the race becomes deterministic."""

    _FILLER = 'Filler::Entry "%s";\n' % ("x" * 100)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name)
        (self.sandbox / "etc").mkdir(parents=True)
        (self.sandbox / "var").mkdir(parents=True)
        (self.sandbox / "etc" / "os-release").write_text(
            'ID=ubuntu\nVERSION_ID="22.04"\nVERSION_CODENAME=jammy\n'
        )
        self._stub_dir = tempfile.mkdtemp(prefix="sau-stubs-")
        self._bash_bin = shutil.which("bash") or "/bin/bash"

    def tearDown(self):
        self._tmp.cleanup()
        shutil.rmtree(self._stub_dir, ignore_errors=True)

    def _write_stub(self, name, first_lines, exit_code=0):
        filler_path = os.path.join(self._stub_dir, "filler.txt")
        with open(filler_path, "w") as f:
            f.write(self._FILLER * 3000)  # ~330KB, several pipe buffers
        path = os.path.join(self._stub_dir, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\ncat <<'EOF'\n%sEOF\ncat '%s'\nexit %d\n"
                    % (first_lines, filler_path, exit_code))
        os.chmod(path, 0o755)

    def _run_agent(self, action):
        env = dict(os.environ)
        env.update(
            {
                "PATH": self._stub_dir + os.pathsep + os.environ.get("PATH", ""),
                "SAU_ACTION": action,
                "SAU_TEST_MODE": "1",
                "SAU_ROOT": str(self.sandbox),
            }
        )
        proc = subprocess.run(
            [self._bash_bin, str(sau.AGENT_PATH)],
            input=b"",
            env=env,
            capture_output=True,
            timeout=60,
        )
        return sau.parse_result(proc.stdout), proc

    def test_settings_early_in_large_apt_config_dump_are_found(self):
        self._write_stub(
            "apt-config",
            'APT::Periodic::Update-Package-Lists "1";\n'
            'APT::Periodic::Download-Upgradeable-Packages "1";\n'
            'APT::Periodic::AutocleanInterval "7";\n'
            'APT::Periodic::Unattended-Upgrade "1";\n'
            'Unattended-Upgrade::Automatic-Reboot "false";\n'
            'Unattended-Upgrade::Remove-New-Unused-Dependencies "true";\n'
            'Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";\n'
            'Unattended-Upgrade::SyslogEnable "true";\n',
        )
        for _ in range(5):
            result, proc = self._run_agent("check")
            self.assertIsNotNone(result, proc.stderr)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["verify"]["apt_config_missing"], [])

    def test_dpkg_lock_detected_in_large_apt_get_output(self):
        stub = os.path.join(self._stub_dir, "id")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\necho 0\n")
        os.chmod(stub, 0o755)
        self._write_stub("dpkg-query", "", exit_code=1)
        self._write_stub(
            "apt-get",
            "E: Could not get lock /var/lib/dpkg/lock-frontend\n",
            exit_code=100,
        )
        result, proc = self._run_agent("apply")
        self.assertIsNotNone(result, proc.stderr)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "DPKG_LOCK_TIMEOUT")


if __name__ == "__main__":
    unittest.main()
