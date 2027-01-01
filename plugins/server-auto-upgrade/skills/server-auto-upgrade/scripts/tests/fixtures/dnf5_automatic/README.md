# dnf5 automatic output fixtures

These three files are **genuine, unedited** `journalctl -u dnf5-automatic.service
-o cat`-equivalent output, captured from real `fedora:42` Docker containers
while developing the Fedora/dnf5 backend of this plugin - never hand-written
or fabricated. render_telegram_hook_dnf()'s own package/error parsing is
tested directly against these files (see
FedoraTelegramHookFixtureTests in test_cli.py), not against inline strings
invented to match the parser.

- `success_with_upgrades.txt`: a real
  `dnf5 automatic --installupdates --downloadupdates` run that found 16
  genuine package upgrades available from Fedora's own `updates` repo,
  captured by running it directly inside the container (stdout, with the
  `stdio` emitter configured) and copying the output verbatim.
- `no_new_upgrades.txt`: the same command run a second time immediately
  after, once nothing was left to upgrade.
- `failure_transaction.txt`: a real failure, captured by pointing the
  `fedora`/`fedora-updates` repo definitions at an unreachable
  `baseurl` (`skip_if_unavailable=False` already set in the stock repo
  files) and running the same command - this is dnf5's own raw metadata-
  load error, which happens to bypass the `stdio` emitter's own
  `short_message()`/`Transaction failed:` wording entirely (the failure
  happens before `AutomaticCommand::run()` itself starts), which is
  exactly why this fixture exists: it exercises the case where ERROR must
  come from systemd's own unit Result/exit status alone, never from
  matching a specific log string, since this real failure's own text
  does not contain any of the `Failed to ...`/`Transaction failed: `
  wording the hook's ERROR_DETAIL enrichment (not its ERROR decision -
  see render_telegram_hook_dnf()'s own comment) looks for.
