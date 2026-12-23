"""Every protocol detail this server relies on, and whether it has been checked on a real MiSTer.

Why a registry instead of comments (the siblings' pattern): a comment saying
"unverified" is easy to miss and never goes away. Here each assumption has an
id that:
  - code cites next to where it depends on it (``# ASSUMPTION Z-RUN-WAITS``),
  - README.md lists in its verification table, with confidence and status,
  - HARDWARE_VALIDATION.md cites in the step that confirms it,
  - `mcp-server-misterfpga doctor` prints, with its status.

tests/test_assumptions.py fails if those drift apart.

To record a hardware result, change ``status`` to "hardware-verified" (or
"hardware-contradicted", with what you saw in ``note``) and commit it.

Id prefixes say where a claim comes from: Z- Zaparoo Core, M- MiSTer itself
(Main_MiSTer, MiSTer Linux), S- MiSTer Super Attract Mode, U- Update All,
H- your particular hardware.

Confidence is about the *claim*, judged from its source:
  high   - documented by the project, or read directly in its source
  medium - inferred from its source or docs; plausible but indirect
  low    - our own guess; the simulator implements it but nothing confirms it

Each hardware run is described once (RUN_1, ...) and every note from it cites that description.
A note that starts "partial:" keeps its status: it says what was seen and what would finish it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Confidence = Literal["high", "medium", "low"]
Status = Literal["simulator-only", "hardware-verified", "hardware-contradicted"]


@dataclass(frozen=True)
class Assumption:
    id: str
    claim: str
    source: str
    confidence: Confidence
    status: Status = "simulator-only"
    note: str = ""


RUN_1 = (
    "Run 1, 2026-12-16 UTC: a MiSTer Pi (MiSTer Linux release 260912, Zaparoo Core 2.25.0), driven with "
    "check, doctor and call (server commit 6a56989) from the Alpine service's host; files and processes checked over "
    "SSH from a third machine; nobody watched the TV"
)

ASSUMPTIONS: tuple[Assumption, ...] = (
    Assumption(
        "Z-ENDPOINT",
        "Zaparoo Core's API is JSON-RPC 2.0 over a WebSocket at ws://<host>:7497/api/v0.1, with string ids; "
        "the text 'ping' is answered with 'pong'.",
        "zaparoo-core docs/api/index.md (declared stable, additive changes only)",
        "high",
        note=f"partial: {RUN_1}. JSON-RPC over ws://<host>:7497/api/v0.1 with string ids worked for every call. "
        "The ping/pong exchange was not observed: run step 1 with check -v for 20 s or more.",
    ),
    Assumption(
        "Z-LEGACY",
        "On MiSTer, Zaparoo admits an unauthenticated plaintext client from the LAN: encryption is off by "
        "default there and MiSTer is a grandfathered 'legacy' platform.",
        "zaparoo-core pkg/api/permissions/permissions.go; cmd/mister sets no encryption default "
        "(cmd/linux, steamos and windows do)",
        "high",
        "hardware-verified",
        f"{RUN_1}. The server, on a different LAN host with no key or pairing, used plain ws:// for check, "
        "doctor, search, launch, status, screenshot, stop and history, and the calls took effect on the "
        "device (the screenshot file appeared under /media/fat/screenshots).",
    ),
    Assumption(
        "Z-LEGACY-CAPS",
        "A legacy client may call run, stop, media.*, systems, launchers, mappings, readers and tokens, and "
        "(grandfathered on MiSTer) screenshot; not device.status or update.*.",
        "zaparoo-core docs/api/methods.md, Access",
        "high",
        note=f"partial: {RUN_1}. Answered without a key: run, stop, media, media.search, media.meta, "
        "media.active, media.history, systems, launchers, screenshot. Not called: mappings, readers, tokens; "
        "the refusal of device.status and update.* was not tried. Steps 2 and 10 finish it. The list of methods a "
        "legacy client may call is frozen upstream (server.go legacyAllowedMethods): later ones are refused.",
    ),
    Assumption(
        "Z-REFUSED",
        "An API key makes Core answer the WebSocket upgrade with 401. Encryption or kiosk mode lets the upgrade "
        "through, answers any plaintext frame with error -32002 and a null id, and closes; turning kiosk mode on "
        "also closes connected unpaired clients. A refused method is data.category 'forbidden' with a reason.",
        "zaparoo-core v2.25.0 pkg/api/server.go (wsHandler, pairingRequired, decryptIncomingFrame, "
        "closeUnpairedSessions, handleRequest) and server_encryption.go (encryptionRequiredErrorResponse)",
        "high",
    ),
    Assumption(
        "Z-RUN-WAITS",
        "run returns only after the ZapScript has finished executing (Core waits up to 30 s), and reports "
        "failures as error.data.category (media_not_found, launch_repair, busy, ...).",
        "zaparoo-core docs/api/methods.md, run",
        "high",
        note=f"partial: {RUN_1}. One launch through run started the game, but nobody watched the screen or "
        "kept the call's output, so when run returned was not seen. Step 4 with -v, watching the TV, finishes it.",
    ),
    Assumption(
        "Z-STOP-MENU",
        "stop returns a running FPGA core to the MiSTer menu.",
        "zaparoo-core pkg/api/methods/run.go (StopForMenu) -> platforms/mister ReturnToMenu -> LaunchMenu",
        "medium",
        note=f"partial: {RUN_1}. return_to_menu sent stop and reported the MiSTer back in the menu with no "
        "warning, so the server then read no active media from Zaparoo and MENU from /tmp/CORENAME. Only the "
        "server's own readings: nobody saw the screen. Watching the TV during step 4 finishes it. Not checked "
        "with a third-party launcher in place of the menu (step 14).",
    ),
    Assumption(
        "Z-MEDIAID",
        "media.meta with a mediaId from media.search returns that row's zapScript; mediaIds stay valid until "
        "the library is reindexed.",
        "zaparoo-core docs/api/methods.md, media.meta ('opaque media database row ID')",
        "medium",
        "hardware-verified",
        f"{RUN_1}. search_games returned refs for two games; launch with one ref (mediaId 6006) started "
        "that game: get_status showed it in now_playing with the same ref, and a screenshot taken nine "
        "minutes later shows its title screen. The ids were used within an hour of indexing; validity "
        "across a reindex was not tried.",
    ),
    Assumption(
        "Z-TRACKS-MENU",
        "Games launched from the MiSTer's own menu (not through Zaparoo) still produce media.started and "
        "media.stopped; matching the exact game needs recents=1 and log_file_entry=1 in MiSTer.ini.",
        "zaparoo-core pkg/platforms/mister/tracker; zaparoo.org docs/platforms/mister, Game tracking",
        "medium",
    ),
    Assumption(
        "Z-NOTIFY",
        "media.started carries systemId, systemName, mediaPath and mediaName; media.stopped adds launcherId "
        "and elapsed (seconds). Both carry slot (primary or background, omitted when empty); media.stopped "
        "also carries reason (finished, exited, stopped or replaced) since 2.21.0.",
        "zaparoo-core docs/api/notifications.md",
        "high",
    ),
    Assumption(
        "Z-HISTORY",
        "media.history and media.history.top include sessions of games launched from the MiSTer menu.",
        "zaparoo-core docs/api/methods.md, media.history (sessionSource active_media)",
        "medium",
        note=f"partial: {RUN_1}. play_history listed a game launched through Zaparoo, with its play time. "
        "The claim is about games launched from the MiSTer's own menu, which was not tried: step 5.",
    ),
    Assumption(
        "Z-BG-HISTORY",
        "A background track gets no media.history row of its own, but its start or stop closes the running "
        "game's row (a start opens another with the same startedAt and mediaPath), so one session can be "
        "several rows whose playTime adds up.",
        "zaparoo-core v2.25.0 pkg/service/media_history_tracker.go listen (no slot check) and "
        "pkg/service/state/state.go applyBackgroundMedia",
        "medium",
    ),
    Assumption(
        "Z-SESSION-TIMES",
        "For one play session, media.active's started and the media.history entry's startedAt are the same "
        "instant (RFC 3339, the MiSTer's clock), within a minute; history's playTime is seconds played.",
        "zaparoo-core docs/api/methods.md, media.active and media.history (one session record behind both)",
        "medium",
        note=f"partial: {RUN_1}. get_status showed started 05:01:44.847Z; play_history then showed "
        "last_played 05:01:44Z and play_time_s 526, consistent with a stop just after the 05:10:28 "
        "screenshot. But last_played is filled from lastPlayedAt or startedAt, and which one Zaparoo sent "
        "wasn't kept. A doctor --dump capture (step 2) of media.history, or step 13, finishes it.",
    ),
    Assumption(
        "Z-SCREENSHOT",
        "screenshot returns {path, data (base64 PNG), size} on MiSTer and saves the file under /media/fat/screenshots.",
        "zaparoo-core docs/api/methods.md, screenshot",
        "high",
        "hardware-verified",
        f"{RUN_1}. take_screenshot returned saved_path /media/fat/screenshots/SNES/<time>-<game>.png and "
        "an image built from the reply's data; the file, fetched separately over SSH, is a 940x720 PNG of "
        "the running game. The size field was not inspected (the code doesn't use it).",
    ),
    Assumption(
        "Z-NFC",
        "readers.write waits for a card on the reader; mapping UIDs are normalized (no spaces or colons, "
        "lower case); a scanned card shows up in tokens / tokens.history with its uid.",
        "zaparoo-core docs/api/methods.md, readers, mappings, tokens",
        "medium",
    ),
    Assumption(
        "Z-SCRIPT",
        "The ZapScript **mister.script:update_all.sh runs Update All on the TV, and run returns once it has started.",
        "zaparoo.org docs/zapscript/mister.md, mister.script",
        "low",
    ),
    Assumption(
        "M-INI-SECTIONS",
        "MiSTer.ini sections are [MiSTer], [arcade], [arcade_vertical], [video=<mode>] and [<core name>] "
        "(case-insensitive, optional trailing * as a prefix wildcard); a line starting with + is an include.",
        "Main_MiSTer cfg.cpp ini_get_section()",
        "high",
        note=f"partial: {RUN_1}. Only [MiSTer] was written (recents, log_file_entry); core sections, "
        "wildcards and includes were not tried: step 7.",
    ),
    Assumption(
        "M-INI-KEYS",
        "The keys MiSTer.ini accepts, with their types and ranges, are those in ini_vars[] (Main_MiSTer 5aed6c8, "
        "release 20261203); keys are case-insensitive and ';' starts a comment.",
        "Main_MiSTer cfg.cpp ini_vars[], ini_getline()",
        "high",
        note=f"partial: {RUN_1}. set_ini accepted recents=1 and log_file_entry=1 and wrote them in place, "
        "and the stock file's ';' comments survived. Whether MiSTer itself honors them was not observed: "
        "step 7 (vscale_mode on an SNES game) finishes it.",
    ),
    Assumption(
        "M-INI-APPLY",
        "A change to the selected INI file takes effect the next time a core loads. MiSTer offers MiSTer.ini, "
        "MiSTer_*.ini in the card's root, and any *.ini not starting with a dot directly in INI/.",
        "Main_MiSTer user_io.cpp calls cfg_parse() at core start; cfg.cpp cfg_scan_dir() at 5aed6c8; "
        "mrext Remote's INI docs",
        "medium",
    ),
    Assumption(
        "M-INI-RENAME",
        "Over SFTP, writing MiSTer.ini.tmp and renaming it over MiSTer.ini works on the SD card's filesystem.",
        "none; our guess (exFAT/FAT rename semantics through MiSTer Linux's SFTP server)",
        "low",
        "hardware-verified",
        f"{RUN_1}. Two set_ini writes to MiSTer.ini (exFAT, CRLF line endings) succeeded. Checked over SSH "
        "afterwards: the file was complete (296 lines, all CRLF, comments intact), differed from its "
        "backup in exactly the changed line, and no MiSTer.ini.tmp was left behind.",
    ),
    Assumption(
        "M-CMD",
        "Writing 'load_core <path>' to /dev/MiSTer_cmd loads that core; load_core /media/fat/menu.rbf is the menu.",
        "Main_MiSTer input.cpp (the MiSTer_cmd handler); MiSTer_SAM uses the same command",
        "high",
        note="partial: seen working by hand on 2026-12-22, on a MiSTer Pi (Zaparoo Core 2.25.0) with a "
        "third-party launcher in place of the menu: the command written over SSH returned it to the menu from a "
        "Mega Drive game and from a PlayStation game. A hand run, not a checklist step; step 6 finishes it.",
    ),
    Assumption(
        "M-CORENAME",
        "/tmp/CORENAME holds the running core's name, MENU in the menu.",
        "zaparoo-core pkg/platforms/mister/config (CoreNameFile, MenuCore)",
        "high",
        "hardware-verified",
        f"{RUN_1}. check and doctor read MENU with the MiSTer in its menu; get_status read SNES while an "
        "SNES game ran (that game is in the screenshot taken at the same time). Not tried with an arcade "
        "or computer core.",
    ),
    Assumption(
        "M-PATHS",
        "Saves are under /media/fat/saves and save states under /media/fat/savestates, one folder per core.",
        "MiSTer conventions (Main_MiSTer, Zaparoo's device backups)",
        "medium",
    ),
    Assumption(
        "M-SSH",
        "MiSTer Linux accepts root SSH logins on port 22 with a key in /root/.ssh/authorized_keys, and serves "
        "SFTP. The stock image ships /root/.ssh group-writable, which sshd's StrictModes rejects, so the "
        "directory needs chmod 700 after ssh-copy-id; and a Linux update replaces /root, removing the key.",
        "MiSTer Linux defaults (root password 1); Update All's own dev tooling uses ssh/scp as root; "
        "observed on hardware (run 1)",
        "medium",
        "hardware-verified",
        f"{RUN_1}. Claim corrected from 'with a key added by ssh-copy-id': after ssh-copy-id the key was "
        "refused (/root/.ssh was drwxrwxr-x) until chmod 700 /root/.ssh. Two Linux updates (to 261203, then "
        "260912) each removed authorized_keys; after the first, /root/.ssh was back to 775 (after the second, a "
        "boot script had already restored the key and mode). With the mode fixed, check and "
        "doctor logged in with the service's key and set_ini wrote over SFTP. See issue #27.",
    ),
    Assumption(
        "S-ACTIVE",
        "MiSTer Super Attract Mode's current engine is a daemon ('samd daemon' in busybox 'ps -o args') that also "
        "runs while SAM is idle; '/media/fat/Scripts/.MiSTer_SAM/samd status' prints one JSON object and exits 0, "
        "and SAM is cycling games exactly while its 'active' is true. The script engine it replaced on 2026-12-08 "
        "cycles games exactly while a process with 'MiSTer_SAM_on.sh loop_core' in its arguments exists.",
        "MiSTer_SAM ec54639 samd/cmd/samd/main.go cmdClient(), samd/internal/daemon/daemon.go status(), "
        "MiSTer_SAM_on.sh samd_daemon() and samd_playing(); script engine: d508723^ MiSTer_SAM_on.sh",
        "high",
        note="Read in samd's Go source; the samd binary was not run. 'active' covers a whole session, so it is also "
        "true while SAM picks its first game, plays a video, is paused, or is still loading the menu on its way out.",
    ),
    Assumption(
        "S-HANDOFF",
        "During attract mode, Start on a controller ends SAM's session and keeps the game; input SAM has no action "
        "for keeps it only with playcurrentgame=yes, and otherwise loads the menu. S-ACTIVE's check then says no, "
        "though samd itself keeps running. SAM loads the kept game again, producing a new media.started, only if it "
        "had muted that core (mute=core, music, or its mute key); with other settings nothing is loaded.",
        "MiSTer_SAM ec54639 samd/internal/session/session.go react() and finish(); script engine: d508723^ "
        "MiSTer_SAM_on.sh handle_joy_activity and play_or_exit",
        "medium",
        note="Corrected from 'picking up a controller stops SAM and reloads the game': neither engine reloads it with "
        "SAM's default mute=Yes. That Zaparoo reports a reload as a new media.started is inferred. samd sends the "
        "reload just before 'active' turns false.",
    ),
    Assumption(
        "S-SCRIPT",
        "A script from MiSTer's Scripts menu, or one Zaparoo shows on screen, runs from /tmp/script, so it is "
        "running exactly while some process in busybox 'ps -o args' has /tmp/script as a whole argument. Zaparoo's "
        "widgets use /tmp/widget_script instead.",
        "Main_MiSTer menu.cpp (MENU_SCRIPTS_FB); zaparoo-core pkg/platforms/mister/scripts.go; mrext checks for a "
        "running script before starting one",
        "medium",
        note="Read from source, not seen on a MiSTer. MiSTer's document viewer uses the same path, so it counts too. "
        "A script run hidden by Zaparoo, or started over SSH or at boot, does not use it and is not seen. What a "
        "launch does to a running script was not traced.",
    ),
    Assumption(
        "U-REBOOT",
        "Update All may reboot the MiSTer when it finishes (autoreboot defaults to true).",
        "Update_All_MiSTer src/update_all/config.py",
        "high",
        note=f"partial: {RUN_1}. Update All's saved settings showed autoreboot: true (the default), and the "
        "Downloader it drives rebooted the MiSTer after installing a Linux image. Update All's own run was "
        "interrupted, so its reboot was not seen, and run_update was not called: step 11.",
    ),
    Assumption(
        "H-SS1",
        "The Retro Remake SuperStation One runs MiSTer Linux with the same paths, and runs Zaparoo Core the same "
        "way a DE10-Nano based MiSTer does.",
        "none",
        "low",
        note="partial: the first SuperStation One seen (2026-12-22, read-only calls) ran Zaparoo Core 2.6.2 "
        "(September 2025), which answers 'Method not found' for play history and listing systems. Paths and "
        "behavior on a current version are still untried: step 12.",
    ),
    Assumption(
        "Z-VERSIONS",
        "Play history and screenshots need Zaparoo Core 2.10.0, refs and listing systems 2.12.0, core names and "
        "one history row per game 2.17.0, and launching a game by ref (media.meta's zapScript) 2.20.0; "
        "game details and the favorites filter 2.12.0, availableImageTypes 2.14.0, cover art at a bounded size "
        "(media.image's maxSize) 2.14.0; save states on MiSTer 2.21.0; "
        "doctor's clients.current 2.16.0. An older Core answers a missing method with JSON-RPC -32601 and ignores "
        "unknown params.",
        "zaparoo-core pkg/api/models, pkg/api/server.go and pkg/api/methods at each x.y.0 tag, 2.6.2 to 2.20.0; "
        "clients.current (2.16.0, its access field 2.17.0) at 2.16.0 to 2.23.0",
        "high",
        note="partial: on 2026-12-22 a Core 2.6.2 answered 'Method not found' for play history and listing "
        "systems. No other old version has been tried.",
    ),
    Assumption(
        "Z-META",
        "media.meta returns tags ({type, tag}) on the file and on its title, a description as the text of "
        "properties['property:description'], and availableImageTypes; media.image {mediaId, maxSize} returns "
        "{contentType, data} in base64 and answers category 'not_found' when there is no art; media.search with "
        "tags ['user:favorite'] returns only favorites.",
        "zaparoo-core v2.25.0 docs/api/methods.md (media.meta, media.image, media.search); pkg/api/methods/"
        "media_meta.go buildMediaMetaResponse, media_image.go HandleMediaImage and mediaImageNoImageError; "
        "pkg/database/tags/tags.go TagUserFavorite",
        "medium",
    ),
    Assumption(
        "Z-CONTROL",
        "media.control {action, args: {slot}} acts on the running game, one started from the MiSTer's menu included. "
        "save_state and load_state press the core's save-state hotkey for slot 1 to 4 (a string, default 1) from Core "
        "2.21.0; save_ram writes the in-game save from 2.22.0, with Zaparoo's build of Main. launcherControls lists "
        "save_state for every FPGA core; one without save states fails when asked. Success means sent, not saved.",
        "zaparoo-core pkg/platforms/mister/controls.go (savestate, saveRAM, withCoreControls: absent at v2.20.0, "
        "present at v2.21.0, saveRAM at v2.22.0), tracker/tracker.go trackedMedia, pkg/platforms/controls.go SlotArg, "
        "pkg/api/methods/media_control.go HandleMediaControl, all to v2.25.0",
        "medium",
        note="Read from source, not seen on a MiSTer. Main_MiSTer user_io.cpp process_ss writes a changed state to the "
        "SD card and shows 'Saving the state' on the TV.",
    ),
    Assumption(
        "Z-SLOT",
        "On MiSTer firmware 20261203 or later, a Zaparoo Core older than 2.25.0 can open some games' cores "
        "without loading the game (36 systems' launch slots differ, NES, SNES and GBA among them).",
        "mrext commit 4b2c0e8 (the firmware drops a launch file whose slot matches nothing in the core); Zaparoo "
        "2.25.0 ships launcher catalog mister/v0.1.2, 2.24.0 v0.1.1",
        "medium",
        note="partial: the effect of a wrong slot was seen on 2026-12-22 with a third-party launcher (an NES "
        "game sent to slot 1 opened the core's menu; slot 0 loaded it). Not seen with Zaparoo.",
    ),
)

BY_ID: dict[str, Assumption] = {a.id: a for a in ASSUMPTIONS}
