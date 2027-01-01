---
name: server-auto-upgrade
description: Checks, installs, verifies and rolls back unattended-upgrades on an Ubuntu 22.04/24.04/26.04, Debian 12/13 or Raspberry Pi OS (32-bit or 64-bit) bookworm/trixie server, or dnf5-automatic on a Fedora 42/43/44 (41 with --allow-eol) server, over plain SSH, and can configure a Resend mail relay (msmtp) and/or Telegram notifications so upgrade reports actually get delivered. Use for "set up automatic security updates", "unattended-upgrades", "dnf5-automatic", "auto updates on my server", "configure apt-daily", "send unattended-upgrades mail via Resend", "notify me on Telegram when my server upgrades". Not for RHEL, CentOS, AlmaLinux, Rocky Linux, Amazon Linux, openSUSE, Arch or other non-apt/non-dnf5 distributions, Fedora below 41, several hosts in one run, other mail providers or Postfix, other chat/notification services, or Ubuntu Pro/Livepatch.
compatibility: Requires Python 3 and OpenSSH on the control machine; the target needs key or agent SSH authentication and root or passwordless sudo. mail-setup additionally needs the 1Password CLI (op) signed in on the control machine; telegram-setup needs the same for the bot token.
user-invocable: true
argument-hint: "check|apply|status|rollback|mail-setup|mail-test|telegram-setup|telegram-test|telegram-remove <ssh-target> [options]"
metadata:
  author: Hieu Tran
  version: "1.6.0"
---

# Server Auto Upgrade

Installs and configures `unattended-upgrades` (Ubuntu/Debian/Raspberry Pi
OS) or `dnf5-automatic` (Fedora) on a server reachable over plain `ssh`,
verifies the configuration actually took effect, and can report status or
roll back later. It is a single self-contained bash script sent with
`ssh ... 'bash -s'`; the control machine needs nothing but Python 3 and
OpenSSH.

## Scope

Ubuntu 22.04, 24.04 and 26.04; Debian 12 (bookworm) and 13 (trixie);
Raspberry Pi OS bookworm/trixie — both the 32-bit Raspbian flavour
(`ID=raspbian`) and the 64-bit Debian-based flavour (`ID=debian` plus an
`archive.raspberrypi.com`/`raspberrypi.org` apt source, detected
automatically); and Fedora 42, 43 and 44 (via `dnf5`/`dnf5-plugin-automatic`)
are supported, with full command parity across all of them. Ubuntu 20.04,
Debian 11 (bullseye), Raspberry Pi OS bullseye and Fedora 41 only proceed
with `--allow-eol` (each is past its distribution's standard
security-support window, except Fedora 41, which is still supported
upstream but is gated the same way for consistency now that it also
defaults to `dnf5`/`dnf5-plugin-automatic` — the `SwitchToDnf5` Change
landed in Fedora 41 itself, one release earlier than this plugin
originally assumed; for Ubuntu `--allow-eol` additionally requires an
Ubuntu Pro attachment for updates to actually arrive). Fedora 40 and
below has no `--allow-eol` escape hatch at all: those releases default to
dnf4's `dnf-automatic` — a different package, config format and systemd
unit — which this plugin does not bridge to, so they fail closed with
`UNSUPPORTED_OS` unconditionally. Any other distribution — RHEL, CentOS,
AlmaLinux, Rocky Linux, Amazon Linux, openSUSE, Arch, and so on — also
fails closed with `UNSUPPORTED_OS`.
One host per invocation — for several hosts, repeat the run. Out of scope
for now: inventory files, non-apt/non-dnf5 distributions other than
Fedora 41-44, Postfix or any mail provider other than Resend, Resend
domain verification, uninstalling the `msmtp` package, any chat/notification
service other than Telegram, Ubuntu Pro attachment, and Livepatch. `msmtp`
has no send queue: if Resend is unreachable when a report is sent, that
report is lost, not retried. Telegram notifications are independent of the
mail relay: either can be enabled alone or both together, and neither
touches the other's files or behavior.

### apt vs. dnf5 backend

This plugin picks its backend from the target's `/etc/os-release` `ID`:
Ubuntu/Debian/Raspbian use `unattended-upgrades`; Fedora uses
`dnf5-plugin-automatic`. Every subcommand and `apply` option below works
on both, mapped as sensibly as the two tools' real designs allow (every
mapping is verified against dnf5's own fetched source — automatic.cpp/
emitters.cpp/config_main.cpp in rpm-software-management/dnf5 — and a real
`dnf5 automatic` run in a fedora:42 container, not assumed):

| Concept | apt (`unattended-upgrades`) | dnf5 (`dnf5-plugin-automatic`) |
|---|---|---|
| Owned config | `20auto-upgrades` + `52unattended-upgrades-local` | `/etc/dnf/automatic.conf` directly — never a conf.d drop-in: dnf5-plugin-automatic does not read `/etc/dnf/automatic.conf.d/*.conf` at all (verified live, repeatedly, against a real `fedora:42` container - apply_updates/download_updates/emit_via/the whole `[command_email]` section all had no effect whatsoever from a conf.d file, while the identical content in `/etc/dnf/automatic.conf` took effect immediately), so this is a genuine two-layer override (the stock `/usr/share` file as the base, `/etc/dnf/automatic.conf` as the one real override point), and `check`/`status`/`apply` all verify the EFFECTIVE merged value across exactly that real chain — `apply` reads it with its own already-elevated privilege (root, or `sudo -n` after `check_privilege()`); `check`/`status` stay read-only and never require privilege, but still read it correctly via a best-effort `sudo -n` fallback when a plain read fails and sudo is available, reporting an explicit `verify.apt_config_unreadable` rather than silently comparing an incomplete chain when neither works |
| `--include-updates` off/on | security origins only / `-updates` added | `upgrade_type = security` / `upgrade_type = default` |
| `--reboot HH:MM` | `Automatic-Reboot-Time` | `reboot = when-needed` + a `reboot_command` that runs `shutdown -r HH:MM '...'` |
| `--reboot-with-users` | `Automatic-Reboot-WithUsers` | folded into `reboot_command` itself: without it, the command only fires when `who` reports no logged-in sessions (dnf5automatic has no separate "skip if users are logged in" setting of its own) |
| `--mail`/mail relay delivery | `Unattended-Upgrade::Mail`, msmtp via `sendmail -oi -t` | `emit_via = stdio,command_email` routed through a small owned wrapper (`dnf-mail-relay.sh`) that builds proper RFC 5322 headers and pipes to the same msmtp, since dnf5automatic's own `command_email` emitter passes the report body alone to `stdin_format`, with no headers |
| `--dl-limit KBPS` | `Acquire::http::Dl-Limit` | `[base] throttle = KBPSk` (`throttle` is dnf.conf's own bandwidth-cap option) |
| `--blacklist REGEX` | `Package-Blacklist` (Python regex) | **not applied** — dnf's own `excludepkgs` matches shell globs, not regexes, and translating one into the other is not safe in general; a `BLACKLIST_UNSUPPORTED_ON_FEDORA` warning says so instead of silently dropping it |
| `--upgrade-time HH:MM` | `apt-daily-upgrade.timer.d/override.conf` | `dnf5-automatic.timer.d/override.conf` |
| `--needrestart` | version-gated on Ubuntu 24.04/26.04; real-presence-checked on Debian/Raspbian | never written: needrestart's Fedora package ships only a dnf4 Python plugin, which dnf5's own plugin architecture never loads (confirmed against a real `fedora:42` container even with the package installed by hand) — always emits `NEEDRESTART_UNSUPPORTED_ON_FEDORA` instead |
| Timer unit(s) | `apt-daily.timer` + `apt-daily-upgrade.timer` | `dnf5-automatic.timer` (one timer; `check`/`status`/`apply` report its state under both the `apt_daily` and `apt_daily_upgrade` JSON fields, so existing consumers of that shape need no change) |
| Post-apply dry-run check | `unattended-upgrade --dry-run --debug` | `dnf5 automatic --no-installupdates --no-downloadupdates` (resolves for real, installs/downloads nothing) |
| Reboot-required signal | `/var/run/reboot-required` | `dnf5 needs-restarting` (ships with `dnf5-plugins`, pulled in automatically by `dnf5-plugin-automatic`) |
| Telegram notification hook | reads byte/inode offsets a pre-run snapshot script records before each run from `unattended-upgrades.log`/its dpkg log | reads a `journalctl --after-cursor=...` boundary a pre-run snapshot script records the same way, via `journalctl -u dnf5-automatic.service -n0 --show-cursor` immediately before each run — the dnf5 analogue of the apt backend's own pre-run byte-offset snapshot, never `--cursor-file=` (which both reads AND re-writes the cursor in one step, after the run, leaving the very first run after `telegram-setup` with no prior cursor to diff against at all — see `render_telegram_snapshot_dnf()`'s own comment in `sau-agent.sh`) |

`check`/`status`/`apply`'s own JSON shape (`files`, `verify`, `warnings`,
...) is unchanged across backends; only the file paths and rendered
content inside it differ.

### Security-update origins per distro

The plugin's own `52unattended-upgrades-local` always renders explicit
security-origin entries, rather than relying only on whatever the stock
`50unattended-upgrades` already enables by default:

- **Ubuntu:** adds nothing for security — the stock file already enables
  `${distro_id}:${distro_codename}-security` by default. `--include-updates`
  adds `${distro_id}:${distro_codename}-updates` (`Allowed-Origins`).
- **Debian** (and the 64-bit Raspberry Pi OS flavour): adds
  `origin=Debian,codename=${distro_codename},label=Debian-Security` and
  `origin=Debian,codename=${distro_codename}-security,label=Debian-Security`
  (`Origins-Pattern`) — verified present, and already enabled by default,
  on real `debian:12`/`debian:13` images; rendered explicitly anyway as a
  second, self-contained guarantee. `--include-updates` additionally adds
  `origin=Debian,codename=${distro_codename}-updates`.
- **The 64-bit Raspberry Pi OS flavour** (`ID=debian` detected alongside an
  `archive.raspberrypi.com`/`raspberrypi.org` apt source) additionally adds
  `origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation`,
  so RPi-specific packages (firmware, kernel, `raspi-config`, ...) are kept
  current too.
- **Raspbian** (`ID=raspbian`, the 32-bit flavour): adds
  `origin=Raspbian,codename=${distro_codename},label=Raspbian` and
  `origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation`.
  Raspbian has no separate `-security` suite — the whole archive, security
  fixes included, ships through that single origin — so `--include-updates`
  has nothing further to add there; it emits a `RASPBIAN_NO_UPDATES_SUITE`
  warning instead of silently doing nothing.

`--needrestart` only ever renders a conf on Ubuntu 24.04/26.04 (unchanged:
a fixed version gate, since needrestart ships there by default reliably
enough that a real presence check adds nothing). On Debian and Raspberry
Pi OS, where needrestart is never installed by default (verified absent
on real `debian:12`/`debian:13` images), it instead checks whether
needrestart is actually installed on the target right now: if it is, the
override is written (and verified, backed up and rolled back exactly like
any other owned file) even though the package arrived by hand rather than
by default; if it is not, nothing is written and a
`NEEDRESTART_NOT_INSTALLED` warning says so explicitly, rather than
silently dropping the flag. On Fedora, needrestart ships only a dnf4
Python plugin (`python3-dnf-plugins-core`, not installed by default) —
dnf5's separate C++ plugin architecture never loads it, confirmed
directly against a real `fedora:42` container even with the `needrestart`
package itself installed by hand — so requesting `--needrestart` there
never writes a conf at all and always emits a
`NEEDRESTART_UNSUPPORTED_ON_FEDORA` warning instead.

The plugin never edits the stock `/etc/apt/apt.conf.d/50unattended-upgrades`
(apt backend) or `/usr/share/dnf5/dnf5-plugins/automatic.conf` (dnf5
backend's own stock file). On the apt backend it
owns only `20auto-upgrades`,
`52unattended-upgrades-local`, the optional
`apt-daily-upgrade.timer.d/override.conf`, the optional
`/etc/needrestart/conf.d/50-server-auto-upgrade.conf`, (after `mail-setup`)
`/etc/msmtprc`, and (after `telegram-setup`) `/etc/server-auto-upgrade/telegram.conf`,
`/usr/local/lib/server-auto-upgrade/telegram-notify.sh`,
`/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh`,
`/etc/systemd/system/sau-telegram-notify.service` and
`/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf`.
On the dnf5 backend (Fedora) it owns only
`/etc/dnf/automatic.conf` (never the stock `/usr/share` file, and never
a conf.d drop-in: dnf5-plugin-automatic does not read
`/etc/dnf/automatic.conf.d/*.conf` at all — verified live, see
[apt vs. dnf5 backend](#apt-vs-dnf5-backend)), the
optional `dnf5-automatic.timer.d/override.conf` (never a needrestart
conf — see above), (after `mail-setup`)
the same `/etc/msmtprc`,
`/usr/local/lib/server-auto-upgrade/dnf-mail-relay.sh` (written whenever
either `apply --mail` or `mail-setup` runs — `mail-setup` always writes
it unconditionally, regardless of `--mail`, so `mail-test` can exercise
the real relay path right after `mail-setup` even before `apply --mail`
ever runs; `apply --mail` writes/updates it too if it differs), and (after
`telegram-setup`) the same `/etc/server-auto-upgrade/telegram.conf`,
`/usr/local/lib/server-auto-upgrade/telegram-notify.sh` and
`/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh` (a
pre-run journal-cursor snapshot, taken via `ExecStartPre=-` exactly like
the apt backend's own pre-run byte-offset snapshot — not the
post-run-cursor design an earlier revision used, which left the very
first run after `telegram-setup` with nothing to diff against) plus
`/etc/systemd/system/sau-telegram-notify.service` and
`/etc/systemd/system/dnf5-automatic.service.d/50-server-auto-upgrade-telegram.conf`.
Every file above carries
a `# managed by server-auto-upgrade` header. (`telegram-setup` also
leaves a small runtime state file, `/var/lib/server-auto-upgrade/telegram-run-offsets`
— not one of the headered/backed-up files above, since on the apt backend
it is regenerated before every `apt-daily-upgrade.service` run, and on the
dnf5 backend it holds the pre-run journal cursor, overwritten before every
`dnf5-automatic.service` run and only ever read, never advanced, by the
hook itself; `telegram-remove` deletes it directly instead of restoring it
from a backup, and it is never one of the files `rollback` restores
either — it is pure runtime bookkeeping, not configuration, and is
deliberately excluded from the managed/backed-up file list, so a
`rollback` run right after `telegram-remove` leaves it missing, not
restored. That's harmless: the snapshot script itself IS restored (it is
one of the managed files above), so the very next scheduled upgrade
run's own `ExecStartPre=-` regenerates a fresh cursor before that run
starts regardless — the exact same no-prior-cursor-yet case the hook's
own STATE_MISSING handling already covers for the very first run after
`telegram-setup`.) Every state-changing
command (`apply`, `mail-setup`, `telegram-setup`, `telegram-remove`) takes
its own fresh backup of every owned file's then-current state, the moment
*that* command first needs to write (or remove) something, to
`/var/backups/server-auto-upgrade/<ts>/`. `rollback` always restores the
single newest backup directory — in other words, it undoes only the one
state-changing command that ran most recently, not a specific one of
`apply`/`mail-setup`/`telegram-setup`/`telegram-remove` by name. This
applies to `telegram-remove` exactly like the others: run `rollback`
immediately after it and it restores Telegram to its pre-removal state,
the same way it would restore any other command's change. To undo an
older command specifically (e.g. `telegram-setup` after a later `apply`), run `rollback`
immediately after that command and before running any other state-changing
command — this is exactly why the workflow below runs `apply` before
`mail-setup`/`telegram-setup`, not after. To disable Telegram notifications
specifically, at any later time, run `telegram-remove` instead — unlike
`rollback`, it always targets Telegram's own files regardless of what has
run since `telegram-setup`. There is no equivalent remove command for
`mail-setup`; to disable mail reporting, run `rollback` immediately after
`mail-setup` (before anything else runs), or edit `/etc/msmtprc` by hand.

### Limitations

The Telegram notification hook derives package names and error detail by
pattern-matching unattended-upgrades' and dpkg's own default English
(C-locale) log wording (apt backend), or dnf5automatic's own English
message strings read back from the journal (dnf5 backend). Neither
backend forces a locale on the upgrade unit itself — only on the hook's
own, separate process — so on a target whose system default locale is not
English, those tools may log translated text instead, which the hook's
patterns will not match. A failing run still triggers a notification
either way (it depends on the systemd unit's own `Result`, never on log
text), but the package list and log-derived error detail may be silently
missing from the message in that case. On the apt backend this wording
comes from dpkg and unattended-upgrades themselves, not from anything
Ubuntu-specific — confirmed directly against a real `debian:12` container,
where `unattended-upgrade --dry-run --debug` logs the identical `Allowed
origins are: ...`/`No packages found that can be upgraded unattended...`
phrasing this plugin already parses — so the hook's log patterns need no
distro-specific variants.

On the dnf5 backend, the "Upgrading"/"Cleanup" package-list lines the hook
parses were confirmed against a real `dnf5 automatic --installupdates
--downloadupdates` run in a fresh `fedora:42` container (16 genuine
package upgrades); "Installing"/"Removing"/"Reinstalling"/"Downgrading"
lines are matched on the same shape by convention (libdnf5's own
transaction-table output uses it consistently for every action kind) but
were not independently captured live, since that run only exercised
upgrades. `--blacklist` is accepted and validated locally like any other
option but is **never applied** on Fedora (`BLACKLIST_UNSUPPORTED_ON_FEDORA`
warning) — dnf's own package-exclusion option matches shell globs, not
Python regexes, and translating one into the other is not a safe general
operation. `--dl-limit`'s mapping to dnf's `throttle` option carries the
same KB/s unit SAU_DL_LIMIT is already documented and validated as, with
only the suffix changed (`throttle = <KBPS>k`); dnf5/libdnf5 do not
publicly document whether that `k` is parsed as 1000 or 1024 bytes, so
this is an approximation, not a byte-exact guarantee, the same way apt's
own `Acquire::http::Dl-Limit` already is.

## Workflow

1. Resolve `SKILL_DIR` — the directory containing this `SKILL.md` — and use
   its absolute path, since plugin installs may live in a runtime cache.
2. Always run `check` first and summarize it for the user: OS, whether the
   package is installed, whether an MTA is present, and what would change.
3. Ask the setup questions below, unless the user's own request already
   answered them. Use AskUserQuestion when it is available; otherwise ask in
   plain chat. Show the resulting profile before proceeding. Only collect
   answers here — do **not** run `mail-setup`/`telegram-setup` yet; see step
   5 for why they must come *after* `apply`, not before it.
   - **Update scope:** security only (default), or security plus
     `-updates`. One line on the trade-off: `-updates` pulls in more fixes
     but also more behavior changes.
   - **Reboot:** no automatic reboot (default), or reboot at `HH:MM` server
     local time. If yes, also ask whether to reboot while users are logged
     in (default no). Turn this on only when the user explicitly asks for
     an automatic reboot.
   - **Mail report:** off (default), or on. If on, ask for the recipient
     address and the report mode (`on-change` default, `only-on-error`, or
     `always`). If `check` showed no MTA, ask "Cài msmtp và cấu hình Resend
     không?" (install and configure msmtp via Resend?). If yes, ask the user
     for a From address on a domain they have already verified with their
     mail provider (Resend) and the 1Password reference, unless already
     known. If no, keep today's `NO_MTA` warning behavior — the plugin
     otherwise never installs an MTA.
   - **Telegram notifications:** off (default), or on — independent of the
     mail report above, offer it regardless of whether mail is enabled. If
     on, ask for the chat id (or `@channelname`) and the 1Password
     reference for the bot token, unless already known, and the report
     mode (`on-change` default, `only-on-error`, or `always`).
   - Do **not** ask about `--blacklist`, `--upgrade-time`, `--needrestart`
     or `--dl-limit`. Apply those only when the user explicitly requests them.
4. Run `apply` with the resulting profile (including `--mail`/`--mail-report`
   if mail reporting was requested — that flag only writes the apt.conf
   `Mail`/`MailReport` directive and works independently of whether
   `mail-setup` has run yet).
5. **Only now**, after `apply` has completed, run `mail-setup`
   (then `mail-test`) and/or `telegram-setup --test` if the user asked for
   either. This order matters for `rollback` (see its description below):
   `rollback` always undoes only the single most recently run
   state-changing command, so running `apply` first means a later
   `rollback` run right after `mail-setup`/`telegram-setup` correctly
   undoes just that command, instead of silently undoing `apply` while
   leaving `mail-setup`/`telegram-setup` untouched.
6. Report the verification results (`verify` block: apt-config dump, timer
   status, `unattended-upgrade --dry-run`, reboot-required state).
7. Offer `status`. For undoing a change, offer `rollback` (undoes whichever
   state-changing command ran most recently — tell the user to ask for it
   immediately after a specific command, before running anything else that
   changes files, if they want to undo that one specifically) and, for
   Telegram specifically, `telegram-remove` (disables it at any later time
   regardless of what else has run since `telegram-setup`). These are
   both "undo" actions, not part of the normal setup flow above.

### Mail relay prerequisites (for `mail-setup`)

- The sender domain is verified in Resend (the user does this themselves).
- There is a send-only Resend API key for that domain, stored in
  1Password, referenced as `op://vault/item/field`.
- The 1Password CLI (`op`) is installed and signed in on the control
  machine — `mail-setup` calls `op read` locally; the key only ever
  crosses the SSH connection over stdin, never as an argument, environment
  variable visible to unrelated processes, or logged value.

### Telegram prerequisites (for `telegram-setup`)

- A Telegram bot already created (via @BotFather) and its token stored in
  1Password, referenced as `op://vault/item/field`.
- The chat id (or `@channelname`) the bot should post to — the user
  obtains this themselves (e.g. by messaging the bot and checking
  `getUpdates`, or Telegram's own chat-info tooling).
- The 1Password CLI (`op`) is installed and signed in on the control
  machine — `telegram-setup` calls `op read` locally; the bot token only
  ever crosses the SSH connection over stdin, the same way the mail
  relay's API key does.

## Commands

```bash
SKILL_DIR=/absolute/path/to/server-auto-upgrade

python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" check my-server
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" apply my-server \
  --accept-new-hostkey \
  --reboot 03:30 \
  --mail admin@example.com --mail-report on-change
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" status my-server

python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" mail-setup my-server \
  --from server-updates@example.com \
  --key-ref "op://vault/item/field" \
  --test-to admin@example.com
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" mail-test my-server \
  --to admin@example.com

python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" telegram-setup my-server \
  --chat-id "-1001234567890" \
  --token-ref "op://vault/item/field" \
  --report on-change --test
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" telegram-test my-server
```

Undoing a change (never part of the normal flow above — see
[Scope](#scope) for exactly what each one undoes):

```bash
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" rollback my-server
python3 "$SKILL_DIR/scripts/server-auto-upgrade.py" telegram-remove my-server
```

`TARGET` is an `~/.ssh/config` alias or `user@host`; add `-p PORT` and
`-i KEY` as needed. Every subcommand prints exactly one JSON object with
`ok`, and either `error.code`/`error.message`/`error.hint` on failure, or
the result fields (`os`, `changed`, `files`, `verify`, `warnings`, ...) on
success. Exit code is 0 on success, 1 on failure, 130 on Ctrl-C.

### `mail-setup` / `mail-test`

| Subcommand | Options | Effect |
|---|---|---|
| `mail-setup TARGET` | `--from ADDR` (required), `--key-ref op://...` (required), `--test-to ADDR` (optional) | Reads the Resend API key locally with `op read`, installs `msmtp-mta` (apt) or `msmtp` (Fedora — its own package already wires into the system `sendmail` alternative, no separate `-mta` subpackage needed), and writes root-only `/etc/msmtprc` configured for Resend SMTP (`smtp.resend.com`, port 465). The configured sender is used for unattended-upgrades'/dnf5automatic's own reports and any caller that does not pass `-f`/`--read-envelope-from` itself. Sends a test mail if `--test-to` is given. Idempotent. |
| `mail-test TARGET` | `--to ADDR` (required) | Sends one test message through `/usr/sbin/sendmail -oi -t`. On failure, reports a fixed diagnostic keyed on msmtp's numeric exit status — never its own stderr text, which a misbehaving server could use to echo the key back. |

`--from` and `--to`/`--test-to` follow the same address rules as `--mail`.
`--key-ref` must start with `op://`. The API key never appears in argv
(local or remote, including the sudo command line), in any process's
environment, in JSON output, in an error message, or in a log: the local
CLI reads it once with `op read`, and the remote command's own `read`
consumes it as the very first line of stdin and hands it to the agent on
a private file descriptor — never an environment variable — before the
agent script itself starts parsing its own stdin; see
`MAIL_SETUP_REMOTE_CMD` in `scripts/server-auto-upgrade.py`.

**Sender forcing is not a root security boundary.** `from` plus
`set_from_header on` make the configured sender apply to
unattended-upgrades' own reports and to any caller that does not pass
`-f`/`--read-envelope-from` to msmtp itself — not an unconditional
guarantee against every possible invocation. A root caller could still
override it by passing those flags directly, but root can already edit
`/etc/msmtprc`, so this is not treated as a boundary to defend.

### `telegram-setup` / `telegram-test` / `telegram-remove`

| Subcommand | Options | Effect |
|---|---|---|
| `telegram-setup TARGET` | `--chat-id ID` (required), `--token-ref op://...` (required), `--report on-change\|only-on-error\|always` (optional, default `on-change`), `--test` (optional) | Reads the bot token locally with `op read`, installs `curl`, and writes a root-only `/etc/server-auto-upgrade/telegram.conf` plus a standalone notification hook wired to run after every `apt-daily-upgrade.service` run via a systemd drop-in (`OnSuccess=`/`OnFailure=`) and its own oneshot unit. The same drop-in's `ExecStartPre=-` (leading dash: a failure here can never fail or skip `apt-daily-upgrade.service` itself) runs a snapshot script that records the current byte size AND inode of the unattended-upgrades log and its dpkg transaction log into a root-only runtime state file immediately before every invocation; the hook later parses only the bytes appended after those offsets (detecting log rotation via the recorded inode, not just a size comparison), binding its output to that exact run without ever comparing timestamps. If that state is missing (e.g. a run before this plugin's drop-in existed, or the state file was lost), no log data is ever parsed for that run — it sends only under `always`, or when the systemd unit itself reports failure, noting plainly that package/error data was unavailable. It derives upgrades from the dpkg log's own `Unpacking <pkg> (<new>) over (<old>) ...` lines (installs from a plain `Unpacking <pkg> (<ver>) ...` with no `over (`, reported separately; the u-u log's own pre-install `Packages that will be upgraded` line is used only as a last-resort fallback, reported as "planned" and never relabeled as completed), and removed/held-back packages from the u-u log's own `auto-removed`/`kept back` lines — any of those (not the reboot-required flag, which is reported purely as context) triggers `on-change`. Errors come from the u-u log's own failure lines (case-insensitive) and `apt-daily-upgrade.service`'s systemd `Result`/exit status. Applies `--report`'s policy (`Unattended-Upgrade::MailReport` semantics) and posts to Telegram's `sendMessage` API — status/hostname/reboot/error details are capped individually and come first, never truncated away entirely; only the package section is cut (on a UTF-8 character boundary) to fit the 4096-byte cap, with a final whole-message safety-net cut as a last resort. A curl/network failure here can never fail the upgrade unit itself; it runs strictly afterward, as a separate unit. Sends an immediate test message if `--test` is given. Idempotent. Independent of `mail-setup`/`--mail` — enabling one never touches the other. |
| `telegram-test TARGET` | none | Sends one test message through the already-configured bot/chat, reading the token back from `/etc/server-auto-upgrade/telegram.conf`. |
| `telegram-remove TARGET` | none | Idempotent: backs up, then removes every Telegram-owned file (conf, hook, snapshot script, service, drop-in) that carries this plugin's own `# managed by server-auto-upgrade` header, plus the runtime state file, and reports exactly what was removed and what was skipped (a path that exists but does NOT carry the header — e.g. an operator's own file at the same name — is left alone, never deleted outright). Reloads systemd if anything with a unit was actually removed. Disables Telegram notifications at any time, regardless of what has run since `telegram-setup` — unlike `rollback`, which only ever undoes the single most recently run command. A second call reports `changed: false` and `removed: []`. |

`--chat-id` accepts a signed integer (including the `-100…` form Telegram
uses for supergroups/channels) or an `@channelname` (5-32 characters,
must start with a letter). `--token-ref` must start with `op://`. The bot
token never appears in argv (local or remote, including the sudo command
line), in any process's environment, in JSON output, in an error message,
or in a log — it crosses the SSH boundary the exact same way the mail
relay's API key does (see `MAIL_SETUP_REMOTE_CMD`, reused as
`TELEGRAM_SETUP_REMOTE_CMD`, in `scripts/server-auto-upgrade.py`). On a
send failure, only Telegram's own numeric `error_code` and the HTTP
status are ever surfaced — its JSON `description` field is never
returned at all, however safe it may look (it is served by
`api.telegram.org` itself over TLS and never echoes the token back in
practice), to avoid any residual risk of the token leaking through it in
some future or malformed response.

`check`/`status` report `telegram_configured` as one of four states, not
a plain boolean: `"true"` (the drop-in, hook, snapshot script and notify
unit all carry this plugin's header, AND the conf exists and is
non-empty), `"false"` (nothing Telegram-related is present at all),
`"incomplete"` (any other subset — e.g. the conf without the drop-in, or
the drop-in without a conf — including right after `telegram-setup` was
interrupted, or a file was deleted out of band without `telegram-remove`),
or `"unknown"` (every unit is present with its header, but the conf's
existence genuinely can't be determined, even via a `sudo -n` fallback —
a rare permissions edge case, never guessed at either way).

### `apply` options (the policy profile)

| Option | Effect |
|---|---|
| `--include-updates` | Apt: appends the `-updates` origin (Ubuntu/Debian/64-bit Raspberry Pi OS; a no-op with a warning on Raspbian, which has no separate updates suite — see [Security-update origins per distro](#security-update-origins-per-distro)). Fedora: sets `upgrade_type = default` instead of `security`. |
| `--reboot HH:MM [--reboot-with-users]` | Enables automatic reboot at that time on every backend (see [apt vs. dnf5 backend](#apt-vs-dnf5-backend) for how Fedora maps `--reboot-with-users`). |
| `--mail ADDR [--mail-report MODE]` | Enables mail reporting (`on-change` default) on every backend. On Fedora this also enables dnf5automatic's own `command_email` emitter, routed through the owned `dnf-mail-relay.sh` wrapper. |
| `--blacklist REGEX` (repeatable) | Apt: adds a `Package-Blacklist` entry. The entry must not contain a double quote, a backslash, or control characters (it is rendered into an apt.conf quoted string, and those characters could otherwise break out of it); it is validated locally and again, independently, on the target, including its regex syntax (unattended-upgrades evaluates it as a Python regex). On `check`/`--dry-run`, if the target has no python3 yet (nothing has installed it), the syntax check is skipped with a `BLACKLIST_REGEX_UNCHECKED` warning rather than failing; a real `apply` installs `unattended-upgrades` (which depends on python3) first if needed, still before writing any config file, so a genuinely invalid regex is always caught before `--blacklist` actually takes effect. **Fedora: never applied** — a `BLACKLIST_UNSUPPORTED_ON_FEDORA` warning explains why (see [apt vs. dnf5 backend](#apt-vs-dnf5-backend)). |
| `--upgrade-time HH:MM` | Writes the `apt-daily-upgrade.timer` (apt) or `dnf5-automatic.timer` (Fedora) override. |
| `--needrestart list\|auto` | Writes the needrestart override on Ubuntu 24.04/26.04 (fixed version gate; a no-op on Ubuntu 22.04/20.04). On Debian and Raspberry Pi OS, writes it only if the `needrestart` package is actually installed on the target (never by default there, but honored if installed by hand); otherwise a `NEEDRESTART_NOT_INSTALLED` warning, not a silent no-op. On Fedora, never writes anything at all — needrestart's Fedora package ships only a dnf4 Python plugin that dnf5 never loads, even with the package installed by hand — and always emits a `NEEDRESTART_UNSUPPORTED_ON_FEDORA` warning instead. |
| `--dl-limit KBPS` | Caps download bandwidth (`Acquire::http::Dl-Limit` on apt, `throttle` on Fedora — same KB/s unit on both). |
| `--dry-run` | Renders and diffs, writes nothing. |
| `--accept-new-hostkey` | Maps to `StrictHostKeyChecking=accept-new`. Never `no`. |
| `--allow-eol` | Required to proceed on Ubuntu 20.04, Debian 11 (bullseye), Raspberry Pi OS bullseye, or Fedora 41. Fedora 40 and below has no `--allow-eol` escape hatch at all: it fails closed unconditionally (see [Scope](#scope)). |

## Guardrails

- Never ask for or accept a password. Authentication is key or agent only.
- Never use `StrictHostKeyChecking=no`.
- On `HOSTKEY_UNKNOWN`, explain how to verify the server's fingerprint out
  of band, and offer `--accept-new-hostkey` only after the user agrees.
- Turn on automatic reboot only when the user explicitly asks for it.
- `check` and `status` are read-only and need no privilege on the target;
  `apply`, `rollback`, `mail-setup`, `mail-test`, `telegram-setup`,
  `telegram-test` and `telegram-remove` require root or passwordless
  `sudo -n`.
- The Resend API key never appears in argv, an environment variable
  visible to an unrelated process, JSON output, an error message, or a
  log. Never print a real key when showing `mail-setup` output to the
  user.
- `/etc/msmtprc` is root-only (mode 0600): the relay only ever works for
  processes running as root, which is exactly how unattended-upgrades
  itself sends mail. Non-root senders cannot use it.
- The Telegram bot token never appears in argv, an environment variable
  visible to an unrelated process, JSON output, an error message, or a
  log. Never print a real token when showing `telegram-setup` output to
  the user. `/etc/server-auto-upgrade/telegram.conf` is root-only (mode
  0600), same as `/etc/msmtprc`.

## Error codes

| Code | Meaning | Remediation |
|---|---|---|
| `BAD_ARGS` | A local argument failed validation. | Fix the flag the message names. |
| `SSH_FAILED` | Could not connect or run the command. | Check connectivity, target, port and key. |
| `HOSTKEY_UNKNOWN` | The server's host key is not yet trusted. | Verify the fingerprint, then re-run with `--accept-new-hostkey`. |
| `SUDO_REQUIRED` | Not root and `sudo -n true` fails. | Configure passwordless sudo for this user, or connect as root. |
| `UNSUPPORTED_OS` | Not Ubuntu, Debian, Raspberry Pi OS or Fedora 41-44, or an unsupported version of one of them. | Use a supported release (see [Scope](#scope)); pass `--allow-eol` for Ubuntu 20.04/Debian, Raspberry Pi OS 11 (bullseye) or Fedora 41 — Fedora 40 and below has no `--allow-eol` escape hatch. |
| `DPKG_LOCK_TIMEOUT` | dpkg lock held past 600s (apt backend). | Usually a fresh VM still running `apt-daily`; retry shortly. |
| `APT_FAILED` | `apt-get install` failed (apt backend). | Check the hint for the apt error and the server's sources. |
| `DNF_LOCK_TIMEOUT` | The dnf5 lock was held by another process (Fedora). | Usually a concurrent `dnf5`/`dnf5-automatic.timer` run; retry shortly. |
| `DNF_FAILED` | `dnf5 install` failed (Fedora). | Check the hint for the dnf5 error and the server's repos. |
| `VERIFY_FAILED` | Post-apply verification failed: the effective config is missing an expected setting (`apt-config dump` on apt, the EFFECTIVE merged value across the stock file and `/etc/dnf/automatic.conf` on Fedora, read with `apply`'s own already-elevated privilege), that same Fedora config chain could not be read back at all even with that privilege, the dry-run check reported errors (`unattended-upgrade --dry-run` / `dnf5 automatic --no-installupdates --no-downloadupdates`), or (only when systemd is actually present) the upgrade timer isn't enabled or isn't active. | Check the hint; the files were written but may need investigation. |
| `NO_BACKUP` | `rollback` with no prior `apply`. | Run `apply` at least once before rolling back. |
| `APPLY_FAILED` | A generic fallback for any unexpected failure in a write/backup/rollback step that doesn't fit a more specific code above (for example, a failed `mktemp` or a mid-operation I/O error). An `EXIT` trap on the remote agent guarantees this is still reported as one structured JSON object rather than the script dying silently under `set -e`. Also used when a real `apply` has `--blacklist` entries but python3 is still absent after installing `unattended-upgrades` (which depends on it): `apply` fails closed here rather than let the blacklist take effect unvalidated — `check`/`--dry-run` only warn with `BLACKLIST_REGEX_UNCHECKED` in the same situation, since they cannot install anything to fix it. It is also used when `mail-setup` installs msmtp (`msmtp-mta` on apt, `msmtp` on Fedora) but post-apply verification (sendmail resolving to msmtp, `/etc/msmtprc` at mode 0600, `msmtp --pretend` parsing the config) does not pass. | Check the hint (the failing command and exit code); re-run, and investigate target disk space/permissions, or why `unattended-upgrades` isn't actually pulling in python3, if it recurs. |
| `SECRET_UNAVAILABLE` | `mail-setup`/`telegram-setup` could not retrieve the API key/bot token: the `op` CLI is missing, not signed in, `op read` failed, it returned an empty value, or the value's shape is wrong (for `mail-setup`: over 256 characters, or characters outside letters/digits/underscore/dash; for `telegram-setup`: not `<digits>:<30-50 letters/digits/underscore/dash>` — checked locally and again, independently, on the target). | Check that `op` is installed and signed in, that `--key-ref`/`--token-ref` points at a readable 1Password item, and that the item holds a plain Resend key or Telegram bot token rather than something else. |
| `MAIL_SEND_FAILED` | `mail-setup --test-to` or `mail-test` could not send through `/usr/sbin/sendmail`. The hint is a fixed message keyed only on sendmail's numeric exit status (auth failure, relay unreachable, or a generic fallback) — msmtp's own stderr is deliberately never captured or returned, since a misbehaving or malicious SMTP server could put the submitted key into it in more encodings than any redaction could reliably catch. | Check the hint's category; for more detail, run `msmtp --debug` manually on the target. Usually means verifying the Resend domain and that the key has send access. |
| `TELEGRAM_NOT_CONFIGURED` | `telegram-test` ran before `telegram-setup`, or `/etc/server-auto-upgrade/telegram.conf` is present but missing the token or chat id. | Run `telegram-setup` first. |
| `TELEGRAM_SEND_FAILED` | `telegram-setup --test` or `telegram-test` could not deliver via the Telegram `sendMessage` API: `curl` is missing, the request could not reach `api.telegram.org`, or the API itself rejected it. When the API responded with a JSON error, only its numeric `error_code` and the HTTP status are surfaced — its own `description` text is never returned, to avoid any residual risk of leaking the bot token through it; otherwise a generic network-failure hint is used. | Check the error code against Telegram's own Bot API error reference; for an API rejection, verify the bot token and that the bot has actually been added to the target chat/channel. For a network failure, check connectivity to `api.telegram.org` from the target. |

## Local regression checks

```bash
cd "$SKILL_DIR"
python3 -B -m unittest discover -s scripts/tests -v
```

These cover local argument validation, the ssh argv builder (default flags,
`accept-new` only with the flag, `StrictHostKeyChecking=no` never appearing,
`mail-setup`'s read-then-exec-on-fd-3 remote command), environment-preamble
quoting, JSON result parsing (valid, junk-prefixed, absent, host-key
failure, timeout), the remote agent's rendering for the default and
full-options profiles via a sandboxed `--transport-cmd` hook, that the
Resend API key never reaches argv, the env preamble, or a JSON result
(with a fake `op` response and a canary string standing in for the key),
and that the SAU_SMTP_TEST_HOST/PORT and SAU_TEST_MODE test-only hooks
have no effect when set in the real CLI's own environment (they are only
ever injected in-process by the test suite itself). A separate
Docker-gated suite (`SAU_DOCKER_TESTS=1`, same command) runs the real
agent in `ubuntu:22.04`/`24.04`/`26.04` and `debian:12`/`13` containers end
to end — check, apply (on Debian, also exercising `--include-updates` and
proving the rendered `Origins-Pattern` lines parse via the real
`apt-config`), a second idempotent apply, and a byte-for-byte rollback,
plus a `debian:11` EOL case (rejected without `--allow-eol`, accepted with
it), and the same apply/rollback lifecycle for `mail-setup`/`mail-test`
against a local fake SMTP sink (proving sender forcing, that the key never
appears in `ps`, `/proc/*/environ` or `/proc/*/cmdline` — including when
every secret-touching variable name is pre-exported and the remote shell
starts with `allexport` already on — and that `--test-to`/`mail-test` both
deliver as a non-root NOPASSWD sudo user) — plus a fake sink that echoes a
submitted key back in three different encodings, proving
`MAIL_SEND_FAILED`'s hint is always the fixed, exit-status-keyed
diagnostic rather than any server-supplied text, and a `rockylinux:9`
negative case for the genuinely unsupported-distribution path (Fedora
itself is supported now - see `FedoraIntegrationTests` below). Raspbian and the
64-bit Raspberry Pi OS flavour have no official Docker image, so their OS
detection and `Origins-Pattern` rendering (including the
`archive.raspberrypi.com`/`raspberrypi.org` apt-source sniffing that tells
the 64-bit flavour apart from plain Debian) are instead covered by the
non-Docker-gated, always-run `DebianOriginsTests`/`RaspbianOriginsTests` in
`scripts/tests/test_cli.py`, against synthetic `/etc/os-release` and apt
sources files under a sandboxed `SAU_ROOT` — the same mechanism
`RenderingIntegrationTests` already uses for Ubuntu. The same Docker-gated
suite also
covers `telegram-setup`/`telegram-test`/`telegram-remove` end to end
against a local fake HTTP sink standing in for `api.telegram.org` (reached
via a `SAU_TEST_MODE`-only `SAU_TG_API_BASE` override, exactly like
`SAU_SMTP_TEST_HOST`/`PORT` for mail) — the full lifecycle (fresh setup,
`--test` delivering, a second idempotent setup, `telegram-test`,
`check`/`status` reporting every `telegram_configured` state including
`"incomplete"` both ways (conf without drop-in, drop-in without conf), and
a byte-for-byte rollback removing every Telegram file); that the bot token
never appears in `/proc/*/environ`, `/proc/*/cmdline` or any JSON output;
that a Telegram API error surfaces only its numeric `error_code`, never
its `description`, regardless of what that description contains; that
`telegram-remove` removes only headered files and reports an unrelated
file at the same path as skipped, leaving it in place; and that
`telegram-test` fails closed with `TELEGRAM_NOT_CONFIGURED` before any
setup has run. The notification hook itself is driven against the real,
installed run-offset snapshot script (never a timestamp override) with
realistic log fixtures using unattended-upgrades'/dpkg's own verbatim
wording (cited inline in each test) for: a confirmed upgrade vs. a fresh
install (the dpkg log's `over (` distinction), an auto-removal failure,
held-back-only and removed-only packages, a reboot flag that never
triggers `on-change` by itself, a missing run-offset state file (both
"must not send" and "sends under `always`/on failure, with a data-missing
note"), a snapshot invocation that fails outright (inode-quota-exhausted
tmpfs) and correctly clears a stale state file rather than leaving it,
log rotation detected by inode, and an oversized hostname plus a huge
single error-detail line that still keep the final message at or under
4096 bytes. A separate test confirms `write_managed_file()` never chmods
a directory it did not itself create. The real Telegram API is never
contacted by this suite.

`FedoraIntegrationTests` covers the dnf5 backend the same way, against
real `fedora:42`/`43`/`44` containers: check/apply (default and
full-options profiles, including `--include-updates`, `--dl-limit`,
`--needrestart` always warning `NEEDRESTART_UNSUPPORTED_ON_FEDORA` and
never writing a conf even with the package actually installed, and
`--blacklist`'s `BLACKLIST_UNSUPPORTED_ON_FEDORA` warning), a second
idempotent apply, a byte-for-byte rollback, a `fedora:40` EOL-style
rejection (no `--allow-eol` escape hatch at all below Fedora 41, unlike
the apt-side EOL releases), real captured dnf5 automatic output fixtures
driving the Telegram hook's package/failure parsing, and the
`mail-setup`/`mail-test` lifecycle against the same
fake SMTP sink (confirming Fedora's own `msmtp` package — not a separate
`-mta` subpackage — wires itself into the system `sendmail` alternative
automatically). Its own notification-hook coverage (real "Upgrading"/
"Cleanup" package lines, a `Transaction failed:` error case, and the
missing-journal-state send policy) runs the real installed hook through
its real `env -i` `ExecStart=`, exactly like the apt suite's own
`_run_hook()`, but feeds it canned journal text via the `SAU_TEST_MODE`-only
`SAU_TG_TEST_JOURNAL` override instead of a real `journalctl` call, since
these containers (like the apt-side ones) have no real systemd/journald
PID 1 to produce one.
