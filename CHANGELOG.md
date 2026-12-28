# Changelog

## [Unreleased]

### Changed

- The minimum `mcp` is now 2.4 (was 2.3), the release the tests run on, so an upgrade of an existing install moves to it. The minimum PyJWT is now 2.15 (was 2.10): older versions can raise a `RecursionError` in the key lookup of the Cloudflare Access check (GHSA-42vr-xj54-vc7v).

## [0.2.0] - 2026-12-22

### Security

- `mister_launch` and `mister_run_update` refuse when they can't read what the MiSTer is running (SSH is set up but fails, and Zaparoo reports no game), instead of taking that for the menu. `mister_return_to_menu` says it couldn't check, and without `host` asks for one. On a MiSTer with no SSH set up they still work, with a warning that only Zaparoo was asked.
- `mister_launch` refuses while a script, such as Update All, is running: it looks idle (menu core, no game), but it may reboot the MiSTer and end the game just launched. The script is seen in the process list over SSH (S-SCRIPT, not yet tried on a MiSTer), and the launch is also refused when that list can't be read. Without SSH it launches, and the warning says a running script isn't visible.

### Added

- Continuous deployment with [ha-deploy](https://github.com/SDNick484/ha-deploy)'s release mode: `deploy/app.toml` (the manifest, both services), `deploy/release/build.sh` (an unprivileged build of one release), and a CI `release` job (`deploy/release/rehearse.sh`) that runs a real adopt, deploy, and rollback of the server and the play tracker in an Alpine container. `python -m misterfpga_mcp` now runs the command line.
- CI `audit` job: pip-audit scans the runtime dependencies for known vulnerabilities on every push, PR, and weekly run.
- `deploy/docker/`: the optional non-root container now has `ENTRYPOINT` plus `CMD` (so `--version` and `check` run as one-off commands), a `/data` volume, a health check and `.dockerignore`, and a CI `docker` job builds it and checks it serves (`smoke-test.sh`).
- `mister_search_games` returns a `note` when nothing matched: what was searched and what to try next.
- `GET /misterfpga/mcp/healthz`, the health check under the MCP path (the only one a tunnel routing `misterfpga/*` reaches), and both health routes report the installed `commit` and `repo` from `/opt/mcp-server-misterfpga/COMMIT`, which `deploy/alpine/install.sh` now writes (pinning the default source to `main`'s current commit first). `remote.py` and the new `deploy/alpine/commit.sh` synced from mcp-server-shared a48209b; the install needs `git`.
- Per-tool authorization (shared `remote.py`, synced from mcp-server-shared): every tool now has an authorization tier (read, everyday or costly). The costly ones, `mister_return_to_menu`, `mister_set_ini`, `mister_run_update` and `mister_write_nfc_card`, ask the person for confirmation before each call and are refused where the app can't show the prompt (today everything but the Claude Code CLI). `call` asks on the terminal.
- `doctor` warns, without failing, when `[MiSTer]` in `MiSTer.ini` sets no `video_mode` (or there is no `MiSTer.ini`): MiSTer then picks the display's preferred mode from its EDID, which gave no picture through an AV receiver to a 4K TV in run 1. The hint names the fix, `set_ini key=video_mode value=0` (720p60), and says most setups need nothing.
- `doctor`, `call` and `--version` say which build is running: `doctor` starts with an `install` line (version, commit or "commit unknown"), `--version` adds the commit when known (`0.1.0 (abc1234)`), and `doctor` and `call` warn (`call` on stderr, still running) when run from a plain install's `venv` beside a `current` release, which deploys never update. New `build.py`.
- Alternate INI files in the SD card's `INI` folder: `mister_get_ini` lists and reads them, and `mister_set_ini` edits them (`file=INI/<name>.ini`). Two keys new in Main_MiSTer release 20261203, `remember_last_core` and `screenshot_info`, are accepted.
- `doctor` has an `access` line with the access and capabilities Zaparoo granted this server (`clients.current`, the one method added to the allow-list; Zaparoo 2.16.0 and later). It fails when Zaparoo turns the server away, and warns when `legacy` access lacks `screenshot`.
- `mister_game_details` says what a game is (tags such as genre, year, and players, the description, and whether the file is missing) and, with `cover`, returns its box art. `mister_search_games` gains `favorites_only`, which also lists the favorites with no `query`. Favorites are read, never set. `media.image` is added to the allowed Zaparoo methods. Details and favorites need Zaparoo 2.12.0 and cover art 2.14.0 (Z-META, not yet tried on a MiSTer).
- `mister_save_state` and `mister_load_state` press the running game's save-state keys (slot 1 to 4) through Zaparoo, so progress can be kept before `mister_return_to_menu` ends the game. They say what was sent, never that a state was saved: the TV shows that. `mister_load_state` asks the person first. `mister_get_status` lists what the running game can be asked for in `now_playing.controls`, and `mister_launch`'s refusal mentions saving. Nothing is sent in attract mode. `media.control` is added to the allowed Zaparoo methods, with three fixed actions and no argument but the slot. This needs Zaparoo 2.21.0, now the minimum for every tool: on 2.20.0 everything else still works, `mister_get_status` says what is missing, and `doctor` warns (Z-CONTROL, not yet tried on a MiSTer).

### Changed

- First hardware run (run 1, 2026-12-16, a MiSTer Pi with Zaparoo Core 2.25.0): Z-LEGACY, Z-MEDIAID, Z-SCREENSHOT, M-INI-RENAME and M-CORENAME are verified on hardware, and M-SSH is verified with its claim corrected (`ssh-copy-id` alone isn't enough: MiSTer Linux ships `/root/.ssh` group-writable, and a Linux update removes the key). Ten more assumptions carry partial notes; launch timing, the return to the menu on screen, menu launches, NFC, backups, attract mode, Update All and the play tracker are still untried. The README's SSH setup now includes the `chmod`.
- Run 1's record names the server commit that drove it (6a56989, an older plain install, without the confirmation for costly tools), which explains the `return_to_menu` that ran unconfirmed. The README now says to run `check`, `doctor` and `call` through `current/run.sh` on a host in release mode, since deploys never update the plain install's venv.
- Both Alpine services start the server with `python -m misterfpga_mcp` from the venv beside `run.sh`, and use `/opt/mcp-server-misterfpga/current` when it exists (release mode). A plain `install.sh` install behaves as before.
- A Cloudflare Access service token now gets 403 unless its client ID is in `MCP_ALLOWED_SERVICE_TOKENS`, and automated callers may use only the tiers in `MCP_AUTOMATION_TIERS` (default `read,power-off`).
- The `dev` extra pins `ruff==0.17.8` and `mypy==2.5.0` exactly (were `>=0.6` and `>=1.11`), so a new linter release arrives as its own Dependabot PR instead of failing an unrelated one (mypy 2.5.0 reported an error in a file no open PR touched).
- `mister_list_systems` lists only systems with games by default, and never rows with neither games nor a core (about 175 rows on a real MiSTer, about 45 usable). `include_empty=true` adds the bare cores that `mister_launch` can open, and the new `hidden` field counts, per MiSTer, what was left out (`no_games`, `unusable`). A system whose game count is unknown is kept.
- SSH on a stock MiSTer, from hardware run 1 (issue #27): `check --ssh` prints the host key's type with its fingerprint and the `ssh-keyscan -t <type>` line that compares like with like (asyncssh negotiated RSA where OpenSSH showed Ed25519), and a refused SSH key now says both causes seen on a stock MiSTer (`/root/.ssh` group-writable, or a Linux update removed the key) with the fix for each, in the error, `get_status` limitations, and `doctor`. DESIGN §8 and the README now say what host-key pinning protects: the host keys are very likely the same on every MiSTer (one device examined), so it catches the wrong device answering, not impersonation on the LAN.
- `mister_set_ini` warns when a MiSTer has more than one INI file, naming them: the change counts only while the edited file is the selected one, so the result no longer says it takes effect. The backup and the new file are flushed to the SD card (`fsync`) before the rename, so a power cut soon after is much less likely to leave an empty or partial INI file.
- `attract_mode` in `mister_get_status` is right again with current MiSTer Super Attract Mode (SAM), whose engine since 2026-12-08 is a daemon, `samd`: it read `false` while SAM cycled games. When `samd`'s daemon runs, the server now asks it with one new fixed SSH command (`/media/fat/Scripts/.MiSTer_SAM/samd status`), and `attract_mode` is `null` when the answer is unclear. The older script engine is still recognized. S-ACTIVE covers both engines, and S-HANDOFF is corrected: SAM loads the kept game again only if it had muted that core.
- An old Zaparoo Core is now named instead of failing with "Method not found". The minimum is 2.20.0 (launching by ref needs it): below it `get_status` leaves out what the version can't do and says to run Update All, `search_games` says why its results have no ref, and `doctor` has a `version` line that fails below 2.20.0 and warns below 2.25.0 (some games may open without loading on MiSTer firmware 20261203). A missing method no longer reads as a refused client in `doctor`, and the play tracker skips the catch-up with one line and keeps tracking. The simulator's Zaparoo version is settable (default 2.25.0).
- `mister_return_to_menu` has a second way: when Zaparoo's `stop` fails or the menu isn't confirmed within 10 s, and SSH is set up, it sends the menu command over SSH once, and says which way worked. When the menu couldn't be confirmed, the answer says what was sent and no longer says the MiSTer is back in the menu.
- When a Zaparoo setting turns this server away, `get_status`, `check`, `doctor`, and the failing tool now name it and the fix: kiosk mode or encryption (error -32002), or an API key (HTTP 401, which used to read "is this Zaparoo Core?"). A `forbidden` answer from any call says why, and `connected` now means Zaparoo has answered, not only that the socket opened. Simulator-only so far.

### Fixed

- The play tracker ignores Zaparoo's background audio slot: music or internet radio no longer starts, ends, or replaces a game session in Home Assistant. When catching up, the history rows that background audio splits one game into are added back together, and the game still running is no longer logged as finished.

## [0.1.0]

First release on PyPI.

### Added

- MCP server for one or more MiSTer FPGA devices through Zaparoo Core (games, history, screenshots, NFC, updates) and SSH/SFTP (MiSTer.ini, save backups), never guessing between them.
- `track`: a play tracker that publishes sessions to Home Assistant over MQTT, in the same shapes as mcp-server-batocera's playtracker.
- CLI: `serve` (stdio, or `--http` behind Cloudflare Access), `check`, `doctor`, `call`, `track` and `simulate` (simulated Zaparoo and SSH, no hardware needed).
- `deploy/alpine/`: OpenRC services and install script.
