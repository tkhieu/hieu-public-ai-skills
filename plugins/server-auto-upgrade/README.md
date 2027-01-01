# server-auto-upgrade

Installs and configures `unattended-upgrades` (Ubuntu/Debian/Raspberry Pi
OS) or `dnf5-automatic` (Fedora) on a server over plain `ssh`, verifies the
configuration actually took effect, and can report status or roll back
later. It can also configure a Resend mail relay (`msmtp`) and/or Telegram
notifications — independently of each other — so upgrade reports actually
get delivered. The control machine needs only Python 3 and OpenSSH — no
Ansible, no extra Python libraries. The target runs a single
self-contained bash script sent with `ssh ... 'bash -s'`.

**Use it for:** setting up automatic security updates on Ubuntu 22.04,
24.04 or 26.04; Debian 12 (bookworm) or 13 (trixie); Raspberry Pi OS
bookworm/trixie (32-bit Raspbian or 64-bit Debian-based); or Fedora 42, 43
or 44 (41 with `--allow-eol`); previewing the change first (`check`,
`--dry-run`); checking the
timer/log/reboot-required state later (`status`); undoing a change
(`rollback`); configuring a Resend mail relay so mail reports actually
arrive (`mail-setup`, `mail-test`); and configuring Telegram notifications
for each upgrade run (`telegram-setup`, `telegram-test`).

**Do not use it for:** RHEL, CentOS, AlmaLinux, Rocky Linux, Amazon Linux,
openSUSE, Arch or other non-apt/non-dnf5 distributions, Fedora below 41,
several hosts in one run, Postfix or any mail provider other than Resend,
any chat/notification service other than Telegram, Ubuntu Pro attachment,
or Livepatch. See the fuller [SKILL.md](skills/server-auto-upgrade/SKILL.md).

## Prerequisites

- SSH key or agent access to the target as root, or as a user with
  passwordless `sudo -n`. Password authentication is never used.
- Ubuntu 22.04, 24.04 or 26.04; Debian 12 or 13; Raspberry Pi OS
  bookworm/trixie; or Fedora 42, 43 or 44 on the target (Ubuntu 20.04,
  Debian 11/bullseye, Raspberry Pi OS bullseye, or Fedora 41 only with
  `--allow-eol` —
  and Ubuntu 20.04 is only useful there with an Ubuntu Pro attachment;
  Fedora 41 already defaults to `dnf5`/`dnf5-plugin-automatic` too (the
  `SwitchToDnf5` Change landed there), so it is gated the same way for
  consistency, not because it runs a different mechanism; Fedora 40 and
  below has no `--allow-eol` escape hatch at all, since it defaults to a
  genuinely different, unsupported upgrade mechanism — dnf4's
  `dnf-automatic`).
- Python 3 and OpenSSH on the control machine; nothing extra to install.
- For `mail-setup`: the sender domain verified in Resend, a send-only
  Resend API key for that domain stored in 1Password, and the 1Password
  CLI (`op`) signed in on the control machine.
- For `telegram-setup`: a Telegram bot already created, its token stored
  in 1Password, the target chat id (or `@channelname`), and the 1Password
  CLI (`op`) signed in on the control machine.

## Quick start

The lifecycle is always `apply` first, then — only if wanted —
`mail-setup`/`telegram-setup`, each followed by its own test. `rollback` and
`telegram-remove` are ways to *undo* a change, not part of this normal flow;
see [Undoing a change](#undoing-a-change) below for why they come last.

```bash
SKILL_DIR=/absolute/path/to/server-auto-upgrade/skills/server-auto-upgrade

python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" check my-server
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" apply my-server \
  --accept-new-hostkey --reboot 03:30 --mail admin@example.com
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" status my-server

python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" mail-setup my-server \
  --from server-updates@example.com --key-ref "op://vault/item/field" \
  --test-to admin@example.com
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" mail-test my-server \
  --to admin@example.com

python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" telegram-setup my-server \
  --chat-id "-1001234567890" --token-ref "op://vault/item/field" --test
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" telegram-test my-server
```

`my-server` is an `~/.ssh/config` alias or `user@host`; add `-p PORT` and
`-i KEY` as needed.

### Undoing a change

```bash
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" rollback my-server
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" telegram-remove my-server
```

`rollback` always restores the single most recently run state-changing
command (`apply`/`mail-setup`/`telegram-setup`/`telegram-remove` — yes,
`telegram-remove` too: it takes its own backup first, like every other
state-changing command, so a `rollback` run right after it restores
Telegram exactly as it was) — see [What it manages](#what-it-manages) for
why command order matters here. `telegram-remove` is different in what it
*targets*: it disables Telegram notifications *at any later time*,
regardless of what has run since `telegram-setup` — idempotent, and it
only ever touches files that carry this plugin's own header (an unrelated
file at the same path is left alone and reported as skipped). There is no
equivalent remove command for `mail-setup`; to disable mail reporting,
run `rollback` immediately after `mail-setup`, before anything else
changes files, or edit `/etc/msmtprc` by hand.

## What it manages

The plugin never edits the stock `/etc/apt/apt.conf.d/50unattended-upgrades`
(apt backend), nor `/usr/share/dnf5/dnf5-plugins/automatic.conf` (the
dnf5/Fedora backend's own stock file). Each owned file
carries a `# managed by server-auto-upgrade`
header. On the apt backend (Ubuntu/Debian/Raspberry Pi OS) it owns only:

- `/etc/apt/apt.conf.d/20auto-upgrades`
- `/etc/apt/apt.conf.d/52unattended-upgrades-local`
- `/etc/systemd/system/apt-daily-upgrade.timer.d/override.conf` (only with
  `--upgrade-time`)
- `/etc/needrestart/conf.d/50-server-auto-upgrade.conf` (only with
  `--needrestart`: a fixed version gate on Ubuntu, 24.04/26.04 only; on
  Debian/Raspberry Pi OS, only when the `needrestart` package is actually
  installed on the target — never by default there, but honored if
  installed by hand; otherwise a `NEEDRESTART_NOT_INSTALLED` warning)
- `/etc/msmtprc`, mode `0600` owned by root (only after `mail-setup`)
- `/etc/server-auto-upgrade/telegram.conf`, mode `0600` owned by root,
  `/usr/local/lib/server-auto-upgrade/telegram-notify.sh`,
  `/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh`,
  `/etc/systemd/system/sau-telegram-notify.service` and
  `/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf`
  (only after `telegram-setup`)

On the dnf5 backend (Fedora) it owns only:

- `/etc/dnf/automatic.conf` directly — never a conf.d drop-in:
  dnf5-plugin-automatic does not read `/etc/dnf/automatic.conf.d/*.conf`
  at all (verified live, repeatedly, against a real `fedora:42`
  container — `apply_updates`/`download_updates`/`emit_via`/the whole
  `[command_email]` section all had no effect whatsoever from a conf.d
  file, while the identical content in `/etc/dnf/automatic.conf` took
  effect immediately). This is a genuine two-layer override — the stock
  `/usr/share` file as the base, `/etc/dnf/automatic.conf` as the one
  real override point — and `check`/`status`/`apply` all verify the
  EFFECTIVE merged value across exactly that real chain: `apply` reads it
  with its own already-elevated privilege (root, or passwordless sudo);
  `check`/`status` stay read-only and never require privilege, but still
  read it correctly via a best-effort passwordless-sudo fallback when a
  plain read fails and sudo is available, reporting an explicit
  "unreadable" result rather than silently comparing an incomplete chain
  when neither works
- `/etc/systemd/system/dnf5-automatic.timer.d/override.conf` (only with
  `--upgrade-time`)
- `/etc/msmtprc`, mode `0600` owned by root (only after `mail-setup`)
- `/usr/local/lib/server-auto-upgrade/dnf-mail-relay.sh` — the wrapper
  dnf5automatic's own `command_email` emitter calls to build a proper
  message and hand it to msmtp, since that emitter otherwise passes only
  the bare report body. Written whenever either `apply --mail` or
  `mail-setup` runs: `mail-setup` always writes it unconditionally,
  regardless of `--mail`, so `mail-test` can exercise the real relay path
  right after `mail-setup` even before `apply --mail` has ever run; `apply
  --mail` writes/updates it too if it differs
- `/etc/server-auto-upgrade/telegram.conf`, mode `0600` owned by root,
  `/usr/local/lib/server-auto-upgrade/telegram-notify.sh`,
  `/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh` (a
  pre-run journal-cursor snapshot, taken via `ExecStartPre=-` exactly
  like the apt backend's own pre-run byte-offset snapshot below),
  `/etc/systemd/system/sau-telegram-notify.service` and
  `/etc/systemd/system/dnf5-automatic.service.d/50-server-auto-upgrade-telegram.conf`
  (only after `telegram-setup`)

**`--needrestart` is never written on Fedora at all**, regardless of
whether the `needrestart` package itself is installed: needrestart's
Fedora package ships only a dnf4-specific Python plugin, which dnf5's own
plugin architecture never loads (confirmed directly against a real
`fedora:42` container even with the package installed by hand) — a
`NEEDRESTART_UNSUPPORTED_ON_FEDORA` warning explains why, instead of
silently dropping the flag or writing a config that would never take
effect.

`telegram-setup` also leaves one small runtime state file,
`/var/lib/server-auto-upgrade/telegram-run-offsets` — not one of the headered
files above: on the apt backend the snapshot script regenerates it before
every `apt-daily-upgrade.service` run (recording the current byte
size/inode of the unattended-upgrades log and its dpkg transaction log),
and on the dnf5 backend the snapshot script regenerates it the same way,
immediately before every `dnf5-automatic.service` run (recording a fresh
journal cursor) — the notification hook on either backend only ever
READS this file, never advances or rewrites it itself, so the very first
run after `telegram-setup` still has a trustworthy boundary to diff
against. `telegram-remove` deletes it directly rather than
restoring it from a backup. It is never one of the files `rollback`
restores either — it is pure runtime bookkeeping, not configuration, and
is deliberately excluded from the managed/backed-up file list — so a
`rollback` run right after `telegram-remove` leaves it missing, not
restored. That's harmless: the snapshot script itself IS restored (it is
one of the managed files above), so the very next scheduled upgrade run's
own pre-run snapshot step regenerates a fresh cursor before that run
starts regardless — the same no-prior-cursor-yet case the hook's own
missing-state handling already covers for the very first run after
`telegram-setup`.

Every owned file that exists is backed up to
`/var/backups/server-auto-upgrade/<UTC-timestamp>/` the moment any of
`apply`, `mail-setup`, `telegram-setup` or `telegram-remove` first needs to
write or remove something, with a manifest `rollback` uses to restore it
byte-for-byte or remove a file that did not previously exist. **`rollback`
always restores the single newest backup** — it undoes only whichever
state-changing command ran most recently, not a specific one by name. To
undo an older command specifically (e.g. `telegram-setup` after a later
`apply`), run `rollback` immediately after that command, before running
any other state-changing command again — this is why the quick-start order
above runs `apply` before `mail-setup`/`telegram-setup`, not after. To
disable Telegram specifically at any later time regardless of what else has
run since, use `telegram-remove` instead (see
[Undoing a change](#undoing-a-change)).

## Command reference

| Command | What it does |
|---|---|
| `check <target>` | Read-only preflight: OS, package state, MTA presence, mail relay kind, what would change. |
| `apply <target> [options]` | Installs the package if missing, writes only the files that differ, verifies the result. |
| `status <target>` | Read-only: verification block, mail relay kind, recent log lines, last run time, reboot-required state. |
| `rollback <target>` | Restores the single newest backup — i.e. undoes only whichever of `apply`/`mail-setup`/`telegram-setup`/`telegram-remove` ran most recently — restoring each owned file byte-for-byte or removing one that did not exist before. Run right after `telegram-remove`, this restores Telegram. |
| `mail-setup <target> --from ADDR --key-ref op://... [--test-to ADDR]` | Installs `msmtp-mta` (apt) or `msmtp` (Fedora) and writes `/etc/msmtprc` configured for the Resend SMTP relay. The configured sender is used for unattended-upgrades'/dnf5automatic's own reports and any caller that does not pass `-f`/`--read-envelope-from` itself. Idempotent. |
| `mail-test <target> --to ADDR` | Sends one test message through the configured relay. |
| `telegram-setup <target> --chat-id ID --token-ref op://... [--report MODE] [--test]` | Installs `curl`, writes a root-only Telegram config and a standalone notification hook wired after every upgrade-unit run (via a systemd `OnSuccess=`/`OnFailure=` drop-in whose `ExecStartPre=-` also snapshots a fresh boundary immediately before each run — apt's own unattended-upgrades/dpkg log byte offsets, or on Fedora a `journalctl --show-cursor` cursor over `dnf5-automatic.service`), which posts an upgrade summary to Telegram according to `--report` (`on-change` default, `only-on-error`, `always`). Independent of `mail-setup`. Idempotent. |
| `telegram-test <target>` | Sends one test message through the already-configured bot/chat. |
| `telegram-remove <target>` | Removes every Telegram-owned file (and the runtime offset-state file) and reports what was removed/skipped. Idempotent; the only way to disable Telegram at any time regardless of what has run since `telegram-setup` — see [Undoing a change](#undoing-a-change). |

`apply`'s policy profile: `--include-updates`, `--reboot HH:MM
[--reboot-with-users]`, `--mail ADDR [--mail-report on-change|only-on-error|always]`,
`--blacklist REGEX` (repeatable; must not contain a double quote, a
backslash, or control characters — it is rendered into an apt.conf quoted
string, and those could otherwise break out of it; validated locally and
again, independently, on the target, including its regex syntax as
unattended-upgrades evaluates it. `check`/`--dry-run` skip the syntax check
with a `BLACKLIST_REGEX_UNCHECKED` warning if the target has no python3
yet; a real `apply` installs `unattended-upgrades` — which depends on
python3 — first if needed, still before writing any config file, so an
invalid regex is always caught before it takes effect. **On Fedora,
`--blacklist` is never applied at all** — dnf's own exclusion option
matches shell globs, not Python regexes, so a `BLACKLIST_UNSUPPORTED_ON_FEDORA`
warning explains why instead of silently dropping it), `--upgrade-time HH:MM`,
`--needrestart list|auto`, `--dl-limit KBPS`, `--dry-run`. Defaults are
security-only updates with no automatic reboot and no mail. See
[SKILL.md](skills/server-auto-upgrade/SKILL.md#apt-vs-dnf5-backend) for how
each option maps onto the dnf5/Fedora backend specifically.

Every subcommand prints exactly one JSON object and exits 0 on success, 1 on
failure (with `error.code` one of `BAD_ARGS`, `SSH_FAILED`,
`HOSTKEY_UNKNOWN`, `SUDO_REQUIRED`, `UNSUPPORTED_OS`, `DPKG_LOCK_TIMEOUT`/
`DNF_LOCK_TIMEOUT`, `APT_FAILED`/`DNF_FAILED`, `VERIFY_FAILED`, `NO_BACKUP`, `APPLY_FAILED` — a generic
fallback for an unexpected write/backup/rollback failure, always still
reported as one JSON object rather than the agent dying silently, also
used when a real `apply` has `--blacklist` entries but python3 is still
absent after installing `unattended-upgrades`: it fails closed rather than
apply the blacklist unvalidated, while `check`/`--dry-run` only warn in
the same case since they cannot install anything to fix it, and when
`mail-setup` fails its own post-install verification), `SECRET_UNAVAILABLE`
(`mail-setup`/`telegram-setup` could not retrieve the API key/bot token
via `op read`, or the retrieved value has an unexpected shape),
`MAIL_SEND_FAILED` (a test message could not be sent; the hint is a fixed
message keyed only on sendmail's exit status — its own stderr is never
captured or returned, since a misbehaving server could put the key into
it), `TELEGRAM_NOT_CONFIGURED` (`telegram-test` ran before
`telegram-setup`), `TELEGRAM_SEND_FAILED` (a Telegram message could not be
sent; only the numeric `error_code` and HTTP status are ever surfaced —
Telegram's own JSON `description` is never returned, however safe it may
look, to avoid any residual risk of the bot token leaking through it), or
130 on Ctrl-C.

## Security

- Host-key checking always stays on; `--accept-new-hostkey` maps only to
  `StrictHostKeyChecking=accept-new`, never `=no`.
- Key or agent authentication only, with `BatchMode=yes`; no passwords are
  ever asked for, sent, or logged.
- `check`/`status` are read-only and need no privilege on the target;
  `apply`/`rollback`/`mail-setup`/`mail-test`/`telegram-setup`/`telegram-test`/
  `telegram-remove` require root or passwordless `sudo -n`, or fail closed
  with `SUDO_REQUIRED`.
- Parameters cross the SSH boundary only as a validated `export SAU_*=...`
  environment preamble (`shlex.quote`d), never interpolated into shell
  strings; the remote agent re-validates everything itself.
- The Resend API key is read locally with `op read` and crosses the SSH
  connection only as the first line of stdin, consumed by the remote
  command's own `read` and handed to the agent on a private file
  descriptor (never an environment variable) before the agent script
  starts parsing its own stdin — never as an argument (local or remote,
  including the sudo command line), in any process's environment, in
  JSON output, in an error message, or in a log. `/etc/msmtprc` is
  written mode `0600` owned by root and is only ever usable by root-run
  processes.
- **Sender forcing is not a root security boundary.** `/etc/msmtprc`'s
  `from` and `set_from_header on` make the configured sender apply to
  unattended-upgrades' own reports and to any caller that does not pass
  `-f`/`--read-envelope-from` itself — not an unconditional guarantee
  against every possible invocation. A root caller could still override
  it by passing those flags to msmtp directly, but root can already edit
  `/etc/msmtprc` itself, so this is not treated as a boundary to defend.
- The Telegram bot token crosses the SSH boundary the same way the
  Resend API key does — read locally with `op read`, handed to the agent
  on a private file descriptor, never an argument, environment variable,
  JSON output, error message, or log entry. `/etc/server-auto-upgrade/telegram.conf`
  is written mode `0600` owned by root. Telegram is entirely independent
  of the mail relay: enabling one never touches the other's files or
  behavior. The notification hook runs as its own systemd unit strictly
  after `apt-daily-upgrade.service` finishes (via an `ExecStartPre=-`
  drop-in, so even a failure in the plugin's own bookkeeping can never
  fail or skip that unit), so a network/curl failure there can never fail
  the upgrade itself. `telegram-remove` only ever deletes a path that
  carries this plugin's own `# managed by server-auto-upgrade` header —
  an unrelated file placed at the same path is left alone and reported as
  skipped, never deleted outright.

## Limitations

- **No mail queue:** `msmtp` has no store-and-forward queue. If Resend is
  unreachable at the moment a report is sent, that report is lost — it is
  not retried or held for later delivery.
- Resend only; Postfix and other mail providers are out of scope.
- Package removal is out of scope: `rollback` restores or removes
  `/etc/msmtprc`, but never uninstalls `msmtp`/`msmtp-mta` itself.
- **Locale-dependent Telegram log parsing.** The notification hook derives
  package names and error detail by pattern-matching unattended-upgrades'
  and dpkg's own default English (C-locale) log wording (apt), or
  dnf5automatic's own English message strings read back from the journal
  (Fedora). Neither backend forces a locale on the upgrade unit itself
  (doing so would be a side effect well beyond what a notification
  feature should impose on the rest of the system), so on a target whose
  system default locale is not English, those tools may log translated
  text instead, which the hook's patterns will not match. A failing run
  still triggers a notification either way (it depends on the systemd
  unit's own Result, never on log text), but the package list and
  log-derived error detail may be silently missing from the message in
  that case.
- **Fedora-specific:** `--blacklist` is accepted but never applied (see
  above); `--dl-limit`'s `throttle` mapping carries the same KB/s unit but
  is not a byte-exact guarantee, since dnf5/libdnf5 do not publicly
  document whether its `k` suffix means 1000 or 1024 bytes; the
  notification hook's "Installing"/"Removing"/"Reinstalling"/"Downgrading"
  package-list lines are matched by convention (consistent with libdnf5's
  own transaction-table wording) rather than independently captured live
  the way its "Upgrading"/"Cleanup" lines were.

## Local regression checks

```bash
cd skills/server-auto-upgrade
python3 -B -m unittest discover -s scripts/tests -v

# Docker-gated end-to-end suite (pulls ubuntu:22.04/24.04/26.04, debian:11/12/13,
# fedora:40/42/43/44, rockylinux:9):
SAU_DOCKER_TESTS=1 python3 -B -m unittest discover -s scripts/tests -v
```

Full command reference, workflow, guardrails and error-code remediation:
[skills/server-auto-upgrade/SKILL.md](skills/server-auto-upgrade/SKILL.md).
