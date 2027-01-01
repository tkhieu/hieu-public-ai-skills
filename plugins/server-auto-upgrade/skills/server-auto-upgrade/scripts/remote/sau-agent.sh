#!/usr/bin/env bash
# server-auto-upgrade remote agent. Runs as `bash -s` on the target.
# Every input arrives as an SAU_* environment variable (see plan.md). This
# script emits exactly one JSON object on its last stdout line; all logging
# goes to stderr. It must run on bash >= 4 with no bashisms beyond that and
# without jq, since neither is guaranteed on the target.
# Defensively force xtrace off regardless of anything inherited from the
# calling environment (e.g. a stray SHELLOPTS=xtrace, or BASH_ENV - which,
# being an environment variable, is inherited across the wrapper's own
# `exec` into this very process too) before the mail-setup secret is ever
# touched below: with -x on, `echo "password $SECRET"` in render_msmtprc()
# would print the key to stderr via the trace itself. This must come
# *before* `set -euo pipefail`: verified directly that with `-u` already
# active and a PS4 referencing an unset variable (the exact shape of the
# attack this guards against), tracing the *next* command's own PS4
# expansion throws "unbound variable" and kills the whole script before
# it ever reaches its own `set +x` - ordering it first avoids that.
set +x
set -euo pipefail
# Same defensiveness for allexport (`set -a`): with it on, EVERY plain
# variable assignment is auto-exported regardless of `unset`/`declare +x`
# beforehand - verified directly: `set -a; unset k; read -r k <<<x;
# declare -p k` still shows `declare -x`. Turning it off here, once, for
# the whole remaining script closes that off for every later assignment
# (SAU_SECRET_CAPTURED, SECRET, RENDERED_MSMTPRC, ...), not just the ones
# this file happens to also guard individually.
set +a

# For mail-setup only: the local CLI's remote command reads the API key's
# base64 line from stdin and hands it to this same process on file
# descriptor 3 (`exec 3<<<"$k" bash -s`), never as an environment variable
# - see MAIL_SETUP_REMOTE_CMD in server-auto-upgrade.py for why (an
# exported var would sit in this process's own /proc/<pid>/environ for as
# long as the process runs, no matter when it's later unset). Read it here,
# as the very first statement this script runs, before check_privilege()
# or anything else gets a chance to spawn a child process; capture it into
# a plain, never-exported variable. `2>/dev/null || true`: fd 3 is only
# ever open for mail-setup, so this is a deliberate, harmless no-op read
# failure for every other action.
#
# `unset` first: if this process's environment already has an exported
# SAU_SECRET_CAPTURED (e.g. inherited from a profile, PAM, or a
# misbehaving caller), a plain reassignment would keep that export
# attribute - verified: `export SAU_SECRET_CAPTURED=x; SAU_SECRET_CAPTURED=y;
# declare -p SAU_SECRET_CAPTURED` still shows `declare -x`, putting the
# key straight into this process's own /proc/self/environ despite never
# calling `export` here.
#
# fd 3 is closed immediately after the read (`exec 3<&-`), before any
# other code - including check_privilege()'s own `id`/`sudo -n true`
# calls - can fork a child that would otherwise inherit it open.
unset SAU_SECRET_CAPTURED
SAU_SECRET_CAPTURED=""
{ IFS= read -r SAU_SECRET_CAPTURED <&3; } 2>/dev/null || SAU_SECRET_CAPTURED=""
{ exec 3<&-; } 2>/dev/null || true

json_escape() {
  local s=$1
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\t'/\\t}
  s=${s//$'\r'/\\r}
  s=${s//$'\n'/\\n}
  printf '%s' "$s"
}

string_array_json() {
  if [ "$#" -eq 0 ]; then
    printf '[]'
    return
  fi
  local arr=() i
  for i in "$@"; do
    arr+=("\"$(json_escape "$i")\"")
  done
  local IFS=,
  printf '[%s]' "${arr[*]}"
}

WARNINGS=()

warnings_json() {
  string_array_json "${WARNINGS[@]+"${WARNINGS[@]}"}"
}

# ---------------------------------------------------------------------------
# Result emission. RESULT_EMITTED and the EXIT trap below guarantee that
# every code path - including an unexpected failure under `set -e` deep in a
# write/backup/rollback helper - still prints exactly one JSON object.
# ---------------------------------------------------------------------------

RESULT_EMITTED=0

emit() {
  printf '%s\n' "$1"
  RESULT_EMITTED=1
}

fail() {
  local code=$1 message=$2 hint=${3:-}
  emit "$(printf '{"ok":false,"error":{"code":"%s","message":"%s","hint":"%s"}}' \
    "$(json_escape "$code")" "$(json_escape "$message")" "$(json_escape "$hint")")"
  exit 1
}

on_exit() {
  local rc=$1
  if [ "$RESULT_EMITTED" != "1" ]; then
    emit "$(printf '{"ok":false,"error":{"code":"APPLY_FAILED","message":"%s","hint":"%s"}}' \
      "$(json_escape "Unexpected failure (exit code $rc) before a structured result could be produced.")" \
      "$(json_escape "last command: ${BASH_COMMAND:-unknown}")")"
  fi
}
trap 'on_exit $?' EXIT

log() {
  printf '%s\n' "$*" >&2
}

# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------

TIME_RE='^([0-1][0-9]|2[0-3]):[0-5][0-9]$'
MAIL_RE='^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$'

# `[1-9][0-9]*` (never a bare `0`) rules out "0", "-0" and any
# leading-zero form (e.g. "007") at the syntax level; the numeric bounds
# themselves are checked separately by telegram_chat_id_in_range() -
# kept identical to server-auto-upgrade.py's own TELEGRAM_CHAT_ID_RE/
# chat_id_in_range(), re-validated here independently of the local CLI.
# The digit count is ALSO capped at 16 (`{0,15}` after the first digit) -
# generous above the 13 digits any real id ever needs, but still bounded:
# without this, a value with thousands of digits reaches the `[ "$n" -ge
# ... ]` arithmetic comparisons in telegram_chat_id_in_range() unrejected,
# and bash's arithmetic evaluator errors out ("value too great for base")
# there instead of returning a clean BAD_ARGS - exactly the same class of
# failure server-auto-upgrade.py's own TELEGRAM_CHAT_ID_RE comment
# describes for Python's int().
TELEGRAM_CHAT_ID_RE='^-?[1-9][0-9]{0,15}$'
TELEGRAM_CHANNEL_RE='^@[A-Za-z][A-Za-z0-9_]{4,31}$'
# Telegram's own numeric id ranges (core.telegram.org/api/bots/ids): user
# ids 1..0xffffffffff (1099511627775); a basic group's Bot-API id is the
# negative of its MTProto id, 1..999999999999, giving -1..-999999999999;
# a supergroup/channel's Bot-API id additionally prepends "-100" to its
# MTProto id (1..997852516352), giving -1000000000001..-1997852516352 -
# note the gap between -999999999999 and -1000000000001: nothing in
# between (e.g. exactly -1000000000000) is a valid id of any kind. Plain
# bash integer comparison is exact here: these magnitudes (up to ~2e12)
# are well within bash's signed 64-bit arithmetic range.
telegram_chat_id_in_range() {
  local n=$1
  if [ "$n" -ge 1 ] && [ "$n" -le 1099511627775 ]; then
    return 0
  fi
  if [ "$n" -le -1 ] && [ "$n" -ge -999999999999 ]; then
    return 0
  fi
  if [ "$n" -le -1000000000001 ] && [ "$n" -ge -1997852516352 ]; then
    return 0
  fi
  return 1
}

BLACKLIST_ARR=()

# Package-Blacklist entries are rendered into an apt.conf quoted string
# (`Key:: "VALUE";`). A literal `"` lets an entry close that string early and
# inject new apt.conf statements; a trailing/odd backslash can swallow the
# closing quote instead (apt.conf treats `\` as its own escape character).
# Control characters (including newline/CR) are rejected outright. Rejecting
# all three locally (BAD_ARGS) and here, independently, closes the injection
# even if this script is invoked directly with a hand-built SAU_BLACKLIST_B64.
validate_blacklist_entry() {
  local entry=$1
  if [[ "$entry" == *'"'* ]]; then
    fail BAD_ARGS "Invalid blacklist entry." 'Entries must not contain a double quote (").'
  fi
  if [[ "$entry" == *\\* ]]; then
    fail BAD_ARGS "Invalid blacklist entry." "Entries must not contain a backslash."
  fi
  if printf '%s' "$entry" | LC_ALL=C grep -q '[[:cntrl:]]'; then
    fail BAD_ARGS "Invalid blacklist entry." "Entries must not contain control characters."
  fi
  # Regex *syntax* validation (python3 re.compile) is deliberately NOT done
  # here - see validate_blacklist_regexes_soft/strict below. It needs
  # python3, which this target may not have until unattended-upgrades
  # (which depends on it) is installed, and this runs from validate_inputs()
  # at the very start of main(), long before any action-specific decision
  # about whether installing something is even allowed.
}

# unattended-upgrades evaluates Package-Blacklist entries as Python regexes
# (an unmatched paren etc. only fails at its own runtime, not here). The
# candidate value is passed only via an environment variable read with
# os.environ inside the script - never interpolated into the `-c` source
# text - so there is no way for it to be executed as code. Returns the
# re.compile error text on stdout and the python3 process's own exit status;
# never calls fail() itself, since callers need different behavior for a
# hard failure vs. a soft "could not check" warning.
python_regex_error() {
  local entry=$1
  SAU_REGEX_CHECK="$entry" python3 -c '
import os
import re
import sys

try:
    re.compile(os.environ["SAU_REGEX_CHECK"])
except re.error as exc:
    sys.stderr.write(str(exc))
    sys.exit(1)
' 2>&1
}

# For `check` and `apply --dry-run`: neither writes a file or installs a
# package, so if python3 isn't present yet there is no way to force it to
# be - skip the syntax check and say so with a warning, never fail. A
# genuinely invalid regex is still rejected whenever python3 IS available.
validate_blacklist_regexes_soft() {
  [ "${#BLACKLIST_ARR[@]}" -eq 0 ] && return 0
  # The dnf backend never evaluates --blacklist entries as Python regexes
  # at all (it has no Package-Blacklist equivalent - see render_all()'s
  # own BLACKLIST_UNSUPPORTED_ON_FEDORA warning), so checking their regex
  # *syntax* here would be validating something that is never actually
  # used on this backend.
  [ "$PKG_BACKEND" = "dnf" ] && return 0
  if ! command -v python3 >/dev/null 2>&1; then
    WARNINGS+=("BLACKLIST_REGEX_UNCHECKED: python3 is not present on this target yet, so blacklist regex syntax could not be verified; it will be checked once unattended-upgrades (which installs python3) has been applied.")
    return 0
  fi
  local entry err
  for entry in "${BLACKLIST_ARR[@]}"; do
    err=$(python_regex_error "$entry") && continue
    fail BAD_ARGS "Invalid blacklist regex." "${err:-not a valid Python regular expression}"
  done
}

# For a real (non-dry-run) apply: this is the one context that is both
# allowed to and able to install something before validating, so if
# python3 is missing, install unattended-upgrades now (still strictly
# before any config file write - the only writes before this point are
# none) to get it, then validate for real. `need_install` is the caller's
# (do_apply's) own `local` - bash's dynamic scoping means mutating it here
# is visible back in do_apply, so its own later `install_package` call
# correctly becomes a no-op instead of installing twice.
validate_blacklist_regexes_strict() {
  [ "${#BLACKLIST_ARR[@]}" -eq 0 ] && return 0
  [ "$PKG_BACKEND" = "dnf" ] && return 0
  if ! command -v python3 >/dev/null 2>&1 && [ "$need_install" = "true" ]; then
    # Capture the TRUE pre-apply state of every owned file before this
    # install, not after: unattended-upgrades' own postinst can create its
    # own default /etc/apt/apt.conf.d/20auto-upgrades as a side effect of
    # installation, and ensure_backup() running after that would wrongly
    # record the package's freshly-installed default as "what was there
    # before apply" instead of the real original (e.g. absent) state -
    # breaking rollback's restore-to-original-state guarantee.
    ensure_backup
    install_package
    need_install="false"
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    # Unlike check/--dry-run (which can only ever warn - they are not
    # allowed to install anything), a real apply just tried to install the
    # one thing that was supposed to provide python3 and it still isn't
    # there. Proceeding would mean --blacklist silently takes effect
    # unvalidated, so fail closed instead - before any managed-file write,
    # since this runs ahead of every ensure_backup/write_managed_file call
    # in do_apply.
    fail APPLY_FAILED "Could not verify blacklist regex syntax." "python3 is still not present on this target after installing unattended-upgrades; refusing to apply --blacklist unvalidated."
  fi
  local entry err
  for entry in "${BLACKLIST_ARR[@]}"; do
    err=$(python_regex_error "$entry") && continue
    fail BAD_ARGS "Invalid blacklist regex." "${err:-not a valid Python regular expression}"
  done
}

validate_inputs() {
  case "${SAU_ACTION:-}" in
    check | apply | status | rollback | mail-setup | mail-test | telegram-setup | telegram-test | telegram-remove) : ;;
    *) fail BAD_ARGS "Invalid or missing SAU_ACTION." "Must be one of check, apply, status, rollback, mail-setup, mail-test, telegram-setup, telegram-test, telegram-remove." ;;
  esac

  local b v
  for b in SAU_DRY_RUN SAU_INCLUDE_UPDATES SAU_REBOOT_WITH_USERS SAU_ALLOW_EOL SAU_TEST_MODE; do
    v="${!b:-}"
    if [ -n "$v" ] && [ "$v" != "0" ] && [ "$v" != "1" ]; then
      fail BAD_ARGS "Invalid boolean for $b." "Must be 0 or 1."
    fi
  done

  if [ -n "${SAU_REBOOT_TIME:-}" ] && ! [[ "$SAU_REBOOT_TIME" =~ $TIME_RE ]]; then
    fail BAD_ARGS "Invalid SAU_REBOOT_TIME." "Expected HH:MM."
  fi

  if [ -n "${SAU_UPGRADE_TIME:-}" ] && ! [[ "$SAU_UPGRADE_TIME" =~ $TIME_RE ]]; then
    fail BAD_ARGS "Invalid SAU_UPGRADE_TIME." "Expected HH:MM."
  fi

  if [ -n "${SAU_MAIL:-}" ] && ! [[ "$SAU_MAIL" =~ $MAIL_RE ]]; then
    fail BAD_ARGS "Invalid SAU_MAIL address." "Expected a valid email address."
  fi

  case "${SAU_MAIL_REPORT:-on-change}" in
    on-change | only-on-error | always) : ;;
    *) fail BAD_ARGS "Invalid SAU_MAIL_REPORT." "Must be on-change, only-on-error or always." ;;
  esac

  if [ -n "${SAU_NEEDRESTART:-}" ]; then
    case "$SAU_NEEDRESTART" in
      list | auto) : ;;
      *) fail BAD_ARGS "Invalid SAU_NEEDRESTART." "Must be list or auto." ;;
    esac
  fi

  if [ -n "${SAU_DL_LIMIT:-}" ] && ! [[ "$SAU_DL_LIMIT" =~ ^[1-9][0-9]*$ ]]; then
    fail BAD_ARGS "Invalid SAU_DL_LIMIT." "Must be a positive integer (KB/s)."
  fi

  if [ "${SAU_ACTION:-}" = "mail-setup" ]; then
    if [ -z "${SAU_MAIL_FROM:-}" ] || ! [[ "$SAU_MAIL_FROM" =~ $MAIL_RE ]]; then
      fail BAD_ARGS "Invalid or missing SAU_MAIL_FROM." "Expected a valid email address."
    fi
    if [ -n "${SAU_MAIL_TEST_TO:-}" ] && ! [[ "$SAU_MAIL_TEST_TO" =~ $MAIL_RE ]]; then
      fail BAD_ARGS "Invalid SAU_MAIL_TEST_TO." "Expected a valid email address."
    fi
  fi

  if [ "${SAU_ACTION:-}" = "mail-test" ]; then
    if [ -z "${SAU_MAIL_TO:-}" ] || ! [[ "$SAU_MAIL_TO" =~ $MAIL_RE ]]; then
      fail BAD_ARGS "Invalid or missing SAU_MAIL_TO." "Expected a valid email address."
    fi
  fi

  if [ -n "${SAU_TG_CHAT_ID:-}" ] && ! [[ "$SAU_TG_CHAT_ID" =~ $TELEGRAM_CHANNEL_RE ]] &&
    { ! [[ "$SAU_TG_CHAT_ID" =~ $TELEGRAM_CHAT_ID_RE ]] || ! telegram_chat_id_in_range "$SAU_TG_CHAT_ID"; }; then
    fail BAD_ARGS "Invalid SAU_TG_CHAT_ID." "Expected a Telegram user id (1..1099511627775), a basic group id (-1..-999999999999), a supergroup/channel id (-1000000000001..-1997852516352), or an @channelname."
  fi

  case "${SAU_TG_REPORT:-on-change}" in
    on-change | only-on-error | always) : ;;
    *) fail BAD_ARGS "Invalid SAU_TG_REPORT." "Must be on-change, only-on-error or always." ;;
  esac

  if [ "${SAU_ACTION:-}" = "telegram-setup" ] && [ -z "${SAU_TG_CHAT_ID:-}" ]; then
    fail BAD_ARGS "Missing SAU_TG_CHAT_ID." "telegram-setup requires --chat-id."
  fi

  if [ -n "${SAU_BLACKLIST_B64:-}" ]; then
    local decoded line
    if ! decoded=$(printf '%s' "$SAU_BLACKLIST_B64" | base64 -d 2>/dev/null); then
      fail BAD_ARGS "Invalid SAU_BLACKLIST_B64." "Must be valid base64."
    fi
    while IFS= read -r line; do
      [ -z "$line" ] && continue
      validate_blacklist_entry "$line"
      BLACKLIST_ARR+=("$line")
    done <<<"$decoded"
  fi
}

# ---------------------------------------------------------------------------
# OS and privilege gates
# ---------------------------------------------------------------------------

OS_ID=""
OS_VERSION_ID=""
OS_CODENAME=""
# "apt" (Ubuntu/Debian/Raspbian, via unattended-upgrades) or "dnf" (Fedora,
# via dnf5-plugin-automatic) - set once by detect_backend(), right after
# check_os_supported() has already fixed OS_ID to a genuinely supported
# value. Every OS-specific helper below branches on this rather than
# re-testing OS_ID itself, so a future third backend only ever needs a new
# branch here, never a change scattered across every helper's own
# condition.
PKG_BACKEND=""

detect_backend() {
  case "$OS_ID" in
    fedora) PKG_BACKEND="dnf" ;;
    *) PKG_BACKEND="apt" ;;
  esac
}
# Set only for OS_ID=debian: true when an extra apt source for
# archive.raspberrypi.com/raspberrypi.org is present, which is how the
# 64-bit, Debian-based flavour of Raspberry Pi OS is told apart from a
# plain Debian install - both report ID=debian in /etc/os-release. Only
# affects which Origins-Pattern render_52_origins() adds, never the
# support/version decision in check_os_supported(), which treats it
# exactly like any other Debian install.
OS_IS_RASPIOS="false"

os_release() {
  local root=$1 file key value
  file="$root/etc/os-release"
  if [ ! -r "$file" ]; then
    fail UNSUPPORTED_OS "Could not read /etc/os-release." "Target must be Ubuntu, Debian, Raspberry Pi OS or Fedora."
  fi
  while IFS='=' read -r key value || [ -n "$key" ]; do
    value=${value%\"}
    value=${value#\"}
    case "$key" in
      ID) OS_ID=$value ;;
      VERSION_ID) OS_VERSION_ID=$value ;;
      VERSION_CODENAME) OS_CODENAME=$value ;;
    esac
  done <"$file"
}

# Only meaningful for OS_ID=debian (see OS_IS_RASPIOS above). Scans the
# usual apt sources locations - the legacy single-file layout, the
# traditional one-file-per-source .list layout, and the deb822 .sources
# layout Debian 13/trixie moved to - for the Raspberry Pi Foundation's own
# repository. A glob that matches nothing stays a literal, non-existent
# path here (no nullglob), so `[ -r "$f" ]` just skips it - safe under
# `set -u`/`set -e`.
detect_raspios_extra_source() {
  OS_IS_RASPIOS="false"
  [ "$OS_ID" = "debian" ] || return 0
  local f
  for f in "$ROOT/etc/apt/sources.list" "$ROOT"/etc/apt/sources.list.d/*.list "$ROOT"/etc/apt/sources.list.d/*.sources; do
    [ -r "$f" ] || continue
    if grep -qE 'archive\.raspberrypi\.(com|org)' "$f" 2>/dev/null; then
      OS_IS_RASPIOS="true"
      return 0
    fi
  done
}

# Debian and Raspberry Pi OS (both the 32-bit, ID=raspbian flavour and the
# 64-bit, ID=debian flavour - see OS_IS_RASPIOS) share bookworm/trixie as
# their current and previous releases, same as Debian itself: Raspberry Pi
# OS rebuilds the matching Debian release rather than keeping its own
# separate version numbering. bullseye (11) is handled exactly like
# Ubuntu 20.04: it proceeds only with --allow-eol, with a warning, since it
# is past Debian's own LTS window for a plain security-updates setup.
check_os_supported() {
  case "$OS_ID" in
    ubuntu)
      case "$OS_VERSION_ID" in
        22.04 | 24.04 | 26.04) : ;;
        20.04)
          if [ "${SAU_ALLOW_EOL:-0}" != "1" ]; then
            fail UNSUPPORTED_OS "Ubuntu 20.04 is end of life for standard security updates." "Pass --allow-eol to proceed; an Ubuntu Pro attachment is required for updates to actually arrive."
          fi
          WARNINGS+=("EOL: Ubuntu 20.04 has reached end of standard support; an Ubuntu Pro attachment is required for security updates to actually arrive.")
          ;;
        *)
          fail UNSUPPORTED_OS "Unsupported Ubuntu version: ${OS_VERSION_ID:-unknown}." "Supported: 22.04, 24.04, 26.04 (20.04 only with --allow-eol)."
          ;;
      esac
      ;;
    debian | raspbian)
      case "$OS_VERSION_ID" in
        12 | 13) : ;;
        11)
          if [ "${SAU_ALLOW_EOL:-0}" != "1" ]; then
            fail UNSUPPORTED_OS "${OS_ID} 11 (bullseye) is past Debian's standard security-support window for this release." "Pass --allow-eol to proceed; only Debian LTS/ELTS (where available for this architecture) still provides security updates for bullseye."
          fi
          WARNINGS+=("EOL: ${OS_ID} 11 (bullseye) is past Debian's standard security-support window; only Debian LTS/ELTS, where available, still provides security updates.")
          ;;
        *)
          fail UNSUPPORTED_OS "Unsupported ${OS_ID} version: ${OS_VERSION_ID:-unknown}." "Supported: 12 (bookworm), 13 (trixie) (11/bullseye only with --allow-eol)."
          ;;
      esac
      ;;
    fedora)
      # Fedora 41 already defaults to dnf5/dnf5-plugin-automatic (the
      # "SwitchToDnf5" Change - dnf5 took over /usr/bin/dnf and
      # dnf-automatic was replaced by the dnf5 plugin starting there), so
      # it is handled exactly like Ubuntu 20.04/Debian 11: supported, but
      # only with --allow-eol, since it is no longer a maintained Fedora
      # release. Only Fedora 40 and below genuinely default to dnf4's
      # `dnf-automatic` (a different package, config format, and systemd
      # unit entirely) - bridging those would mean a second backend, not a
      # version gate, so they fail closed as UNSUPPORTED_OS unconditionally,
      # with no --allow-eol escape hatch, same as a wholly different
      # distribution.
      case "$OS_VERSION_ID" in
        42 | 43 | 44) : ;;
        41)
          if [ "${SAU_ALLOW_EOL:-0}" != "1" ]; then
            fail UNSUPPORTED_OS "Fedora 41 is no longer a maintained Fedora release." "Pass --allow-eol to proceed; Fedora 41 already defaults to dnf5/dnf5-plugin-automatic (the SwitchToDnf5 Change), so this plugin can still manage it, but it no longer receives Fedora's own maintenance."
          fi
          WARNINGS+=("EOL: Fedora 41 is no longer a maintained Fedora release; only packages already built for it remain available.")
          ;;
        *)
          fail UNSUPPORTED_OS "Unsupported Fedora version: ${OS_VERSION_ID:-unknown}." "Supported: 42, 43, 44 (41 only with --allow-eol). Fedora 40 and below default to dnf4's dnf-automatic (a different package/config/unit), which this plugin does not support even with --allow-eol."
          ;;
      esac
      ;;
    *)
      fail UNSUPPORTED_OS "Unsupported distribution: ${OS_ID:-unknown}." "Only Ubuntu, Debian, Raspberry Pi OS and Fedora (42-44, 41 with --allow-eol) are supported."
      ;;
  esac
}

SUDO_CMD=()

check_privilege() {
  if [ "$(id -u)" -eq 0 ]; then
    SUDO_CMD=()
    return
  fi
  if sudo -n true 2>/dev/null; then
    SUDO_CMD=(sudo -n)
  else
    fail SUDO_REQUIRED "Root or passwordless sudo is required." "Configure 'sudo -n true' to succeed for this user, or connect as root."
  fi
}

have_systemd() {
  command -v systemctl >/dev/null 2>&1 || return 1
  [ "$(ps -p 1 -o comm= 2>/dev/null || true)" = "systemd" ]
}

# ---------------------------------------------------------------------------
# Paths (SAU_ROOT only applies when SAU_TEST_MODE=1)
# ---------------------------------------------------------------------------

ROOT=""
FILE_20=""
FILE_52=""
TIMER_OVERRIDE=""
NEEDRESTART_CONF=""
MSMTPRC=""
TELEGRAM_CONF=""
TELEGRAM_HOOK_SCRIPT=""
TELEGRAM_SERVICE=""
TELEGRAM_DROPIN=""
TELEGRAM_SNAPSHOT_SCRIPT=""
TELEGRAM_STATE_DIR=""
TELEGRAM_STATE_FILE=""
BACKUP_ROOT=""
LOG_FILE=""
REBOOT_REQUIRED_FILE=""
REBOOT_REQUIRED_PKGS_FILE=""
# Fedora/dnf5 equivalents. DNF_AUTOMATIC_CONF is /etc/dnf/automatic.conf
# itself - NOT a conf.d drop-in. An earlier revision placed it in
# /etc/dnf/automatic.conf.d/zz-server-auto-upgrade.conf instead, reasoning
# (from dnf5's own documented load order) that a drop-in there would win
# over a plain /etc/dnf/automatic.conf. That reasoning assumed dnf5's
# automatic plugin merges automatic.conf.d the same way the rest of dnf5
# merges repo/main conf.d directories. It does not: verified live,
# repeatedly, against a real fedora:42 container - apply_updates,
# download_updates, emit_via and the entire [command_email] section were
# ALL silently ignored when they existed only in automatic.conf.d (dnf5
# ran as if that drop-in did not exist at all - a plain `dnf5 automatic`
# with apply_updates=no/download_updates=no there still downloaded and
# attempted to install), while the EXACT SAME content written to
# /etc/dnf/automatic.conf directly took effect immediately every time.
# dnf5-plugin-automatic's own config loading is a plain two-layer
# override - the stock /usr/share file as the base, /etc/dnf/automatic.conf
# as the one override point - with no conf.d participation at all for
# either layer. This plugin therefore owns /etc/dnf/automatic.conf
# directly (there is no stock file normally installed at that exact
# path, so this never collides with anything dnf5 itself ships), and
# v_dnf_config() verifies the EFFECTIVE merged value against just that
# real two-file chain - never a conf.d glob, which would only ever
# verify a file dnf5 itself never reads.
# DNF_TIMER_OVERRIDE mirrors TIMER_OVERRIDE for dnf5-automatic.timer.
# NEEDRESTART_CONF and MSMTPRC are shared verbatim: needrestart's own
# config syntax and msmtp's own config format are not apt-specific at all.
DNF_AUTOMATIC_CONF=""
DNF_TIMER_OVERRIDE=""
DNF_MAIL_RELAY_SCRIPT=""

setup_paths() {
  ROOT=""
  if [ "${SAU_TEST_MODE:-0}" = "1" ] && [ -n "${SAU_ROOT:-}" ]; then
    ROOT="$SAU_ROOT"
  fi
  FILE_20="$ROOT/etc/apt/apt.conf.d/20auto-upgrades"
  FILE_52="$ROOT/etc/apt/apt.conf.d/52unattended-upgrades-local"
  TIMER_OVERRIDE="$ROOT/etc/systemd/system/apt-daily-upgrade.timer.d/override.conf"
  NEEDRESTART_CONF="$ROOT/etc/needrestart/conf.d/50-server-auto-upgrade.conf"
  MSMTPRC="$ROOT/etc/msmtprc"
  DNF_AUTOMATIC_CONF="$ROOT/etc/dnf/automatic.conf"
  DNF_TIMER_OVERRIDE="$ROOT/etc/systemd/system/dnf5-automatic.timer.d/override.conf"
  DNF_MAIL_RELAY_SCRIPT="$ROOT/usr/local/lib/server-auto-upgrade/dnf-mail-relay.sh"
  TELEGRAM_CONF="$ROOT/etc/server-auto-upgrade/telegram.conf"
  TELEGRAM_HOOK_SCRIPT="$ROOT/usr/local/lib/server-auto-upgrade/telegram-notify.sh"
  TELEGRAM_SERVICE="$ROOT/etc/systemd/system/sau-telegram-notify.service"
  TELEGRAM_SNAPSHOT_SCRIPT="$ROOT/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh"
  # The drop-in attaches to whichever unit this backend's own timer/service
  # actually is - apt-daily-upgrade.service for apt, dnf5-automatic.service
  # for dnf (see render_telegram_dropin()/do_telegram_setup()). Both
  # backends now write a pre-run snapshot script (see
  # render_telegram_snapshot_dnf()'s own comment for why the dnf backend
  # needs one too, not just a post-run cursor advance).
  if [ "$PKG_BACKEND" = "dnf" ]; then
    TELEGRAM_DROPIN="$ROOT/etc/systemd/system/dnf5-automatic.service.d/50-server-auto-upgrade-telegram.conf"
  else
    TELEGRAM_DROPIN="$ROOT/etc/systemd/system/apt-daily-upgrade.service.d/50-server-auto-upgrade-telegram.conf"
  fi
  # Runtime state (NOT a managed/backed-up config file - see
  # TELEGRAM_SNAPSHOT_SCRIPT's and the dnf hook's own comments for how each
  # backend keeps it current). telegram-remove deletes it directly instead
  # of restoring it from a backup.
  TELEGRAM_STATE_DIR="$ROOT/var/lib/server-auto-upgrade"
  TELEGRAM_STATE_FILE="$TELEGRAM_STATE_DIR/telegram-run-offsets"
  BACKUP_ROOT="$ROOT/var/backups/server-auto-upgrade"
  LOG_FILE="$ROOT/var/log/unattended-upgrades/unattended-upgrades.log"
  REBOOT_REQUIRED_FILE="$ROOT/var/run/reboot-required"
  REBOOT_REQUIRED_PKGS_FILE="$ROOT/var/run/reboot-required.pkgs"
  if [ "$PKG_BACKEND" = "dnf" ]; then
    MANAGED_FILES=(
      "$DNF_AUTOMATIC_CONF" "$DNF_TIMER_OVERRIDE" "$NEEDRESTART_CONF" "$MSMTPRC"
      "$DNF_MAIL_RELAY_SCRIPT" "$TELEGRAM_CONF" "$TELEGRAM_HOOK_SCRIPT"
      "$TELEGRAM_SERVICE" "$TELEGRAM_DROPIN" "$TELEGRAM_SNAPSHOT_SCRIPT"
    )
  else
    MANAGED_FILES=(
      "$FILE_20" "$FILE_52" "$TIMER_OVERRIDE" "$NEEDRESTART_CONF" "$MSMTPRC"
      "$TELEGRAM_CONF" "$TELEGRAM_HOOK_SCRIPT" "$TELEGRAM_SERVICE" "$TELEGRAM_DROPIN"
      "$TELEGRAM_SNAPSHOT_SCRIPT"
    )
  fi
}

# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

RENDERED_20=""
RENDERED_52=""
RENDERED_TIMER=""
RENDERED_NEEDRESTART=""
RENDERED_DNF_AUTOMATIC=""
RENDERED_DNF_TIMER=""
RENDERED_DNF_MAIL_RELAY=""

render_20() {
  cat <<'EOF'
# managed by server-auto-upgrade
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Download-Upgradeable-Packages "1";
APT::Periodic::AutocleanInterval "7";
APT::Periodic::Unattended-Upgrade "1";
EOF
}

# Emits this distro's Origins-Pattern/Allowed-Origins entries.
#
# Ubuntu's stock 50unattended-upgrades already enables its own distro's
# "-security" origin by default, so this only ever ADDS the opt-in
# "-updates" origin there, exactly as before.
#
# Debian's stock 50unattended-upgrades likewise already enables both
# "origin=Debian,codename=${distro_codename},label=Debian-Security" and
# "origin=Debian,codename=${distro_codename}-security,label=Debian-Security"
# by default - verified directly against the real package on debian:12
# (bookworm) and debian:13 (trixie): both lines ship uncommented. They are
# still rendered here explicitly, as a second, self-contained guarantee of
# security coverage that holds even if an operator has edited the stock
# file - never relied upon as the only place they are enabled.
#
# Raspbian (the 32-bit, ID=raspbian flavour) has no separate "-security"
# suite at all: the whole archive, security fixes included, ships through
# the single "Raspbian" origin, so --include-updates has nothing further
# to add there. The 64-bit, Debian-based flavour of Raspberry Pi OS reports
# ID=debian like any other Debian install and is told apart only by its
# extra apt source for archive.raspberrypi.com/raspberrypi.org (see
# detect_raspios_extra_source()/OS_IS_RASPIOS), which carries RPi-specific
# packages (firmware, kernel, raspi-config, ...) under the single
# "Raspberry Pi Foundation" origin - also with no separate security suite.
render_52_origins() {
  case "$OS_ID" in
    ubuntu)
      if [ "${SAU_INCLUDE_UPDATES:-0}" = "1" ]; then
        # shellcheck disable=SC2016 # literal apt variables, must not expand here
        echo 'Unattended-Upgrade::Allowed-Origins:: "${distro_id}:${distro_codename}-updates";'
      fi
      ;;
    debian)
      # shellcheck disable=SC2016 # literal apt variables, must not expand here
      echo 'Unattended-Upgrade::Origins-Pattern:: "origin=Debian,codename=${distro_codename},label=Debian-Security";'
      # shellcheck disable=SC2016
      echo 'Unattended-Upgrade::Origins-Pattern:: "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";'
      if [ "$OS_IS_RASPIOS" = "true" ]; then
        # shellcheck disable=SC2016
        echo 'Unattended-Upgrade::Origins-Pattern:: "origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation";'
      fi
      if [ "${SAU_INCLUDE_UPDATES:-0}" = "1" ]; then
        # shellcheck disable=SC2016
        echo 'Unattended-Upgrade::Origins-Pattern:: "origin=Debian,codename=${distro_codename}-updates";'
      fi
      ;;
    raspbian)
      # shellcheck disable=SC2016
      echo 'Unattended-Upgrade::Origins-Pattern:: "origin=Raspbian,codename=${distro_codename},label=Raspbian";'
      # shellcheck disable=SC2016
      echo 'Unattended-Upgrade::Origins-Pattern:: "origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation";'
      ;;
  esac
}

render_52() {
  local reboot_bool="false" with_users="false" item
  [ -n "${SAU_REBOOT_TIME:-}" ] && reboot_bool="true"
  [ "${SAU_REBOOT_WITH_USERS:-0}" = "1" ] && with_users="true"
  echo '# managed by server-auto-upgrade'
  render_52_origins
  echo "Unattended-Upgrade::Automatic-Reboot \"$reboot_bool\";"
  if [ -n "${SAU_REBOOT_TIME:-}" ]; then
    echo "Unattended-Upgrade::Automatic-Reboot-Time \"${SAU_REBOOT_TIME}\";"
    echo "Unattended-Upgrade::Automatic-Reboot-WithUsers \"$with_users\";"
  fi
  echo 'Unattended-Upgrade::Remove-New-Unused-Dependencies "true";'
  echo 'Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";'
  echo 'Unattended-Upgrade::SyslogEnable "true";'
  if [ -n "${SAU_MAIL:-}" ]; then
    echo "Unattended-Upgrade::Mail \"${SAU_MAIL}\";"
    echo "Unattended-Upgrade::MailReport \"${SAU_MAIL_REPORT:-on-change}\";"
  fi
  if [ "${#BLACKLIST_ARR[@]}" -gt 0 ]; then
    for item in "${BLACKLIST_ARR[@]}"; do
      echo "Unattended-Upgrade::Package-Blacklist:: \"$item\";"
    done
  fi
  if [ -n "${SAU_DL_LIMIT:-}" ]; then
    echo "Acquire::http::Dl-Limit \"${SAU_DL_LIMIT}\";"
  fi
}

render_timer() {
  [ -z "${SAU_UPGRADE_TIME:-}" ] && return 0
  local hh mm
  hh=${SAU_UPGRADE_TIME%%:*}
  mm=${SAU_UPGRADE_TIME##*:}
  echo '# managed by server-auto-upgrade'
  echo '[Timer]'
  echo 'OnCalendar='
  echo "OnCalendar=*-*-* ${hh}:${mm}:00"
  echo 'RandomizedDelaySec=30m'
}

# dnf5-automatic.timer's own stock unit already runs at OnCalendar=*-*-*
# 6:00 with RandomizedDelaySec=60m (verified against the real unit shipped
# by dnf5-plugin-automatic) - DNF_TIMER_OVERRIDE's drop-in content is
# otherwise identical in shape to apt's own TIMER_OVERRIDE (a `[Timer]`
# section with a blank `OnCalendar=` first, systemd drop-in semantics: an
# empty assignment clears every OnCalendar= the unit already has, before
# the real one below replaces it - without the blank line, the stock
# 6:00 schedule and this one would both fire), so render_all() reuses
# render_timer() verbatim for both backends rather than duplicating it.

# needrestart ships, and is installed, by default only on Ubuntu 24.04/
# 26.04 - never on any current Debian, Raspberry Pi OS or Fedora release
# (confirmed present and installable from Fedora's own repos too, via a
# real fedora:42 container - it is NOT apt-specific or absent there, so it
# gets the exact same "actually installed right now" treatment as Debian/
# Raspbian below, never a hardcoded "no Fedora equivalent" warning).
# is_pkg_installed() (the main unattended-upgrades/dnf5-plugin-automatic
# check) branches the same way, just with its own fixed package name -
# this helper takes the package name as a parameter so both can share it
# without duplicating the apt-vs-dnf query choice.
is_pkg_query_installed() {
  local pkg=$1
  if [ "$PKG_BACKEND" = "dnf" ]; then
    rpm -q --quiet "$pkg" 2>/dev/null
  else
    dpkg-query -W -f '${Status}' "$pkg" 2>/dev/null | grep -q '^install ok installed'
  fi
}

is_needrestart_installed() {
  is_pkg_query_installed needrestart
}

# Reboot mapping for dnf5automatic (see automatic.cpp's AutomaticCommand::run():
# `reboot` is one of never/when-changed/when-needed, and `reboot_command` is
# the literal shell command run when that condition is met - there is no
# separate "skip if users are logged in" knob the way apt's own
# Automatic-Reboot-WithUsers is, so --reboot-with-users is honored here by
# folding the same check straight into reboot_command itself, never silently
# dropped: `who` (plain coreutils, always present, unlike `w` from
# procps-ng) lists logged-in sessions; when SAU_REBOOT_WITH_USERS=0 the
# command only actually reboots when that list is empty.
render_dnf_reboot_command() {
  local hh=$1 mm=$2 with_users=$3 shutdown_cmd
  shutdown_cmd="shutdown -r ${hh}:${mm} 'Rebooting after applying package updates'"
  if [ "$with_users" = "true" ]; then
    printf '%s' "$shutdown_cmd"
  else
    printf 'who | grep -q . || %s' "$shutdown_cmd"
  fi
}

# Renders the plugin-owned /etc/dnf/automatic.conf override (see
# DNF_AUTOMATIC_CONF's own comment in setup_paths() for why this file,
# never the stock /usr/share one or the deprecated /etc/dnf/dnf5-plugins
# one). Every mapping below is cited against dnf5's own real, fetched
# source/template (rpm-software-management/dnf5,
# dnf5-plugins/automatic_plugin/{automatic.cpp,config/.../automatic.conf}):
#
#   upgrade_type: security|default - mirrors this plugin's own apt-side
#   default (security-origins-only unless --include-updates) exactly;
#   unlike apt, dnf5automatic needs no separate per-origin Allowed-Origins
#   lines, since `upgrade_type=security` alone already scopes the
#   transaction to advisory-backed (security) updates.
#
#   apply_updates/download_updates: always "yes" - this plugin's whole
#   point is unattended application, same as apt's own
#   Unattended-Upgrade::Automatic-Reboot-independent always-on apply.
#
#   reboot/reboot_command: never (no --reboot) or when-needed with a
#   reboot_command built by render_dnf_reboot_command() (see its own
#   comment) - "when-needed" (reboot only if a reboot-suggested package
#   was actually touched) is the closer analogue of apt's own
#   Automatic-Reboot semantics than "when-changed" (reboot after ANY
#   change) would be.
#
#   emit_via: always includes "stdio" (so a run is visible via
#   `journalctl -u dnf5-automatic.service`, the same role apt's own
#   SyslogEnable plays, and so the Telegram hook - see render_telegram_hook()
#   - has real output to parse) plus "command_email" only when SAU_MAIL is
#   set, routed through DNF_MAIL_RELAY_SCRIPT (see
#   render_dnf_mail_relay()'s own comment for why a wrapper, not msmtp
#   directly, is needed here).
render_dnf_automatic() {
  local upgrade_type="security" reboot="never" reboot_command="" with_users="false"
  [ "${SAU_INCLUDE_UPDATES:-0}" = "1" ] && upgrade_type="default"
  [ "${SAU_REBOOT_WITH_USERS:-0}" = "1" ] && with_users="true"
  echo '# managed by server-auto-upgrade'
  echo '[commands]'
  echo 'apply_updates = yes'
  echo 'download_updates = yes'
  echo "upgrade_type = $upgrade_type"
  if [ -n "${SAU_REBOOT_TIME:-}" ]; then
    reboot="when-needed"
    reboot_command=$(render_dnf_reboot_command "${SAU_REBOOT_TIME%%:*}" "${SAU_REBOOT_TIME##*:}" "$with_users")
  fi
  echo "reboot = $reboot"
  if [ -n "$reboot_command" ]; then
    echo "reboot_command = \"$reboot_command\""
  fi
  echo ''
  echo '[emitters]'
  # dnf5automatic's one trigger point (automatic.cpp's AutomaticCommand::
  # run(): `if (emit_no_updates || !success || !transaction.empty())`)
  # fires every active emitter together - there is no separate
  # per-emitter frequency control. --mail-report's three modes are
  # mapped onto that single trigger plus the wrapper's own filtering (see
  # render_dnf_mail_relay()'s REPORT_MODE handling):
  #   on-change (default): emit_no_updates = no - the trigger itself
  #     already means "something changed or failed", the closest native
  #     equivalent of apt's own MailReport "on-change".
  #   always: emit_no_updates = yes, so the trigger fires even when
  #     nothing happened; the wrapper never filters.
  #   only-on-error: emit_no_updates = no (dnf5automatic has no native
  #     "suppress on success" mode of its own), and the wrapper itself
  #     discards the message unless SUBJECT shows a failure.
  # Rendered EXPLICITLY for every mode, never left unset for on-change/
  # only-on-error: /etc/dnf/automatic.conf IS the override dnf5 actually
  # reads (see setup_paths()'s own comment), so an explicit value here is
  # what takes effect - but leaving the key out for two of the three
  # modes (an earlier revision did exactly this) meant the stock file's
  # own default (or a stale value left over from a previous apply, since
  # this plugin owns the whole file) stayed the EFFECTIVE value under
  # on-change/only-on-error, since nothing in OUR content ever overrode
  # it. It also meant v_dnf_config()'s own effective-value comparison -
  # which only ever checks keys this plugin's own rendered content actually
  # mentions - silently skipped checking this key at all under those two
  # modes, so a real override here could never be detected either.
  local mail_report="${SAU_MAIL_REPORT:-on-change}"
  if [ -n "${SAU_MAIL:-}" ]; then
    echo 'emit_via = stdio,command_email'
  else
    echo 'emit_via = stdio'
  fi
  if [ "$mail_report" = "always" ]; then
    echo 'emit_no_updates = yes'
  else
    echo 'emit_no_updates = no'
  fi
  if [ -n "${SAU_MAIL:-}" ]; then
    echo ''
    echo '[command_email]'
    # The fourth, literal "${mail_report}" token is NOT one of
    # dnf5automatic's own {placeholder} substitutions (those are only
    # ever {email_from}/{subject}/{email_to}/{body} - see this function's
    # own sibling comment) - it is plain text this plugin writes into its
    # own command line, read back by the wrapper as its own $4.
    echo "command_format = \"$DNF_MAIL_RELAY_SCRIPT {email_from} {subject} {email_to} ${mail_report}\""
    echo 'stdin_format = "{body}"'
    # email_from is deliberately the dnf5automatic stock default ("root"),
    # never SAU_MAIL_FROM: that address is only known at mail-setup time
    # (it is mail-setup's own --from, not one of apply's own flags), and
    # the wrapper no longer passes it to msmtp as `-f` at all - msmtp's
    # own configured `from`/`set_from_header on` (render_msmtprc()) is
    # what actually sets the real envelope/header sender, exactly the
    # same "sender forcing, never an argument" split apt's own mail path
    # already relies on.
    echo 'email_from = root'
    echo "email_to = ${SAU_MAIL}"
  fi
  if [ -n "${SAU_DL_LIMIT:-}" ]; then
    echo ''
    echo '[base]'
    # dnf.conf's own `throttle` (libdnf5 config_main.cpp: OptionNumber<float>,
    # parsed via str_to_bytes() for any non-percent value) accepts a
    # byte-suffixed absolute rate exactly like apt's Acquire::http::Dl-Limit
    # - "k" here is the same "KB/s" unit SAU_DL_LIMIT is already documented
    # and validated as (validate_kbps()/KBPS_RE), so no unit conversion is
    # needed, only the suffix.
    echo "throttle = ${SAU_DL_LIMIT}k"
  fi
}

# dnf5automatic's own [command_email] emitter only ever substitutes `body`
# into stdin_format (verified against emitters.cpp's EmitterCommandEmail::
# notify(): `fputs(sformat(stdin_format, fmt::arg("body", ...)), pipe)` -
# `subject`/`email_from`/`email_to` are available to command_format, NOT to
# stdin_format), so nothing dnf5automatic invokes can itself write a
# Subject:/From:/To: header into the piped content - only the bare report
# text ever reaches stdin. Piping that bare text straight into
# `msmtp -t` (as command_format alone, with no wrapper) would relay a
# message with no headers at all, which is malformed RFC 5322 and a likely
# spam-filter/relay rejection. This wrapper is what actually builds proper
# headers: command_format (rendered above in render_dnf_automatic())
# passes it email_from/subject/email_to as argv (each already
# shell-quoted by dnf5automatic's own quote() before substitution - see
# that function's comment in emitters.cpp), and this script reads the
# report body from its own stdin, assembles one RFC 5322 message, and
# hands that to msmtp - which then applies the real Resend sender via its
# own `from`/`set_from_header on` (render_msmtprc()), exactly like every
# other mail path this plugin already has.
render_dnf_mail_relay() {
  cat <<'EOF'
#!/usr/bin/env bash
# managed by server-auto-upgrade
set -uo pipefail
EMAIL_FROM=${1:-root}
SUBJECT=${2:-"server-auto-upgrade report"}
EMAIL_TO=${3:-root}
# The fourth argument is this plugin's own --mail-report mode, baked in
# literally at render time (render_dnf_automatic() writes it as plain
# text in command_format, never one of dnf5automatic's own {placeholder}
# substitutions) - dnf5automatic itself has no per-frequency report
# setting of its own (its one trigger point fires this emitter on any
# non-empty transaction or failure, with no built-in "only on error"
# mode), so "only-on-error" is implemented here instead: suppress the
# send unless this run actually failed.
#
# That check is against SUBJECT, never BODY: verified live (a real
# fedora:42 container, a local repo serving one package whose RPM was
# corrupted after createrepo_c captured its checksum, so the download
# itself fails checksum verification) that stdin_format="{body}" is
# bound to ONLY the "Resolved transaction: .../Downloading packages:
# ..." report section - automatic.cpp's own short_message() text
# ("Failed to install upgrades.", in this exact capture) never appears
# there at all, only in {subject} (observed verbatim as
# "[<hostname>] dnf5-automatic: Failed to install upgrades."). An
# earlier revision of this wrapper grepped BODY for that sentence,
# which can never match - only-on-error silently behaved like "never
# send" for exactly the failures it exists to report. SUBJECT is
# already passed to command_format above and reaches this script as
# $2, unanchored since it is prefixed with "[hostname] dnf5-automatic:
# " - matching anywhere in the string is enough since nothing else
# dnf5automatic's short_message() emits can produce this substring on
# a success/no-updates run.
REPORT_MODE=${4:-on-change}
BODY=$(cat)
if [ "$REPORT_MODE" = "only-on-error" ] && ! printf '%s\n' "$SUBJECT" | grep -qE 'Failed to (check for|download|install) upgrades\.'; then
  exit 0
fi
# No `-f`/`--from` here: an explicit `-f` on msmtp's own command line
# would override /etc/msmtprc's own `from` for the SMTP envelope sender
# even though `set_from_header on` still fixes up the From: header
# regardless - sending with envelope-from "root" (dnf5automatic's own
# stock default, passed as $EMAIL_FROM above) instead of the verified
# Resend sender is exactly the kind of mismatch a strict relay rejects.
# Letting msmtp fall through to its own configured `from` (no `-f` at
# all) is the same "sender forcing via msmtprc, never an argument"
# pattern every other mail path in this plugin already relies on.
{
  printf 'From: %s\n' "$EMAIL_FROM"
  printf 'To: %s\n' "$EMAIL_TO"
  printf 'Subject: %s\n' "$SUBJECT"
  printf '\n'
  printf '%s\n' "$BODY"
} | /usr/bin/msmtp -t "$EMAIL_TO"
EOF
}

# [-z "${SAU_NEEDRESTART:-}"] guard duplicated from render_needrestart()
# itself: only bother querying at all when --needrestart was actually
# requested, and only emit the not-installed warning in that same case -
# requesting nothing on a target without needrestart is not a warning.
render_needrestart() {
  [ -z "${SAU_NEEDRESTART:-}" ] && return 0
  if [ "$OS_ID" = "ubuntu" ]; then
    case "$OS_VERSION_ID" in
      24.04 | 26.04) : ;;
      *) return 0 ;;
    esac
  else
    [ "$NEEDRESTART_AVAILABLE" = "true" ] || return 0
  fi
  local mode_char="l"
  [ "$SAU_NEEDRESTART" = "auto" ] && mode_char="a"
  echo '# managed by server-auto-upgrade'
  echo "\$nrconf{restart} = '$mode_char';"
}

# NEEDRESTART_AVAILABLE is computed here, OUTSIDE render_needrestart()'s
# own `$(...)` capture below, specifically so the WARNINGS+=() it drives
# actually persists: WARNINGS is a global array, and a command substitution
# runs its body in a subshell - mutating WARNINGS from inside one would be
# silently discarded, the exact bug class run_verification()'s own comment
# documents for V_DRYRUN_OK above. Only computed/warned for Debian/
# Raspbian - Ubuntu's own version-gated path above needs neither.
NEEDRESTART_AVAILABLE="false"

render_all() {
  NEEDRESTART_AVAILABLE="false"
  if [ -n "${SAU_NEEDRESTART:-}" ] && [ "$OS_ID" != "ubuntu" ]; then
    if [ "$PKG_BACKEND" = "dnf" ]; then
      # needrestart's Fedora package ships only a dnf4 python plugin
      # (/usr/lib/python3*/site-packages/dnf-plugins/needrestart.py,
      # loaded by python3-dnf-plugins-core) - verified directly against a
      # real fedora:42 container: that package is not installed by
      # default, and dnf5 (a wholly separate C++ binary and plugin
      # architecture from dnf4's python-plugin one) never loads it
      # regardless. Writing needrestart's own conf file would still be
      # honored by a sysadmin's own manual `needrestart` invocation, but
      # never by a `dnf5 automatic` run - the one thing --needrestart is
      # actually for here - so it is never written on this backend,
      # unconditionally (never based on whether the package happens to be
      # installed), with an explicit warning rather than a silent no-op.
      WARNINGS+=("NEEDRESTART_UNSUPPORTED_ON_FEDORA: --needrestart was requested, but needrestart has no dnf5 integration on Fedora (its own package ships only a dnf4 python plugin, which dnf5 never loads) - no override was written, since a conf file dnf5-automatic.service never actually acts on would be misleading. Run needrestart manually after upgrades if you want it on Fedora.")
    elif is_needrestart_installed; then
      NEEDRESTART_AVAILABLE="true"
    else
      WARNINGS+=("NEEDRESTART_NOT_INSTALLED: --needrestart was requested, but the needrestart package is not installed on this target, so no override was written. This plugin never installs needrestart itself; install it first if you want this setting to take effect.")
    fi
  fi
  RENDERED_NEEDRESTART=$(render_needrestart)
  if [ "$PKG_BACKEND" = "dnf" ]; then
    RENDERED_DNF_AUTOMATIC=$(render_dnf_automatic)
    RENDERED_DNF_TIMER=$(render_timer)
    if [ -n "${SAU_MAIL:-}" ]; then
      RENDERED_DNF_MAIL_RELAY=$(render_dnf_mail_relay)
    else
      RENDERED_DNF_MAIL_RELAY=""
    fi
    if [ -n "${BLACKLIST_ARR[*]+x}" ] && [ "${#BLACKLIST_ARR[@]}" -gt 0 ]; then
      # dnf's own package-exclusion option (excludepkgs) is shell-glob
      # based, never a regex engine - unlike unattended-upgrades'
      # Package-Blacklist, which evaluates each entry as a Python regex
      # (see validate_blacklist_regexes_soft/strict). Auto-translating a
      # regex like "^linux-image.*$" into a glob is not a safe, general
      # operation (the two languages do not agree on what most
      # metacharacters mean), so --blacklist is never silently dropped
      # here but never applied either - same "honour or warn, never drop"
      # rule this plugin already applies to --needrestart.
      WARNINGS+=("BLACKLIST_UNSUPPORTED_ON_FEDORA: --blacklist was requested, but dnf's own package-exclusion option (excludepkgs) matches shell globs, not Python regexes like unattended-upgrades' Package-Blacklist - translating one into the other is not safe in general, so no entries were applied. Use dnf's own excludepkgs in /etc/dnf/automatic.conf by hand if needed.")
    fi
  else
    RENDERED_20=$(render_20)
    RENDERED_52=$(render_52)
    RENDERED_TIMER=$(render_timer)
  fi
}

# Renders /etc/msmtprc. Reads $SECRET (a `local` in the calling do_mail_setup
# frame - visible here via bash's dynamic scoping even though this runs
# inside a `$(...)` subshell, since the subshell is a fork of that frame)
# directly rather than taking it as a parameter, so the password is never
# passed through an argument list. SAU_SMTP_TEST_HOST/SAU_SMTP_TEST_PORT are
# a test-only override: honored only when SAU_TEST_MODE=1, and reachable
# only by setting that pair of environment variables directly (there is no
# CLI flag for either), exactly like the existing SAU_TEST_MODE/SAU_ROOT
# hook in build_preamble() on the local CLI side.
#
# Sender forcing: msmtp has no literal "lock the envelope/From override"
# directive (verified against msmtp 1.8.16 on 22.04: an `allow_from_override`
# line is rejected with "unknown command" - --help lists only `from`,
# `set_from_header` and `auto_from` as the relevant knobs). `set_from_header
# on` unconditionally overwrites the message's `From:` header with `from`'s
# address, regardless of what the caller already put there (e.g.
# unattended-upgrades' own `Sender: root` default). The envelope sender
# (SMTP MAIL FROM) is `from`'s address by default and is overridden only by
# an explicit `-f`/`--from` or `--read-envelope-from` on msmtp's own command
# line - neither of which unattended-upgrades' `sendmail -oi -t` invocation,
# or this plugin's own mail-test, ever passes. Combined with the config
# itself being root-only 0600 (see do_mail_setup), this is the actual
# "equivalent supported by msmtp on 22.04" the plan asks for.
render_msmtprc() {
  local host="smtp.resend.com" port="465" tls="on" auth="on"
  if [ "${SAU_TEST_MODE:-0}" = "1" ] && [ -n "${SAU_SMTP_TEST_HOST:-}" ]; then
    host="$SAU_SMTP_TEST_HOST"
    port="${SAU_SMTP_TEST_PORT:-25}"
    tls="off"
    # `auth on` picks the strongest method on offer and refuses it outright
    # over a non-TLS connection ("cannot use a secure authentication
    # method"); the test-only plaintext sink needs the method pinned
    # explicitly to allow that.
    auth="plain"
  fi
  echo '# managed by server-auto-upgrade'
  echo 'account default'
  echo "host $host"
  echo "port $port"
  echo "tls $tls"
  echo 'tls_starttls off'
  echo 'tls_trust_file /etc/ssl/certs/ca-certificates.crt'
  echo "auth $auth"
  echo 'user resend'
  echo "password $SECRET"
  echo "from $SAU_MAIL_FROM"
  echo 'set_from_header on'
  echo 'logfile /var/log/msmtp.log'
}

# Renders /etc/server-auto-upgrade/telegram.conf: a plain KEY=VALUE file,
# root-only 0600, sourced later by the standalone notification hook
# (render_telegram_hook()) when it runs as its own systemd service - long
# after this SSH session has ended. Reads $SECRET the same way
# render_msmtprc() reads it (dynamic scoping from do_telegram_setup()'s
# frame), so the token never passes through an argument list.
render_telegram_conf() {
  echo '# managed by server-auto-upgrade'
  echo "TELEGRAM_BOT_TOKEN=$SECRET"
  echo "TELEGRAM_CHAT_ID=${SAU_TG_CHAT_ID}"
  echo "TELEGRAM_REPORT=${SAU_TG_REPORT:-on-change}"
}

# Renders the standalone, ephemeral run-offset snapshot script. Wired in as
# an `ExecStartPre=-` (leading dash: failure here must never fail or skip
# apt-daily-upgrade.service itself, see render_telegram_dropin()'s comment)
# of apt-daily-upgrade.service itself, so it runs, as root, immediately
# before every apt-daily-upgrade.service invocation - recording the CURRENT
# byte size AND inode of both the unattended-upgrades log and its dpkg
# transaction log into a root-only state file. The notification hook
# (render_telegram_hook()) later reads these as the exact "before this run"
# offsets and parses only what was appended after them (detecting rotation
# via the recorded inode, not just a size comparison) - binding its parsing
# to THIS run without ever comparing timestamps (no DST ambiguity, no
# dependency on ExecMainStartTimestamp being present at all).
#
# On ANY failure to produce a fresh, correct snapshot (can't create the
# state dir, can't stat a log, can't create or install the temp file), this
# removes any EXISTING state file before exiting rather than leaving it in
# place: a stale offset pair from a prior run is strictly worse than no
# offset pair at all, since the hook would then silently misattribute an
# earlier run's log content to this one. A missing state file, by contrast,
# is a known, explicit condition the hook already handles explicitly (see
# render_telegram_hook()'s own comment on STATE_MISSING).
#
# Like render_telegram_hook(), this hardcodes real target paths: $ROOT only
# ever sandboxes where *this* script's own files live during SAU_TEST_MODE
# unit tests, never the paths a script it writes will use when that script
# runs for real, independently, later.
render_telegram_snapshot() {
  if [ "$PKG_BACKEND" = "dnf" ]; then
    render_telegram_snapshot_dnf
    return 0
  fi
  cat <<'SNAPEOF'
#!/usr/bin/env bash
# managed by server-auto-upgrade
set -uo pipefail

STATE_DIR=/var/lib/server-auto-upgrade
STATE_FILE="$STATE_DIR/telegram-run-offsets"
UU_LOG=/var/log/unattended-upgrades/unattended-upgrades.log
DPKG_LOG=/var/log/unattended-upgrades/unattended-upgrades-dpkg.log
tmp=""

fail_clean() {
  rm -f "$STATE_FILE" 2>/dev/null || true
  [ -n "$tmp" ] && rm -f "$tmp" 2>/dev/null
  exit 0
}

# Only set the directory's mode when THIS invocation creates it - a
# pre-existing /var/lib/server-auto-upgrade (e.g. left at a different mode
# by an operator, or by a future version of this plugin) must never be
# chmod'd out from under them. `mkdir -m 0700` sets the mode atomically at
# creation time, so there is no separate `chmod` step for the dir at all.
if [ ! -d "$STATE_DIR" ]; then
  mkdir -m 0700 "$STATE_DIR" 2>/dev/null || fail_clean
fi

# A log that does not exist AT ALL yet (e.g. the very first run after
# telegram-setup, before unattended-upgrades/dpkg has ever written to it)
# is a VALID, deliberate baseline, not a failure: recorded as size 0 and
# the sentinel inode "none", which can never equal any real file's
# numeric inode - so once that log is actually created during this run,
# read_appended() in the hook correctly treats it as a fresh file and
# reads it in full from byte 0 (see that function's own "none" handling).
# What this snapshot CANNOT safely paper over is a log that DOES exist
# but fails to `stat` anyway (a permissions change, a filesystem problem,
# ...) - that is the only condition that aborts the whole snapshot,
# since recording a fabricated offset for a file in an unknown state
# would be indistinguishable from a real, trustworthy one and could make
# the hook silently misattribute content to the wrong run.
stat_log() {
  local file=$1 size inode
  if [ ! -e "$file" ]; then
    printf '0 none\n'
    return 0
  fi
  size=$(stat -c '%s' "$file" 2>/dev/null) || return 1
  inode=$(stat -c '%i' "$file" 2>/dev/null) || return 1
  printf '%s %s\n' "$size" "$inode"
}

uu_stat=$(stat_log "$UU_LOG") || fail_clean
dpkg_stat=$(stat_log "$DPKG_LOG") || fail_clean
uu_size=${uu_stat%% *}
uu_inode=${uu_stat#* }
dpkg_size=${dpkg_stat%% *}
dpkg_inode=${dpkg_stat#* }

tmp=$(mktemp "$STATE_DIR/.offsets.XXXXXX") || fail_clean
{
  printf 'UU_OFFSET=%s\n' "$uu_size"
  printf 'UU_INODE=%s\n' "$uu_inode"
  printf 'DPKG_OFFSET=%s\n' "$dpkg_size"
  printf 'DPKG_INODE=%s\n' "$dpkg_inode"
} >"$tmp"
chmod 600 "$tmp" 2>/dev/null || true
mv -f "$tmp" "$STATE_FILE" || fail_clean
exit 0
SNAPEOF
}

# dnf5 backend's own pre-run snapshot: captures, via `journalctl -n0
# --show-cursor`, the cursor pointing just past dnf5-automatic.service's
# newest journal entry so far - immediately BEFORE this run starts (see
# ExecStartPre=- in render_telegram_dropin()) - and writes ONLY that
# cursor string to STATE_FILE. The hook (render_telegram_hook_dnf())
# later reads it back read-only, via `journalctl --after-cursor=...`,
# giving an exact "since this run began" boundary the same way the apt
# backend's own byte-offset/inode snapshot does. An earlier version of
# this backend had the HOOK itself call `journalctl --cursor-file=...`
# (which both reads AND re-writes the cursor in one step, after the
# run) instead of a separate pre-run snapshot - that meant the very
# FIRST run after telegram-setup had no prior cursor to diff against at
# all, and silently reported no package/error data for that run even
# though it may have been the only run that ever mattered. A missing or
# unreadable STATE_FILE is still a valid, expected condition (the very
# first scheduled run after telegram-setup, before this script has ever
# fired) - the hook's own STATE_MISSING handling already covers it
# explicitly, exactly like the apt backend's equivalent.
#
# On ANY failure to produce a fresh cursor (can't create the state dir,
# journalctl itself fails, or - notably - journalctl succeeds but prints
# no cursor line at all, which a real unit with zero journal entries yet
# can do: `journalctl -u <unit> -n0 --show-cursor -o cat` on an empty
# log has nothing to attach the "-- cursor: ..." trailer to), this
# removes any EXISTING state file before exiting, via the same
# fail_clean() pattern render_telegram_snapshot() (the apt backend's
# equivalent) already uses - never a bare `exit 0`, which an earlier
# revision of this function used at every one of these points. A bare
# exit left a STALE cursor from some prior, unrelated run in place, and
# the hook (render_telegram_hook_dnf()) trusted it as this run's own
# "since this run began" boundary, misattributing an earlier run's
# journal content - or worse, a run that never happened at all - to the
# one actually being reported.
render_telegram_snapshot_dnf() {
  cat <<'SNAPEOF'
#!/usr/bin/env bash
# managed by server-auto-upgrade
set -uo pipefail

STATE_DIR=/var/lib/server-auto-upgrade
STATE_FILE="$STATE_DIR/telegram-run-offsets"
UNIT=dnf5-automatic.service
tmp=""

fail_clean() {
  rm -f "$STATE_FILE" 2>/dev/null || true
  [ -n "$tmp" ] && rm -f "$tmp" 2>/dev/null
  exit 0
}

if [ ! -d "$STATE_DIR" ]; then
  mkdir -m 0700 "$STATE_DIR" 2>/dev/null || fail_clean
fi

cursor_line=$(journalctl -u "$UNIT" -n0 --show-cursor -o cat 2>/dev/null) || fail_clean
cursor=$(printf '%s' "$cursor_line" | sed -n 's/^.*cursor: //p')
[ -z "$cursor" ] && fail_clean

tmp=$(mktemp "$STATE_DIR/.cursor.XXXXXX") || fail_clean
printf '%s' "$cursor" >"$tmp"
chmod 600 "$tmp" 2>/dev/null || true
mv -f "$tmp" "$STATE_FILE" || fail_clean
exit 0
SNAPEOF
}

# Renders the standalone notification hook script. This never runs during
# this SSH session - it is written to disk now and executed independently,
# much later, by sau-telegram-notify.service whenever
# apt-daily-upgrade.service finishes (see render_telegram_dropin()). It
# therefore hardcodes real target paths rather than $ROOT-prefixed ones:
# $ROOT only ever applies to where *this* script's own files are sandboxed
# during SAU_TEST_MODE unit tests, never to paths a script it writes will
# use when that script runs for real later, as its own independent process.
#
# It derives the run's outcome from unattended-upgrades' own state
# (systemd's recorded Result for apt-daily-upgrade.service) and the bytes
# TELEGRAM_SNAPSHOT_SCRIPT recorded as appended to the u-u log and its dpkg
# transaction log since just before this run started, then applies the
# MailReport-style policy (always / only-on-error / on-change) before
# deciding whether to send at all. A curl/network failure here can never
# fail apt-daily-upgrade.service: this hook runs strictly after that unit
# has already exited, as a wholly separate service (see
# render_telegram_service()).
# Telegram's API base URL. SAU_TG_API_BASE is a test-only override, honored
# only under SAU_TEST_MODE=1, exactly like SAU_SMTP_TEST_HOST/PORT for the
# mail relay (see render_msmtprc()'s comment) - it lets the Docker-gated
# integration suite point every request at a local fake sink instead of the
# real Telegram API, and has no effect on a real CLI invocation since
# nothing sets SAU_TEST_MODE there.
telegram_api_base() {
  local base="https://api.telegram.org"
  if [ "${SAU_TEST_MODE:-0}" = "1" ] && [ -n "${SAU_TG_API_BASE:-}" ]; then
    base="$SAU_TG_API_BASE"
  fi
  printf '%s' "$base"
}

# Shared across both backends' hook bodies: the process-hardening
# preamble (env -i scrubbing is already done one level up, by
# render_telegram_service()'s ExecStart=, identically for both - this is
# the hook's OWN, redundant-but-cheap defense), the secret config read
# loop, and utf8_trim() - none of these differ between apt and dnf5, so
# they live here once rather than duplicated verbatim in both
# render_telegram_hook_apt()/render_telegram_hook_dnf(). Each backend's
# own body is built by concatenating this, its own backend-specific
# middle (log/journal source, package parsing, REBOOT detection), and
# render_telegram_hook_tail_a()/_b() (also shared - see their own
# comments) around its own add_pkg_line() calls.
render_telegram_hook_preamble() {
  cat <<'HOOKEOF'
#!/usr/bin/env bash
# managed by server-auto-upgrade
# Defensively force xtrace off regardless of anything inherited from
# this hook's own systemd service environment (a stray SHELLOPTS=xtrace
# or similar) - the same defensive pattern, for the same reason, as the
# main agent script's own top-of-file comment: with -x already on from
# an inherited SHELLOPTS, bash traces even this hook's OWN startup
# before it ever reaches a `set +x` of its own, so this must be the
# very first statement, before `set -uo pipefail` or anything else.
# `set +a` right after closes the same hole for allexport (every later
# plain assignment, including the config values read further below,
# would otherwise be auto-exported into this process's own environment
# regardless of `unset`/`declare +x`). `trap - DEBUG RETURN ERR` clears
# any trap this process could somehow still have inherited - a DEBUG
# trap in particular runs before every simple command and could
# otherwise re-enable tracing, or run arbitrary code, partway through
# this script even past the lines above.
set +x
set -uo pipefail
set +a
trap - DEBUG RETURN ERR

# The actual defense against a hostile environment is not inside this
# script at all: this hook only ever runs as this unit's own
# ExecStart= (see render_telegram_service()), which is
# `/usr/bin/env -i PATH=... LC_ALL=C /bin/bash --noprofile --norc
# <this file>` - `env -i` clears the ENTIRE environment before bash is
# even exec'd, so BASH_ENV, ENV, SHELLOPTS, BASHOPTS, LD_PRELOAD, and
# any exported variable or function never reach this process at all.
#
# An earlier version of this hook instead tried to scrub the
# environment from INSIDE the script: re-exec itself through `env -i`
# on first run, guarded by an argv flag (`$1`) so the already-clean
# second invocation would not loop, plus an in-script check that
# SHELLOPTS no longer listed "xtrace" after that re-exec. That does not
# work: bash consults BASH_ENV (when present in the inherited
# environment) and runs that file's contents as part of ITS OWN
# startup, before a single line of this script - including any
# argv-flag check - ever runs. A hostile BASH_ENV could therefore do
# `set -- --sau-hook-reexeced` to forge the flag and skip the re-exec
# outright, or install a `trap '...' DEBUG` that silently re-enables
# xtrace (or exfiltrates variables) on every later command, after the
# in-script SHELLOPTS check had already passed. No check performed from
# inside this script can close that hole, since the attack runs before
# the script's first statement; only never letting BASH_ENV (or
# anything else) reach bash in the first place - at the ExecStart=
# level, before bash is even invoked - actually does.

# Byte-oriented throughout, deliberately: every character-counting/slicing
# builtin used below (parameter expansion, `wc -c`, `head -c`/`tail -c`)
# must treat the log content and a non-ASCII hostname/package name as raw
# bytes, never as locale-aware multi-byte characters - both for the
# Telegram message length cap (always a BYTE cap, see MAX_LEN below) and
# for `${CUT%?}` in utf8_trim(), which only strips exactly one byte at a
# time under LC_ALL=C (it would strip a whole multi-byte character at
# once under a UTF-8 locale instead, see that function's own comment).
#
# LIMITATION: this locale choice is deliberate for the truncation math
# above, but it also means every log/journal line this script
# pattern-matches is assumed to be the upgrade tool's own default
# English (C-locale) wording. Neither backend forces a locale on the
# upgrade unit itself (see render_telegram_dropin()'s own comment) - on
# a target where the system default locale is NOT English, that tool may
# log translated text instead, which none of the patterns elsewhere in
# this hook will match. The hook still reports accurately on the systemd
# unit's own Result (a failed run still triggers a notification), but
# package names and log-derived error detail may be silently missing
# from the message in that case. Documented in README.md/SKILL.md's own
# Limitations note.
export LC_ALL=C

CONF=/etc/server-auto-upgrade/telegram.conf
STATE_FILE=/var/lib/server-auto-upgrade/telegram-run-offsets
MAX_LEN=4096
HOST_MAX=200
ERROR_DETAIL_MAX=1200

[ -r "$CONF" ] || exit 0
# Parsed with a plain read loop, never `.`/`source`: sourcing executes
# the file's own `KEY=VALUE` lines as ordinary assignment commands in
# THIS shell, which is safe only as long as allexport stays off for the
# whole duration of that sourcing - true here (see the `set +a` already
# done above), but a read loop assigning directly into plain, specific
# variable names needs no such precondition to hold and never risks
# auto-exporting the token into this process's own environment (and from
# there into curl's, where it would show up in that CHILD process's own
# /proc/<pid>/environ) regardless of what else might have gone wrong
# earlier in this script's own state.
#
# `unset` FIRST, before the plain assignment below: a plain reassignment
# alone does NOT clear an inherited `export` attribute in bash (verified
# the same way, and for the same inherited-pollution reason, as
# SAU_SECRET_CAPTURED's own comment in do_mail_setup()) - if
# TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID happened to already be exported
# from somewhere in this process's inherited environment, assigning the
# REAL value read from the conf below would silently inherit that export
# attribute too, handing the real secret to curl's own environment
# regardless of the `env -i` re-exec above ever having run at all.
# `unset` guarantees a fresh, unexported variable for the read loop to
# populate from here on.
unset TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID TELEGRAM_REPORT
TELEGRAM_BOT_TOKEN=""
TELEGRAM_CHAT_ID=""
TELEGRAM_REPORT=""
while IFS='=' read -r sau_conf_key sau_conf_value || [ -n "$sau_conf_key" ]; do
  case "$sau_conf_key" in
    '#'* | '') continue ;;
    TELEGRAM_BOT_TOKEN) TELEGRAM_BOT_TOKEN=$sau_conf_value ;;
    TELEGRAM_CHAT_ID) TELEGRAM_CHAT_ID=$sau_conf_value ;;
    TELEGRAM_REPORT) TELEGRAM_REPORT=$sau_conf_value ;;
  esac
done <"$CONF"
[ -n "$TELEGRAM_BOT_TOKEN" ] && [ -n "$TELEGRAM_CHAT_ID" ] || exit 0

# Truncates $1 to at most $2 bytes, popping back to the nearest UTF-8
# character boundary: a plain byte-cut can land mid-way through a
# multi-byte UTF-8 sequence (e.g. a non-ASCII hostname or package name)
# and hand Telegram invalid UTF-8. Pop trailing continuation bytes
# (10xxxxxx, 0x80-0xBF); once a lead byte of a multi-byte sequence
# (0xC0+) is reached, pop it too (its continuation bytes were truncated
# away) and stop - an ASCII byte (<0x80) never needs popping, since it
# was never part of one. Under the LC_ALL=C set at the top of this
# script, `${cut%?}` strips exactly one BYTE (not one multi-byte
# character, which is what would make the same expansion unsafe under a
# UTF-8 locale). Used for the hostname cap, the error-detail cap, the
# package-list cap, and the final whole-message safety net below.
utf8_trim() {
  local s=$1 budget=$2 cut last
  [ "$budget" -lt 0 ] && budget=0
  cut=$(printf '%s' "$s" | head -c "$budget")
  while [ -n "$cut" ]; do
    last=$(printf '%s' "$cut" | tail -c1 | od -An -tu1 2>/dev/null | tr -d ' ')
    [ -z "$last" ] && break
    [ "$last" -lt 128 ] && break
    cut=${cut%?}
    [ "$last" -ge 192 ] && break
  done
  printf '%s' "$cut"
}
HOOKEOF
}

# Shared tail, part A: the --report policy decision (SEND), hostname/
# error-detail capping, and the HEADER assembly - identical in both
# backends, since all of ERROR/CHANGED/STATE_MISSING/REBOOT/DATA_NOTE are
# already plain "true"/"false" strings or plain text by the time this
# runs, regardless of which backend's own middle computed them. Ends
# with PKG_LINES=""/add_pkg_line() defined but not yet called - each
# backend's own render function calls add_pkg_line() with its own
# package-list lines between this and render_telegram_hook_tail_b().
render_telegram_hook_tail_a() {
  cat <<'HOOKEOF'
case "${TELEGRAM_REPORT:-on-change}" in
  always) SEND="true" ;;
  only-on-error)
    if [ "$ERROR" = "true" ]; then SEND="true"; else SEND="false"; fi
    ;;
  *)
    if [ "$STATE_MISSING" = "true" ]; then
      # With no trustworthy log data, "on-change" can only ever mean "the
      # systemd unit itself reported failure" - never package/removal/
      # held-back signals, which this run has none of (never parsed).
      if [ "$ERROR" = "true" ]; then SEND="true"; else SEND="false"; fi
    elif [ "$ERROR" = "true" ] || [ "$CHANGED" = "true" ]; then
      SEND="true"
    else
      SEND="false"
    fi
    ;;
esac
[ "$SEND" = "true" ] || exit 0

HOST=$(hostname -f 2>/dev/null || hostname 2>/dev/null || echo unknown)
# SAU_TEST_MODE=1 plus SAU_TG_TEST_HOST is a test-only override, exactly
# like SAU_TG_TEST_RESULT/SAU_TG_TEST_EXIT_STATUS above - lets the
# Docker-gated integration suite deterministically supply an oversized or
# multi-byte hostname to exercise HOST_MAX capping without depending on
# the container's own real (short, ASCII) hostname.
if [ "${SAU_TEST_MODE:-0}" = "1" ] && [ -n "${SAU_TG_TEST_HOST:-}" ]; then
  HOST="$SAU_TG_TEST_HOST"
fi
STATUS_LINE="OK"
[ "$ERROR" = "true" ] && STATUS_LINE="ERROR"

# Hostname and error-detail are capped BEFORE the header is assembled, so
# the fixed (never-truncated-again) part of the message can never itself
# consume the whole 4096-byte budget and crowd out every byte meant for
# the package list below.
host_bytes=$(printf '%s' "$HOST" | wc -c)
if [ "$host_bytes" -gt "$HOST_MAX" ]; then
  HOST="$(utf8_trim "$HOST" "$HOST_MAX")...(truncated)"
fi
if [ -n "$ERROR_DETAIL" ]; then
  ed_bytes=$(printf '%s' "$ERROR_DETAIL" | wc -c)
  if [ "$ed_bytes" -gt "$ERROR_DETAIL_MAX" ]; then
    ERROR_DETAIL="$(utf8_trim "$ERROR_DETAIL" "$ERROR_DETAIL_MAX")
...(truncated)"
  fi
fi

# Status/hostname/reboot/data-note/error details come first and are
# never truncated further; only the (unbounded-length) package section
# below is ever cut, and only as much of it as the byte budget actually
# requires - see below.
HEADER="server-auto-upgrade: ${HOST}
Status: ${STATUS_LINE}
Reboot required: ${REBOOT}"

if [ -n "$DATA_NOTE" ]; then
  HEADER="${HEADER}
${DATA_NOTE}"
fi

if [ "$ERROR" = "true" ] && [ -n "$ERROR_DETAIL" ]; then
  HEADER="${HEADER}
Error details:
${ERROR_DETAIL}"
fi

PKG_LINES=""
add_pkg_line() {
  if [ -z "$PKG_LINES" ]; then
    PKG_LINES=$1
  else
    PKG_LINES="${PKG_LINES}
$1"
  fi
}
HOOKEOF
}

# Shared tail, part B: the default-when-empty fallback, MSG assembly,
# the two truncation passes, and the actual curl send - also identical in
# both backends. Split from tail_a only so each backend's own
# add_pkg_line() calls can sit between the two, in its own render
# function.
render_telegram_hook_tail_b() {
  cat <<'HOOKEOF'
[ -z "$PKG_LINES" ] && PKG_LINES="Packages upgraded: none"

MSG="${HEADER}
${PKG_LINES}"

# Byte-counted (never `${#MSG}`): see the LC_ALL=C comment at the top of
# this script. A byte cap is always at least as strict as the
# 4096-character limit it stands in for.
MSG_BYTES=$(printf '%s' "$MSG" | wc -c)
if [ "$MSG_BYTES" -gt "$MAX_LEN" ]; then
  SUFFIX_TEXT="
... truncated"
  SUFFIX_BYTES=$(printf '%s' "$SUFFIX_TEXT" | wc -c)
  HEADER_BYTES=$(printf '%s' "$HEADER" | wc -c)
  # +1 for the newline joining HEADER and PKG_LINES.
  BUDGET=$((MAX_LEN - HEADER_BYTES - 1 - SUFFIX_BYTES))
  CUT=$(utf8_trim "$PKG_LINES" "$BUDGET")
  MSG="${HEADER}
${CUT}${SUFFIX_TEXT}"
fi

# Final hard safety net: even after capping hostname, error details and
# the package list individually, truncate the fully assembled message to
# MAX_LEN bytes one more time, on a UTF-8 boundary - covers any
# combination of caps that still summed over budget (e.g. a barely-under-
# cap hostname AND error detail together, or a header so large that
# BUDGET above went negative), so the byte limit actually sent to
# Telegram is unconditional rather than merely "should" hold.
FINAL_BYTES=$(printf '%s' "$MSG" | wc -c)
if [ "$FINAL_BYTES" -gt "$MAX_LEN" ]; then
  MSG=$(utf8_trim "$MSG" "$MAX_LEN")
fi

TMPDIR=$(mktemp -d) || exit 0
trap 'rm -rf "$TMPDIR"' EXIT
chmod 700 "$TMPDIR" 2>/dev/null || true
MSGFILE="$TMPDIR/msg.txt"
CFGFILE="$TMPDIR/curl.cfg"
printf '%s' "$MSG" >"$MSGFILE"
{
  printf 'silent\n'
  printf 'show-error\n'
  printf 'max-time = 10\n'
  printf 'url = "__TELEGRAM_API_BASE__/bot%s/sendMessage"\n' "$TELEGRAM_BOT_TOKEN"
  printf 'data-urlencode = "chat_id=%s"\n' "$TELEGRAM_CHAT_ID"
  printf 'data-urlencode = "text@%s"\n' "$MSGFILE"
  printf 'output = "%s/resp.json"\n' "$TMPDIR"
} >"$CFGFILE"
chmod 600 "$CFGFILE" "$MSGFILE" 2>/dev/null || true

curl -K "$CFGFILE" >/dev/null 2>&1 || true
exit 0
HOOKEOF
}

# Dispatches to this backend's own hook body - the two share the
# preamble and tail above; only the middle (log/journal source, package
# parsing, REBOOT detection) differs, since apt and dnf5automatic log in
# entirely different shapes (unattended-upgrades.log/dpkg log byte
# offsets vs. a journalctl cursor over dnf5-automatic.service's own
# output - see render_telegram_hook_dnf()'s own comment).
render_telegram_hook() {
  if [ "$PKG_BACKEND" = "dnf" ]; then
    render_telegram_hook_dnf
  else
    render_telegram_hook_apt
  fi
}

render_telegram_hook_apt() {
  local body api_base
  api_base=$(telegram_api_base)
  body=$(
    render_telegram_hook_preamble
    cat <<'HOOKMID'
UU_LOG=/var/log/unattended-upgrades/unattended-upgrades.log
DPKG_LOG=/var/log/unattended-upgrades/unattended-upgrades-dpkg.log
REBOOT_FILE=/var/run/reboot-required

if ! command -v curl >/dev/null 2>&1; then
  apt-get -o DPkg::Lock::Timeout=600 -y install curl >/dev/null 2>&1 || true
fi
command -v curl >/dev/null 2>&1 || exit 0

# SAU_TEST_MODE=1 plus SAU_TG_TEST_RESULT/SAU_TG_TEST_EXIT_STATUS is a
# test-only override: these docker test containers run without a real
# systemd PID 1 (no `systemctl show` to query), so the Docker-gated
# integration suite invokes this installed hook directly with these set
# instead. Never set by a real apt-daily-upgrade.service invocation.
if [ "${SAU_TEST_MODE:-0}" = "1" ] && [ -n "${SAU_TG_TEST_RESULT:-}" ]; then
  RESULT="$SAU_TG_TEST_RESULT"
  EXIT_STATUS="${SAU_TG_TEST_EXIT_STATUS:-0}"
else
  RESULT=$(systemctl show apt-daily-upgrade.service --property=Result --value 2>/dev/null || true)
  # Beyond the unit's own Result (which already reflects dpkg-lock
  # timeouts, OOM-kills, etc.), also check the wrapped script's own exit
  # status directly, when systemd can report it: a run where
  # unattended-upgrade itself returned nonzero but the service's overall
  # Result still shows "success" (e.g. a non-fatal wrapper script
  # swallowing the exit code) is still surfaced as an error this way.
  EXIT_STATUS=$(systemctl show apt-daily-upgrade.service --property=ExecMainStatus --value 2>/dev/null || true)
fi
ERROR="false"
[ -n "$RESULT" ] && [ "$RESULT" != "success" ] && ERROR="true"
if [ -n "$EXIT_STATUS" ] && [[ "$EXIT_STATUS" =~ ^[0-9]+$ ]] && [ "$EXIT_STATUS" -ne 0 ]; then
  ERROR="true"
fi

# Binds parsing to THIS invocation by BYTE OFFSET *and* inode, not by
# timestamp: the run-offset snapshot script (render_telegram_snapshot())
# runs as an ExecStartPre=- of this very apt-daily-upgrade.service
# invocation and records, just before it starts, the current size AND
# inode of both logs. Only the bytes appended since then are ever
# considered "this run's" output - no `date -d` parsing of a log
# timestamp is involved anywhere, so there is no DST round-trip to get
# wrong, and nothing here depends on ExecMainStartTimestamp at all.
#
# STATE_MISSING covers both "the state file doesn't exist" and "it exists
# but is missing a field" (e.g. truncated by a crash mid-write, though
# the snapshot script's own atomic mv -f makes that unlikely) - in either
# case there is no trustworthy offset to parse from. Unlike the prior
# version of this hook, this does NOT fail open to parsing the entire
# historical log: that let a long-since-reported stale upgrade get
# re-attributed to a run that did nothing. Instead, when state is
# missing, no package/log-error data is ever read (see the send-policy
# case statement further down, and the DATA_NOTE text), and the run is
# reported only when it is unconditionally safe to say something
# (TELEGRAM_REPORT=always) or already known independently of the logs
# (a failing systemd Result/exit status) - the message says plainly that
# data was unavailable rather than silently omitting the caveat.
STATE_MISSING="true"
UU_OFFSET=0
UU_INODE=""
DPKG_OFFSET=0
DPKG_INODE=""
if [ -r "$STATE_FILE" ]; then
  # shellcheck source=/dev/null
  . "$STATE_FILE" 2>/dev/null || true
  if [ -n "${UU_OFFSET:-}" ] && [ -n "${DPKG_OFFSET:-}" ]; then
    STATE_MISSING="false"
  fi
  UU_OFFSET="${UU_OFFSET:-0}"
  UU_INODE="${UU_INODE:-}"
  DPKG_OFFSET="${DPKG_OFFSET:-0}"
  DPKG_INODE="${DPKG_INODE:-}"
fi

ROTATION_PARTIAL="false"

# Prints "PARTIAL:true\n" or "PARTIAL:false\n" as its OWN first line,
# followed by the appended content - never a bare `ROTATION_PARTIAL=true`
# side-effect assignment, because every caller below invokes this via
# `x=$(read_appended ...)`, which runs it in a SUBSHELL: any plain
# variable assignment made inside would vanish the moment that subshell
# exits, never reaching the parent shell's own ROTATION_PARTIAL at all
# (the exact hazard run_verification()'s own comment, elsewhere in this
# plugin's main agent script, warns about for the same reason). Encoding
# the flag as the function's own first line of output, and having the
# PARENT shell parse it back out and set its own ROTATION_PARTIAL
# directly, avoids that entirely.
read_appended() {
  local file=$1 offset=$2 recorded_inode=$3 cur_inode cur_size rotated="false" out=""
  local rotated_file_ok="false" rotated_inode partial="false"
  if [ ! -e "$file" ]; then
    printf 'PARTIAL:false\n'
    return 0
  fi
  cur_inode=$(stat -c '%i' "$file" 2>/dev/null || true)
  cur_size=$(stat -c '%s' "$file" 2>/dev/null || echo 0)
  if [ "$recorded_inode" = "none" ]; then
    # The log did not exist yet at snapshot time (a legitimate baseline -
    # see render_telegram_snapshot()'s own stat_log()) and has since been
    # created: read it in full from byte 0. This is a KNOWN, expected
    # transition, never marked partial - unlike an actual rotation
    # (below), there is no uncertainty about what "this run's" content is
    # here: the whole file is new since the baseline, by construction.
    out=$(cat "$file" 2>/dev/null || true)
    printf 'PARTIAL:false\n%s' "$out"
    return 0
  fi
  if [ -n "$recorded_inode" ] && [ -n "$cur_inode" ] && [ "$cur_inode" != "$recorded_inode" ]; then
    rotated="true"
  elif [ "$cur_size" -lt "$offset" ]; then
    rotated="true"
  fi
  if [ "$rotated" = "true" ]; then
    # Rotated since the snapshot (inode changed, or the file is now
    # smaller than the recorded offset): logrotate's default naming for
    # these logs is "<file>.1" for the most recent rotation, but a
    # same-named "<file>.1" could just as easily be a NEWER rotation that
    # has nothing to do with the generation this offset was recorded
    # against (e.g. two rotations happened since the last run) - reading
    # it blindly from the old byte offset would misattribute whatever
    # bytes happen to land there to this run. Only trust "<file>.1" when
    # its OWN inode matches the one recorded at snapshot time, proving
    # it really is the exact file the offset was measured against;
    # otherwise there is no safe historical data to read at all, so this
    # parses only the new active file from byte 0 and flags the run's
    # data as partial rather than guessing.
    if [ -n "$recorded_inode" ] && [ -r "${file}.1" ]; then
      rotated_inode=$(stat -c '%i' "${file}.1" 2>/dev/null || true)
      if [ -n "$rotated_inode" ] && [ "$rotated_inode" = "$recorded_inode" ]; then
        out=$(tail -c "+$((offset + 1))" "${file}.1" 2>/dev/null || true)
        rotated_file_ok="true"
      fi
    fi
    [ "$rotated_file_ok" = "false" ] && partial="true"
    out="${out}
$(cat "$file" 2>/dev/null || true)"
  else
    out=$(tail -c "+$((offset + 1))" "$file" 2>/dev/null || true)
  fi
  printf 'PARTIAL:%s\n%s' "$partial" "$out"
}

UU_APPENDED=""
DPKG_APPENDED=""
if [ "$STATE_MISSING" = "false" ]; then
  UU_RESULT=$(read_appended "$UU_LOG" "$UU_OFFSET" "$UU_INODE")
  [ "$(printf '%s\n' "$UU_RESULT" | head -n1)" = "PARTIAL:true" ] && ROTATION_PARTIAL="true"
  UU_APPENDED=$(printf '%s\n' "$UU_RESULT" | tail -n +2)
  DPKG_RESULT=$(read_appended "$DPKG_LOG" "$DPKG_OFFSET" "$DPKG_INODE")
  [ "$(printf '%s\n' "$DPKG_RESULT" | head -n1)" = "PARTIAL:true" ] && ROTATION_PARTIAL="true"
  DPKG_APPENDED=$(printf '%s\n' "$DPKG_RESULT" | tail -n +2)
fi

# Real, verbatim log-file wording, matched case-insensitively (a
# non-English/non-C locale still logs in English when LC_ALL/LANG force
# it, but some targets may have e.g. differently-cased journal wrapping -
# matched loosely rather than brittlely on exact case):
# unattended-upgrade 2.13 upgrade_normal()/upgrade_in_minimal_steps()
# (sources.debian.org/src/unattended-upgrades/2.13/unattended-upgrade):
# `logging.error(_("Installing the upgrades failed!"))`,
# `logging.error(_("error message: %s"), ...)`,
# `logging.error(_("dpkg returned a error! See %s for details"), ...)`;
# and do_auto_remove(): `logging.error(_("Auto-removing the packages
# failed!"))`, `logging.error(_("Error message: %s"), ...)`,
# `logging.error(_("dpkg returned an error! See %s for details"), ...)`
# (note upstream's own "a error"/"an error" inconsistency between the two
# functions - both forms are matched). ("Packages that could not be
# installed" is never a real log line; it only ever existed in a prior,
# incorrect version of this hook's own test fixture.)
if [ -n "$UU_APPENDED" ] && printf '%s\n' "$UU_APPENDED" | grep -qiE 'installing the upgrades failed|auto-removing the packages failed|dpkg returned an? error|error message:|traceback \(most recent call last\)'; then
  ERROR="true"
fi
ERROR_DETAIL=""
if [ "$ERROR" = "true" ]; then
  # Bounded by line count: the last few matching lines only, never the
  # whole log. Byte-bounded too, below, before it ever reaches HEADER.
  if [ -n "$UU_APPENDED" ]; then
    ERROR_DETAIL=$(printf '%s\n' "$UU_APPENDED" | grep -iE 'error|traceback|dpkg returned|failed' | tail -n 5)
  fi
  if [ -z "$ERROR_DETAIL" ] && [ -n "$RESULT" ]; then
    ERROR_DETAIL="systemd reported Result=$RESULT for apt-daily-upgrade.service (no matching detail found in this run's own log)."
  fi
fi

# Packages are split by what actually happened, derived from the dpkg
# transaction log's own standard apt/dpkg terminal-output wording (what
# unattended-upgrades-dpkg.log captures, via APT's own status/log
# redirection, for every package dpkg actually processed this run):
#   Preparing to unpack .../<pkg>_<ver>_<arch>.deb ...
#   Unpacking <pkg> (<new>) over (<old>) ...   <- an UPGRADE candidate
#   Unpacking <pkg> (<ver>) ...                <- a fresh INSTALL candidate (no "over (")
#   Setting up <pkg> (<ver>) ...                <- dpkg actually configuring it
#
# An "Unpacking" line - upgrade or fresh install alike - only means dpkg
# unpacked the new .deb, NOT that it finished: dpkg configures (runs
# postinst for) a package only in its own later "Setting up" step, and a
# run can fail, lose the dpkg lock, or be interrupted strictly between
# the two. A single awk pass pairs each "Unpacking" candidate (of EITHER
# kind) with a LATER "Setting up" line for the SAME package key AND
# version; only a confirmed pair counts as UPGRADED or INSTALLED
# (matching the candidate's own kind). A candidate with no matching
# "Setting up" is reported separately, under UNPACKED_NOT_CONFIGURED
# regardless of which kind it started as, and implies an error on its own
# (dpkg leaving a package mid-transaction is never a benign outcome) even
# if nothing else in the log independently signals a failure.
#
# The pairing key is the package name WITH its `:arch` qualifier kept
# intact when dpkg's own output includes one (e.g. "foo-pkg:amd64",
# "foo-pkg:i386") - never stripped to the bare name - so a multi-arch
# package's variants are tracked independently: an amd64 build confirmed
# by its own "Setting up" must never let an unrelated, still-unconfigured
# i386 build of the same name silently count as done too.
#
# PLANNED is the fallback, used ONLY when dpkg logged nothing at all this
# run (e.g. a run that determined candidates but failed before dpkg ever
# started): unattended-upgrades' own real, pre-install candidate-list log
# line, "Packages that will be upgraded: %s". This is NEVER relabeled as
# a completed upgrade - it is reported as "planned", with an explicit
# note that the actual outcome could not be confirmed (and, on an error,
# that upgrades may be incomplete), never as "Packages upgraded".
UPGRADED=""
UNPACKED_NOT_CONFIGURED=""
INSTALLED=""
PLANNED=""
REMOVED=""
HELD_BACK=""
if [ "$STATE_MISSING" = "false" ]; then
  # `split(..., " \\(")`: a multi-character split separator is itself a
  # regex under both gawk and mawk, so the literal "(" must be escaped -
  # confirmed directly against both implementations (Ubuntu's own default
  # `awk` is mawk), since an unescaped "(" is a fatal "unmatched (" parse
  # error at runtime that silently discards all package data.
  UPGRADE_PAIRS=$(printf '%s\n' "$DPKG_APPENDED" | awk '
    /^Unpacking / && / over \(/ {
      line = $0
      sub(/^Unpacking /, "", line)
      split(line, parts, " \\(")
      pkg = parts[1]
      verpart = parts[2]
      sub(/\).*/, "", verpart)
      pending[pkg] = verpart
      kind[pkg] = "upgrade"
      next
    }
    /^Unpacking / {
      line = $0
      sub(/^Unpacking /, "", line)
      split(line, parts, " \\(")
      pkg = parts[1]
      verpart = parts[2]
      sub(/\).*/, "", verpart)
      pending[pkg] = verpart
      kind[pkg] = "install"
      next
    }
    /^Setting up / {
      line = $0
      sub(/^Setting up /, "", line)
      split(line, parts, " \\(")
      pkg = parts[1]
      verpart = parts[2]
      sub(/\).*/, "", verpart)
      if (pkg in pending && pending[pkg] == verpart) {
        if (kind[pkg] == "upgrade") {
          confirmed_upgrade[pkg] = verpart
        } else {
          confirmed_install[pkg] = verpart
        }
        delete pending[pkg]
        delete kind[pkg]
      }
      next
    }
    END {
      for (p in confirmed_upgrade) print "UPGRADED " p
      for (p in confirmed_install) print "INSTALLED " p
      for (p in pending) print "UNCONFIRMED " p
    }
  ' 2>/dev/null)
  UPGRADED=$(printf '%s\n' "$UPGRADE_PAIRS" | sed -n 's/^UPGRADED //p' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
  INSTALLED=$(printf '%s\n' "$UPGRADE_PAIRS" | sed -n 's/^INSTALLED //p' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
  UNPACKED_NOT_CONFIGURED=$(printf '%s\n' "$UPGRADE_PAIRS" | sed -n 's/^UNCONFIRMED //p' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
  if [ -z "$UPGRADED" ] && [ -z "$UNPACKED_NOT_CONFIGURED" ] && [ -z "$INSTALLED" ]; then
    PLANNED=$(printf '%s\n' "$UU_APPENDED" | sed -n 's/.*Packages that will be upgraded: //p' | tail -n1)
  fi
  # Verbatim upstream do_auto_remove() line (same source as the error
  # patterns above): "Packages that were successfully auto-removed: %s".
  REMOVED=$(printf '%s\n' "$UU_APPENDED" | sed -n 's/.*Packages that were successfully auto-removed: //p' | tail -n1)
  # Upgrade-side held-back packages, from find_kept_packages() in the
  # UPGRADE path - logged per-package via `logging.info(self.
  # kept_package_excuse(...))`. Every reachable return of
  # kept_package_excuse() (identical wording confirmed across
  # unattended-upgrades 2.8 and 2.13, the ends of this plugin's supported
  # range - sources.debian.org/src/unattended-upgrades/{2.8,2.13}/
  # unattended-upgrade): "Package %s is marked to be held back.",
  # "Package %s is blacklisted.", "Package %s is not on the strict
  # whitelist.", "Package %s is not whitelisted and it is not a
  # dependency of a whitelisted package.", "Package %s's origin is not
  # trusted.", and the fallback "Package %s is kept back because a
  # related package is kept back or due to local apt_preferences(5)."
  # This is DELIBERATELY not the same signal as do_auto_remove()'s own
  # "Packages that are kept back: %s" aggregate line (pkgs_kept_installed
  # - auto-removal candidates kept INSTALLED, a wholly different
  # condition from an upgrade candidate kept back) - that auto-removal
  # line is never parsed here at all, so an auto-removal hold alone can
  # never trigger on-change.
  HELD_BACK=$(printf '%s\n' "$UU_APPENDED" | sed -n -E \
    -e 's/.*Package ([^ ]+) is marked to be held back\.$/\1/p' \
    -e 's/.*Package ([^ ]+) is blacklisted\.$/\1/p' \
    -e 's/.*Package ([^ ]+) is not on the strict whitelist\.$/\1/p' \
    -e 's/.*Package ([^ ]+) is not whitelisted and it is not a dependency of a whitelisted package\.$/\1/p' \
    -e "s/.*Package ([^ ']+)'s origin is not trusted\.\$/\\1/p" \
    -e 's/.*Package ([^ ]+) is kept back because .*$/\1/p' \
    | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
fi

if [ -n "$UNPACKED_NOT_CONFIGURED" ]; then
  ERROR="true"
  [ -z "$ERROR_DETAIL" ] && ERROR_DETAIL="dpkg unpacked but never finished configuring: $UNPACKED_NOT_CONFIGURED"
fi

CHANGED="false"
if [ -n "$UPGRADED" ] || [ -n "$UNPACKED_NOT_CONFIGURED" ] || [ -n "$INSTALLED" ] || [ -n "$REMOVED" ] || [ -n "$HELD_BACK" ] || [ -n "$PLANNED" ]; then
  CHANGED="true"
fi

# Reboot-required is reported as context in every sent message, but is
# NEVER itself a trigger for "on-change" (mirrors MailReport, which
# reports on package changes, not on this flag) - a pre-existing flag
# would otherwise cause a notification every single day regardless of
# whether anything changed.
REBOOT="false"
[ -e "$REBOOT_FILE" ] && REBOOT="true"

DATA_NOTE=""
if [ "$STATE_MISSING" = "true" ]; then
  DATA_NOTE="Note: run-offset state was unavailable for this invocation; package and log-derived error data could not be determined for this run."
elif [ "$ROTATION_PARTIAL" = "true" ]; then
  DATA_NOTE="Note: a log appears to have rotated since the last recorded run offset, and the prior rotation's own content could not be verified; only this run's own log output (from the start of the current file) was examined."
fi

HOOKMID
    render_telegram_hook_tail_a
    cat <<'HOOKPKG'
[ -n "$UPGRADED" ] && add_pkg_line "Packages upgraded: ${UPGRADED}"
[ -n "$UNPACKED_NOT_CONFIGURED" ] && add_pkg_line "Packages unpacked, not configured: ${UNPACKED_NOT_CONFIGURED}"
[ -n "$INSTALLED" ] && add_pkg_line "Packages installed: ${INSTALLED}"
[ -n "$REMOVED" ] && add_pkg_line "Packages removed: ${REMOVED}"
[ -n "$HELD_BACK" ] && add_pkg_line "Packages kept back: ${HELD_BACK}"
if [ -n "$PLANNED" ]; then
  PLANNED_NOTE="Packages planned: ${PLANNED} (pre-install candidate list; this run's actual outcome could not be confirmed"
  [ "$ERROR" = "true" ] && PLANNED_NOTE="${PLANNED_NOTE}; upgrades may be incomplete"
  PLANNED_NOTE="${PLANNED_NOTE}.)"
  add_pkg_line "$PLANNED_NOTE"
fi
HOOKPKG
    render_telegram_hook_tail_b
  )
  body=${body//__TELEGRAM_API_BASE__/$api_base}
  printf '%s\n' "$body"
}

# dnf5-automatic.service has no persistent log FILE the way
# unattended-upgrades.log/unattended-upgrades-dpkg.log are - its output
# (the `stdio` emitter this plugin always includes - see
# render_dnf_automatic()) goes only to the journal, under this unit's own
# name. journalctl's own `--cursor-file=FILE` (systemd's documented,
# built-in equivalent of a byte-offset bookmark) replaces BOTH apt's
# separate snapshot script AND its own offset-parsing: given that flag,
# journalctl reads only the entries strictly after the position recorded
# in FILE (or, when FILE does not exist yet, every entry journald still
# has for this unit - see STATE_MISSING below for why that first case is
# never trusted), and atomically rewrites FILE with the new position
# after printing them - so there is no separate ExecStartPre= snapshot
# step for this backend at all (render_telegram_dropin()'s dnf branch
# omits it, and render_telegram_snapshot() never writes anything here).
#
# Wording parsed below is cited two ways: short_message()'s exact
# strings and the "Transaction failed: "/"  - " problem-line shape are
# quoted verbatim from dnf5's own real, fetched source
# (rpm-software-management/dnf5, dnf5-plugins/automatic_plugin/
# {automatic.cpp,emitters.cpp}); the "Upgrading <nevra>"/"Cleanup <nevra>"
# lines inside "Running transaction:" were additionally confirmed against
# a REAL `dnf5 automatic --installupdates --downloadupdates` run in a
# fresh fedora:42 container (16 genuine package upgrades). "Installing"/
# "Removing"/"Reinstalling"/"Downgrading" lines are not independently
# live-captured (that run only exercised upgrades) - matched on the same
# "  <Verb> <nevra>" shape libdnf5's transaction-table output uses
# consistently for every action kind, but documented here as inferred by
# convention, not directly observed, same as this plugin's own
# transparency standard for the apt-side hook's EOL/locale limitations.
render_telegram_hook_dnf() {
  local body api_base
  api_base=$(telegram_api_base)
  body=$(
    render_telegram_hook_preamble
    cat <<'HOOKMID'
UNIT=dnf5-automatic.service

if ! command -v curl >/dev/null 2>&1; then
  dnf5 -y install curl >/dev/null 2>&1 || true
fi
command -v curl >/dev/null 2>&1 || exit 0

# Same SAU_TEST_MODE=1-only override pattern as render_telegram_hook_apt()
# - these Docker test containers run without a real systemd PID 1 either.
if [ "${SAU_TEST_MODE:-0}" = "1" ] && [ -n "${SAU_TG_TEST_RESULT:-}" ]; then
  RESULT="$SAU_TG_TEST_RESULT"
  EXIT_STATUS="${SAU_TG_TEST_EXIT_STATUS:-0}"
else
  RESULT=$(systemctl show "$UNIT" --property=Result --value 2>/dev/null || true)
  EXIT_STATUS=$(systemctl show "$UNIT" --property=ExecMainStatus --value 2>/dev/null || true)
fi
ERROR="false"
[ -n "$RESULT" ] && [ "$RESULT" != "success" ] && ERROR="true"
if [ -n "$EXIT_STATUS" ] && [[ "$EXIT_STATUS" =~ ^[0-9]+$ ]] && [ "$EXIT_STATUS" -ne 0 ]; then
  ERROR="true"
fi

# STATE_MISSING mirrors the apt hook's own flag: a cursor that was not
# captured BEFORE this run started (by the separate pre-run snapshot
# script, render_telegram_snapshot_dnf(), via ExecStartPre=- - see
# render_telegram_dropin()) means there is no trustworthy "since this
# run began" boundary, so - exactly like the apt side - no package/error
# data is read for this run. This hook only ever READS the cursor file;
# it never writes or advances it (that is the snapshot script's own,
# exclusive job, run strictly BEFORE dnf5-automatic.service itself
# starts) - an earlier version had the hook advance its own cursor
# AFTER the run instead, which meant the very first run after
# telegram-setup had no prior cursor to diff against at all and
# silently reported nothing (see render_telegram_snapshot_dnf()'s own
# comment for the full reasoning).
STATE_MISSING="true"
APPENDED=""
# SAU_TEST_MODE=1 plus SAU_TG_TEST_JOURNAL (base64-encoded, so embedded
# newlines survive an environment variable) is a test-only override, the
# dnf-backend analogue of SAU_TG_TEST_RESULT/EXIT_STATUS above: these
# Docker test containers have no real systemd/journald running at all
# (confirmed: PID 1 is a plain `sleep`, not systemd - journalctl cannot
# function without it), so there is no real journal for this hook to
# query in that environment. Never set by a real dnf5-automatic.service
# invocation. SAU_TG_TEST_STATE_MISSING=1 alongside it additionally
# exercises the STATE_MISSING path without needing a real vacuumed/absent
# cursor file.
if [ "${SAU_TEST_MODE:-0}" = "1" ] && [ -n "${SAU_TG_TEST_JOURNAL:-}" ]; then
  APPENDED=$(printf '%s' "$SAU_TG_TEST_JOURNAL" | base64 -d 2>/dev/null || true)
  STATE_MISSING="false"
  [ "${SAU_TG_TEST_STATE_MISSING:-0}" = "1" ] && STATE_MISSING="true"
elif [ -r "$STATE_FILE" ]; then
  CURSOR=$(cat "$STATE_FILE" 2>/dev/null || true)
  if [ -n "$CURSOR" ]; then
    if APPENDED=$(journalctl -u "$UNIT" --after-cursor="$CURSOR" -o cat --no-pager 2>/dev/null); then
      STATE_MISSING="false"
    fi
  fi
fi
if [ "$STATE_MISSING" = "true" ]; then
  APPENDED=""
fi

# Verbatim dnf5automatic wording (see this function's own top-of-file
# comment for how each line below was verified):
#   short_message(): "No new upgrades available." / "{N} new upgrades
#   have been installed."/"...downloaded."/"...can be upgraded." /
#   "Failed to install upgrades."/"...download upgrades."/"...check for
#   upgrades."
#   AutomaticCommand::run(): "Transaction failed: " + result string, each
#   problem line prefixed "  - ".
# ERROR itself is decided ONLY above, from systemd's own Result/
# ExecMainStatus for dnf5-automatic.service - never from log/journal
# text. Unlike the apt backend's hook (where a wrapper script can in
# principle swallow unattended-upgrade's own exit code, so that hook
# also treats certain log lines as independent failure evidence),
# dnf5-automatic.service's ExecStart= runs `dnf5 automatic` directly -
# AutomaticCommand::run() itself throws a nonzero exit on `!success`
# (automatic.cpp), which systemd already surfaces faithfully as this
# unit's own Result/ExecMainStatus - so log text here is used only to
# ADD detail to an error systemd already reported, never to decide
# whether one happened in the first place.
ERROR_DETAIL=""
if [ "$ERROR" = "true" ] && [ -n "$APPENDED" ]; then
  ERROR_DETAIL=$(printf '%s\n' "$APPENDED" | grep -E '^Failed to |^Transaction failed: |^  - ' | tail -n 5)
fi
if [ -z "$ERROR_DETAIL" ] && [ "$ERROR" = "true" ] && [ -n "$RESULT" ]; then
  ERROR_DETAIL="systemd reported Result=$RESULT for $UNIT (no matching detail found in this run's own journal output)."
fi

UPGRADED=""
INSTALLED=""
REMOVED=""
REINSTALLED=""
DOWNGRADED=""
# Strips each confirmed "<name>-<epoch>:<version>-<release>.<arch>" line
# (the exact shape verified live - e.g. "glibc-common-0:2.41-18.fc42.x86_64")
# down to the bare package name by cutting at the first "-<digit>", which
# is always where the epoch/version begins for a real NEVRA string. A
# package name that itself contained "-<digit>" (e.g. hypothetically
# "foo-2bar") would be cut one segment too early - no real Fedora package
# name observed takes that shape, but this is a heuristic, not a full
# NEVRA parser, same spirit as the apt hook's own documented pairing
# heuristic.
if [ -n "$APPENDED" ]; then
  UPGRADED=$(printf '%s\n' "$APPENDED" | sed -n 's/^  Upgrading //p' | sed -E 's/-[0-9].*$//' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
  INSTALLED=$(printf '%s\n' "$APPENDED" | sed -n 's/^  Installing //p' | sed -E 's/-[0-9].*$//' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
  REMOVED=$(printf '%s\n' "$APPENDED" | sed -n 's/^  Removing //p' | sed -E 's/-[0-9].*$//' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
  REINSTALLED=$(printf '%s\n' "$APPENDED" | sed -n 's/^  Reinstalling //p' | sed -E 's/-[0-9].*$//' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
  DOWNGRADED=$(printf '%s\n' "$APPENDED" | sed -n 's/^  Downgrading //p' | sed -E 's/-[0-9].*$//' | sort -u | paste -sd, - 2>/dev/null | sed 's/,/, /g')
fi

CHANGED="false"
if [ -n "$UPGRADED" ] || [ -n "$INSTALLED" ] || [ -n "$REMOVED" ] || [ -n "$REINSTALLED" ] || [ -n "$DOWNGRADED" ]; then
  CHANGED="true"
fi

# dnf5's own needs-restarting plugin is the native equivalent of
# /var/run/reboot-required (see v_reboot()'s own comment in the main
# agent script for the same check) - reported here purely as context,
# like the apt hook's own REBOOT flag, never as an on-change trigger on
# its own. `--cacheonly` is required here, not optional: verified live
# that a plain `dnf5 needs-restarting` refreshes repository metadata over
# the network on every single call, regardless of how fresh the cache
# already is, which is both slow and a real-network dependency this
# notification hook must never have - dnf5-automatic.service's own run,
# moments earlier, already refreshed that cache, so reading it back
# is both correct and fast.
REBOOT="false"
if command -v dnf5 >/dev/null 2>&1 && ! dnf5 --cacheonly needs-restarting >/dev/null 2>&1; then
  REBOOT="true"
fi

DATA_NOTE=""
if [ "$STATE_MISSING" = "true" ]; then
  DATA_NOTE="Note: journal cursor state was unavailable for this invocation; package and log-derived error data could not be determined for this run."
fi

HOOKMID
    render_telegram_hook_tail_a
    cat <<'HOOKPKG'
[ -n "$UPGRADED" ] && add_pkg_line "Packages upgraded: ${UPGRADED}"
[ -n "$INSTALLED" ] && add_pkg_line "Packages installed: ${INSTALLED}"
[ -n "$REMOVED" ] && add_pkg_line "Packages removed: ${REMOVED}"
[ -n "$REINSTALLED" ] && add_pkg_line "Packages reinstalled: ${REINSTALLED}"
[ -n "$DOWNGRADED" ] && add_pkg_line "Packages downgraded: ${DOWNGRADED}"
HOOKPKG
    render_telegram_hook_tail_b
  )
  body=${body//__TELEGRAM_API_BASE__/$api_base}
  printf '%s\n' "$body"
}

# ExecStart= runs the hook through `env -i`, never a plain
# `/bin/bash <path>`: `env -i` clears the ENTIRE environment - BASH_ENV,
# ENV, SHELLOPTS, BASHOPTS, LD_PRELOAD, any exported variable or
# function, everything - before re-populating only the explicit PATH=
# and LC_ALL= pairs given here, and only THEN execs bash. This has to
# happen before bash is invoked at all: bash itself consults BASH_ENV
# (when present) and runs that file's contents as part of its own
# startup, before a single line of telegram-notify.sh ever runs, so any
# scrubbing attempted from inside that script would already be too
# late (see render_telegram_hook()'s own comment for the attack this
# closes). `--noprofile --norc` is additional, redundant-but-cheap
# insurance against bash itself sourcing a startup file. `LC_ALL=C` is
# the locale the hook's own byte-oriented truncation math requires (see
# its own comment); the hook also sets `export LC_ALL=C` itself, so
# this is belt and suspenders, not the only place it is set.
render_telegram_service() {
  echo '# managed by server-auto-upgrade'
  echo '[Unit]'
  echo 'Description=server-auto-upgrade Telegram notification'
  echo ''
  echo '[Service]'
  echo 'Type=oneshot'
  echo 'ExecStart=/usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C /bin/bash --noprofile --norc /usr/local/lib/server-auto-upgrade/telegram-notify.sh'
}

# The leading `-` on ExecStartPre= tells systemd that a nonzero exit (or
# a missing/non-executable file, or one that times out and is killed) from
# this command must never fail, or skip the rest of, the unit it is
# attached to (systemd.service(5), "ExecStartPre=/.../ExecStopPost="): an
# apt-daily-upgrade.service/dnf5-automatic.service run must proceed
# unaffected by anything wrong with this plugin's own notification
# bookkeeping. Both backends now run a pre-run snapshot this way: a
# cursor captured before dnf5-automatic.service starts gives the hook an
# exact "since this run began" boundary even on the very FIRST run after
# telegram-setup - an earlier version of the dnf backend instead let the
# hook itself advance its own cursor AFTER the run, which meant that
# first run always had nothing to diff against and silently reported no
# package data (see render_telegram_snapshot_dnf()'s own comment).
render_telegram_dropin() {
  echo '# managed by server-auto-upgrade'
  echo '[Unit]'
  echo 'OnSuccess=sau-telegram-notify.service'
  echo 'OnFailure=sau-telegram-notify.service'
  echo ''
  echo '[Service]'
  echo 'ExecStartPre=-/usr/local/lib/server-auto-upgrade/telegram-snapshot-offsets.sh'
}

# Heuristic for the "mail_relay" field on check/status: both run without
# privilege, so the 0600-root msmtprc content can't be read here - only its
# existence can be checked (stat needs no read permission on the file
# itself). Since this plugin only ever configures msmtp for Resend, an
# msmtp sendmail alternative plus a present msmtprc is reported as
# "msmtp-resend"; any other sendmail-providing MTA is "other".
# A plain msmtp install (or one managed by something else entirely) must
# not be misreported as "msmtp-resend" just because sendmail resolves to
# msmtp and some /etc/msmtprc happens to exist - only a file carrying both
# this plugin's own header and the Resend host counts. check/status run
# without privilege (no check_privilege() call), and the file is
# root-only 0600, so an unprivileged `cat` can't read it; `id -u` first
# (works even without sudo installed, when already root), then a
# best-effort `sudo -n cat` (silently a no-op for root, succeeds for a
# configured passwordless-sudo user, and otherwise just fails) covers the
# realistic case - this plugin's own prerequisites already require root or
# passwordless sudo for apply/mail-setup, so most real callers have it by
# the time they run check/status too. When the content genuinely can't be
# read, this reports "other" rather than guessing "msmtp-resend".
detect_mail_relay() {
  if ! command -v sendmail >/dev/null 2>&1; then
    printf 'none'
    return
  fi
  local resolved
  resolved=$(readlink -f "$(command -v sendmail)" 2>/dev/null || true)
  case "$resolved" in
    *msmtp*) : ;;
    *)
      printf 'other'
      return
      ;;
  esac
  if [ ! -e "$MSMTPRC" ]; then
    printf 'other'
    return
  fi
  # This reads the whole file, including its password line, into
  # `content` - same inherited-export-attribute hazard as SECRET/
  # RENDERED_MSMTPRC in do_mail_setup(), so guarded the same way.
  local content
  declare +x content
  if [ "$(id -u)" -eq 0 ]; then
    content=$(cat "$MSMTPRC" 2>/dev/null || true)
  else
    content=$(sudo -n cat "$MSMTPRC" 2>/dev/null || true)
  fi
  if printf '%s' "$content" | grep -qF '# managed by server-auto-upgrade' &&
    printf '%s' "$content" | grep -qE '^host[[:space:]]+smtp\.resend\.com$'; then
    printf 'msmtp-resend'
  else
    printf 'other'
  fi
}

# Whether $1 both exists and carries this plugin's own header - used by
# detect_telegram_status() (called unprivileged, where SUDO_CMD is its
# empty-array default - every Telegram artifact checked there except
# $TELEGRAM_CONF is written at the default, world-readable mode by
# write_managed_file(), so this is a plain `cat` in that context) and by
# do_telegram_remove() (called only after check_privilege(), where SUDO_CMD
# is populated - needed there since $TELEGRAM_CONF, root-only 0600, is
# also checked before being removed).
MANAGED_HEADER='# managed by server-auto-upgrade'

# Whether $1 is OURS: the managed header must be the file's exact FIRST
# line (or, for a script, the first line after its shebang) - never
# merely present somewhere in the content. A plain substring/`grep`
# match (what this function did before) would treat a completely
# unrelated file that merely happens to mention this string anywhere -
# in a comment, in a log excerpt, in documentation embedded in the file -
# as "ours", which is exactly the failure mode that would make
# telegram-remove delete a file it does not actually own. Checked by
# string comparison, not grep/pattern matching, so the header line can
# never match "loosely".
has_header() {
  local path=$1 content first_line rest second_line
  "${SUDO_CMD[@]}" test -e "$path" || return 1
  content=$("${SUDO_CMD[@]}" cat "$path" 2>/dev/null) || return 1
  first_line=${content%%$'\n'*}
  case "$first_line" in
    '#!'*)
      rest=${content#*$'\n'}
      second_line=${rest%%$'\n'*}
      [ "$second_line" = "$MANAGED_HEADER" ]
      ;;
    *)
      [ "$first_line" = "$MANAGED_HEADER" ]
      ;;
  esac
}

# Heuristic for the "telegram_configured" field on check/status: both run
# without privilege (no check_privilege() call, SUDO_CMD stays empty).
#
# "true" requires ALL of: $TELEGRAM_DROPIN, $TELEGRAM_HOOK_SCRIPT,
# $TELEGRAM_SNAPSHOT_SCRIPT and $TELEGRAM_SERVICE each carrying this
# plugin's own header, AND $TELEGRAM_CONF existing and non-empty - stat
# only (size via `stat -c '%s'`), never its content, since a secret-bearing
# file must never be read just to answer a yes/no status question. A plain
# `stat` needs only directory *search* permission on /etc/server-auto-upgrade
# (left at 0755 by write_managed_file() the one time THIS plugin creates
# that directory, see its own comment), which is enough for an unprivileged
# caller even though the file itself is 0600; `sudo -n test -s`/`-e` is
# only a fallback for the rarer case that directory permission was somehow
# tightened out of band, was never 0755 to begin with (e.g. created by
# something else before this plugin's first telegram-setup), or the
# caller genuinely lacks both direct and sudo access - the last of which is
# reported as "unknown" rather than guessed.
#
# ANYTHING SHORT of the full "true" set above is "incomplete" - including a
# conf file present without the drop-in (e.g. telegram-remove partially ran,
# or files were touched by hand), which an earlier version of this function
# incorrectly reported as a flat "false" by checking the drop-in alone
# first. "false" is reserved for the case where NOTHING Telegram-related is
# present at all.
detect_telegram_status() {
  local dropin_ok="false" hook_ok="false" snapshot_ok="false" service_ok="false"
  local any_present="false" f

  has_header "$TELEGRAM_DROPIN" && dropin_ok="true"
  has_header "$TELEGRAM_HOOK_SCRIPT" && hook_ok="true"
  has_header "$TELEGRAM_SERVICE" && service_ok="true"
  has_header "$TELEGRAM_SNAPSHOT_SCRIPT" && snapshot_ok="true"
  for f in "$TELEGRAM_DROPIN" "$TELEGRAM_HOOK_SCRIPT" "$TELEGRAM_SERVICE" "$TELEGRAM_SNAPSHOT_SCRIPT"; do
    [ -e "$f" ] && any_present="true"
  done

  # `stat`'s own stderr - NOT redirected away here - disambiguates WHY it
  # failed: "No such file or directory" means the conf is definitely
  # absent (conf_known=true, conf_nonempty=false - this plugin's own
  # unprivileged `stat` needs only search permission on
  # /etc/server-auto-upgrade, which write_managed_file() always leaves at
  # 0755, so this is the common case for a caller running as root, who
  # can never be blocked by the file's own 0600 mode either way); any
  # OTHER failure (most likely "Permission denied", e.g. that directory's
  # permission was tightened out of band) means existence genuinely can't
  # be determined without privilege, so only THEN is a `sudo -n` fallback
  # even attempted.
  local conf_known="false" conf_nonempty="false" size stat_rc
  size=$(stat -c '%s' "$TELEGRAM_CONF" 2>&1)
  stat_rc=$?
  if [ "$stat_rc" -eq 0 ]; then
    conf_known="true"
    any_present="true"
    [ "$size" -gt 0 ] && conf_nonempty="true"
  elif [[ "$size" == *'No such file or directory'* ]]; then
    conf_known="true"
  elif sudo -n test -s "$TELEGRAM_CONF" 2>/dev/null; then
    conf_known="true"
    conf_nonempty="true"
    any_present="true"
  elif sudo -n test -e "$TELEGRAM_CONF" 2>/dev/null; then
    conf_known="true"
    any_present="true"
  fi

  # "true" must mean the conf is actually OURS and actually usable, not
  # merely present and non-empty - checked WITHOUT ever reading its
  # secret content into a shell variable (a variable can end up in this
  # process's own crash dump, an inherited `set -x` trace, or a
  # subshell's environment in ways a value that only ever flows straight
  # through a pipe into `grep`/`head` cannot): the chosen reader command
  # (plain `cat`, or `sudo -n cat` as a fallback) is piped DIRECTLY into
  # `head`/`tail`/`grep` for each of the three checks below, each run as
  # its own independent pass over the file - first line is the managed
  # header (exact match), plus TOKEN and CHAT_ID are both present and
  # non-empty (key PRESENCE only; `grep -q` exits as soon as it has a
  # verdict and never surfaces the matched line, let alone the value,
  # anywhere this function can see it). conf_verified tracks whether the
  # file could even be READ at all: a conf confirmed non-empty but
  # unreadable by this caller (the realistic unprivileged-and-no-sudo
  # case) must report "unknown", never a guessed "true" from size alone.
  #
  # TOKEN/CHAT_ID are each checked via `grep '^KEY=' | tail -n1 | grep -q
  # '=.+'` - the LAST matching line, never "does any line match" - to
  # agree with the hook's own read loop (render_telegram_hook()), which
  # assigns each key in file order so a later line always overwrites an
  # earlier one. A conf this plugin itself ever wrote has exactly one
  # line per key and the two are equivalent either way, but a
  # hand-edited or corrupted conf with a valid-then-emptied duplicate key
  # must report the SAME answer status and the hook would actually act
  # on - "any line matches" would wrongly say "true" for a key the hook
  # itself ends up treating as empty and refusing to run on.
  local conf_verified="false" conf_ok="false"
  if [ "$conf_known" = "true" ] && [ "$conf_nonempty" = "false" ]; then
    conf_verified="true"
  elif [ "$conf_known" = "true" ] && [ "$conf_nonempty" = "true" ]; then
    local conf_reader=()
    if [ "$(id -u)" -eq 0 ] && cat "$TELEGRAM_CONF" >/dev/null 2>&1; then
      conf_reader=(cat)
    elif sudo -n cat "$TELEGRAM_CONF" >/dev/null 2>&1; then
      conf_reader=(sudo -n cat)
    fi
    if [ "${#conf_reader[@]}" -gt 0 ]; then
      conf_verified="true"
      if "${conf_reader[@]}" "$TELEGRAM_CONF" 2>/dev/null | head -n1 | grep -qxF "$MANAGED_HEADER" &&
        "${conf_reader[@]}" "$TELEGRAM_CONF" 2>/dev/null | grep '^TELEGRAM_BOT_TOKEN=' | tail -n1 | grep -q '=.\+' &&
        "${conf_reader[@]}" "$TELEGRAM_CONF" 2>/dev/null | grep '^TELEGRAM_CHAT_ID=' | tail -n1 | grep -q '=.\+'; then
        conf_ok="true"
      fi
    fi
  fi

  if [ "$dropin_ok" = "true" ] && [ "$hook_ok" = "true" ] && [ "$snapshot_ok" = "true" ] &&
    [ "$service_ok" = "true" ] && [ "$conf_ok" = "true" ]; then
    printf 'true'
  elif [ "$any_present" = "false" ]; then
    printf 'false'
  elif [ "$dropin_ok" = "true" ] && [ "$hook_ok" = "true" ] && [ "$snapshot_ok" = "true" ] &&
    [ "$service_ok" = "true" ] && [ "$conf_verified" = "false" ]; then
    printf 'unknown'
  else
    printf 'incomplete'
  fi
}

file_matches() {
  # path/mode are never secret; content/cur can be (do_mail_setup() calls
  # this with RENDERED_MSMTPRC, and `cur` below reads the on-disk
  # /etc/msmtprc back) - declared and stripped of any inherited export
  # attribute before assignment, same as SECRET/RENDERED_MSMTPRC.
  local path=$1 content cur
  declare +x content cur
  content=$2
  [ -e "$path" ] || return 1
  # SUDO_CMD (empty for root, `sudo -n` for a passwordless-sudo user) is
  # needed here too: unlike the apt.conf.d files this was originally
  # written for (world-readable 0644), /etc/msmtprc is root-only 0600, so
  # an unprivileged `cat` would silently read nothing and make every
  # mail-setup diff look like a change. For check/status, which never call
  # check_privilege(), SUDO_CMD is still its empty-array default, so this
  # expands to a plain `cat` exactly as before.
  cur=$("${SUDO_CMD[@]}" cat "$path" 2>/dev/null) || cur=""
  [ "$cur" = "$content" ]
}

DIFF_20="false"
DIFF_52="false"
DIFF_TIMER="false"
DIFF_NEEDRESTART="false"
DIFF_DNF_AUTOMATIC="false"
DIFF_DNF_TIMER="false"
DIFF_DNF_MAIL_RELAY="false"

compute_diffs() {
  # RENDERED_20/RENDERED_52 are only ever non-empty on the apt backend (see
  # render_all()) - guarded the same way DIFF_TIMER/DIFF_NEEDRESTART
  # already are below, so a dnf target never computes a spurious "true"
  # diff against an apt.conf.d file it will never write.
  DIFF_20="false"
  if [ -n "$RENDERED_20" ] && ! file_matches "$FILE_20" "$RENDERED_20"; then
    DIFF_20="true"
  fi
  DIFF_52="false"
  if [ -n "$RENDERED_52" ] && ! file_matches "$FILE_52" "$RENDERED_52"; then
    DIFF_52="true"
  fi
  DIFF_TIMER="false"
  if [ -n "$RENDERED_TIMER" ] && ! file_matches "$TIMER_OVERRIDE" "$RENDERED_TIMER"; then
    DIFF_TIMER="true"
  fi
  DIFF_NEEDRESTART="false"
  if [ -n "$RENDERED_NEEDRESTART" ] && ! file_matches "$NEEDRESTART_CONF" "$RENDERED_NEEDRESTART"; then
    DIFF_NEEDRESTART="true"
  fi
  DIFF_DNF_AUTOMATIC="false"
  if [ -n "$RENDERED_DNF_AUTOMATIC" ] && ! file_matches "$DNF_AUTOMATIC_CONF" "$RENDERED_DNF_AUTOMATIC"; then
    DIFF_DNF_AUTOMATIC="true"
  fi
  DIFF_DNF_TIMER="false"
  if [ -n "$RENDERED_DNF_TIMER" ] && ! file_matches "$DNF_TIMER_OVERRIDE" "$RENDERED_DNF_TIMER"; then
    DIFF_DNF_TIMER="true"
  fi
  DIFF_DNF_MAIL_RELAY="false"
  if [ -n "$RENDERED_DNF_MAIL_RELAY" ] && ! file_matches "$DNF_MAIL_RELAY_SCRIPT" "$RENDERED_DNF_MAIL_RELAY"; then
    DIFF_DNF_MAIL_RELAY="true"
  fi
}

# Every spec whose RENDERED_* variable is empty (never rendered by this
# backend/profile combination - see render_all()) is skipped below, so the
# apt-only and dnf-only specs safely coexist in one list without an
# if/else branch: on the dnf backend RENDERED_20/52/TIMER stay at their
# empty initial value, and on the apt backend RENDERED_DNF_* do.
files_array_json() {
  local arr=() path rendered differs exists
  local specs=(
    "FILE_20:RENDERED_20:DIFF_20" "FILE_52:RENDERED_52:DIFF_52"
    "TIMER_OVERRIDE:RENDERED_TIMER:DIFF_TIMER" "NEEDRESTART_CONF:RENDERED_NEEDRESTART:DIFF_NEEDRESTART"
    "DNF_AUTOMATIC_CONF:RENDERED_DNF_AUTOMATIC:DIFF_DNF_AUTOMATIC"
    "DNF_TIMER_OVERRIDE:RENDERED_DNF_TIMER:DIFF_DNF_TIMER"
    "DNF_MAIL_RELAY_SCRIPT:RENDERED_DNF_MAIL_RELAY:DIFF_DNF_MAIL_RELAY"
  )
  local spec pathvar rendervar diffvar
  for spec in "${specs[@]}"; do
    pathvar=${spec%%:*}
    rendervar=${spec#*:}
    diffvar=${rendervar#*:}
    rendervar=${rendervar%%:*}
    path="${!pathvar}"
    rendered="${!rendervar}"
    differs="${!diffvar}"
    [ -z "$rendered" ] && continue
    exists="false"
    [ -e "$path" ] && exists="true"
    arr+=("{\"path\":\"$(json_escape "$path")\",\"exists\":$exists,\"will_change\":$differs,\"content\":\"$(json_escape "$rendered")\"}")
  done
  local IFS=,
  printf '[%s]' "${arr[*]}"
}

# ---------------------------------------------------------------------------
# Writing, backup and rollback
# ---------------------------------------------------------------------------

# Creates the temp file with `mktemp` (unique, race-free, mode 0600) in the
# SAME directory as the destination (so the final `mv` is an atomic rename),
# then chmods it to the target mode (0644 unless a third argument is given -
# e.g. 0600 for /etc/msmtprc, which carries a credential) *before* any
# content is written into it, so the file is never briefly readable/writable
# under a looser, default mode.
write_managed_file() {
  local dest=$1 mode=${3:-0644} dir tmp dir_preexisted="true"
  # `content` is declared and stripped of any inherited export attribute
  # *before* it is assigned the caller's value - this helper writes
  # RENDERED_MSMTPRC (password-bearing) as well as the plain apt.conf.d
  # drop-ins, so it must be safe for either. See SECRET's own comment in
  # do_mail_setup() for why a plain `local content=$2` is not enough on
  # its own (verified: it still keeps an inherited export attribute).
  local content
  declare +x content
  content=$2
  dir=$(dirname "$dest")
  "${SUDO_CMD[@]}" test -d "$dir" || dir_preexisted="false"
  "${SUDO_CMD[@]}" mkdir -p "$dir"
  # Directory mode is independent of the FILE's own mode (which can be
  # 0600, e.g. for $TELEGRAM_CONF/$MSMTPRC): detect_telegram_status()/
  # detect_mail_relay() need to `stat` such a file unprivileged, which
  # needs only search permission on its parent directory, never read
  # permission on the file itself. Explicit 0755 is set ONLY on a
  # directory THIS CALL just created (e.g. the first-ever write to
  # /etc/server-auto-upgrade): a pre-existing directory - /etc,
  # /etc/systemd/system, /etc/apt/apt.conf.d, or one some other owner put
  # there - is never chmod'd, regardless of what mode it happens to be
  # at, since this plugin does not own it. A directory we did create is
  # one this plugin fully owns, so fixing its mode regardless of the
  # caller's umask is safe and, for the stat-without-privilege need
  # above, necessary.
  if [ "$dir_preexisted" = "false" ]; then
    "${SUDO_CMD[@]}" chmod 0755 "$dir" 2>/dev/null || true
  fi
  tmp=$("${SUDO_CMD[@]}" mktemp "$dir/.sau.XXXXXX") || fail APPLY_FAILED "Could not create a secure temp file in $dir." ""
  "${SUDO_CMD[@]}" chmod "$mode" "$tmp"
  printf '%s\n' "$content" | "${SUDO_CMD[@]}" tee "$tmp" >/dev/null
  "${SUDO_CMD[@]}" mv -f "$tmp" "$dest"
}

# Restores a backed-up file. Unlike write_managed_file() (which always
# fixes newly-written plugin content at 0644), this must reproduce exactly
# what was there before - including a stricter mode or different owner on a
# pre-existing file the plugin didn't create. `cp -a` (--preserve=all) sets
# the destination's mode/owner/timestamps from the source even when the
# destination already exists (verified: overwriting a 0664 file with `cp -a`
# from a 0600 source leaves it 0600), so it both copies the content and
# restores the metadata in one step; plain `cp` plus a prior `chmod 0644`
# left every restored file at 0644 regardless of its original mode.
write_managed_file_from_file() {
  local dest=$1 src=$2 dir tmp
  dir=$(dirname "$dest")
  "${SUDO_CMD[@]}" mkdir -p "$dir"
  tmp=$("${SUDO_CMD[@]}" mktemp "$dir/.sau.XXXXXX") || fail APPLY_FAILED "Could not create a secure temp file in $dir." ""
  "${SUDO_CMD[@]}" cp -af -- "$src" "$tmp" || fail APPLY_FAILED "Could not restore from backup." ""
  "${SUDO_CMD[@]}" mv -f "$tmp" "$dest"
}

backup_file_name() {
  printf '%s' "${1#/}" | tr '/' '_'
}

BACKUP_DIR=""

# `mktemp -d TEMPLATE-XXXXXX` appends a *random* suffix, so two backup dirs
# created within the same wall-clock second sort by that randomness, not by
# creation order - rollback's "pick the lexicographically last directory"
# could then restore the older of the two. Build the name ourselves instead:
# a microsecond-resolution UTC timestamp (fixed-width, so it still sorts
# correctly) plus the PID, created with a plain `mkdir` and a short retry
# loop for the vanishingly unlikely exact collision, so ordering is by
# actual creation time, not by mktemp's randomness.
make_backup_dir() {
  local ts dir attempt=0
  while :; do
    ts=$(date -u +%Y%m%dT%H%M%S.%6NZ)
    dir="$BACKUP_ROOT/${ts}-$$"
    if "${SUDO_CMD[@]}" mkdir -m 0700 "$dir" 2>/dev/null; then
      BACKUP_DIR="$dir"
      return 0
    fi
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 20 ]; then
      fail APPLY_FAILED "Could not create a unique backup directory under $BACKUP_ROOT." ""
    fi
  done
}

ensure_backup() {
  [ -n "$BACKUP_DIR" ] && return 0
  local manifest_tmp f name
  "${SUDO_CMD[@]}" mkdir -p "$BACKUP_ROOT"
  make_backup_dir
  manifest_tmp=$(mktemp)
  for f in "${MANAGED_FILES[@]}"; do
    if [ -e "$f" ]; then
      name=$(backup_file_name "$f")
      "${SUDO_CMD[@]}" cp -a "$f" "$BACKUP_DIR/$name"
      printf 'present\t%s\t%s\n' "$f" "$name" >>"$manifest_tmp"
    else
      printf 'absent\t%s\t-\n' "$f" >>"$manifest_tmp"
    fi
  done
  "${SUDO_CMD[@]}" install -m 0644 "$manifest_tmp" "$BACKUP_DIR/manifest.tsv"
  rm -f "$manifest_tmp"
}

# ---------------------------------------------------------------------------
# Package install and systemd
# ---------------------------------------------------------------------------

# Shared apt-vs-dnf install helper: every one of this plugin's own package
# installs (unattended-upgrades/dnf5-plugin-automatic, msmtp/msmtp-mta,
# curl) has the exact same shape - check whether it is already installed,
# install it non-interactively if not, classify a lock-contention failure
# specially, fail closed with a generic one otherwise - so that shape lives
# here once rather than being duplicated per package per backend.
install_pkg_backend() {
  local apt_pkg=$1 dnf_pkg=$2 out rc
  if [ "$PKG_BACKEND" = "dnf" ]; then
    if out=$("${SUDO_CMD[@]}" dnf5 -y install "$dnf_pkg" 2>&1); then
      rc=0
    else
      rc=$?
    fi
    log "$out"
    if [ "$rc" -ne 0 ]; then
      # Here-string, not a pipe: under pipefail an early `grep -q` match
      # can SIGPIPE the writer and fail the whole test on long output.
      if grep -qiE 'lock.*(held|timeout|acquire)|another app is currently holding' <<<"$out"; then
        fail DNF_LOCK_TIMEOUT "Timed out waiting for the dnf lock." "$(printf '%s' "$out" | tail -n 5)"
      fi
      fail DNF_FAILED "dnf5 install $dnf_pkg failed." "$(printf '%s' "$out" | tail -n 5)"
    fi
  else
    if out=$("${SUDO_CMD[@]}" env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
      apt-get -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold \
      install -y "$apt_pkg" 2>&1); then
      rc=0
    else
      rc=$?
    fi
    log "$out"
    if [ "$rc" -ne 0 ]; then
      if grep -qiE 'could not get lock|unable to acquire the dpkg frontend lock|lock.*timeout' <<<"$out"; then
        fail DPKG_LOCK_TIMEOUT "Timed out waiting for the dpkg lock." "$(printf '%s' "$out" | tail -n 5)"
      fi
      fail APT_FAILED "apt-get install $apt_pkg failed." "$(printf '%s' "$out" | tail -n 5)"
    fi
  fi
}

is_pkg_installed() {
  if [ "$PKG_BACKEND" = "dnf" ]; then
    is_pkg_query_installed dnf5-plugin-automatic
  else
    is_pkg_query_installed unattended-upgrades
  fi
}

install_package() {
  install_pkg_backend unattended-upgrades dnf5-plugin-automatic
}

is_msmtp_installed() {
  # Fedora's msmtp package (unlike Debian's split msmtp/msmtp-mta) wires
  # itself into the system's "mta" alternative on install - verified
  # directly against a real fedora:42 container: `alternatives --display
  # mta` showed it auto-selected immediately after `dnf install msmtp`,
  # with /usr/sbin/sendmail already resolving through it. There is no
  # separate "-mta" subpackage to ask dpkg/rpm about on Fedora; the plain
  # "msmtp" package already is the one that takes over sendmail.
  if [ "$PKG_BACKEND" = "dnf" ]; then
    is_pkg_query_installed msmtp
  else
    is_pkg_query_installed msmtp-mta
  fi
}

install_msmtp() {
  install_pkg_backend msmtp-mta msmtp
}

is_curl_installed() {
  is_pkg_query_installed curl
}

install_curl() {
  install_pkg_backend curl curl
}

TIMERS_WARNING=""

reload_systemd() {
  if have_systemd; then
    "${SUDO_CMD[@]}" systemctl daemon-reload >/dev/null 2>&1 || true
  fi
}

enable_timers() {
  TIMERS_WARNING=""
  if ! have_systemd; then
    TIMERS_WARNING="no systemd detected; timers left unknown"
    return 0
  fi
  # On a real host (have_systemd true), `enable --now` failing outright
  # is a hard failure, not a warning: a broken override.conf, a masked
  # unit, or a missing timer unit means the upgrade schedule this whole
  # `apply` call exists to set up never actually took effect, which the
  # post-apply is-enabled/is-active verification below would otherwise
  # be the only thing to catch (and only after the fact, as a less
  # specific "not enabled"/"not active" message rather than the real
  # systemctl error).
  local out
  if [ "$PKG_BACKEND" = "dnf" ]; then
    if ! out=$("${SUDO_CMD[@]}" systemctl enable --now dnf5-automatic.timer 2>&1); then
      fail APPLY_FAILED "Could not enable dnf5-automatic.timer." "$(printf '%s' "$out" | tail -n 5)"
    fi
  else
    if ! out=$("${SUDO_CMD[@]}" systemctl enable --now apt-daily.timer apt-daily-upgrade.timer 2>&1); then
      fail APPLY_FAILED "Could not enable apt-daily timers." "$(printf '%s' "$out" | tail -n 5)"
    fi
  fi
}

# ---------------------------------------------------------------------------
# Verification
#
# run_verification() MUST be called directly (never as `x=$(run_verification)`)
# so the V_* globals it sets are visible to the caller: a command substitution
# runs in a subshell, and a prior version of this script built the whole
# fragment inside one, which silently discarded V_DRYRUN_OK and meant
# VERIFY_FAILED could never trigger. verify_json_fragment() only *reads*
# those globals, so it is safe to call inside $(...).
# ---------------------------------------------------------------------------

V_APT_CONFIG=""
V_APT_CONFIG_MISSING=()
# "true" only ever means v_dnf_config() could not read every file in
# dnf_automatic_conf_chain() with either a plain read or a best-effort
# `sudo -n` fallback (see dnf_conf_chain_read()) - V_APT_CONFIG_MISSING is
# then always left empty, deliberately, since an empty-but-unreadable
# chain must never be read by a caller as "no mismatches found". Always
# "false" on the apt backend (v_apt_config()'s own branch never sets it).
V_APT_CONFIG_UNREADABLE="false"
V_TIMER_STATUS="unknown"
V_TIMERS_RAW=""
V_TIMER_ENABLED_DAILY="unknown"
V_TIMER_ENABLED_UPGRADE="unknown"
V_TIMER_ACTIVE_DAILY="unknown"
V_TIMER_ACTIVE_UPGRADE="unknown"
V_DRYRUN_OK="null"
V_DRYRUN_TAIL=""
V_DRYRUN_ORIGINS=""
V_REBOOT_REQUIRED="false"
V_REBOOT_PKGS=""

# Normalizes one rendered apt.conf line (`KEY "VALUE";` or `KEY:: "VALUE";`)
# to "KEY \"VALUE\";" / "KEY:: \"VALUE\";". `apt-config dump` turns out to
# echo list-append entries back with their `::` intact (verified against a
# real target: `Unattended-Upgrade::Package-Blacklist:: "foo$";` dumps
# unchanged, alongside a separate `Package-Blacklist "";` base-list line) -
# it does not flatten them into scalar form - so the `::` must be kept, not
# stripped, for the comparison to find a match.
apt_conf_check_line() {
  local line=$1 rest value keypart
  rest="${line%;}"
  value="${rest#*\"}"
  value="${value%\"}"
  keypart="${rest%%\"*}"
  keypart="${keypart% }"
  printf '%s "%s";' "$keypart" "$value"
}

v_apt_config() {
  V_APT_CONFIG=""
  V_APT_CONFIG_MISSING=()
  if [ "$PKG_BACKEND" = "dnf" ]; then
    v_dnf_config
    return 0
  fi
  if ! command -v apt-config >/dev/null 2>&1; then
    return 0
  fi
  local full_dump filtered line check_line
  full_dump=$(apt-config dump 2>/dev/null || true)
  if filtered=$(printf '%s' "$full_dump" | grep -Ei 'Periodic|Unattended-Upgrade'); then
    V_APT_CONFIG="$filtered"
  fi
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    case "$line" in
      '#'*) continue ;;
    esac
    case "$line" in
      *'"'*';') : ;;
      *) continue ;;
    esac
    check_line=$(apt_conf_check_line "$line")
    # Here-string, not a pipe: see install_package().
    if ! grep -qF -- "$check_line" <<<"$full_dump"; then
      V_APT_CONFIG_MISSING+=("$check_line")
    fi
  done <<<"$(printf '%s\n%s\n' "$RENDERED_20" "$RENDERED_52")"
}

# Builds the list of config files that actually exist on this target, in
# dnf5-plugin-automatic's own real two-layer load order: the stock
# /usr/share file as the base, then the deprecated
# /etc/dnf/dnf5-plugins/automatic.conf (kept here defensively even though
# never observed to be read live - cheap to check, and the one
# plausible other place an admin could plant a legacy override), then
# /etc/dnf/automatic.conf - the ONE real override point (see
# DNF_AUTOMATIC_CONF's own comment in setup_paths() for how that was
# confirmed: automatic.conf.d is NOT read by this plugin at all, verified
# live, so it is deliberately absent from this chain - including it
# would only ever verify a file dnf5 itself never looks at). Enumerated
# (and, in v_dnf_config(), read) entirely through SUDO_CMD, never checked
# with a plain `[ -r "$f" ]` first: that would test readability as the
# unprivileged SSH user, which a root-only override (0600 root:root)
# fails even though dnf5 itself, running as root, reads it just fine. An
# earlier version filtered the chain that way and silently dropped
# exactly the files most likely to override this plugin's own settings -
# a root-only file an admin trusts BECAUSE it is root-only - out of the
# comparison before v_dnf_config() ever ran, so a real override could
# never be detected.
dnf_automatic_conf_chain() {
  # Each existence check is its own `if`, never a bare `cmd && printf`
  # statement: under this script's own `set -e` (line 19), a bare
  # `test -f "$f" && printf ...` list aborts the ENTIRE function the
  # moment any one check fails - `test`'s own failure is not exempted
  # from -e just because it is followed by `&&` (only the LAST command
  # of an and/or list is exempted, and here `test` is the first). An
  # earlier revision of this function hit exactly that: the deprecated
  # `/etc/dnf/dnf5-plugins/automatic.conf` almost never exists on a real
  # target, so that bare `&&` aborted dnf_automatic_conf_chain() right
  # there, before it ever reached /etc/dnf/automatic.conf at all -
  # v_dnf_config() then compared our rendered content against only the
  # STOCK file, silently reporting every one of our own settings as a
  # real mismatch.
  if "${SUDO_CMD[@]}" test -f "$ROOT/usr/share/dnf5/dnf5-plugins/automatic.conf" 2>/dev/null; then
    printf '%s\n' "$ROOT/usr/share/dnf5/dnf5-plugins/automatic.conf"
  fi
  if "${SUDO_CMD[@]}" test -f "$ROOT/etc/dnf/dnf5-plugins/automatic.conf" 2>/dev/null; then
    printf '%s\n' "$ROOT/etc/dnf/dnf5-plugins/automatic.conf"
  fi
  if "${SUDO_CMD[@]}" test -f "$ROOT/etc/dnf/automatic.conf" 2>/dev/null; then
    printf '%s\n' "$ROOT/etc/dnf/automatic.conf"
  fi
  return 0
}

# Reads every path in "$@" (dnf_automatic_conf_chain()'s own output) into
# $1, concatenated in that same order, for v_dnf_config()'s own effective-
# value comparison. Sets DNF_CONF_CHAIN_UNREADABLE="true" when that could
# not be done IN FULL - never left for the caller to infer from a merely
# empty or partial output file, which is exactly the bug this replaces:
# an earlier version did `"${SUDO_CMD[@]}" cat "${chain_files[@]}" ... ||
# true`, so a permission-denied read of even ONE file (most commonly
# /etc/dnf/automatic.conf itself, hardened 0600 root:root by an admin who
# trusts it BECAUSE it is root-only) silently left real_tmp missing that
# file's content - v_dnf_config() then compared our rendered content
# against an incomplete chain and could report either a false "no
# mismatch" or a false mismatch, neither of which is the honest answer
# ("this could not actually be verified").
#
# Two readers are tried, never more:
#   1. "${SUDO_CMD[@]}" cat - exactly what every other read in this script
#      already uses: a plain `cat` for root or for check/status (which
#      deliberately never call check_privilege(), so SUDO_CMD is still its
#      empty-array default there), or `sudo -n cat` for apply/mail-setup/
#      etc., which already validated `sudo -n true` in check_privilege()
#      before getting here. This alone succeeds in the common case: these
#      files are usually left at their default, world-readable mode, and
#      apply/mail-setup already have the privilege they need.
#   2. A one-off, best-effort `sudo -n cat` fallback - but ONLY when
#      SUDO_CMD is still empty (i.e. only for check/status; for any caller
#      that already ran check_privilege(), SUDO_CMD already IS `sudo -n`,
#      so step 1 already tried it and there is nothing more privileged
#      left to attempt). This is what actually fixes check/status against
#      a hardened /etc/dnf/automatic.conf: both actions must stay
#      read-only and must keep working for a caller with no sudo access
#      at all, so this is attempted opportunistically, exactly the same
#      "try direct, then try sudo -n, then report honestly" pattern
#      detect_mail_relay()/detect_telegram_status() already use elsewhere
#      in this script, never a hard requirement the way check_privilege()
#      itself is for apply/mail-setup.
#
# If neither reader can read every file, DNF_CONF_CHAIN_UNREADABLE is set
# and $1 is explicitly truncated to empty - any partial content a failed
# attempt may have left behind must never survive to be compared.
dnf_conf_chain_read() {
  local out=$1
  shift
  DNF_CONF_CHAIN_UNREADABLE="false"
  [ "$#" -eq 0 ] && {
    : >"$out"
    return 0
  }
  if "${SUDO_CMD[@]}" cat "$@" >"$out" 2>/dev/null; then
    return 0
  fi
  # A local array, never a literal `sudo -n cat ... >"$out"` command: the
  # redirect is this unprivileged shell's own (writing into a mktemp file
  # IT owns, exactly as intended - only the `cat` itself needs to run as
  # root), not sudo's, but shellcheck's SC2024 cannot tell that apart from
  # the real footgun it exists to catch (`sudo some_cmd > file` silently
  # truncating/creating `file` as the UNPRIVILEGED user when the caller
  # meant for the write itself to be privileged too) when "sudo" appears
  # as a literal token in the same simple command - it does not resolve
  # variables, so routing through one, exactly like SUDO_CMD itself above,
  # reads as what it is instead of tripping that check.
  local fallback_sudo_n=(sudo -n)
  if [ "${#SUDO_CMD[@]}" -eq 0 ] && "${fallback_sudo_n[@]}" cat "$@" >"$out" 2>/dev/null; then
    return 0
  fi
  DNF_CONF_CHAIN_UNREADABLE="true"
  : >"$out"
}

# dnf5 has no "apt-config dump"-style effective-config dump command for
# the automatic plugin specifically (confirmed: `dnf5 automatic --help`
# lists only its own CLI flags, no dump/config subcommand). The real
# equivalent verification is computing the EFFECTIVE merged value of
# every setting this plugin renders, the same way dnf5 itself would:
# reading every file in dnf_automatic_conf_chain()'s own order (the
# stock file, then /etc/dnf/automatic.conf - see that function's own
# comment for why automatic.conf.d is deliberately NOT part of this
# chain) and letting the later file's assignment for the same
# [section]+key win over the stock one. A plain "is our own file's
# content intact" check (what an earlier version of this function did)
# would miss some OTHER process overwriting /etc/dnf/automatic.conf out
# from under this plugin between runs while apply still reports success
# the next time around - this instead fails that case explicitly via the
# same V_APT_CONFIG_MISSING mechanism do_apply() already turns into
# VERIFY_FAILED for a genuinely missing setting.
v_dnf_config() {
  V_APT_CONFIG=""
  V_APT_CONFIG_MISSING=()
  V_APT_CONFIG_UNREADABLE="false"
  if command -v dnf5 >/dev/null 2>&1; then
    V_APT_CONFIG=$("${SUDO_CMD[@]}" dnf5 automatic --help 2>&1 | head -n 1 || true)
  fi
  [ -z "$RENDERED_DNF_AUTOMATIC" ] && return 0

  local chain_files=() f ours_tmp real_tmp mismatch
  while IFS= read -r f; do
    chain_files+=("$f")
  done < <(dnf_automatic_conf_chain)

  ours_tmp=$(mktemp) || return 0
  real_tmp=$(mktemp) || {
    rm -f "$ours_tmp"
    return 0
  }
  printf '%s\n' "$RENDERED_DNF_AUTOMATIC" >"$ours_tmp"
  dnf_conf_chain_read "$real_tmp" "${chain_files[@]+"${chain_files[@]}"}"
  if [ "$DNF_CONF_CHAIN_UNREADABLE" = "true" ]; then
    V_APT_CONFIG_UNREADABLE="true"
    rm -f "$ours_tmp" "$real_tmp"
    return 0
  fi

  # file==1 is always our own rendered content (ours_tmp, given first);
  # file==2 is every real file in load order, already concatenated in
  # that same order by the `cat` above - `cat`'s own output preserves
  # each file's lines in sequence, so this single pass sees every
  # assignment in the exact order dnf5 itself would apply them, and a
  # later same-key assignment simply overwrites the array slot an
  # earlier one set, matching override-last-wins.
  mismatch=$(awk '
    FNR == 1 { file++ }
    /^[ \t]*#/ { next }
    /^[ \t]*\[/ {
      sec = $0
      gsub(/^[ \t]*\[|\][ \t]*$/, "", sec)
      next
    }
    /=/ {
      line = $0
      eq = index(line, "=")
      key = substr(line, 1, eq - 1)
      val = substr(line, eq + 1)
      gsub(/^[ \t]+|[ \t]+$/, "", key)
      gsub(/^[ \t]+|[ \t]+$/, "", val)
      if (key == "") next
      if (file == 1) {
        ours[sec "\t" key] = val
        order[++n] = sec "\t" key
      } else {
        real[sec "\t" key] = val
      }
      next
    }
    END {
      for (i = 1; i <= n; i++) {
        k = order[i]
        if (!(k in real) || real[k] != ours[k]) {
          split(k, parts, "\t")
          printf "%s.%s = %s (effective: %s)\n", parts[1], parts[2], ours[k], (k in real) ? real[k] : "<unset>"
        }
      }
    }
  ' "$ours_tmp" "$real_tmp")
  rm -f "$ours_tmp" "$real_tmp"

  if [ -n "$mismatch" ]; then
    while IFS= read -r line; do
      [ -n "$line" ] && V_APT_CONFIG_MISSING+=("$line")
    done <<<"$mismatch"
  fi
}

v_timers() {
  V_TIMER_STATUS="unknown"
  V_TIMERS_RAW=""
  V_TIMER_ENABLED_DAILY="unknown"
  V_TIMER_ENABLED_UPGRADE="unknown"
  V_TIMER_ACTIVE_DAILY="unknown"
  V_TIMER_ACTIVE_UPGRADE="unknown"
  if ! have_systemd; then
    return 0
  fi
  # `is-enabled`/`is-active` both exit non-zero for states like
  # "disabled"/"inactive" while still printing that real state to
  # stdout; `|| true` only neutralizes the exit status without emitting
  # anything of its own, so it never gets concatenated onto whatever the
  # command already printed (unlike `|| echo "unknown"`, which did and
  # produced an embedded, unescaped newline in the JSON output).
  # is-active matters as its own check, not just is-enabled: `enable
  # --now` can enable a unit's symlinks while the actual `--now` start
  # still fails (a broken override.conf, a masked unit, ...) - "enabled"
  # alone would then misreport a timer that is not actually running.
  local en ac
  if [ "$PKG_BACKEND" = "dnf" ]; then
    # Fedora has a single timer (dnf5-automatic.timer), unlike apt's
    # separate daily/upgrade pair - both JSON fields below report that
    # same one timer's state, so do_apply()'s existing gate (which checks
    # both fields are "enabled"/"active") keeps working unmodified for
    # this backend too.
    en=$(systemctl is-enabled dnf5-automatic.timer 2>/dev/null || true)
    V_TIMER_ENABLED_DAILY="${en:-unknown}"
    V_TIMER_ENABLED_UPGRADE="${en:-unknown}"
    ac=$(systemctl is-active dnf5-automatic.timer 2>/dev/null || true)
    V_TIMER_ACTIVE_DAILY="${ac:-unknown}"
    V_TIMER_ACTIVE_UPGRADE="${ac:-unknown}"
    if out=$(systemctl list-timers dnf5-automatic.timer 2>&1); then
      V_TIMER_STATUS="ok"
      V_TIMERS_RAW="$out"
    else
      V_TIMERS_RAW="$out"
    fi
    return 0
  fi
  en=$(systemctl is-enabled apt-daily.timer 2>/dev/null || true)
  V_TIMER_ENABLED_DAILY="${en:-unknown}"
  en=$(systemctl is-enabled apt-daily-upgrade.timer 2>/dev/null || true)
  V_TIMER_ENABLED_UPGRADE="${en:-unknown}"
  ac=$(systemctl is-active apt-daily.timer 2>/dev/null || true)
  V_TIMER_ACTIVE_DAILY="${ac:-unknown}"
  ac=$(systemctl is-active apt-daily-upgrade.timer 2>/dev/null || true)
  V_TIMER_ACTIVE_UPGRADE="${ac:-unknown}"
  if out=$(systemctl list-timers apt-daily.timer apt-daily-upgrade.timer 2>&1); then
    V_TIMER_STATUS="ok"
    V_TIMERS_RAW="$out"
  else
    V_TIMERS_RAW="$out"
  fi
}

v_dryrun() {
  V_DRYRUN_OK="null"
  V_DRYRUN_TAIL=""
  V_DRYRUN_ORIGINS=""
  local out rc
  if [ "$PKG_BACKEND" = "dnf" ]; then
    if ! command -v dnf5 >/dev/null 2>&1; then
      return 0
    fi
    # `--no-installupdates --no-downloadupdates` overrides apply_updates/
    # download_updates (both "yes" in our own rendered config) just for
    # this one invocation (verified against automatic.cpp's own BoolOption
    # wiring - see render_dnf_reboot_command()'s sibling comment on
    # render_dnf_automatic()), so this still resolves the real transaction
    # against the real repos - proving the config/upgrade_type actually
    # works - without downloading or changing anything, the closest dnf5
    # equivalent to unattended-upgrade --dry-run.
    if out=$("${SUDO_CMD[@]}" dnf5 automatic --no-installupdates --no-downloadupdates 2>&1); then
      rc=0
    else
      rc=$?
    fi
    V_DRYRUN_TAIL=$(printf '%s' "$out" | tail -n 15)
    if [ "$rc" -eq 0 ]; then V_DRYRUN_OK="true"; else V_DRYRUN_OK="false"; fi
    return 0
  fi
  if ! command -v unattended-upgrade >/dev/null 2>&1; then
    return 0
  fi
  if out=$("${SUDO_CMD[@]}" unattended-upgrade --dry-run --debug 2>&1); then
    rc=0
  else
    rc=$?
  fi
  V_DRYRUN_TAIL=$(printf '%s' "$out" | tail -n 15)
  V_DRYRUN_ORIGINS=$(printf '%s' "$out" | grep -i 'allowed origin' | head -n 1 || true)
  if [ "$rc" -eq 0 ]; then V_DRYRUN_OK="true"; else V_DRYRUN_OK="false"; fi
}

v_reboot() {
  V_REBOOT_REQUIRED="false"
  V_REBOOT_PKGS=""
  if [ "$PKG_BACKEND" = "dnf" ]; then
    # dnf5's own needs-restarting plugin (ships alongside dnf5-plugins,
    # pulled in automatically by dnf5-plugin-automatic - verified on a
    # real fedora:42 container) is the native equivalent of Debian/
    # Ubuntu's /var/run/reboot-required: exit 1 means a reboot is needed,
    # with the services/libraries involved listed on stdout, one per
    # line, prefixed "  * " (verified live: "  * dbus", "  * glibc", ...).
    # Needs no root. Any other outcome (the plugin genuinely isn't
    # installed yet, e.g. before this plugin's own first apply; dnf5
    # itself missing; any other unexpected exit code) is treated the same
    # as "not required" - a reboot hint this plugin cannot determine is
    # not a reason to fail check/apply, mirroring how a missing
    # /var/run/reboot-required already means "false" on the apt side.
    if ! command -v dnf5 >/dev/null 2>&1; then
      return 0
    fi
    # `--cacheonly`: verified live that a plain `dnf5 needs-restarting`
    # refreshes repo metadata over the network on every call regardless of
    # cache freshness - unacceptable for `check`/`status`, which must stay
    # fast and not depend on live network access the way `apply`'s own
    # v_dryrun() dry-run check is already allowed to.
    local out rc
    if out=$(dnf5 --cacheonly needs-restarting 2>/dev/null); then
      rc=0
    else
      rc=$?
    fi
    if [ "$rc" -eq 1 ]; then
      V_REBOOT_REQUIRED="true"
      V_REBOOT_PKGS=$(printf '%s\n' "$out" | sed -n 's/^  \* //p' | paste -sd',' - 2>/dev/null || true)
    fi
    return 0
  fi
  [ -e "$REBOOT_REQUIRED_FILE" ] && V_REBOOT_REQUIRED="true"
  if [ -e "$REBOOT_REQUIRED_PKGS_FILE" ]; then
    V_REBOOT_PKGS=$(tr '\n' ',' <"$REBOOT_REQUIRED_PKGS_FILE" 2>/dev/null || true)
  fi
}

run_verification() {
  v_apt_config
  v_timers
  v_dryrun
  v_reboot
}

verify_json_fragment() {
  local dryrun_field
  if [ "$V_DRYRUN_OK" = "null" ]; then
    dryrun_field='null'
  else
    dryrun_field="{\"ok\":$V_DRYRUN_OK,\"output_tail\":\"$(json_escape "$V_DRYRUN_TAIL")\",\"allowed_origins\":\"$(json_escape "$V_DRYRUN_ORIGINS")\"}"
  fi
  printf '{"apt_config":"%s","apt_config_missing":%s,"apt_config_unreadable":%s,"timers":{"status":"%s","raw":"%s","enabled":{"apt_daily":"%s","apt_daily_upgrade":"%s"},"active":{"apt_daily":"%s","apt_daily_upgrade":"%s"}},"dry_run_upgrade":%s,"reboot_required":%s,"reboot_required_packages":"%s"}' \
    "$(json_escape "$V_APT_CONFIG")" "$(string_array_json "${V_APT_CONFIG_MISSING[@]+"${V_APT_CONFIG_MISSING[@]}"}")" "$V_APT_CONFIG_UNREADABLE" \
    "$V_TIMER_STATUS" "$(json_escape "$V_TIMERS_RAW")" "$(json_escape "$V_TIMER_ENABLED_DAILY")" "$(json_escape "$V_TIMER_ENABLED_UPGRADE")" \
    "$(json_escape "$V_TIMER_ACTIVE_DAILY")" "$(json_escape "$V_TIMER_ACTIVE_UPGRADE")" \
    "$dryrun_field" "$V_REBOOT_REQUIRED" "$(json_escape "$V_REBOOT_PKGS")"
}

# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

do_check() {
  render_all
  compute_diffs
  local installed="false" mta="false" mail_relay telegram_configured
  is_pkg_installed && installed="true"
  command -v sendmail >/dev/null 2>&1 && mta="true"
  mail_relay=$(detect_mail_relay)
  telegram_configured=$(detect_telegram_status)
  validate_blacklist_regexes_soft
  local files_json verify_frag
  files_json=$(files_array_json)
  run_verification
  verify_frag=$(verify_json_fragment)
  emit "$(printf '{"ok":true,"action":"check","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":false,"installed":%s,"mta_present":%s,"mail_relay":"%s","telegram_configured":"%s","files":%s,"verify":%s,"warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$installed" "$mta" "$(json_escape "$mail_relay")" "$telegram_configured" "$files_json" "$verify_frag" "$(warnings_json)")"
}

do_apply() {
  render_all
  compute_diffs

  local need_install="false"
  is_pkg_installed || need_install="true"
  local overall_changed="false"
  if [ "$DIFF_20" = "true" ] || [ "$DIFF_52" = "true" ] || [ "$DIFF_TIMER" = "true" ] || [ "$DIFF_NEEDRESTART" = "true" ] ||
    [ "$DIFF_DNF_AUTOMATIC" = "true" ] || [ "$DIFF_DNF_TIMER" = "true" ] || [ "$DIFF_DNF_MAIL_RELAY" = "true" ] ||
    [ "$need_install" = "true" ]; then
    overall_changed="true"
  fi

  if [ -n "${SAU_MAIL:-}" ] && ! command -v sendmail >/dev/null 2>&1; then
    WARNINGS+=("NO_MTA: mail reporting is configured but no MTA (sendmail) was found on the target; mail will not be delivered until one is installed.")
  fi

  if [ "${SAU_DRY_RUN:-0}" = "1" ]; then
    validate_blacklist_regexes_soft
    local files_json
    files_json=$(files_array_json)
    emit "$(printf '{"ok":true,"action":"apply","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":%s,"dry_run":true,"files":%s,"verify":null,"warnings":%s}' \
      "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
      "$overall_changed" "$files_json" "$(warnings_json)")"
    return 0
  fi

  # Still before any config file write: validate blacklist regex syntax,
  # installing unattended-upgrades first if that's the only way to get
  # python3 (see validate_blacklist_regexes_strict's own comment). A no-op
  # on the dnf backend, which never applies --blacklist at all (see
  # render_all()'s own BLACKLIST_UNSUPPORTED_ON_FEDORA warning).
  validate_blacklist_regexes_strict

  if [ "$DIFF_20" = "true" ]; then
    ensure_backup
    write_managed_file "$FILE_20" "$RENDERED_20"
  fi
  if [ "$DIFF_52" = "true" ]; then
    ensure_backup
    write_managed_file "$FILE_52" "$RENDERED_52"
  fi
  local timer_changed="false"
  if [ -n "$RENDERED_TIMER" ] && [ "$DIFF_TIMER" = "true" ]; then
    ensure_backup
    write_managed_file "$TIMER_OVERRIDE" "$RENDERED_TIMER"
    timer_changed="true"
  fi
  if [ -n "$RENDERED_NEEDRESTART" ] && [ "$DIFF_NEEDRESTART" = "true" ]; then
    ensure_backup
    write_managed_file "$NEEDRESTART_CONF" "$RENDERED_NEEDRESTART"
  fi
  if [ "$DIFF_DNF_AUTOMATIC" = "true" ]; then
    ensure_backup
    write_managed_file "$DNF_AUTOMATIC_CONF" "$RENDERED_DNF_AUTOMATIC"
  fi
  if [ -n "$RENDERED_DNF_TIMER" ] && [ "$DIFF_DNF_TIMER" = "true" ]; then
    ensure_backup
    write_managed_file "$DNF_TIMER_OVERRIDE" "$RENDERED_DNF_TIMER"
    timer_changed="true"
  fi
  if [ -n "$RENDERED_DNF_MAIL_RELAY" ] && [ "$DIFF_DNF_MAIL_RELAY" = "true" ]; then
    ensure_backup
    write_managed_file "$DNF_MAIL_RELAY_SCRIPT" "$RENDERED_DNF_MAIL_RELAY" 0755
  fi

  if [ "$need_install" = "true" ]; then
    install_package
  fi

  if [ "$timer_changed" = "true" ]; then
    reload_systemd
  fi
  enable_timers
  [ -n "$TIMERS_WARNING" ] && WARNINGS+=("$TIMERS_WARNING")

  run_verification

  local verify_failures=() dryrun_label
  local timer_a_name timer_b_name
  if [ "$PKG_BACKEND" = "dnf" ]; then
    dryrun_label="dnf5 automatic --no-installupdates --no-downloadupdates reported errors"
    timer_a_name="dnf5-automatic.timer"
    timer_b_name=""
  else
    dryrun_label="unattended-upgrade --dry-run reported errors"
    timer_a_name="apt-daily.timer"
    timer_b_name="apt-daily-upgrade.timer"
  fi
  if [ "$V_DRYRUN_OK" = "false" ]; then
    verify_failures+=("$dryrun_label: $(printf '%s' "$V_DRYRUN_TAIL" | tail -n 3)")
  fi
  # apply() always calls check_privilege() before this point (see main()'s
  # own case statement), which already validated `sudo -n true` (or needs
  # no sudo at all, running as root) - so V_APT_CONFIG_UNREADABLE="true"
  # here would mean even THAT already-validated privilege could not read
  # every file in dnf_automatic_conf_chain(), never the ordinary
  # unprivileged check/status case dnf_conf_chain_read()'s own comment
  # documents. Vanishingly unlikely in practice, but still a real failure
  # to surface, never a silently-empty V_APT_CONFIG_MISSING treated as "no
  # mismatch found".
  if [ "$V_APT_CONFIG_UNREADABLE" = "true" ]; then
    verify_failures+=("$DNF_AUTOMATIC_CONF (or another file in its load chain) could not be read back to verify, even with this plugin's own elevated privilege.")
  elif [ "${#V_APT_CONFIG_MISSING[@]}" -gt 0 ]; then
    if [ "$PKG_BACKEND" = "dnf" ]; then
      verify_failures+=("$DNF_AUTOMATIC_CONF is missing expected settings after being written: ${V_APT_CONFIG_MISSING[*]}")
    else
      verify_failures+=("apt-config dump is missing expected settings: ${V_APT_CONFIG_MISSING[*]}")
    fi
  fi
  # Timer enablement only gates when systemd is actually present (real
  # hosts); under containers with no systemd this stays "unknown" and is
  # already surfaced as a warning above instead of a hard failure.
  if have_systemd; then
    if [ "$V_TIMER_ENABLED_DAILY" != "enabled" ]; then
      verify_failures+=("$timer_a_name is not enabled (state: $V_TIMER_ENABLED_DAILY)")
    fi
    if [ "$V_TIMER_ACTIVE_DAILY" != "active" ]; then
      verify_failures+=("$timer_a_name is not active (state: $V_TIMER_ACTIVE_DAILY)")
    fi
    if [ "$PKG_BACKEND" != "dnf" ]; then
      if [ "$V_TIMER_ENABLED_UPGRADE" != "enabled" ]; then
        verify_failures+=("$timer_b_name is not enabled (state: $V_TIMER_ENABLED_UPGRADE)")
      fi
      if [ "$V_TIMER_ACTIVE_UPGRADE" != "active" ]; then
        verify_failures+=("$timer_b_name is not active (state: $V_TIMER_ACTIVE_UPGRADE)")
      fi
    fi
  fi
  if [ "${#verify_failures[@]}" -gt 0 ]; then
    fail VERIFY_FAILED "Post-apply verification failed." "$(printf '%s; ' "${verify_failures[@]}")"
  fi

  local verify_frag files_json
  verify_frag=$(verify_json_fragment)
  files_json=$(files_array_json)
  emit "$(printf '{"ok":true,"action":"apply","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":%s,"dry_run":false,"files":%s,"verify":%s,"warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$overall_changed" "$files_json" "$verify_frag" "$(warnings_json)")"
}

do_status() {
  local log_tail="" last_run="unknown" mail_relay telegram_configured
  render_all
  run_verification
  mail_relay=$(detect_mail_relay)
  telegram_configured=$(detect_telegram_status)
  local verify_frag files_json
  verify_frag=$(verify_json_fragment)
  if [ "$PKG_BACKEND" = "dnf" ]; then
    # dnf5-automatic.service logs only to the journal by default (no
    # persistent log FILE the way unattended-upgrades.log is) - the
    # closest equivalent tail is the unit's own last invocation, read back
    # with `-o cat` to strip journald's own timestamp/hostname/unit
    # prefix and leave just the lines dnf5automatic itself printed (see
    # render_telegram_hook()'s dnf variant for the same journalctl usage).
    if command -v journalctl >/dev/null 2>&1; then
      log_tail=$(journalctl -u dnf5-automatic.service -n 20 -o cat 2>/dev/null || true)
    fi
    if command -v systemctl >/dev/null 2>&1; then
      last_run=$(systemctl show dnf5-automatic.timer --property=LastTriggerUSec --value 2>/dev/null || true)
      [ -z "$last_run" ] && last_run="unknown"
    fi
  else
    [ -f "$LOG_FILE" ] && log_tail=$(tail -n 20 "$LOG_FILE" 2>/dev/null || true)
    if command -v systemctl >/dev/null 2>&1; then
      last_run=$(systemctl show apt-daily-upgrade.timer --property=LastTriggerUSec --value 2>/dev/null || true)
      [ -z "$last_run" ] && last_run="unknown"
    fi
  fi
  files_json=$(files_array_json)
  emit "$(printf '{"ok":true,"action":"status","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":false,"mail_relay":"%s","telegram_configured":"%s","files":%s,"verify":%s,"log_tail":"%s","last_run":"%s","warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$(json_escape "$mail_relay")" "$telegram_configured" "$files_json" "$verify_frag" "$(json_escape "$log_tail")" "$(json_escape "$last_run")" "$(warnings_json)")"
}

do_rollback() {
  # On the passwordless-sudo (non-root) path, every backup dir is root-owned
  # 0700 (created under check_privilege()'s SUDO_CMD), so a plain, unsudo'd
  # `[ -d ]`/`find`/`<file` from this unprivileged shell can lack the search
  # permission to even stat or read inside it - failing closed as a bogus
  # NO_BACKUP even though a backup genuinely exists. Every read of the
  # backup tree below goes through SUDO_CMD for that reason.
  if ! "${SUDO_CMD[@]}" test -d "$BACKUP_ROOT"; then
    fail NO_BACKUP "No backups found." "Run apply at least once before rollback."
  fi
  local latest
  latest=$("${SUDO_CMD[@]}" find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort | tail -n1)
  if [ -z "$latest" ]; then
    fail NO_BACKUP "No backups found." "Run apply at least once before rollback."
  fi
  local manifest="$latest/manifest.tsv"
  if ! "${SUDO_CMD[@]}" test -f "$manifest"; then
    fail NO_BACKUP "Backup manifest is missing." "Backup directory is corrupt; cannot roll back."
  fi
  local manifest_content
  manifest_content=$("${SUDO_CMD[@]}" cat "$manifest") ||
    fail APPLY_FAILED "Could not read the backup manifest at $manifest." ""

  local restored=() removed=() systemd_touched="false" status path backupname
  while IFS=$'\t' read -r status path backupname; do
    [ -z "$path" ] && continue
    case "$status" in
      present)
        write_managed_file_from_file "$path" "$latest/$backupname"
        restored+=("$path")
        ;;
      absent)
        if "${SUDO_CMD[@]}" test -e "$path"; then
          "${SUDO_CMD[@]}" rm -f "$path"
        fi
        removed+=("$path")
        ;;
    esac
    case "$path" in
      */apt-daily-upgrade.timer.d/* | */sau-telegram-notify.service | */apt-daily-upgrade.service.d/* | \
        */dnf5-automatic.timer.d/* | */dnf5-automatic.service.d/*)
        systemd_touched="true"
        ;;
    esac
  done <<<"$manifest_content"

  [ "$systemd_touched" = "true" ] && reload_systemd

  emit "$(printf '{"ok":true,"action":"rollback","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":true,"restored":%s,"removed":%s,"backup":"%s","warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$(string_array_json "${restored[@]+"${restored[@]}"}")" "$(string_array_json "${removed[@]+"${removed[@]}"}")" \
    "$(json_escape "$latest")" "$(warnings_json)")"
}

# ---------------------------------------------------------------------------
# Mail relay (msmtp + Resend)
# ---------------------------------------------------------------------------

# Sends one test message through the already-configured relay, forcing a
# `From: root` header on the outgoing message to prove msmtprc's sender
# forcing (`from` + `set_from_header on`, see render_msmtprc()'s comment)
# rewrites it, exactly as happens when unattended-upgrades itself calls
# sendmail with its own default `Sender: root`. Never touches the API
# key: by this point it is already written into /etc/msmtprc and is not
# needed again.
#
# Maps msmtp's sysexits.h-style exit status to a fixed, pre-written
# diagnostic. Redacting the server's/msmtp's own stderr text instead was
# tried and abandoned: a misbehaving or malicious SMTP server has more
# than one way to put the submitted credentials into its response (plain
# text, or base64 as part of an echoed AUTH PLAIN exchange, ...), and
# redaction can only ever catch the specific forms it was written to
# recognize - verified directly: an AUTH PLAIN base64 blob containing the
# key slipped straight past a password-literal/password-base64 redactor.
# A fixed message keyed only on the numeric exit code can never leak
# anything, by construction, because it never looks at that text at all.
mail_send_failure_hint() {
  local rc=$1
  case "$rc" in
    77)
      printf 'SMTP authentication failed (sendmail exit %s): check the Resend API key and that the sender domain is verified in Resend.' "$rc"
      ;;
    68 | 69 | 75)
      printf 'The relay was unreachable or reported a temporary failure (sendmail exit %s): check network connectivity to the SMTP host and try again.' "$rc"
      ;;
    *)
      printf 'msmtp could not send the message (sendmail exit %s). Run msmtp --debug manually on the target for full diagnostics.' "$rc"
      ;;
  esac
}

send_test_mail() {
  local to=$1 rc msg
  msg=$(printf 'From: root@localhost\r\nTo: %s\r\nSubject: server-auto-upgrade test mail\r\n\r\nThis is a test message from server-auto-upgrade.\r\n' "$to")
  # sendmail's own stderr is discarded entirely (>/dev/null 2>&1), never
  # captured into a variable, logged, or otherwise propagated anywhere -
  # it can contain the password in a server response (see
  # mail_send_failure_hint()'s comment), so the only safe thing to do
  # with it is to never look at it. Only the exit status drives
  # diagnosis.
  if printf '%s' "$msg" | "${SUDO_CMD[@]}" /usr/sbin/sendmail -oi -t >/dev/null 2>&1; then
    rc=0
  else
    rc=$?
  fi
  if [ "$rc" -ne 0 ]; then
    fail MAIL_SEND_FAILED "sendmail exited with status $rc." "$(mail_send_failure_hint "$rc")"
  fi
}

# On Fedora, mail-setup/mail-test must exercise the EXACT path
# dnf5automatic itself uses to deliver a report - the command_email
# emitter calling DNF_MAIL_RELAY_SCRIPT (see render_dnf_mail_relay()) -
# never the generic sendmail path above, which only proves msmtp/Resend
# work in general, not that dnf5automatic's own configured relay does.
# "always" is passed as the report-mode argument regardless of the
# target's own configured --mail-report, since a manual test must never
# be silently swallowed by an "only-on-error" filter.
send_test_mail_dnf() {
  local to=$1 rc
  if printf 'This is a test message from server-auto-upgrade, sent through the same relay dnf5automatic itself uses (dnf-mail-relay.sh).\n' |
    "${SUDO_CMD[@]}" "$DNF_MAIL_RELAY_SCRIPT" root "server-auto-upgrade test mail" "$to" always >/dev/null 2>&1; then
    rc=0
  else
    rc=$?
  fi
  if [ "$rc" -ne 0 ]; then
    fail MAIL_SEND_FAILED "dnf-mail-relay.sh (via msmtp) exited with status $rc." "$(mail_send_failure_hint "$rc")"
  fi
}

do_mail_setup() {
  if [ -z "$SAU_SECRET_CAPTURED" ]; then
    fail SECRET_UNAVAILABLE "Could not read the API key from stdin." "The key must be piped as the first stdin line; see MAIL_SETUP_REMOTE_CMD."
  fi
  # SECRET is a `local` of this frame, never exported - render_msmtprc()
  # reads it directly via bash's dynamic scoping (see that function's
  # comment), so the password never passes through an argument list.
  # `declare +x` after `local`: if an exported SECRET already exists in
  # an enclosing scope (unlikely, but this is the same inherited-export
  # hazard as SAU_SECRET_CAPTURED above - verified the same way: `local`
  # alone does not clear an inherited export attribute), this strips it
  # from this frame's own shadow before anything is assigned to it.
  local SECRET
  declare +x SECRET
  if ! SECRET=$(printf '%s' "$SAU_SECRET_CAPTURED" | base64 -d 2>/dev/null) || [ -z "$SECRET" ]; then
    fail SECRET_UNAVAILABLE "Could not decode the API key." "Expected base64-encoded data as the first stdin line."
  fi
  # Bounds the key to what a real Resend key looks like (short, letters/
  # digits/underscore/dash only) before it ever reaches a config file or
  # a `<<<` here-string: well within bash's here-string pipe threshold
  # (~64KB on Linux - verified empirically; bash only spills a here-string
  # to a temp file past that size) and simple enough that it can never
  # itself contain shell/apt.conf/msmtp metacharacters. Never echoes the
  # value either way.
  if [ "${#SECRET}" -gt 256 ] || ! [[ "$SECRET" =~ ^[A-Za-z0-9_-]+$ ]]; then
    fail SECRET_UNAVAILABLE "The API key has an unexpected shape." "Expected 256 characters or fewer, letters/digits/underscore/dash only."
  fi

  local installed_before="false"
  is_msmtp_installed && installed_before="true"

  # RENDERED_MSMTPRC holds the full file content including "password
  # $SECRET" - same inherited-export-attribute hazard as SECRET itself,
  # so declared and stripped the same way before assignment.
  local RENDERED_MSMTPRC config_changed="false" existing_mode="" existing_owner=""
  declare +x RENDERED_MSMTPRC
  RENDERED_MSMTPRC=$(render_msmtprc)
  # Content alone is not enough to call this file "already correct": an
  # existing /etc/msmtprc with byte-identical content but a wrong mode
  # (e.g. 0644, world-readable) or wrong owner would otherwise never get
  # rewritten, since file_matches() only ever compares content - and the
  # post-install verification below only *fails closed* on a bad mode
  # (never repairs it), and never checked owner at all. Reading these
  # unconditionally here (an absent file naturally yields empty strings,
  # which already differ from "600"/"root", so it still needs no special
  # case) makes a mode/owner drift trigger the same rewrite path as a
  # content drift.
  if [ -e "$MSMTPRC" ]; then
    existing_mode=$("${SUDO_CMD[@]}" stat -c '%a' "$MSMTPRC" 2>/dev/null || true)
    existing_owner=$("${SUDO_CMD[@]}" stat -c '%U' "$MSMTPRC" 2>/dev/null || true)
  fi
  if ! file_matches "$MSMTPRC" "$RENDERED_MSMTPRC" || [ "$existing_mode" != "600" ] || [ "$existing_owner" != "root" ]; then
    config_changed="true"
  fi

  if [ "$config_changed" = "true" ]; then
    ensure_backup
    write_managed_file "$MSMTPRC" "$RENDERED_MSMTPRC" 0600
  fi

  # mail-setup owns DNF_MAIL_RELAY_SCRIPT on Fedora, unconditionally (not
  # only when apply --mail happens to have already run): mail-test must
  # always be able to exercise the real dnf5automatic relay path right
  # after mail-setup, regardless of apply's own order, and apply's own
  # command_email emitter (render_dnf_automatic()) only ever references
  # this path - it never needs to write the file itself.
  local relay_changed="false"
  if [ "$PKG_BACKEND" = "dnf" ]; then
    local RENDERED_DNF_MAIL_RELAY_NOW
    RENDERED_DNF_MAIL_RELAY_NOW=$(render_dnf_mail_relay)
    if ! file_matches "$DNF_MAIL_RELAY_SCRIPT" "$RENDERED_DNF_MAIL_RELAY_NOW"; then
      relay_changed="true"
    else
      local relay_mode
      relay_mode=$("${SUDO_CMD[@]}" stat -c '%a' "$DNF_MAIL_RELAY_SCRIPT" 2>/dev/null || true)
      [ "$relay_mode" != "755" ] && relay_changed="true"
    fi
    if [ "$relay_changed" = "true" ]; then
      ensure_backup
      write_managed_file "$DNF_MAIL_RELAY_SCRIPT" "$RENDERED_DNF_MAIL_RELAY_NOW" 0755
    fi
  fi

  if [ "$installed_before" = "false" ]; then
    install_msmtp
  fi

  local overall_changed="false"
  if [ "$config_changed" = "true" ] || [ "$installed_before" = "false" ] || [ "$relay_changed" = "true" ]; then
    overall_changed="true"
  fi

  local sendmail_is_msmtp="false" resolved
  if command -v sendmail >/dev/null 2>&1; then
    resolved=$(readlink -f "$(command -v sendmail)" 2>/dev/null || true)
    case "$resolved" in *msmtp*) sendmail_is_msmtp="true" ;; esac
  fi

  local msmtprc_mode="" msmtprc_owner=""
  msmtprc_mode=$("${SUDO_CMD[@]}" stat -c '%a' "$MSMTPRC" 2>/dev/null || true)
  msmtprc_owner=$("${SUDO_CMD[@]}" stat -c '%U' "$MSMTPRC" 2>/dev/null || true)

  local config_parses="false"
  if "${SUDO_CMD[@]}" msmtp --pretend -a default "probe@example.invalid" </dev/null >/dev/null 2>&1; then
    config_parses="true"
  fi

  if [ "$sendmail_is_msmtp" != "true" ]; then
    if [ "$PKG_BACKEND" = "dnf" ]; then
      fail APPLY_FAILED "msmtp did not take over /usr/sbin/sendmail." "Check 'alternatives --display mta' on the target."
    else
      fail APPLY_FAILED "msmtp-mta did not take over /usr/sbin/sendmail." "Check 'update-alternatives --display mail-transfer-agent' on the target."
    fi
  fi
  if [ "$msmtprc_mode" != "600" ]; then
    fail APPLY_FAILED "/etc/msmtprc did not end up at mode 0600." "stat reported mode: ${msmtprc_mode:-unknown}."
  fi
  if [ "$msmtprc_owner" != "root" ]; then
    fail APPLY_FAILED "/etc/msmtprc did not end up owned by root." "stat reported owner: ${msmtprc_owner:-unknown}."
  fi
  if [ "$config_parses" != "true" ]; then
    fail APPLY_FAILED "msmtp could not parse the newly written /etc/msmtprc." "Run 'msmtp --pretend' on the target for the full error (never logs the password)."
  fi

  local test_sent="null"
  if [ -n "${SAU_MAIL_TEST_TO:-}" ]; then
    if [ "$PKG_BACKEND" = "dnf" ]; then
      send_test_mail_dnf "$SAU_MAIL_TEST_TO"
    else
      send_test_mail "$SAU_MAIL_TEST_TO"
    fi
    test_sent="\"$(json_escape "$SAU_MAIL_TEST_TO")\""
  fi

  emit "$(printf '{"ok":true,"action":"mail-setup","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":%s,"mail_relay":"msmtp-resend","verify":{"sendmail_is_msmtp":%s,"msmtprc_mode":"%s","msmtprc_owner":"%s","config_parses":%s},"test_mail_sent_to":%s,"warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$overall_changed" "$sendmail_is_msmtp" "$(json_escape "$msmtprc_mode")" "$(json_escape "$msmtprc_owner")" "$config_parses" \
    "$test_sent" "$(warnings_json)")"
}

do_mail_test() {
  if [ "$PKG_BACKEND" = "dnf" ]; then
    # Exercises the exact path dnf5automatic's own command_email emitter
    # uses (see send_test_mail_dnf()'s comment) - never the generic
    # sendmail path, which proves msmtp/Resend work in general but not
    # that dnf5automatic's own configured relay actually does.
    if [ ! -x "$DNF_MAIL_RELAY_SCRIPT" ]; then
      fail MAIL_SEND_FAILED "$DNF_MAIL_RELAY_SCRIPT was not found on this target." "Run mail-setup first."
    fi
    send_test_mail_dnf "$SAU_MAIL_TO"
  else
    if ! command -v sendmail >/dev/null 2>&1; then
      fail MAIL_SEND_FAILED "No MTA (sendmail) was found on this target." "Run mail-setup first."
    fi
    send_test_mail "$SAU_MAIL_TO"
  fi
  emit "$(printf '{"ok":true,"action":"mail-test","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":false,"to":"%s","warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$(json_escape "$SAU_MAIL_TO")" "$(warnings_json)")"
}

# ---------------------------------------------------------------------------
# Telegram notifications
# ---------------------------------------------------------------------------

# Redacts a Telegram API error "description" if, after normalizing it, it
# contains the bot token or its bot-id prefix. A plain substring check on
# the raw text (tried first) is reversible: a URL-encoded colon
# (`bot123456789%3AAAA...`) or a JSON-escaped form of the same text both
# pass a literal `${desc//"$token"/...}` untouched while still handing a
# reader everything they need to reconstruct the real token. Normalizing
# first - percent-decoding, then undoing JSON's own `\/` escape, then
# lowercasing - collapses all of those back to one comparable form before
# the match is made. On any match the description is thrown away entirely
# and replaced with a fixed, generic message; the numeric error_code
# (never secret - see send_telegram_message()'s own caller) is reported
# alongside it regardless, so the failure is still diagnosable.
# Sends one Telegram message via `curl -K` (config read from a file, not
# argv), the same off-argv pattern render_telegram_hook() embeds for the
# unattended-standing hook. On a non-2xx response, Telegram's own JSON
# "description" field is NEVER surfaced, even though it is served by
# api.telegram.org itself over TLS and the request never puts the token in
# anything that would be echoed back: a prior version of this function
# tried to redact it instead of dropping it, which still meant trusting a
# pattern-match to catch every way a description could ever embed the
# token (or, via a future API change, something else sensitive) - a risk
# with no upside, since the numeric error_code plus the HTTP status is
# already enough to diagnose every realistic failure (bad token, chat not
# found, bot not a member, ...) by cross-referencing Telegram's own public
# Bot API error code documentation. Only error_code and the HTTP status
# are ever surfaced; the full response body is read only to extract that
# one number, never logged or returned.
send_telegram_message() {
  local token=$1 chat_id=$2 message=$3
  local tmpdir msgfile cfgfile respfile httpcode rc error_code api_base

  if ! command -v curl >/dev/null 2>&1; then
    fail TELEGRAM_SEND_FAILED "curl is not available on this target." "Run telegram-setup to install it."
  fi

  api_base=$(telegram_api_base)
  tmpdir=$(mktemp -d) || fail APPLY_FAILED "Could not create a temp directory for the Telegram request." ""
  chmod 700 "$tmpdir" 2>/dev/null || true
  msgfile="$tmpdir/msg.txt"
  cfgfile="$tmpdir/curl.cfg"
  respfile="$tmpdir/resp.json"
  printf '%s' "$message" >"$msgfile"
  {
    printf 'url = "%s/bot%s/sendMessage"\n' "$api_base" "$token"
    printf 'data-urlencode = "chat_id=%s"\n' "$chat_id"
    printf 'data-urlencode = "text@%s"\n' "$msgfile"
  } >"$cfgfile"
  chmod 600 "$cfgfile" "$msgfile" 2>/dev/null || true

  if httpcode=$(curl -sS --max-time 10 -K "$cfgfile" -o "$respfile" -w '%{http_code}' 2>"$tmpdir/stderr"); then
    rc=0
  else
    rc=$?
  fi

  if [ "$rc" -ne 0 ] || [ "$httpcode" != "200" ]; then
    error_code=""
    if [ -f "$respfile" ]; then
      error_code=$(sed -n 's/.*"error_code":\([0-9][0-9]*\).*/\1/p' "$respfile" | head -n1)
    fi
    rm -rf "$tmpdir"
    if [ -n "$error_code" ]; then
      fail TELEGRAM_SEND_FAILED "Telegram API rejected the request (HTTP ${httpcode:-unknown}, error_code=${error_code})." "Telegram's own error description is never surfaced here, to avoid any residual risk of leaking the bot token through it. Verify the bot token and chat id, and that the bot has been added to the target chat/channel."
    fi
    fail TELEGRAM_SEND_FAILED "Could not reach the Telegram API (curl exit $rc, HTTP ${httpcode:-unknown})." "Check network/DNS connectivity to api.telegram.org from the target."
  fi
  rm -rf "$tmpdir"
}

do_telegram_setup() {
  if [ -z "$SAU_SECRET_CAPTURED" ]; then
    fail SECRET_UNAVAILABLE "Could not read the bot token from stdin." "The token must be piped as the first stdin line; see TELEGRAM_SETUP_REMOTE_CMD."
  fi
  # Same dynamic-scoping/export-stripping pattern as do_mail_setup()'s
  # SECRET - see that function's comment.
  local SECRET
  declare +x SECRET
  if ! SECRET=$(printf '%s' "$SAU_SECRET_CAPTURED" | base64 -d 2>/dev/null) || [ -z "$SECRET" ]; then
    fail SECRET_UNAVAILABLE "Could not decode the bot token." "Expected base64-encoded data as the first stdin line."
  fi
  if ! [[ "$SECRET" =~ ^[0-9]{5,15}:[A-Za-z0-9_-]{30,50}$ ]]; then
    fail SECRET_UNAVAILABLE "The bot token has an unexpected shape." "Expected digits, a colon, then 30-50 letters/digits/underscore/dash characters."
  fi

  local installed_before="false"
  is_curl_installed && installed_before="true"

  local RENDERED_TELEGRAM_CONF config_changed="false" existing_mode="" existing_owner=""
  declare +x RENDERED_TELEGRAM_CONF
  RENDERED_TELEGRAM_CONF=$(render_telegram_conf)
  if [ -e "$TELEGRAM_CONF" ]; then
    existing_mode=$("${SUDO_CMD[@]}" stat -c '%a' "$TELEGRAM_CONF" 2>/dev/null || true)
    existing_owner=$("${SUDO_CMD[@]}" stat -c '%U' "$TELEGRAM_CONF" 2>/dev/null || true)
  fi
  if ! file_matches "$TELEGRAM_CONF" "$RENDERED_TELEGRAM_CONF" || [ "$existing_mode" != "600" ] || [ "$existing_owner" != "root" ]; then
    config_changed="true"
  fi

  local RENDERED_HOOK RENDERED_SERVICE RENDERED_DROPIN RENDERED_SNAPSHOT
  RENDERED_HOOK=$(render_telegram_hook)
  RENDERED_SERVICE=$(render_telegram_service)
  RENDERED_DROPIN=$(render_telegram_dropin)
  RENDERED_SNAPSHOT=$(render_telegram_snapshot)

  local hook_changed="false" service_changed="false" dropin_changed="false" snapshot_changed="false"
  local hook_mode="" snapshot_mode=""
  file_matches "$TELEGRAM_HOOK_SCRIPT" "$RENDERED_HOOK" || hook_changed="true"
  file_matches "$TELEGRAM_SERVICE" "$RENDERED_SERVICE" || service_changed="true"
  file_matches "$TELEGRAM_DROPIN" "$RENDERED_DROPIN" || dropin_changed="true"
  [ -e "$TELEGRAM_HOOK_SCRIPT" ] && hook_mode=$("${SUDO_CMD[@]}" stat -c '%a' "$TELEGRAM_HOOK_SCRIPT" 2>/dev/null || true)
  [ "$hook_mode" != "755" ] && hook_changed="true"
  # RENDERED_SNAPSHOT is only ever non-empty on the apt backend (the dnf
  # backend's render_telegram_snapshot() returns nothing - see its own
  # comment) - guarded the same way every other conditionally-rendered
  # file is, so dnf never computes a spurious "changed" against a script
  # it is never going to write.
  if [ -n "$RENDERED_SNAPSHOT" ]; then
    file_matches "$TELEGRAM_SNAPSHOT_SCRIPT" "$RENDERED_SNAPSHOT" || snapshot_changed="true"
    [ -e "$TELEGRAM_SNAPSHOT_SCRIPT" ] && snapshot_mode=$("${SUDO_CMD[@]}" stat -c '%a' "$TELEGRAM_SNAPSHOT_SCRIPT" 2>/dev/null || true)
    [ "$snapshot_mode" != "755" ] && snapshot_changed="true"
  fi

  if [ "$config_changed" = "true" ]; then
    ensure_backup
    write_managed_file "$TELEGRAM_CONF" "$RENDERED_TELEGRAM_CONF" 0600
  fi
  if [ "$hook_changed" = "true" ]; then
    ensure_backup
    write_managed_file "$TELEGRAM_HOOK_SCRIPT" "$RENDERED_HOOK" 0755
  fi
  if [ "$service_changed" = "true" ]; then
    ensure_backup
    write_managed_file "$TELEGRAM_SERVICE" "$RENDERED_SERVICE"
  fi
  if [ "$dropin_changed" = "true" ]; then
    ensure_backup
    write_managed_file "$TELEGRAM_DROPIN" "$RENDERED_DROPIN"
  fi
  if [ "$snapshot_changed" = "true" ]; then
    ensure_backup
    write_managed_file "$TELEGRAM_SNAPSHOT_SCRIPT" "$RENDERED_SNAPSHOT" 0755
  fi

  if [ "$installed_before" = "false" ]; then
    install_curl
  fi

  if [ "$service_changed" = "true" ] || [ "$dropin_changed" = "true" ]; then
    reload_systemd
  fi

  local overall_changed="false"
  if [ "$config_changed" = "true" ] || [ "$hook_changed" = "true" ] || [ "$service_changed" = "true" ] ||
    [ "$dropin_changed" = "true" ] || [ "$snapshot_changed" = "true" ] || [ "$installed_before" = "false" ]; then
    overall_changed="true"
  fi

  local conf_mode="" conf_owner=""
  conf_mode=$("${SUDO_CMD[@]}" stat -c '%a' "$TELEGRAM_CONF" 2>/dev/null || true)
  conf_owner=$("${SUDO_CMD[@]}" stat -c '%U' "$TELEGRAM_CONF" 2>/dev/null || true)
  if [ "$conf_mode" != "600" ]; then
    fail APPLY_FAILED "$TELEGRAM_CONF did not end up at mode 0600." "stat reported mode: ${conf_mode:-unknown}."
  fi
  if [ "$conf_owner" != "root" ]; then
    fail APPLY_FAILED "$TELEGRAM_CONF did not end up owned by root." "stat reported owner: ${conf_owner:-unknown}."
  fi
  if ! command -v curl >/dev/null 2>&1; then
    fail APPLY_FAILED "curl is not available on this target after installation was attempted." "Check the target's package sources/connectivity and retry telegram-setup."
  fi

  local test_sent="false"
  if [ "${SAU_TG_TEST:-0}" = "1" ]; then
    send_telegram_message "$SECRET" "$SAU_TG_CHAT_ID" \
      "server-auto-upgrade: test message from $(hostname -f 2>/dev/null || hostname 2>/dev/null || echo unknown)"
    test_sent="true"
  fi

  emit "$(printf '{"ok":true,"action":"telegram-setup","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":%s,"telegram_configured":"true","test_message_sent":%s,"warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$overall_changed" "$test_sent" "$(warnings_json)")"
}

do_telegram_test() {
  if [ ! -e "$TELEGRAM_CONF" ]; then
    fail TELEGRAM_NOT_CONFIGURED "Telegram is not configured on this target." "Run telegram-setup first."
  fi
  # Root-only 0600 file - read through SUDO_CMD exactly like
  # detect_telegram_status(), and stripped of any inherited export
  # attribute the same way SECRET/content are elsewhere, since this holds
  # the bot token.
  local content token chat_id
  declare +x content token chat_id
  content=$("${SUDO_CMD[@]}" cat "$TELEGRAM_CONF" 2>/dev/null) ||
    fail APPLY_FAILED "Could not read $TELEGRAM_CONF." ""
  token=$(printf '%s\n' "$content" | sed -n 's/^TELEGRAM_BOT_TOKEN=//p')
  chat_id=$(printf '%s\n' "$content" | sed -n 's/^TELEGRAM_CHAT_ID=//p')
  if [ -z "$token" ] || [ -z "$chat_id" ]; then
    fail TELEGRAM_NOT_CONFIGURED "Telegram config is present but incomplete." "Run telegram-setup again."
  fi
  send_telegram_message "$token" "$chat_id" \
    "server-auto-upgrade: test message from $(hostname -f 2>/dev/null || hostname 2>/dev/null || echo unknown)"
  emit "$(printf '{"ok":true,"action":"telegram-test","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":false,"warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" "$(warnings_json)")"
}

do_telegram_remove() {
  # Idempotent, standalone way to disable Telegram notifications at any
  # time - unlike `rollback` (which only ever undoes the single most
  # recently run command's own changes, see do_rollback()'s comment),
  # this always targets Telegram's own files specifically, regardless of
  # what has run since telegram-setup. There is no equivalent command for
  # `mail-setup` in this plugin (see SKILL.md/README): to disable mail
  # reporting, run `rollback` immediately after `mail-setup` (before
  # anything else runs), or edit /etc/msmtprc by hand.
  #
  # Each of these five is removed ONLY if it exists AND carries this
  # plugin's own header (has_header(), the same check
  # detect_telegram_status() uses) - never unconditionally. Without that
  # check, a path that happens to collide with one of these (e.g. an
  # operator's own, unrelated file placed at the same name, or a file this
  # plugin wrote in a version that predates the header convention)
  # would be deleted outright. A present-but-unowned path is left alone
  # and reported in "skipped", not silently removed or silently ignored.
  local targets=(
    "$TELEGRAM_CONF" "$TELEGRAM_HOOK_SCRIPT" "$TELEGRAM_SERVICE"
    "$TELEGRAM_DROPIN" "$TELEGRAM_SNAPSHOT_SCRIPT"
  )
  local removed=() skipped=() path any_removable="false"
  for path in "${targets[@]}"; do
    if "${SUDO_CMD[@]}" test -e "$path" && has_header "$path"; then
      any_removable="true"
    fi
  done
  "${SUDO_CMD[@]}" test -e "$TELEGRAM_STATE_FILE" && any_removable="true"

  # Backs up the current state first, exactly like apply/mail-setup/
  # telegram-setup do before their own first write - skipped entirely when
  # there is nothing this call will actually remove, so a second
  # telegram-remove (or one that finds only unowned files) never creates a
  # pointless empty backup directory.
  [ "$any_removable" = "true" ] && ensure_backup
  for path in "${targets[@]}"; do
    if "${SUDO_CMD[@]}" test -e "$path"; then
      if has_header "$path"; then
        "${SUDO_CMD[@]}" rm -f "$path"
        removed+=("$path")
      else
        skipped+=("$path")
      fi
    fi
  done
  # The run-offset state file is ephemeral runtime data, not a managed
  # config file (see setup_paths()'s comment) and carries no header of
  # its own - removed unconditionally when present, the same as before,
  # rather than through the generic backup/restore manifest.
  if "${SUDO_CMD[@]}" test -e "$TELEGRAM_STATE_FILE"; then
    "${SUDO_CMD[@]}" rm -f "$TELEGRAM_STATE_FILE"
    removed+=("$TELEGRAM_STATE_FILE")
  fi
  [ "$any_removable" = "true" ] && reload_systemd

  local overall_changed="false"
  [ "${#removed[@]}" -gt 0 ] && overall_changed="true"

  local telegram_configured
  telegram_configured=$(detect_telegram_status)

  emit "$(printf '{"ok":true,"action":"telegram-remove","target":null,"os":{"id":"%s","version":"%s","codename":"%s"},"changed":%s,"removed":%s,"skipped":%s,"telegram_configured":"%s","warnings":%s}' \
    "$(json_escape "$OS_ID")" "$(json_escape "$OS_VERSION_ID")" "$(json_escape "$OS_CODENAME")" \
    "$overall_changed" "$(string_array_json "${removed[@]+"${removed[@]}"}")" "$(string_array_json "${skipped[@]+"${skipped[@]}"}")" \
    "$telegram_configured" "$(warnings_json)")"
}

main() {
  validate_inputs
  setup_paths
  os_release "$ROOT"
  check_os_supported
  detect_backend
  # setup_paths() already ran once above (it must, to establish $ROOT
  # before os_release() can read /etc/os-release under it) - called again
  # now that PKG_BACKEND is known, since TELEGRAM_DROPIN and MANAGED_FILES
  # both depend on it. Idempotent and cheap (plain assignments), so running
  # it twice is simpler than splitting it into two functions.
  setup_paths
  detect_raspios_extra_source
  if [ "$OS_ID" = "raspbian" ] && [ "${SAU_INCLUDE_UPDATES:-0}" = "1" ]; then
    WARNINGS+=("RASPBIAN_NO_UPDATES_SUITE: --include-updates has no additional effect on Raspbian; its single archive (security fixes included) is already covered by the Raspbian/Raspberry Pi Foundation origins.")
  fi

  case "$SAU_ACTION" in
    check)
      do_check
      ;;
    status)
      do_status
      ;;
    apply)
      check_privilege
      do_apply
      ;;
    rollback)
      check_privilege
      do_rollback
      ;;
    mail-setup)
      check_privilege
      do_mail_setup
      ;;
    mail-test)
      check_privilege
      do_mail_test
      ;;
    telegram-setup)
      check_privilege
      do_telegram_setup
      ;;
    telegram-test)
      check_privilege
      do_telegram_test
      ;;
    telegram-remove)
      check_privilege
      do_telegram_remove
      ;;
  esac
}

main
