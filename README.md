# mcp-server-misterfpga

An [MCP](https://modelcontextprotocol.io) server for [MiSTer FPGA](https://github.com/MiSTer-devel)
devices: find and launch games, see what's being played and what's been played most, take
screenshots, make NFC cards, change `MiSTer.ini` settings (globally or per core), back up saves,
and start Update All, from Claude Code, Claude Desktop or, through a Cloudflare Tunnel, the Claude apps
anywhere. It talks to each MiSTer through
[Zaparoo Core](https://zaparoo.org)'s API and, for what Zaparoo doesn't cover, SSH. One server
drives several MiSTers, and a companion service publishes what each one plays to Home
Assistant over MQTT ([Play tracking](#play-tracking-in-home-assistant)).

A sibling of [mcp-server-harmony](https://github.com/SDNick484/mcp-server-harmony),
[mcp-server-sofabaton](https://github.com/SDNick484/mcp-server-sofabaton),
[mcp-server-webos](https://github.com/SDNick484/mcp-server-webos) and
[mcp-server-batocera](https://github.com/SDNick484/mcp-server-batocera), with the same
conventions, and sharing code with them through
[mcp-server-shared](https://github.com/SDNick484/mcp-server-shared).
[docs/DESIGN.md](https://github.com/SDNick484/mcp-server-misterfpga/blob/main/docs/DESIGN.md) is the design, the research behind it, and the decisions.

**Status:** one partial run on a real MiSTer Pi (2026-12-16): Zaparoo access without a key, search,
launch by ref, status, screenshots, `set_ini` and SSH work; six assumptions are verified on hardware and
the rest are still simulator-only ([table](#what-has-been-confirmed-on-hardware)).
[HARDWARE_VALIDATION.md](https://github.com/SDNick484/mcp-server-misterfpga/blob/main/HARDWARE_VALIDATION.md)
is the checklist, with what each step has seen so far.

## Set up your MiSTer

### 1. Zaparoo Core

**Use Zaparoo Core 2.21.0 or later, and 2.25.0 or later on MiSTer firmware 20261203 or later.** On an
older Core the server still does what it can (NFC reading, MiSTer.ini, and backups among it), leaves the
rest out of `get_status`'s capabilities, and says what to update (2.20.0 lacks only the save states);
`doctor` fails below 2.20.0, where games can't be launched, and warns
below 2.25.0, where some games may open their core without loading (`Z-VERSIONS`, `Z-SLOT` below). Running
**Update All** on the MiSTer updates it.

Zaparoo isn't on a MiSTer by default. From Zaparoo's
[MiSTer page](https://zaparoo.org/docs/platforms/mister/):

1. Run **Update All**. During its countdown, press UP to open its settings, turn on **Zaparoo**
   under **Tools & Scripts**, choose **SAVE**, and let it run.
2. On the MiSTer, open **Scripts → zaparoo** and accept the prompt to start it as a service at
   boot.
3. From another machine, open `http://<mister-ip>:7497/app/`: that's Zaparoo's web UI. Let it
   build its media database (that's what `search_games` searches).
4. For accurate tracking of games launched from the MiSTer's own menu, Zaparoo asks for
   `recents=1` and `log_file_entry=1` in `[MiSTer]` of `MiSTer.ini`. Once SSH works (below),
   `set_ini` can do it; `doctor` tells you when they're off. `doctor` also notes when `[MiSTer]` sets
   no `video_mode` (or there's no `MiSTer.ini`): MiSTer then picks the display's EDID mode, which gave
   no picture through an AV receiver to a 4K TV once. It's a hint, a warning that doesn't fail `doctor`.

This server talks to Zaparoo without a key or pairing: on MiSTer, Zaparoo admits unauthenticated
clients from the LAN (`Z-LEGACY` below). Don't configure a Zaparoo API key for it: once any key is
configured, Zaparoo refuses every client without one, the Zaparoo phone app included.

**Three Zaparoo settings turn this server away** (`Z-REFUSED`), because it sends no key and can't pair
([DESIGN §1.4](https://github.com/SDNick484/mcp-server-misterfpga/blob/main/docs/DESIGN.md)).
`get_status`, `check`, `doctor`, and the failing tool say which, and the server keeps reconnecting, so it
recovers on its own once the setting is off:

| Zaparoo setting | What you see | Fix, on the MiSTer |
| --- | --- | --- |
| Kiosk mode (Zaparoo 2.23.0 and later) | error -32002 | Zaparoo's Settings, Kiosk mode, Turn off |
| Encryption | error -32002 (the same answer as kiosk mode) | set encryption off in Zaparoo's settings |
| An API key | HTTP 401 | remove `api_keys` from Zaparoo's `auth.toml` |

`doctor` also prints the access and capabilities Zaparoo granted; on a normal MiSTer that is `legacy`
with `screenshot` among them.

### 2. SSH (for MiSTer.ini, save backups, attract-mode detection and the running core)

MiSTer's root password is `1`. Give it a key once, from the machine this server runs on:

```sh
ssh-keygen -t ed25519 -N "" -f ~/.ssh/mister_ed25519
ssh-copy-id -i ~/.ssh/mister_ed25519.pub root@<mister-ip>
ssh root@<mister-ip> 'chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys'
```

The `chmod` matters: MiSTer Linux ships `/root/.ssh` group-writable, and sshd ignores the key until it
isn't.

**After a MiSTer Linux update, SSH stops working** until you put the key back: the update removes
`authorized_keys` and makes `/root/.ssh` group-writable again (issue #27). Everything that needs SSH
fails (MiSTer.ini, save backups, the running core, attract mode), and so do launches and updates, which first check
that nothing is running. The other Zaparoo-only tools keep working.
`get_status` lists it under that MiSTer's `limitations` (and `doctor` shows it under `ssh`) as "refused the
SSH key". Fix it by repeating the two commands above (`ssh-copy-id`, then the `chmod`). The pinned host key
survives an update, so no new `check` is needed.

SSH is optional per MiSTer; without it, `get_status` lists what's unavailable. The running core is read over
SSH, so without it a launch or an update can only ask Zaparoo whether a game is running, and its result says so.

### 3. Tell the server about it

```sh
mcp-server-misterfpga check --host <mister-ip> --name "Family Room" --model "SuperStation One" \
    --ssh --ssh-key ~/.ssh/mister_ed25519
```

`check` confirms Zaparoo answers, shows the MiSTer's SSH host key fingerprint with its key type and
**pins** it once you say yes, tests the login, and saves the MiSTer to `config.json`. Name MiSTers by where they
are; `--model` says what each one is (a MiSTer Pi, a SuperStation One, a DE10-Nano), because
nothing on the network says so reliably. A MiSTer has a host key of each type (RSA, Ed25519, and so on), each with its own fingerprint, and the
server's SSH library may negotiate a different one from your `ssh`. To check what `check` showed, ask for
the same type it printed, which it also prints with the type filled in:

```sh
ssh-keyscan -t rsa <mister-ip> | ssh-keygen -lf -       # or: -t ed25519, -t ecdsa
```

Pinning catches the wrong device answering at an address. It does not stop someone on your LAN who
deliberately impersonates a MiSTer: the host keys on a stock MiSTer very likely come with the public Linux
image and are the same on every MiSTer (seen on one device so far; DESIGN §8, issue #27). A stock MiSTer
also accepts root with the password `1` over SSH and FTP, so keep it on a network you trust.

Then:

```sh
mcp-server-misterfpga doctor
```

## Install

```sh
python -m venv ~/.venvs/misterfpga && . ~/.venvs/misterfpga/bin/activate
pip install mcp-server-misterfpga
```

From source instead (for the newest code, or to run the tests):

```sh
git clone https://github.com/SDNick484/mcp-server-misterfpga.git && cd mcp-server-misterfpga
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]" && pytest
```

Python 3.11 or newer. Every compiled dependency ships a musl wheel, so Alpine needs no compiler.

## Use it from Claude

```sh
claude mcp add misterfpga -- /path/to/.venv/bin/mcp-server-misterfpga     # Claude Code, stdio
```

For Claude Desktop, add it to `claude_desktop_config.json` under `mcpServers` with the same
command. To use it from claude.ai or the mobile app too, run it as a service and add it as a connector
(see [Remote access](#remote-access-stdio-or-http-behind-cloudflare-access)).

### Tools

All tools are prefixed with `mister_` to eliminate namespace collisions when multiple MCP servers run concurrently in an agent's context. CLI commands support shorthand (e.g., `mcp-server-misterfpga call search_games query=gunstar` or `call status`).

| Tool | Does | Annotations |
| --- | --- | --- |
| `mister_get_status` | each MiSTer: model, what's playing, running core, attract mode, library size, free space, capabilities and limitations | read-only |
| `mister_list_systems` | systems each MiSTer has games for, with game counts and the core that runs each; `include_empty` adds bare cores with no games, and `hidden` counts what was left out | read-only |
| `mister_search_games` | find games by name, optionally in one system; each result has a `ref`; `favorites_only` keeps those marked as favorites in Zaparoo | read-only |
| `mister_game_details` | what a `ref` is: genre, year, players, description, and more, as scraped by Zaparoo; `cover` adds the box art as an image | read-only |
| `mister_play_history` | recently played, or most played by total time, from Zaparoo's own records | read-only |
| `mister_get_ini` | `MiSTer.ini` (or an alternate) parsed into sections, as MiSTer reads it | read-only |
| `mister_list_nfc` | NFC readers, card mappings, the last card scanned | read-only |
| `mister_launch` | a game by `ref`, or a system's core with no game; confirmed running; refuses while anything runs, a script such as Update All included | idempotent |
| `mister_return_to_menu` | end what's running (unsaved progress is lost); Zaparoo's `stop`, then the menu command over SSH if that isn't confirmed | destructive |
| `mister_save_state` | press the running game's save-state key for `slot` 1 to 4, replacing what the slot holds; with no `slot`, writes only the in-game save where the game lists `save_ram`, else uses slot 1 | destructive |
| `mister_load_state` | press the running game's load-state key for `slot` 1 to 4 (progress since that state is lost) | destructive |
| `mister_take_screenshot` | what the MiSTer shows, as an image | — |
| `mister_set_ini` | one `MiSTer.ini` key, global or per core, with a backup first; `dry_run` shows the diff; warns when there are alternate INI files | idempotent |
| `mister_backup_saves` | saves and save states into a dated snapshot in your backup folder (rate-limited) | idempotent |
| `mister_run_update` | start Update All on the MiSTer's screen (it may reboot); needs `host` and `confirm` | destructive |
| `mister_write_nfc_card` | write a game onto the card on the reader (overwrites the card) | destructive |
| `mister_map_nfc_card` | make a card's UID launch a game, without writing to it | idempotent |

A **ref** is `<MiSTer>/<id>`, e.g. `Family Room/4812`: the same game on two MiSTers has two
refs, and the ref decides which TV it launches on. Actions return
`{"host", "outcome": "done" | "unchanged" | "dry_run", "detail", "warnings"}`; failures are tool
errors that say what to do ("Family Room is running Super Metroid. Call return_to_menu ...",
"Which MiSTer should open the core? Pass host: Office, Family Room.").

**Save states are sent, not confirmed.** `now_playing.controls` in `mister_get_status` lists what the running
game can be asked for: `save_state`, `load_state`, and `save_ram` (which also needs Zaparoo's build of MiSTer's
main binary, and Zaparoo 2.22.0). Zaparoo lists the first two for every core and refuses when the core has no save
states. Otherwise it reports only that the key was pressed, so these two tools answer `outcome: "sent"`, never
`"done"`: check the TV before ending the game.

**Costly tools ask a person first.** `mister_return_to_menu`, `mister_load_state`, `mister_set_ini`,
`mister_run_update` and `mister_write_nfc_card` are a chore to undo (lost progress, a rewritten config, an update
that may reboot, an
overwritten card), so each call shows the person a confirmation prompt and runs only on an explicit yes. Only
an app that can show the prompt can run them, today the Claude Code CLI; elsewhere they are refused and
nothing is done. `mcp-server-misterfpga call` asks on the terminal. Every tool has a tier (read, everyday or
costly; `@tier` in `server.py`), and an automated caller is limited to the tiers in `MCP_AUTOMATION_TIERS`
(see [Remote access](#remote-access-stdio-or-http-behind-cloudflare-access)), never costly ones.

Resource `misterfpga://ini-keys`: every key `set_ini` accepts, with type and range, and the
refused ones with the reason. Prompt `make_nfc_cards`: one card at a time, for a list of games.

### What the model can't do

- **No paths, no ZapScript, no shell.** Games launch by `ref`; the server asks Zaparoo for that
  game's own launch script. A system launch is built from a validated system id. SSH runs six
  fixed commands, nothing else.
- **SFTP stays in its lane:** reads of the INI files (`MiSTer*.ini` in the card's root, `*.ini` directly
  in `INI/`) and `saves/`, `savestates/`; writes of an INI file (with a backup); deletes of this server's
  own old INI backups only. In `INI/` it accepts names of letters, digits, spaces, and `_ - . ( ) +` that
  don't start with a dot (50 characters before `.ini`); MiSTer takes more, and those files aren't listed.
- **Alternate INI files:** MiSTer can run on `MiSTer.ini` or an alternate, and which one is selected can't
  be read without widening the command list. So when there is more than one, `set_ini` names them in a
  warning and doesn't promise the change takes effect.
- **No Zaparoo settings, profiles, playtime limits, device power or Zaparoo updates:** the
  methods it may send are an allow-list, pinned by a test. The one `clients.*` method on it,
  `clients.current`, only reads what this server was granted.
- **No pairing, API key, or turning kiosk mode off:** while Zaparoo requires one, nothing that goes
  through it works.
- **`set_ini` refuses** `main` (another Main binary), `bootcore`, `shared_folder` and `debug`,
  plus array keys (`player_1_controller`, ...); values are checked against MiSTer's own table.
- **No marking favorites, free-form tag filters, or scraping.** Those are done in Zaparoo's own app. Scraped
  descriptions and tags come from the internet and from file names, so they are cut to a length and passed
  on as data, not instructions.
- **Three game controls, no other key press.** Of the actions Zaparoo can send to a running core, only
  `save_state`, `load_state`, and `save_ram` are used, and the model picks only a slot from 1 to 4: no reset, cheats,
  or free-form action. Nothing is sent while attract mode plays, so a demo can't replace your own state.
- **Never guess a MiSTer.** An action that could mean either MiSTer is refused, naming both.
- **Never replace a running game.** `launch` and `run_update` refuse, also when what is running can't be read
  (SSH is set up but fails); ending a game is its own call. `launch` also refuses while a script such as Update All
  is running, because the script may reboot the MiSTer (seeing it needs SSH; without it, the result says so).
- Rate limits per MiSTer: launches and returns to the menu (4, then 1 per 15 s), screenshots,
  cover art, save-state keys (6, then 1 per 10 s), INI writes, NFC, and Update All (once an hour).

### Dry run

`serve --dry-run` (or `MISTERFPGA_DRY_RUN=1`) reads the MiSTers but changes nothing: every action
returns `outcome: "dry_run"` with what it would do. `set_ini` and `backup_saves` also take a
per-call `dry_run`.

## config.json

`~/.config/mcp-server-misterfpga/config.json` (or `$MISTERFPGA_CONFIG_DIR`); `check` writes it.

```json
{
  "hosts": [
    {"host": "192.168.1.70", "name": "Office", "model": "MiSTer Pi",
     "ssh": {"key": "~/.ssh/mister_ed25519", "host_key": "ssh-ed25519 AAAA..."}},
    {"host": "192.168.1.71", "name": "Family Room", "model": "SuperStation One",
     "manufacturer": "Retro Remake"}
  ],
  "backup_dir": "/mnt/backups/mister-saves",
  "backup_keep": 30
}
```

- `ssh`: `key` (no passwords are stored), `host_key` (pinned by `check --ssh`; a host without one
  is never connected to), optional `user` (root) and `port` (22).
- `zaparoo_port`: 7497 unless you changed Zaparoo's `api_port`.
- `backup_dir` (or `$MISTERFPGA_BACKUP_DIR`) has **no default**: any folder this server can
  write to (a local disk, NFS, SMB, an OpenMediaVault share mounted into the LXC). Until it's set,
  `backup_saves` says how to set it.
- `MISTERFPGA_HOSTS` (comma-separated addresses) replaces the list, keeping names from the file.

## Backups

`backup_saves` reads `/media/fat/saves` and `/media/fat/savestates` over SFTP into
`<backup_dir>/<host>/<date_time>/`. Files unchanged since the last snapshot (same size and
modification time) are hard-linked to it, as `rsync --link-dest` does: every snapshot is
complete on its own, and only changes cost space. A snapshot is written as `.partial` and renamed
when complete. The newest `backup_keep` (30) are kept. The MiSTer is only read.

## Play tracking in Home Assistant

`mcp-server-misterfpga track` publishes what each MiSTer plays to Home Assistant over MQTT, with
the same entities and payloads as
[mcp-server-batocera](https://github.com/SDNick484/mcp-server-batocera)'s playtracker, so one
automation or dashboard card covers the arcade and both MiSTers. It runs as a second service next
to the MCP server, not on the MiSTer: Zaparoo already pushes `media.started` / `media.stopped`
over the network, so nothing goes on the SD card and a reflash can't lose it. It covers games
launched any way: from the MiSTer's menu, an NFC card, the Zaparoo app, or `launch`.

### What gets logged

- A **session** is a game from start to quit. Sessions under `MISTERFPGA_MIN_SESSION_SECONDS`
  (default 60) aren't logged.
- **Background audio isn't a session.** Music or internet radio that Zaparoo plays behind a game,
  or in the menu, never starts, ends, or replaces one.
- **Missed sessions are caught up.** If the tracker or a MiSTer's connection was down, it reads
  Zaparoo's own play history on reconnect and publishes what it missed, back to the last session it
  published (kept in `/var/lib/mcp-server-misterfpga/track-state.json`). The very first run starts
  from now instead of replaying all of Zaparoo's history.
- A session's `started` comes from the MiSTer, and its length from Zaparoo's own count, so they
  agree with `play_history`.
- **Not yet: attract mode.** MiSTer Super Attract Mode's demo games are real launches, so until
  attract detection lands they're logged like any other session over the minimum length.

### Install

1. In Home Assistant, create a user for it (*Settings > People > Users*, e.g. `misterfpga`). The
   Mosquitto add-on accepts Home Assistant users.
2. In `/etc/mcp-server-misterfpga/env` (see [Service and Cloudflare](#service-and-cloudflare)), set
   `MISTERFPGA_MQTT_HOST`, `_USER` and `_PASSWORD`. The file is readable by the service user only.
3. Start it: `rc-update add mcp-server-misterfpga-track default && rc-service mcp-server-misterfpga-track start`.
   It logs to `/var/log/mcp-server-misterfpga/track.log`.

A device per MiSTer appears in Home Assistant under MQTT, named from its name and model: *Office
MiSTer Pi*, *Family Room SuperStation One*.

### Entities

For a MiSTer named Office with model MiSTer Pi (check the device page for the exact IDs):

| Entity | State | Attributes |
| --- | --- | --- |
| `sensor.office_mister_pi_now_playing` | game name, or `Idle` | system, rom, started, source, host, device |
| `binary_sensor.office_mister_pi_playing` | on while a game runs | |
| `sensor.office_mister_pi_now_playing_system` | system id (`SNES`) | |
| `sensor.office_mister_pi_last_played` | last game logged | system, rom, started, ended, duration_s, host, device |
| `sensor.office_mister_pi_last_session_length` | minutes | |
| `event.office_mister_pi_game_session` | `session_start`, `session_end` | game, system, rom, source, started (+ ended, duration_s at the end), host, device |
| `sensor.office_mister_pi_activity` | `menu`, `playing`, `off` | |
| availability | `misterfpga/<mister>/status` and `misterfpga/_tracker/status` | |

**For automations** (lights when a game starts), use *Activity*. It follows only the tracker, so
when a MiSTer is switched off it reads `off` rather than *unavailable*. `menu` means no game is
running; a core opened without a game (say, ao486) also reads `menu`. The other entities go
*unavailable* when either the MiSTer or the tracker is gone, so a stale "playing" never shows.

Topics are `misterfpga/<mister>/now_playing` (retained), `last_session` (retained), `session`
(events), `activity` (retained) and `status`, where `<mister>` is the name in lower case
(`family_room`). Unlike Batocera's script, the tracker keeps its broker connection open, so its MQTT
last will marks everything unavailable if it dies. There's no equivalent of Batocera's *Cabinet*
event: Zaparoo has no power events, and a MiSTer rebooting looks the same as one switched off.

If the broker is unreachable (Home Assistant restarting, say), the latest state of each entity is
sent when it's back, along with logged sessions; a `session_start` that would arrive late is
dropped, so its automation doesn't fire at the wrong time (Batocera's rule).

Daily play time on one MiSTer:

```yaml
sensor:
  - platform: history_stats
    name: Office MiSTer play time today
    entity_id: binary_sensor.office_mister_pi_playing
    state: "on"
    type: time
    start: "{{ today_at() }}"
    end: "{{ now() }}"
```

## Remote access: stdio, or HTTP behind Cloudflare Access

There are two ways to run it:

- **stdio**: Claude Code or Claude Desktop launches it on a machine on your LAN.
- **`serve --http`**: Streamable HTTP on `127.0.0.1:8716/misterfpga/mcp`, as a long-lived service (see
  [Service and Cloudflare](#service-and-cloudflare)). Published through a Cloudflare Tunnel with Cloudflare
  Access in front, it's one URL you add as a connector in Claude Code, Claude Desktop and the mobile app,
  the same way as its siblings (Onkyo, Shield TV, Harmony, Sofabaton, webOS, Batocera).

The HTTP transport is `remote.py`, shared byte for byte with those siblings through
[mcp-server-shared](https://github.com/SDNick484/mcp-server-shared). What sits behind it is more powerful
than a TV remote: this server can start an update that **reboots a MiSTer**, and its SSH key is **root** on
them. Zaparoo, on MiSTer, has no authentication either. So the server is the gate, and it doesn't rely on
Cloudflare's edge alone:

- **With Access configured, every request needs a valid Access assertion**, checked here: signature
  (Access's published keys), the application's audience tag, issuer, expiry, and `MCP_ALLOWED_EMAILS` if
  set. Anything else gets a plain 403, so a request that reaches the port from the LAN, around the tunnel,
  is refused too. **Set `MCP_ALLOWED_EMAILS`** to yourself: it keeps that control yours even if the Access
  policy is later widened for another app.
- **Without Access, it serves only the machine it runs on.** It won't listen on anything but loopback,
  won't start with a `--public-host`, and answers 403 to anything a tunnel or proxy forwarded.
  `--insecure-no-auth` turns that off for a short trusted-LAN test; **never run the service with it**: it
  would give anything that can reach the port reboot-capable, root-over-SSH control of your MiSTers. Its
  Host and Origin checks block DNS-rebinding from a browser, not a direct request.
- **Never expose Zaparoo (7497) or SSH (22) themselves.** Only this server's port goes through the tunnel.
- The [limits below](#what-the-model-cant-do) are in the tools, not the transport. `run_update` still needs
  `host` and `confirm`, and is rate-limited to once an hour per MiSTer.
- **Who may do what** (shared `remote.py`): a person (an Access login with an email) may use every tool,
  confirming each costly one; so may this machine (stdio, or HTTP without Access). An **Access service
  token is refused (403) unless its client ID is in `MCP_ALLOWED_SERVICE_TOKENS`**, and then may use only
  the tiers in `MCP_AUTOMATION_TIERS` (default `read,power-off`; this server has no power-off tools, so
  that is the read tools; add `everyday` for launches and the like). Costly tools are never open to it.

### Service and Cloudflare

`deploy/alpine/` installs it as an OpenRC service on an always-on Alpine machine on the MiSTers' LAN (a
Proxmox LXC, for example), in the siblings' `deploy/alpine/` layout so they can share a container: owned
by its own user `mcp-mister`, with the SSH key and `config.json` in `/var/lib/mcp-server-misterfpga`
(0700), and the HTTP and Access settings in `/etc/mcp-server-misterfpga/env`:

```sh
sh deploy/alpine/install.sh        # prints the next steps: key, ssh-copy-id, check, doctor, start
```

The service runs `/opt/mcp-server-misterfpga/run.sh` (`serve --http`) under `supervise-daemon` (restarted
if it exits) as `mcp-mister`, logging to `/var/log/mcp-server-misterfpga/server.log`. Its settings are the
`MCP_HTTP_*`, `MCP_PUBLIC_HOSTS`, `CF_ACCESS_*` and `MCP_ALLOWED_*` lines in the env file:

| Flag | Variable | Default |
| --- | --- | --- |
| `--bind` | `MCP_HTTP_BIND` | `127.0.0.1` |
| `--port` | `MCP_HTTP_PORT` | `8716` (the siblings use 8711 to 8715, Batocera 8717, Pixelcade 8718) |
| `--path` | `MCP_HTTP_PATH` | `/misterfpga/mcp` |
| `--public-host` | `MCP_PUBLIC_HOSTS` | none: only loopback Host headers pass |
| | `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD` | none: serves only this machine |
| | `MCP_ALLOWED_EMAILS` | anyone Access lets in (set it) |
| | `MCP_ALLOWED_SERVICE_TOKENS` | none: every Access service token gets 403 (comma-separated client IDs, e.g. `token-1.access`) |
| | `MCP_AUTOMATION_TIERS` | `read,power-off`: what an admitted service token may use (may add `everyday`; never `costly`) |

To use it as a connector, with cloudflared running on the same machine (keep the `127.0.0.1` bind):

1. **Tunnel route:** a public hostname, say `mcp.example.com`, path `misterfpga/*`, to
   `http://localhost:8716`. Several servers can share the hostname, one path each.
2. **Access application** (self-hosted) covering that hostname and path, with a policy for who may use it
   and Managed OAuth turned on, so Claude's connector can sign in through Access. Note its AUD tag.
3. **The env file:** `MCP_PUBLIC_HOSTS=mcp.example.com`, `CF_ACCESS_TEAM_DOMAIN=<team>.cloudflareaccess.com`,
   `CF_ACCESS_AUD=<the AUD tag>`, `MCP_ALLOWED_EMAILS=<you>`, then `rc-service mcp-server-misterfpga restart`.
4. **The connector:** `https://mcp.example.com/misterfpga/mcp`.

`GET /healthz` and `GET /misterfpga/mcp/healthz` (the one a tunnel that routes only `misterfpga/*`
reaches) answer without auth, for monitoring, with the commit the install script stamped (`"commit"`,
`"repo"`; from `/opt/mcp-server-misterfpga/COMMIT`). Details are in `src/misterfpga_mcp/remote.py`. CI runs
`deploy/alpine/smoke-test.sh` in a stock `python:3.12-alpine` container: install, the test suite on musl,
the OpenRC service as its user, an MCP call over HTTP against the simulator, and the Access settings from
the env file turning the Access check on.

#### Deployed on every merge (optional)

`deploy/app.toml` is the manifest for [ha-deploy](https://github.com/SDNick484/ha-deploy)'s release
mode, which deploys every merge to `main` whose checks passed and puts the previous release back if
the new one does not come up reporting its commit on `/healthz`. It covers both services, the MCP
server and the play tracker, and restarts both on every deploy, so the tracker needs its settings
(`MISTERFPGA_MQTT_*`, and a MiSTer in `config.json`) on a host that deploys this way, or it exits at
start. It builds each commit as an unprivileged user with `deploy/release/build.sh` (a venv and
`run.sh`, nothing else), installs it as `/opt/mcp-server-misterfpga/releases/<sha>`, and points
`/opt/mcp-server-misterfpga/current` at it. The OpenRC scripts use `current` when it exists and the
plain install otherwise, so one host can move from `install.sh` to release mode without a reinstall:
the settings in `/etc/mcp-server-misterfpga/env` and the files in `/var/lib/mcp-server-misterfpga` are
never touched. On the deploy host, once:

```sh
# as root, after `sh deploy/alpine/install.sh` has been run at some point (user, settings, services)
vim /etc/ha-deploy/projects.conf      # this server's line: mode=release repo=... user=mcp-mister service=mcp-server-misterfpga,mcp-server-misterfpga-track health=...
rc-service ha-deploy reload
su -s /bin/sh deploy -c 'git -C /srv/mcp/mcp-server-misterfpga pull --ff-only'
su -s /bin/sh deploy -c 'ha-deploy adopt mcp-misterfpga --sha "$(git -C /srv/mcp/mcp-server-misterfpga rev-parse HEAD)"'
rc-update add mcp-server-misterfpga default
```

From then on, run `check`, `doctor` and `call` by hand through the release too, as the service does:
`su -s /bin/sh mcp-mister -c '/opt/mcp-server-misterfpga/current/run.sh doctor'`. The plain install's
`/opt/mcp-server-misterfpga/venv` stays behind as the fallback, at whatever `install.sh` last put there,
and deploys never update it: a command run from it is older code than the service, and may lack
checks the service has (the confirmation for costly tools, for one). Once a release runs, you can remove
the plain install's `venv` and `run.sh` from `/opt/mcp-server-misterfpga` (never `releases` or
`current`): without them, a host that loses `current` fails to start instead of running that old code.

`doctor`, `call` and `--version` now say which build answers: `doctor` starts with an `install` line (version
and commit, or "commit unknown"), `--version` adds the commit when the `COMMIT` file names one
(`mcp-server-misterfpga 0.1.0 (abc1234)`), and when the command runs from the plain install's `venv` beside a
`current` release, `doctor` warns (with the fix) and `call` prints the same warning on stderr, before the call
runs and without touching its JSON on stdout. `serve` and `track` do not warn: the init scripts already pick the release.

The CI `release` job (`deploy/release/rehearse.sh`) runs that adoption with the real deployer in an
`alpine:3.24` container, then a deploy of a second commit, and a deploy of a commit that cannot start,
which must end with the previous release running again, both services included.

### In a container (optional)

`deploy/docker/Dockerfile` builds a non-root image (user 10001) with `config.json`, the SSH key it points to,
`track-state.json` and the save backups in the `/data` volume (`MISTERFPGA_CONFIG_DIR=/data`,
`MISTERFPGA_BACKUP_DIR=/data/backups`):

```sh
docker build -f deploy/docker/Dockerfile -t mcp-server-misterfpga .
docker run --rm -it -v misterfpga-data:/data mcp-server-misterfpga check --host <mister ip> \
  --ssh --ssh-key /data/mister_ed25519                                     # once per MiSTer, key copied into /data first
docker run -d --name misterfpga -p 127.0.0.1:8716:8716 -v misterfpga-data:/data \
  -e MCP_HTTP_BIND=0.0.0.0 -e CF_ACCESS_TEAM_DOMAIN=<team>.cloudflareaccess.com -e CF_ACCESS_AUD=<aud tag> \
  mcp-server-misterfpga
```

Inside the container the server has to listen on `0.0.0.0`, which it refuses without the Access settings.
The container needs TCP 7497 (Zaparoo Core) and TCP 22 (SSH) to each MiSTer; nothing is discovered, so
bridge networking is enough. The play tracker is the same image with `track` as its command, the same `/data`
volume and the `MISTERFPGA_MQTT_*` settings. `deploy/docker/docker-compose.yml` is the same thing with host
networking. CI builds the image and checks that it runs as non-root and that `serve --http` answers `/healthz`
(`deploy/docker/smoke-test.sh`).

## Logs

stderr only (stdout is the MCP stdio transport). Addresses and MACs are redacted unless
`--no-redact` (`MISTERFPGA_LOG_UNREDACTED=1`); keys and tokens always are. `-v` adds protocol
traffic, including SSH.

## Testing without a MiSTer

```sh
pip install -e ".[dev]" && pytest && ruff check . && ruff format --check . && mypy
mcp-server-misterfpga simulate                # two simulated MiSTers; prints what to run next, e.g.:
MISTERFPGA_CONFIG_DIR=~/.config/mcp-server-misterfpga-sim/config mcp-server-misterfpga call launch game="Office/101"
```

The simulator (`src/misterfpga_mcp/sim/`) runs, for each MiSTer, a fake Zaparoo Core speaking
JSON-RPC over a real WebSocket and a fake MiSTer SSH server (real SSH and SFTP, chrooted to a
folder standing in for the SD card), over one shared device state, so launching through Zaparoo
changes what `/tmp/CORENAME` says over SSH. The server's real clients connect to both. Two
MiSTers on 127.0.0.1 and 127.0.0.2: Office (a MiSTer Pi) and Family Room (a SuperStation One),
with *Super Metroid* on both on purpose.

`tests/test_track.py` runs the play tracker against the same simulator and a small fake MQTT
broker: menu launches, outages, catching up after a restart, a broker restart.

`doctor --dump DIR` records a real MiSTer's read-only Zaparoo answers (redacted); put them in
`tests/fixtures/recorded/` and `test_recorded.py` replays them through the tools.

## Shared code

`src/misterfpga_mcp/remote.py`, `logsafe.py`, `tasks.py`, `ratelimit.py`, their tests and
`scripts/sync_shared.py` come from mcp-server-shared, pinned by `shared.lock`. Don't edit them
here: change them there, then `python scripts/sync_shared.py --update`. CI's `shared-drift` job
fails on a copy that differs.

## What has been confirmed on hardware

Every protocol detail this server relies on is in `src/misterfpga_mcp/assumptions.py`, with its
source and how confident that source is. `doctor` prints the unconfirmed ones;
HARDWARE_VALIDATION.md says which step confirms each.

| Assumption | Confidence | Status | Claim |
| --- | --- | --- | --- |
| `Z-ENDPOINT` | high | simulator-only | Zaparoo's API: JSON-RPC 2.0 over `ws://<host>:7497/api/v0.1`; `ping` → `pong` |
| `Z-LEGACY` | high | hardware-verified | MiSTer admits unauthenticated LAN clients (no encryption by default) |
| `Z-LEGACY-CAPS` | high | simulator-only | such a client may launch, search, screenshot, use NFC; not device or update methods |
| `Z-REFUSED` | high | simulator-only | what an API key (401), encryption or kiosk mode (-32002), and a refused method (`forbidden`) look like |
| `Z-RUN-WAITS` | high | simulator-only | `run` returns after the launch finishes, with categorized errors |
| `Z-STOP-MENU` | medium | simulator-only | `stop` returns an FPGA core to the menu |
| `Z-MEDIAID` | medium | hardware-verified | `media.meta` by `mediaId` gives the launch script; ids last until a reindex |
| `Z-TRACKS-MENU` | medium | simulator-only | menu launches are tracked too (with `recents=1`, `log_file_entry=1`) |
| `Z-NOTIFY` | high | simulator-only | `media.started` / `media.stopped` payloads |
| `Z-HISTORY` | medium | simulator-only | play history includes menu launches |
| `Z-BG-HISTORY` | medium | simulator-only | background audio splits a game's history row (the catch-up adds the parts) |
| `Z-SESSION-TIMES` | medium | simulator-only | a session's live start and its history entry agree (the tracker's catch-up) |
| `Z-SCREENSHOT` | high | hardware-verified | `screenshot` returns a base64 PNG and where it was saved |
| `Z-NFC` | medium | simulator-only | `readers.write` waits for a card; UIDs are normalized; scans show in `tokens` |
| `Z-SCRIPT` | low | simulator-only | `**mister.script:update_all.sh` runs Update All on screen |
| `M-INI-SECTIONS` | high | simulator-only | how MiSTer matches `[sections]` |
| `M-INI-KEYS` | high | simulator-only | the key table, from Main_MiSTer `cfg.cpp` (release 20261203) |
| `M-INI-APPLY` | medium | simulator-only | changes to the selected INI file apply at the next core load; which files MiSTer offers |
| `M-INI-RENAME` | low | hardware-verified | write-then-rename works on the SD card over SFTP |
| `M-CMD` | high | simulator-only | `load_core` on `/dev/MiSTer_cmd` |
| `M-CORENAME` | high | hardware-verified | `/tmp/CORENAME`, `MENU` in the menu |
| `M-PATHS` | medium | simulator-only | saves and save states locations |
| `M-SSH` | medium | hardware-verified | root SSH with a key (once `/root/.ssh` is mode 700; lost on a Linux update), and SFTP |
| `S-ACTIVE` | high | simulator-only | attract mode ⇔ `samd status` says `active` (current SAM), or a `loop_core` process exists (SAM before 2026-12-08) |
| `S-HANDOFF` | medium | simulator-only | Start on a controller ends attract mode and keeps the game, which is loaded again only if SAM had muted its core |
| `S-SCRIPT` | medium | simulator-only | a script is running ⇔ a process has `/tmp/script` as a whole argument |
| `U-REBOOT` | high | simulator-only | Update All may reboot when it finishes |
| `H-SS1` | low | simulator-only | the SuperStation One behaves like any MiSTer here |
| `Z-VERSIONS` | high | simulator-only | which Zaparoo version first has each method and field used (2.21.0 for all) |
| `Z-META` | medium | simulator-only | the shape of a game's tags, description, and cover art, and the favorites filter |
| `Z-CONTROL` | medium | simulator-only | saving and loading states with `media.control`, its slots, and that it reaches a game started from the MiSTer's menu |
| `Z-SLOT` | medium | simulator-only | below 2.25.0, some games may open without loading on firmware 20261203 |

## License

MIT. Zaparoo Core, Main_MiSTer and mrext are GPL-3.0; this server uses their documented
protocols and cites facts read from their source (such as the INI key table), and copies none of
their code.
