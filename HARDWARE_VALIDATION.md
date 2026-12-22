# Hardware validation (MiSTer FPGA)

This is the checklist for sessions with real MiSTers. The steps are ordered so each depends only on
the ones before it, and each names the assumptions it confirms (ids from
`src/misterfpga_mcp/assumptions.py`, sources in [docs/DESIGN.md](docs/DESIGN.md) §9).

**Runs so far.** Run 1 (2026-12-16, a MiSTer Pi, MiSTer Linux release 260912, Zaparoo Core 2.25.0)
covered parts of steps 1, 3, 4, 5 and 7, driven with `check`, `doctor` and `call` from the Alpine
service's host (the server at commit 6a56989, from the host's older plain install), with nobody
watching the TV. What it saw is recorded under each step, and
`assumptions.py` has the notes. Steps 2, 6 and 8 to 13 have not run.

Plan on about an hour for the first MiSTer and twenty minutes for the second. Steps 1 to 6 are
the core; 7 to 11 each cover one feature and can wait.

## Before you start

- Zaparoo Core installed and running as a service on each MiSTer (README, "Set up your MiSTer").
- An SSH key copied to each (`ssh-copy-id -i ~/.ssh/mister_ed25519.pub root@<ip>`; password `1`),
  then `ssh root@<ip> 'chmod 700 /root/.ssh'`. MiSTer Linux ships that directory group-writable, and
  sshd ignores the key until it isn't (run 1). A MiSTer Linux update removes the key again.
- The MiSTer's TV in view.
- Seen in run 1, before the server was involved: with no `MiSTer.ini`, MiSTer picks the display's
  native mode from its EDID, and through an AV receiver to a 4K TV that gave no picture; setting
  `video_mode=0` (720p60) fixed it; `doctor` now warns when `MiSTer.ini` sets no `video_mode`. And during long Downloader runs the MiSTer Pi's Ethernet stopped
  receiving (sent packets kept counting, received ones froze, no kernel message) until a power cycle;
  `downloader_threads_limit = 2` in `downloader.ini` avoided it on the next run. If the MiSTer stops
  answering mid-session, check that before blaming a step.
- On the machine that will run the server:

```sh
git clone https://github.com/SDNick484/mcp-server-misterfpga.git && cd mcp-server-misterfpga
python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
pytest -q          # expect: all passed, 1 skipped (no recordings yet)
```

**Recording a result.** When a step confirms an assumption, set its `status` to
`"hardware-verified"` in `assumptions.py` and in README's table. When it contradicts one, set
`"hardware-contradicted"`, put what you saw in `note`, and keep the output. Commit both.

**Tool calls** use `mcp-server-misterfpga call <tool> key=value ...`: the same MCP layer the
model uses, so arguments are validated the same way. Add `-v` to see the protocol traffic.
The costly tools (`return_to_menu`, `load_state`, `set_ini`, `run_update`, `write_nfc_card`) print their
confirmation prompt first: type `yes` to run them. Run `call` in a terminal; with stdin piped it says no.

---

## 1. Zaparoo answers, without a key

```sh
mcp-server-misterfpga check --host <ip> --name "Office" --model "MiSTer Pi"
```

Expect `Zaparoo Core <version>: ok`. That's a WebSocket JSON-RPC session on 7497 with no key or
pairing.

- Confirms **Z-ENDPOINT** (`check -v` shows the frames, and `ping`/`pong` every 20 s),
  **Z-LEGACY**.
- If it says "connection refused": Zaparoo isn't running. If it says the handshake failed, compare
  the API path with Zaparoo's docs.

**Run 1 (2026-12-16, MiSTer Pi, Zaparoo Core 2.25.0):** `check` printed `Zaparoo Core 2.25.0: ok`
from another LAN host with no key, and every later call worked over the same plain `ws://` session:
**Z-LEGACY** verified. `-v` was not used, so the `ping`/`pong` part of **Z-ENDPOINT** was not seen
(partial note in the registry).

## 2. Read-only answers, recorded

```sh
mcp-server-misterfpga doctor --dump tests/fixtures/recorded
pytest tests/test_recorded.py -v
```

Expect doctor's zaparoo lines `ok`, and the replay test passing against your MiSTer's real
answers. Review `tests/fixtures/recorded/*.json` before committing it (it lists your library).

The dump includes one game's `media.meta` (one with cover art, if the first search rows have any), with
folders removed and every property's text replaced by its length. Then check by hand, on a game you have
scraped and one you have marked as a favorite in Zaparoo:

```sh
mcp-server-misterfpga call search_games favorites_only=true
mcp-server-misterfpga call game_details game=<ref> cover=true
```

- Confirms **Z-META**: the tags and description match what Zaparoo's app shows, `cover` names an image type
  (`call` prints only that; ask from Claude to see the picture), and only favorites are listed.
- Confirms part of **Z-LEGACY-CAPS** (search, systems, launchers, readers and mappings answer).

## 3. SSH

```sh
mcp-server-misterfpga check --host <ip> --ssh --ssh-key ~/.ssh/mister_ed25519
```

Compare the fingerprint with `ssh-keyscan <ip> | ssh-keygen -lf -`, then answer `y`. Expect
`SSH login as root: ok (running core: MENU, ...)`.

- Confirms **M-SSH**, **M-CORENAME** (`MENU` while in the menu).
- `call get_status` should now show `core`, `attract_mode` and `free_space_mb`.
- The fingerprints may differ in key type: `check` (asyncssh) negotiated the **RSA** host key on
  run 1, while OpenSSH elsewhere had the Ed25519 one. Compare like with like:
  `ssh-keyscan -t rsa <ip> | ssh-keygen -lf -`.

**Run 1 (2026-12-16, MiSTer Pi):** `ssh-copy-id` alone left the key refused until
`chmod 700 /root/.ssh` (see "Before you start"); then `check --ssh` pinned the RSA host key and
logged in, `running core: MENU`. `get_status` showed `core`, `attract_mode: false` and
`free_space_mb`. **M-SSH** verified with its claim corrected; **M-CORENAME** verified (it also read
`SNES` during step 4).

## 4. Launch, status, back to the menu

```sh
mcp-server-misterfpga call search_games query=<a game you have>
mcp-server-misterfpga call launch game="<ref from the search>"
mcp-server-misterfpga call get_status host=Office
mcp-server-misterfpga call return_to_menu host=Office
```

Expect the game on the TV, and `launch` returning `done` with no warning (so `media.active`
confirmed it). `get_status` should show the game in `now_playing` and its core in `core`. Then
`return_to_menu` should put the MiSTer back in the menu.

- Confirms **Z-MEDIAID** (the ref went through `media.meta`), **Z-RUN-WAITS** (`-v`: the `run`
  reply arrives after the game is up), **Z-STOP-MENU**.
- Also try `call launch game="Office/999999"`: expect "search again" (`media_not_found`).

**Run 1 (2026-12-16, MiSTer Pi):** `search_games` found the game inside a zip on an NFS-mounted
folder (`SNES/NAS/<game>.zip/<game>.sfc`). `launch` by its ref started it (its output wasn't kept);
`get_status` then showed it in `now_playing` with the same ref and `core: SNES`, and a screenshot
showed its title screen: **Z-MEDIAID** verified. A second `launch` while it ran was refused, naming
`return_to_menu` and warning about unsaved progress. `return_to_menu` reported the MiSTer back in the
menu with no warning. Nobody watched the TV, so **Z-RUN-WAITS** and **Z-STOP-MENU** stay unchecked
(partial notes). Not tried: `-v`, and the `Office/999999` refusal.

Explained after the run: `return_to_menu` ran with no confirmation prompt, pasted with seven other
lines and then again typed alone with a game running. The `call` commands came from the host's old
plain-install venv (commit 6a56989), which predates the confirmation for costly tools; the service
itself ran a release with it. Run `call` through `/opt/mcp-server-misterfpga/current/run.sh` on a host
in release mode (README, "Deployed on every merge"). The observations above don't depend on the
confirmation, so they stand. Re-tested the same day from the release, typed alone with the MiSTer in
the menu: `call return_to_menu` asked `Type yes to run it:`, and `n` ended it with "Not confirmed;
nothing was done".

## 5. Games launched from the MiSTer's own menu

Turn on `recents=1` and `log_file_entry=1` if doctor warned about them (step 7 shows how with
`set_ini`, or edit the file). Then launch a game **with the controller, from the MiSTer menu**.
Next, `call get_status` and `call play_history`, and run `call screenshot host=Office` while it's
running.

- Confirms **Z-TRACKS-MENU** (`now_playing` shows that game), **Z-HISTORY** (after you quit it,
  `play_history` lists it), and **Z-NOTIFY**: run `serve -v` in another terminal and watch
  `media.started`/`media.stopped` arrive with the documented fields.
- The screenshot comes back as an image, and the file is in `/media/fat/screenshots`. That
  confirms **Z-SCREENSHOT** and the rest of **Z-LEGACY-CAPS**.

**Run 1 (2026-12-16, MiSTer Pi):** only the screenshot part, and for a game launched through
Zaparoo (step 4), not from the menu. `take_screenshot` returned
`/media/fat/screenshots/SNES/<time>-<game>.png`; the file, fetched separately over SSH, shows the
running game: **Z-SCREENSHOT** verified. `play_history` listed that game with `play_time_s: 526`,
which is not a menu launch, so **Z-HISTORY**, **Z-SESSION-TIMES** and **Z-LEGACY-CAPS** got partial
notes only. Not run: a menu launch, `serve -v`, so **Z-TRACKS-MENU** and **Z-NOTIFY** are untouched.

## 6. Without Zaparoo: the menu over SSH

Launch a game, then stop Zaparoo on the MiSTer (`/media/fat/Scripts/zaparoo.sh -service stop`
over SSH). Within a minute, `call get_status` should list the Zaparoo limitation. Then run
`call return_to_menu host=Office`. Afterwards, restart Zaparoo, or reboot.

- Confirms **M-CMD**: the menu loads from `load_core /media/fat/menu.rbf` on `/dev/MiSTer_cmd`.

## 7. MiSTer.ini

```sh
mcp-server-misterfpga call get_ini host=Office
mcp-server-misterfpga call set_ini host=Office section=SNES key=vscale_mode value=1 dry_run=true
mcp-server-misterfpga call set_ini host=Office section=SNES key=vscale_mode value=1
```

Expect the diff, then `done` with a `backup` path. Load an SNES game: the picture is scaled per
`vscale_mode=1`. Load another core: unchanged. Over SSH, check that `MiSTer.ini.<time>.bak`
exists and that your comments survived.

- Confirms **M-INI-SECTIONS**, **M-INI-KEYS**, **M-INI-APPLY** (the change shows up only after
  the core loads), and **M-INI-RENAME** (no `MiSTer.ini.tmp` left behind; the file is complete).
- Undo it with `value=null`.
- With an alternate selected (put a copy of `MiSTer.ini` at `INI/test.ini` if there is none, and pick
  it in MiSTer's menu): `get_ini` lists it; `set_ini` on `MiSTer.ini` warns, naming the files, and the
  change does nothing when a core loads; `set_ini file=INI/test.ini` does apply. MiSTer's menu lists no
  `.bak` or `.tmp` file. Afterwards select the file you had. Finishes **M-INI-APPLY**.

**Run 1 (2026-12-16, MiSTer Pi):** not the `vscale_mode` test; instead the two settings doctor asked
for, in `[MiSTer]`: `set_ini key=recents value=1 dry_run=true` showed the diff, then `recents` and
`log_file_entry` were set, each with its own `MiSTer.ini.<time>.bak`. Over SSH afterwards: the file
kept its CRLF line endings on all 296 lines and its comments, each write changed exactly one line, and
no `MiSTer.ini.tmp` was left: **M-INI-RENAME** verified; **M-INI-KEYS** and **M-INI-SECTIONS** got
partial notes. `get_ini`, a core section and `M-INI-APPLY`'s core load were not tried.

## 8. Save backups

Set `backup_dir` (any writable folder), then:

```sh
mcp-server-misterfpga call backup_saves host=Office
mcp-server-misterfpga call backup_saves host=Office      # again: everything should be "linked"
```

Expect the first run's `copied` to match the files under `saves/` and `savestates/`, and the
second's `copied` to be 0. Compare a save with the MiSTer's copy (`cmp`).

- Confirms **M-PATHS**.

## 9. Attract mode

Needs MiSTer Super Attract Mode (SAM). Over SSH on the MiSTer, record its version and its processes:

```sh
/media/fat/Scripts/.MiSTer_SAM/samd version     # "not found": a SAM from before 2026-12-08, the script engine
ps -o args | grep -E '[s]amd|[l]oop_core'       # current SAM: "samd daemon", also while it is idle
```

1. **Idle.** With SAM installed and enabled but not showing games (press a button, stay in the menu),
   `call get_status` should show `attract_mode: false`, and `samd status` on the MiSTer
   `"active":false`.
2. **Playing.** Start SAM (Scripts → MiSTer_SAM_on, or let the menu idle). While it cycles games,
   `call get_status` should show `attract_mode: true`, and `samd status` `"active":true`.
3. **Handoff.** While SAM shows a game, press Start on a controller. The game should stay, and
   `attract_mode` should then be `false` with the same game playing. Run it with `serve -v` twice: with
   SAM's default `mute="Yes"` the game should not be loaded again (no new `media.started`), and with
   `mute="Core"` in `MiSTer_SAM.ini` it should be (one new `media.started`).

`attract_mode: null` while SAM is installed is a finding: record what `samd status; echo $?` prints.

- Confirms **S-ACTIVE** (1 and 2, for the engine you have), **S-HANDOFF** (3).

## 10. NFC

With a reader on the MiSTer: `call list_nfc host=Office`. Scan a blank card, then:

```sh
mcp-server-misterfpga call map_nfc_card game="<ref>"
```

Tap the card: the game launches. With a writable reader and a card on it, run
`call write_nfc_card game="<ref>"` and tap that card.

- Confirms **Z-NFC** (the scan showed up in `list_nfc` as `last_card`, normalized; the write
  waited for the card).

## 11. Update All

Only when you want an update anyway:

```sh
mcp-server-misterfpga call run_update host=Office confirm=true
```

Expect Update All on the TV within seconds, and the call returning while it runs.

- Confirms **Z-SCRIPT**, **U-REBOOT** (if it updated Linux or Main, the MiSTer reboots at the end).

## 12. The second MiSTer (the SuperStation One)

First record its Zaparoo version (`check` prints it, and `doctor` has a `version` line). The first
SuperStation One seen (2026-12-22) ran 2.6.2, below the 2.21.0 this server needs. If it still does, run
`doctor` and `call get_status`, confirm that what they leave out matches what fails (**Z-VERSIONS**), then
run Update All on it. If it has a Core below 2.25.0 on firmware 20261203 or later, launch an NES or SNES
game and look at the screen before updating: a core with no game confirms **Z-SLOT**.

Then repeat steps 1 to 4 and 7 with `--name "Family Room" --model "SuperStation One"`. Then, with both
configured, run `call search_games query=<a game on both>`. It should come back twice, with two
refs. `call launch system=SNES` without `host` should be refused, naming both.

- Confirms **H-SS1**.
- Compare the SSH host keys of the two MiSTers, by type: run
  `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on each (over SSH or on the console), and the
  same for `ssh_host_rsa_key.pub`; also note the files' dates and comments (run 1's MiSTer Pi had
  2016-12-31 and `root@de10-nano`). What the result means for DESIGN §8:
  - **Identical fingerprints**: the host keys ship in the public image, so they are the same on every
    MiSTer. Pinning then only catches the wrong device answering at an address, not deliberate
    impersonation on the LAN. Record it, and leave the design question (unique host keys per MiSTer) to
    issue #27.
  - **Different fingerprints**: the keys are per device after all (generated on first boot or by the
    image's maker). Pinning is worth more than DESIGN §8 says; correct that paragraph and README's note.
  - Same on the Ed25519 key but different on RSA, or the reverse: record which; pin the type `check`
    shows and say so in §8.

## 13. Play tracking in Home Assistant

With the `track` service running (README, "Play tracking in Home Assistant"), check Home Assistant's
MQTT integration: one device per MiSTer, e.g. *Office MiSTer Pi*, with the entities listed there.

1. Launch a game from the MiSTer's menu. *Activity* turns `playing`, *Now playing* shows it, and the
   *Game session* entity fires `session_start`.
2. Play past `MISTERFPGA_MIN_SESSION_SECONDS`, then quit. *Last played* shows it with a length close
   to what you played, and `session_end` fires.
3. Stop the service (`rc-service mcp-server-misterfpga-track stop`), play and quit another game,
   start it again. Within seconds that game becomes *Last played* and a `session_end` fires for it,
   once. Restart the service again: nothing new fires (it isn't logged twice).
4. While a game runs, restart the service: *Now playing* stays on the game and no second
   `session_start` fires.
5. If the MiSTer has background audio (Zaparoo's music or internet radio): start it in the menu.
   *Activity* stays `menu`. Then play a game past the minimum with the audio running, changing track
   once, and quit: one `session_start`, one `session_end`, with the whole length. Repeat with the
   service stopped (as in step 3): it is caught up once, and `call play_history` shows whether the
   game came out as several rows.

- Step 5 checks **Z-NOTIFY**'s `slot` and **Z-BG-HISTORY**.
- Steps 3 and 4 confirm **Z-SESSION-TIMES** (the live session and the history entry are recognized as
  one) and, again, **Z-HISTORY**. Turn the MiSTer off: its entities go unavailable and *Activity*
  reads `off`.

## 14. Return to the menu with a launcher in place of the menu

Only on a MiSTer whose menu is replaced by a third-party launcher. Call the tools from Claude Code
through the MCP server, not with `call`, so the confirmation is the one a client shows. Start a game
from the launcher, call `mister_get_status` (record `core` and `now_playing`), then call
`mister_return_to_menu`. Record:

- whether a confirmation prompt appeared;
- which way returned to the menu (the `detail` and `warnings`), and how long it took;
- whether the launcher came back on the TV, and `core` from another `mister_get_status`;
- whether Zaparoo's log has a `stop` request.

Do this for one game Zaparoo reports in `now_playing` and one it doesn't, if you can find both. If
the call doesn't return, look in the server's log for an `Authorization:` line for
`mister_return_to_menu`: with no `confirmed` line, the tool never ran.

- Confirms **Z-STOP-MENU** (if `stop` alone did it) and **M-CMD** (if the menu command did).

## 15. Launch while a script runs

With SSH set up. On the MiSTer's console or over SSH, make a harmless script:

```sh
printf '#!/bin/bash\nsleep 60\necho finished > /tmp/sleep_test.done\n' > /media/fat/Scripts/sleep_test.sh
```

Start it from the MiSTer's Scripts menu, and within its 60 seconds run:

```sh
ssh root@<ip> 'ps -o args | grep tmp/script'
mcp-server-misterfpga call launch host=Office game="<ref>"
```

`ps` should show a line with `/tmp/script` as its own word, and `launch` should refuse, saying a
script is running. The script should carry on: after a minute `/tmp/sleep_test.done` exists. Launch
again once it has finished (leave the "Press any key" screen first): it should go ahead. Then remove
both files.

- Confirms **S-SCRIPT**. Record the `ps` line.

## 16. Kiosk mode turns this server away

With the server connected (an MCP client that stays open, or the Alpine service: `call` starts a new
server each time, so it can't show the recovery). On the MiSTer, turn kiosk mode on in the Zaparoo app
(Settings, Kiosk mode). Then run, from the server's machine:

```sh
mcp-server-misterfpga check --host <ip>
mcp-server-misterfpga doctor --host Office
mcp-server-misterfpga call get_status host=Office
```

and ask the connected client for `mister_get_status`. Record the sentences: each should name kiosk mode
and encryption and error -32002, and never "is this Zaparoo Core?". Then turn kiosk mode off at the
MiSTer. Within a few seconds the connected client's `mister_get_status` should show Zaparoo connected
again, with nothing restarted. With it off, `doctor`'s `access` line should read `legacy` with
`screenshot` among the capabilities; record it.

- Confirms **Z-REFUSED** (the kiosk mode path) and, again, **Z-LEGACY** and **Z-LEGACY-CAPS**. The API
  key's 401 is not tried here.

## 17. Save and load a state

Needs someone watching the TV, and Zaparoo Core 2.21.0 or later. Use a game with nothing you want to keep in
save-state slot 4: the save replaces it. Launch an SNES or GBA game, get past its title screen, then run:

```sh
mcp-server-misterfpga call get_status host=Office       # record now_playing.controls
mcp-server-misterfpga call save_state host=Office slot=4
```

Record what the TV showed (Main's source says "Saving the state") and whether
`/media/fat/savestates/<core>/` has a new file. Play on until the picture is clearly different, then run:

```sh
mcp-server-misterfpga call load_state host=Office slot=4
```

Record what the TV showed, and whether the game went back to the saved spot. Then:

1. Repeat both with a game started from the MiSTer's own menu.
2. In a Genesis game (a core without save states), record `controls` (Zaparoo's source says `save_state` is listed
   all the same) and call `save_state slot=4`: it should be refused, saying the core has no save states.
3. Record whether any game lists `save_ram`. If one does, save inside the game, call `save_state` with no `slot`, and
   record what the TV showed and whether the file in `/media/fat/saves/<core>/` changed.
4. With attract mode running, call `save_state slot=4`: it should be refused, and the demo should go on.

- Confirms **Z-CONTROL**.
