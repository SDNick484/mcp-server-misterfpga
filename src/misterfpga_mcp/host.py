"""One MiSTer: its Zaparoo connection, its SSH shell, its rate limits, and what each tool does to it.

server.py decides *which* MiSTer a call is about (through hosts.py) and shapes
the results; this module does the work on one MiSTer. Every write here:
- checks the rate limit before doing anything (all-or-nothing, see ratelimit.py),
- in dry-run mode, says what it would do and does nothing,
- confirms what it can instead of trusting that a request was accepted.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from . import limits, versions
from .backup import BackupResult, Progress, backup_saves
from .config import HostSettings, Settings, name_key
from .errors import CannotTell, MisterError, Unavailable, ZaparooError
from .ini import Change, IniFile, check_section, check_value, key_info
from .logsafe import mask_url
from .ratelimit import TokenBucket, refusal
from .ssh import SD, Command, MisterShell, check_path, is_ini_name
from .zaparoo import RUN_TIMEOUT, SETUP_HINT, WRITE_TIMEOUT, ZaparooClient

log = logging.getLogger(__name__)

MENU_CORE = "MENU"  # ASSUMPTION M-CORENAME
UPDATE_SCRIPT = "**mister.script:update_all.sh"  # ASSUMPTION Z-SCRIPT
SCRIPT_PATH = "/tmp/script"  # ASSUMPTION S-SCRIPT: what Main and Zaparoo run a script from
CONFIRM_SECONDS = 10.0
CARD_FRESH = timedelta(minutes=2)
SAVE_SLOTS = (1, 4)  # ASSUMPTION Z-CONTROL
_UID = re.compile(r"[0-9a-f]{4,64}")
_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_SYSTEM_ID = re.compile(r"[A-Za-z0-9_+-]{1,40}")
_SAMD_DAEMON = re.compile(r"(\S*/)?samd daemon(\s.*)?")  # one process's arguments; not `samd index`, `samd status`, ...


# --- result shapes --------------------------------------------------------------------------
Control = Literal["save_state", "load_state", "save_ram"]
CONTROLS: tuple[Control, ...] = ("save_state", "load_state", "save_ram")  # all this server ever asks media.control for


class NowPlaying(TypedDict):
    ref: str | None  # launchable ref, when Zaparoo knows the game's row
    game: str
    system: str
    system_name: str
    started: str
    # Which of CONTROLS Zaparoo offers for it. Not a promise: every FPGA core lists save_state and load_state, and
    # Zaparoo checks whether the running core has save states only when it is asked for one.
    controls: list[Control]


class Backend(TypedDict):
    connected: bool
    detail: str | None  # version when connected, else why not


class Library(TypedDict):
    indexed: bool
    indexing: bool
    total_media: int | None


class HostStatus(TypedDict):
    name: str
    model: str
    reachable: bool
    zaparoo: Backend
    ssh: Backend | None  # None: not configured for this host
    now_playing: NowPlaying | None
    core: str | None  # the running core ("MENU" in the menu); needs SSH
    attract_mode: bool | None  # MiSTer Super Attract Mode cycling games; needs SSH
    library: Library | None
    free_space_mb: int | None
    capabilities: list[str]
    limitations: list[str]


class Outcome(TypedDict):
    host: str
    outcome: Literal["done", "unchanged", "dry_run"]
    detail: str  # one sentence for the user
    warnings: list[str]


class Sent(TypedDict):
    """The answer of a control. Never "done": the request went out, and nothing reports what came of it."""

    host: str
    outcome: Literal["sent", "dry_run"]
    action: Control  # save_state with no slot may have become save_ram
    slot: int | None  # None for save_ram, which has none
    detail: str
    warnings: list[str]


def ref(host: str, media_id: object) -> str | None:
    return f"{host}/{media_id}" if isinstance(media_id, int) and not isinstance(media_id, bool) else None


def _outcome(host: str, outcome: Literal["done", "unchanged", "dry_run"], detail: str, *warn: str) -> Outcome:
    return {"host": host, "outcome": outcome, "detail": detail, "warnings": [w for w in warn if w]}


class GameDetails(TypedDict):
    ref: str
    host: str
    name: str
    system: str
    system_name: str
    path: str  # launcher-relative, or just the file name
    missing: bool  # the indexed file isn't there right now
    tags: dict[str, list[str]]  # {type: values}, e.g. {"genre": ["action"], "year": ["1994"]}
    description: str | None  # untrusted text from a scraper
    description_truncated: bool
    image_types: list[str] | None  # None: this Zaparoo doesn't say
    cover: str | None  # the content type of the attached image
    note: str | None  # what is missing, and why


def _clip(value: object, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _tags(*lists: object) -> dict[str, list[str]]:
    """The file's and the title's tags, merged and grouped by type (ASSUMPTION Z-META)."""
    out: dict[str, list[str]] = {}
    for tags in lists:
        for t in tags if isinstance(tags, list) else []:
            kind, value = _clip(_dict(t).get("type"), limits.TAG_MAX), _clip(_dict(t).get("tag"), limits.TAG_MAX)
            if not (kind and value) or (kind not in out and len(out) >= limits.TAG_TYPES_MAX):
                continue
            values = out.setdefault(kind, [])
            if value not in values and len(values) < limits.TAG_VALUES_MAX:
                values.append(value)
    return out


def _description(*scopes: dict[str, Any]) -> str:
    """The first ``property:description`` among the file's and then the title's properties (ASSUMPTION Z-META)."""
    for scope in scopes:
        text = _dict(_dict(scope.get("properties")).get("property:description")).get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
    return ""


def run_error(exc: ZaparooError, host: str, what: str) -> MisterError:
    """A readable sentence for a failed `run` (ASSUMPTION Z-RUN-WAITS)."""
    reason = exc.reason or ""
    by_category = {
        "media_not_found": f"Zaparoo on {host} couldn't find {what} any more; search again (the library may have "
        "been reindexed).",
        "busy": f"Another launch is already in progress on {host}; try again in a moment.",
        "playtime_limit": f"A Zaparoo playtime limit on {host} blocked launching {what}.",
        "disabled": f"ZapScript is turned off in Zaparoo's settings on {host}.",
        "blocked": f"Zaparoo on {host} refused to launch {what}: {exc}.",
        "timeout": f"Zaparoo on {host} stopped waiting for {what} after 30 s; it may still be loading. Check "
        "get_status before trying again.",
        "unavailable": f"Zaparoo on {host} is shutting down.",
    }
    if exc.category == "launch_repair":
        if reason in ("launcher_not_installed", "launcher_plugin_missing", "launcher_component_missing"):
            return MisterError(f"The core for {what} isn't installed on {host}; Update All installs cores.")
        if reason in ("storage_unavailable", "media_unavailable", "media_access_revoked"):
            return MisterError(
                f"The file for {what} isn't available on {host}: is the SD card, USB drive or network share "
                "with your games mounted?"
            )
        return MisterError(f"{host} can't launch {what} yet: {exc} ({reason or 'no reason given'}).")
    return MisterError(by_category.get(exc.category or "", f"Zaparoo on {host} couldn't launch {what}: {exc}."))


def control_error(exc: ZaparooError, host: str, action: Control, game: str) -> MisterError:
    """A readable sentence for a failed media.control (ASSUMPTION Z-CONTROL).

    Told apart by Zaparoo's text: before 2.25.0 these errors carry no category, and since then a core without save
    states is "internal", the same as any other failure.
    """
    said = str(exc).lower()
    if "does not support save states" in said:
        return MisterError(
            f"The core running {game} on {host} has no save states, so Zaparoo sent it nothing. Save inside the game "
            "instead, if it can."
        )
    if "no active media" in said:
        return MisterError(f"{game} is no longer running on {host}, so nothing was sent.")
    return MisterError(f"Zaparoo on {host} couldn't send {action} to {game}: {_clip(exc, limits.PATH_MAX)}.")


class MisterHost:
    def __init__(self, settings: HostSettings, app: Settings) -> None:
        self.settings = settings
        self.app = app
        self.name = settings.label
        self.zaparoo = ZaparooClient(self.name, settings.host, settings.zaparoo_port)
        self.shell = MisterShell(self.name, settings.host, settings.ssh) if settings.ssh is not None else None
        self.launch_bucket: TokenBucket = limits.bucket(limits.LAUNCH)
        self.screenshot_bucket: TokenBucket = limits.bucket(limits.SCREENSHOT)
        self.cover_bucket: TokenBucket = limits.bucket(limits.COVER)
        self.control_bucket: TokenBucket = limits.bucket(limits.CONTROL)
        self.ini_bucket: TokenBucket = limits.bucket(limits.INI_WRITE)
        self.nfc_bucket: TokenBucket = limits.bucket(limits.NFC)
        self.update_bucket: TokenBucket = limits.bucket(limits.UPDATE)
        self.backup_bucket: TokenBucket = limits.bucket(limits.BACKUP)
        self._backup_lock = asyncio.Lock()

    @property
    def dry_run(self) -> bool:
        return self.app.dry_run

    def answers_to(self, name: str) -> bool:
        key = name_key(name)
        return bool(key) and (key == name_key(self.name) or name.strip() == self.settings.host)

    async def start(self) -> None:
        await self.zaparoo.start()

    async def stop(self) -> None:
        await self.zaparoo.stop()
        if self.shell is not None:
            await self.shell.close()

    def _limit(self, bucket: TokenBucket, what: str) -> None:
        wait = bucket.take()
        if wait:
            raise MisterError(refusal(what, wait, self.name))

    def _ssh(self, what: str) -> MisterShell:
        if self.shell is None:
            raise Unavailable(
                f"{what} needs SSH, which isn't set up for {self.name}. Add an ssh entry for it in config.json "
                "(the README's 'Set up your MiSTer' has the steps)."
            )
        return self.shell

    # --- reads -------------------------------------------------------------------------------
    async def _ssh_text(self, command: Command) -> str | None:
        """A command's output, or None when SSH isn't set up or fails (status reads must never raise)."""
        if self.shell is None:
            return None
        try:
            return (await self.shell.run(command)).strip()
        except MisterError as exc:
            log.debug("%s: %s: %s", self.name, command.name, exc)
            return None

    async def core(self) -> str | None:
        return await self._ssh_text(Command.CORENAME)  # ASSUMPTION M-CORENAME

    async def attract_mode(self) -> bool | None:
        """Whether MiSTer Super Attract Mode (SAM) is cycling games; None when that can't be told.

        SAM's old script engine has a loop_core process only while it cycles games, so seeing the process is the
        answer. Its current engine, samd, is a daemon that also runs while SAM waits for the MiSTer to go idle, so
        there the process only says that samd can be asked. A MiSTer without SAM costs no second command.
        """
        out = await self._ssh_text(Command.PROCESSES)
        if out is None:
            return None
        processes = [line.strip() for line in out.splitlines()]
        if any("MiSTer_SAM_on.sh loop_core" in p for p in processes):  # ASSUMPTION S-ACTIVE
            return True
        if not any(_SAMD_DAEMON.fullmatch(p) for p in processes):
            return False
        return self._samd_active(await self._ssh_text(Command.SAM_STATUS))

    @staticmethod
    def _samd_active(status: str | None) -> bool | None:
        """``active`` from `samd status`, or None for anything else: samd is there, so a bad answer is not a no."""
        try:
            answer = json.loads(status or "")
        except ValueError:
            return None
        active = answer.get("active") if isinstance(answer, dict) else None
        return active if isinstance(active, bool) else None

    async def free_space_mb(self) -> int | None:
        out = await self._ssh_text(Command.FREE_SPACE)
        if not out:
            return None
        lines = out.splitlines()
        with contextlib.suppress(IndexError, ValueError):
            return int(lines[-1].split()[3]) // 1024  # Filesystem 1K-blocks Used Available Use% Mounted
        return None

    async def active(self) -> dict[str, Any] | None:
        result = await self.zaparoo.call("media.active")
        return result if isinstance(result, dict) else None

    def now_playing(self, active: dict[str, Any]) -> NowPlaying:
        return {
            "ref": ref(self.name, active.get("mediaId")),
            "game": str(active.get("mediaName") or ""),
            "system": str(active.get("systemId") or ""),
            "system_name": str(active.get("systemName") or ""),
            "started": str(active.get("started") or ""),
            "controls": self._controls(active),
        }

    def _controls(self, active: dict[str, Any]) -> list[Control]:
        """The controls of a media.active answer that this server can send (ASSUMPTION Z-CONTROL)."""
        listed = active.get("launcherControls")
        if not isinstance(listed, list) or versions.older_than(self.zaparoo.version, versions.SAVE_STATES):
            return []
        return [c for c in CONTROLS if c in listed]

    async def busy(self) -> str | None:
        """What's running, in words, or None in the menu. Used to refuse replacing a game.

        Raises CannotTell when it couldn't be read: a failed read is not the menu. Zaparoo only knows the games
        it launched or recognized; a core opened from MiSTer's own menu shows only over SSH. A MiSTer with no SSH
        set up therefore answers with what Zaparoo says, and callers add ``unseen_core_warning``.
        """
        if self.zaparoo.connected:
            active = await self.active()
            if active:
                return str(active.get("mediaName") or "a game")
            if self.shell is None:
                return None
        core = await self.core()
        if not core:
            raise CannotTell(
                f"Couldn't check what {self.name} is running: Zaparoo reports no game, and the running core couldn't "
                "be read over SSH. mister_get_status says what is wrong."
                if self.zaparoo.connected
                else f"Couldn't check what {self.name} is running: neither Zaparoo nor SSH answered."
                + (f" {self.zaparoo.error}" if self.zaparoo.refusal else "")
            )
        return f"the {core} core" if core != MENU_CORE else None

    async def script_running(self) -> bool:
        """Whether a script, such as Update All, is running. It shows as no game and the menu core, so ``busy``
        says the MiSTer is idle.

        Without SSH nothing can be seen (False, and callers warn). With SSH, a process list that can't be read
        raises CannotTell, as ``busy`` does for the core.
        """
        if self.shell is None:
            return False
        out = await self._ssh_text(Command.PROCESSES)
        if not out:
            raise CannotTell(
                f"Couldn't check whether a script is running on {self.name}: the process list couldn't be read over "
                "SSH. mister_get_status says what is wrong."
            )
        # A whole argument: Zaparoo's widgets run /tmp/widget_script, which is not a script to wait for.
        return any(SCRIPT_PATH in line.split() for line in out.splitlines())  # ASSUMPTION S-SCRIPT

    def unseen_core_warning(self, *, script: bool = False) -> str:
        """For an action that needed an idle MiSTer, on one whose running core can't be read at all.

        ``script``: the action also needed no script to be running, which can't be seen either.
        """
        if self.shell is not None:
            return ""
        return (
            f"SSH isn't set up for {self.name}, so only Zaparoo was asked whether something was running; a core "
            "opened from MiSTer's own menu isn't visible to it."
            + (" Neither is a running script, such as Update All." if script else "")
        )

    async def status(self) -> HostStatus:
        z = self.zaparoo
        now: NowPlaying | None = None
        library: Library | None = None
        if z.connected:
            try:
                media = await z.call("media")
                actives = media.get("active") if isinstance(media, dict) else None
                primary = [a for a in actives or [] if isinstance(a, dict) and a.get("slot", "primary") == "primary"]
                if primary:
                    now = self.now_playing(primary[0])
                db = media.get("database") if isinstance(media, dict) else None
                if isinstance(db, dict):
                    library = {
                        "indexed": bool(db.get("exists")),
                        "indexing": bool(db.get("indexing")),
                        "total_media": db.get("totalMedia") if isinstance(db.get("totalMedia"), int) else None,
                    }
            except MisterError as exc:
                log.debug("%s: media: %s", self.name, exc)
        core, attract, free = await asyncio.gather(self.core(), self.attract_mode(), self.free_space_mb())
        caps, limits_ = self.capabilities(library)
        ssh: Backend | None = None
        if self.shell is not None:
            ssh = {"connected": self.shell.connected, "detail": self.shell.error}
        return {
            "name": self.name,
            "model": self.settings.model,
            "reachable": z.connected or (self.shell is not None and self.shell.connected),
            "zaparoo": {"connected": z.connected, "detail": z.version if z.connected else z.error},
            "ssh": ssh,
            "now_playing": now,
            "core": core,
            "attract_mode": attract,
            "library": library,
            "free_space_mb": free,
            "capabilities": caps,
            "limitations": limits_,
        }

    def capabilities(self, library: Library | None = None) -> tuple[list[str], list[str]]:
        """What works on this MiSTer right now, and what doesn't with what would fix it (Sofabaton's model)."""
        caps: list[str] = []
        limits_: list[str] = []
        if self.zaparoo.connected:
            lacking = {c for f in versions.missing(self.zaparoo.version) for c in f.capabilities}
            every = [
                "search",
                "details",
                "cover_art",
                "favorites",
                "launch",
                "save_state",
                "history",
                "screenshot",
                "nfc_read",
                "nfc_write",
                "nfc_map",
                "update",
            ]
            caps += [c for c in every if c not in lacking]
            old = versions.too_old(self.name, self.zaparoo.version)
            if old is not None:
                limits_.append(old)
            if library is not None and not library["indexed"]:
                web_url = mask_url(f"http://{self.settings.host}:{self.settings.zaparoo_port}/app/")
                limits_.append(
                    f"Zaparoo on {self.name} hasn't indexed any games yet, so search finds nothing: open Zaparoo's "
                    f"web UI ({web_url}) and update the media "
                    "database."
                )
        else:
            why = self.zaparoo.error or f"Zaparoo on {self.name} isn't connected yet."
            # A refusal comes from an installed Zaparoo, and says what to change itself.
            hint = "" if SETUP_HINT in why or self.zaparoo.refusal else f" {SETUP_HINT}"
            limits_.append(f"{why}{hint} Without it: no search, launching, history, screenshots or NFC.")
        if self.shell is None:
            limits_.append(
                f"SSH isn't set up for {self.name}: MiSTer.ini editing, save backups, attract-mode detection and "
                "the running core's name are unavailable. See the README's 'Set up your MiSTer'."
            )
        elif self.shell.error and not self.shell.connected:
            limits_.append(self.shell.error)
        else:
            caps += ["ini_read", "ini_write", "core_name", "attract_detection"]
            if self.app.backup_dir is not None:
                caps.append("backup_saves")
            else:
                limits_.append(
                    "backup_saves needs a folder to write to: set backup_dir in config.json, or "
                    "MISTERFPGA_BACKUP_DIR (any writable folder: a local disk, NFS, SMB, an OMV share)."
                )
        return caps, limits_

    # --- games -------------------------------------------------------------------------------
    async def search(self, query: str, system: str | None, limit: int, favorites: bool = False) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": query, "maxResults": limit, "fuzzySystem": True}
        if system:
            params["systems"] = [system]
        if favorites:
            # Before 2.12.0 there are no favorites to find, and before 2.7.0 `tags` is ignored: every game would
            # come back as one.
            if versions.older_than(self.zaparoo.version, versions.REFS):
                raise MisterError(versions.too_old(self.name, self.zaparoo.version) or "")
            params["tags"] = ["user:favorite"]  # ASSUMPTION Z-META; the only tag this server ever sends
        result = await self.zaparoo.call("media.search", params)
        rows = result.get("results") if isinstance(result, dict) else None
        return [r for r in rows or [] if isinstance(r, dict)]

    async def history(self, mode: Literal["recent", "top"], system: str | None, limit: int) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit, "fuzzySystem": True}
        if system:
            params["systems"] = [system]
        if mode == "recent":
            params["distinctMedia"] = True
        result = await self.zaparoo.call("media.history" if mode == "recent" else "media.history.top", params)
        rows = result.get("entries") if isinstance(result, dict) else None
        return [r for r in rows or [] if isinstance(r, dict)]  # ASSUMPTION Z-HISTORY

    async def systems(self) -> list[dict[str, Any]]:
        result = await self.zaparoo.call("systems")
        rows = result.get("systems") if isinstance(result, dict) else None
        return [r for r in rows or [] if isinstance(r, dict)]

    async def cores(self) -> dict[str, tuple[str, str]]:
        """System id -> (core name, core path) its default launcher runs, e.g. "SNES" -> ("SNES", "_Console/SNES").

        The core name is what MiSTer.ini sections are named after ([SNES]).
        """
        result = await self.zaparoo.call("launchers")
        out: dict[str, tuple[str, str]] = {}
        for launcher in (result.get("launchers") if isinstance(result, dict) else None) or []:
            if not isinstance(launcher, dict) or launcher.get("backend") != "mister_core":
                continue
            core = launcher.get("misterCore")
            system = launcher.get("systemId")
            if not (isinstance(core, dict) and isinstance(system, str) and launcher.get("available", True)):
                continue
            name, path = core.get("name"), core.get("mglPath")
            if isinstance(name, str) and isinstance(path, str) and (system not in out or launcher.get("default")):
                out[system] = (name, path)
        return out

    async def game(self, media_id: int) -> tuple[str, str]:
        """(display name, zapScript) for a media row (ASSUMPTION Z-MEDIAID). Raises when it's gone."""
        if versions.older_than(self.zaparoo.version, versions.LAUNCH_BY_REF):
            # media.meta answers from 2.12.0 but without zapScript, which would read as "the game is gone".
            raise MisterError(versions.too_old(self.name, self.zaparoo.version) or "")
        media = await self._meta(media_id)
        if not media.get("zapScript") or media.get("isMissing"):
            raise self._unavailable(media_id)
        return self._game_name(media, media_id), str(media["zapScript"])

    def _unavailable(self, media_id: int) -> MisterError:
        return MisterError(f"Game {self.name}/{media_id} isn't available on {self.name} any more; search again.")

    async def _meta(self, media_id: int) -> dict[str, Any]:
        try:
            result = await self.zaparoo.call("media.meta", {"mediaId": media_id})
        except ZaparooError as exc:
            raise MisterError(
                f"Game {self.name}/{media_id} isn't in {self.name}'s library any more ({exc}); search again."
            ) from None
        media = result.get("media") if isinstance(result, dict) else None
        if not isinstance(media, dict):
            raise self._unavailable(media_id)
        return media

    def _game_name(self, media: dict[str, Any], media_id: int) -> str:
        title = _dict(media.get("title"))
        return str(title.get("name") or Path(str(media.get("path") or "")).stem or f"game {media_id}")

    async def details(self, media_id: int) -> GameDetails:
        """What Zaparoo knows about a media row. Works on a missing file, unlike a launch."""
        media = await self._meta(media_id)
        title = _dict(media.get("title"))
        system = _dict(title.get("system"))
        tags = _tags(media.get("tags"), title.get("tags"))
        description = _description(media, title)
        types: list[str] | None = None
        if not versions.older_than(self.zaparoo.version, versions.IMAGE_TYPES):
            found = [media.get("availableImageTypes"), title.get("availableImageTypes")]
            types = list(dict.fromkeys(_clip(t, limits.TAG_MAX) for f in found if isinstance(f, list) for t in f))
            types = types[: limits.TAG_TYPES_MAX]
        note = None
        if not description:
            what = "description" if tags else "tags or description"
            note = (
                f"The game is in {self.name}'s library, but Zaparoo has no {what} for it: nothing has been scraped. "
                "Scraping it in Zaparoo's app fills that in."
            )
        return {
            "ref": f"{self.name}/{media_id}",
            "host": self.name,
            "name": _clip(self._game_name(media, media_id), limits.NAME_MAX),
            "system": _clip(system.get("id"), limits.TAG_MAX),
            "system_name": _clip(system.get("name"), limits.NAME_MAX),
            # Never the absolute path: where a relative one isn't given, the file name is enough.
            "path": _clip(media.get("relativePath") or Path(str(media.get("path") or "")).name, limits.PATH_MAX),
            "missing": bool(media.get("isMissing")),
            "tags": tags,
            "description": _clip(description, limits.DESCRIPTION_MAX) or None,
            "description_truncated": len(description) > limits.DESCRIPTION_MAX,
            "image_types": types,
            "cover": None,
            "note": note,
        }

    async def cover(self, media_id: int) -> tuple[bytes, str] | str:
        """(image bytes, content type), or a sentence saying why there is none."""
        if versions.older_than(self.zaparoo.version, versions.COVERS):
            return versions.too_old(self.name, self.zaparoo.version) or ""
        self._limit(self.cover_bucket, "fetch cover art")
        try:
            # No `delivery`: inline is the default, a path on the MiSTer is no use here, and 2.14 to 2.16 refuse the
            # parameter as unknown.
            result = await self.zaparoo.call(
                "media.image", {"mediaId": media_id, "maxSize": limits.COVER_SIZE}, timeout=20.0
            )  # ASSUMPTION Z-META
        except ZaparooError as exc:
            if exc.category == "not_found" or "no image found" in str(exc):
                return (
                    f"Zaparoo on {self.name} has no cover art for this game; scraping it in Zaparoo's app may add some."
                )
            raise MisterError(
                f"Zaparoo on {self.name} couldn't send the cover art: {_clip(exc, limits.PATH_MAX)}"
            ) from None
        answer = _dict(result)
        kind, encoded = str(answer.get("contentType") or ""), answer.get("data")
        if kind not in _IMAGE_TYPES or not isinstance(encoded, str):
            return f"Zaparoo on {self.name} sent cover art in a form this server can't show."
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return f"Zaparoo on {self.name} sent cover art that isn't valid base64."
        if len(data) > limits.COVER_BYTES_MAX:
            return f"The cover art on {self.name} is too large to send ({len(data) // 1024} KiB)."
        return data, kind

    async def launch(self, media_id: int | None, system: str | None) -> Outcome:
        if (media_id is None) == (system is None):
            raise MisterError(
                "Pass exactly one of game (a ref from mister_search_games) or system (from mister_list_systems)."
            )
        self.zaparoo.require()  # a launch goes through it, and "isn't connected" is the useful thing to say
        running = await self.busy()
        if running:
            raise MisterError(
                f"{self.name} is running {running}. Call mister_return_to_menu for {self.name} first (that ends the "
                f"game, so unsaved progress is lost), then launch.{await self._save_first()}"
            )
        if await self.script_running():
            raise MisterError(
                f"A script (possibly Update All) is running on {self.name} and may reboot it, which would end what you "
                "launch. Wait for it to finish, then launch."
            )
        if media_id is not None:
            what, script = await self.game(media_id)
        else:
            assert system is not None
            known = {str(s.get("id")).lower(): str(s.get("id")) for s in await self.systems()}
            if not _SYSTEM_ID.fullmatch(system) or system.lower() not in known:
                raise MisterError(f"{self.name} has no system {system!r}; list_systems shows what it has.")
            system = known[system.lower()]
            what, script = f"the {system} core", f"**launch.system:{system}"
        if self.dry_run:
            return _outcome(self.name, "dry_run", f"DRY RUN: would launch {what} on {self.name} ({script}).")
        self._limit(self.launch_bucket, f"launch {what}")
        try:
            await self.zaparoo.call("run", {"text": script}, timeout=RUN_TIMEOUT)  # ASSUMPTION Z-RUN-WAITS
        except ZaparooError as exc:
            raise run_error(exc, self.name, what) from None
        confirmed = await self._confirm(lambda: self._is_running(media_id is not None))
        warn = "" if confirmed else f"Zaparoo accepted the launch, but {self.name} hasn't reported it running yet."
        unseen = self.unseen_core_warning(script=True)
        return _outcome(self.name, "done", f"Launched {what} on {self.name}.", warn, unseen)

    async def _save_first(self) -> str:
        """For launch's refusal: that the running game's state can be saved, when Zaparoo offers it."""
        with contextlib.suppress(MisterError):
            if self.zaparoo.connected and "save_state" in self._controls(await self.active() or {}):
                return (
                    " To keep the progress, call mister_save_state with a slot before that and check on the TV that it "
                    "worked; not every core has save states."
                )
        return ""

    async def save_state(self, slot: int | None) -> Sent:
        """``save_state`` to a slot. With no slot: ``save_ram`` where the game lists it, else slot 1."""
        return await self.control("save_state", slot)

    async def load_state(self, slot: int) -> Sent:
        return await self.control("load_state", slot)

    async def control(self, wanted: Literal["save_state", "load_state"], slot: int | None) -> Sent:
        """Ask the running game for one of CONTROLS (ASSUMPTION Z-CONTROL).

        The action is one of three constants and the slot a small number, so nothing the model writes reaches
        media.control. ``slot`` is the action's own argument: the parameter of that name beside ``action`` picks
        Zaparoo's media slot (background audio), and is never sent, which means the game.
        """
        self.zaparoo.require()
        if versions.older_than(self.zaparoo.version, versions.SAVE_STATES):
            raise MisterError(versions.too_old(self.name, self.zaparoo.version) or "")
        low, high = SAVE_SLOTS
        if slot is not None and not low <= slot <= high:
            raise MisterError(f"There is no save-state slot {slot}: pass slot {low} to {high}.")
        try:
            active = await self.active()
        except MisterError as exc:
            raise CannotTell(f"Couldn't check what {self.name} is running, so nothing was sent: {exc}") from None
        if active is None:
            raise MisterError(await self._no_game())
        game = _clip(active.get("mediaName") or "a game", limits.NAME_MAX)
        listed = self._controls(active)
        action: Control = "save_ram" if wanted == "save_state" and slot is None and "save_ram" in listed else wanted
        if action not in listed:
            raise MisterError(
                f"Zaparoo doesn't offer {action} for {game} on {self.name}, so nothing was sent. "
                f"It offers: {', '.join(listed) or 'nothing this server can send'}."
            )
        # A demo game is not the person's: a save would replace their own state for it in that slot.
        attract = await self.attract_mode()
        if attract:
            raise MisterError(
                f"{self.name} is in attract mode (SAM), and {game} is its demo, so nothing was sent: saving would "
                "replace your own state in that slot, and loading would last only until the next demo. Start the "
                "game yourself first."
            )
        unsure = "" if attract is False else self._unseen_attract_warning(game)
        number = None if action == "save_ram" else slot or low
        what = action if number is None else f"{action} (slot {number})"
        warnings = [unsure] if unsure else []
        sent: Sent = {
            "host": self.name,
            "outcome": "dry_run",
            "action": action,
            "slot": number,
            "detail": f"DRY RUN: would send {what} to {game} on {self.name}.",
            "warnings": warnings,
        }
        if number is None:
            warnings.append(
                "save_ram is not a save state: progress since the last save inside the game isn't in it. To save the "
                f"exact spot, pass slot ({low} to {high})."
            )
        if self.dry_run:
            return sent
        self._limit(self.control_bucket, f"send {action}")
        params: dict[str, Any] = {"action": action}
        if number is not None:
            params["args"] = {"slot": str(number)}  # Core's args are strings; a number is refused
        try:
            await self.zaparoo.call("media.control", params)
        except ZaparooError as exc:
            raise control_error(exc, self.name, action, game) from None
        sent["outcome"] = "sent"
        if number is None:
            sent["detail"] = (
                f"Sent save_ram to {game} on {self.name}, which asks the core to write its in-game save (battery save "
                "or memory card) to the SD card. Zaparoo doesn't report whether it did."
            )
        else:
            sent["detail"] = (
                f"Sent the {action.replace('_', '-')} key press for slot {number} to {game} on {self.name}. Zaparoo "
                "reports only that the key was pressed, not what the core did: look for the core's own message on "
                "the TV."
            )
        return sent

    async def _no_game(self) -> str:
        """Why there is nothing to save or load. A running script and a bare core both look like this to Zaparoo."""
        why = f"Zaparoo reports no game running on {self.name}, so nothing was sent."
        with contextlib.suppress(CannotTell):
            if await self.script_running():
                return f"{why} A script (possibly Update All) is running there."
        core = await self.core()
        if core and core != MENU_CORE:
            return f"{why} The {core} core is open, but Zaparoo only controls a game it knows about."
        return why

    def _unseen_attract_warning(self, game: str) -> str:
        why = f"SSH isn't set up for {self.name}" if self.shell is None else f"{self.name} gave no clear answer"
        return f"{why}, so this server couldn't tell whether {game} is only an attract mode (SAM) demo."

    async def _is_running(self, game: bool) -> bool:
        if game:
            return await self.active() is not None
        core = await self.core()
        return core is not None and core != MENU_CORE

    async def _confirm(self, check: Any) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CONFIRM_SECONDS
        while True:
            with contextlib.suppress(MisterError):
                if await check():
                    return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.5)

    async def return_to_menu(self) -> Outcome:
        try:
            running = await self.busy()
        except CannotTell:
            running = "whatever was running (it couldn't be checked)"  # the person already agreed to end it
        if running is None:
            detail = f"{self.name} is already in the menu."
            return _outcome(self.name, "unchanged", detail, self.unseen_core_warning())
        if self.dry_run:
            return _outcome(self.name, "dry_run", f"DRY RUN: would stop {running} on {self.name}.")
        self._limit(self.launch_bucket, f"stop {running}")
        # Two ways to the menu: Zaparoo's stop, then MiSTer's command pipe over SSH. The second is for a stop
        # that fails, or is accepted and does nothing: nobody has seen stop work with a launcher as the menu.
        via_zaparoo = self.zaparoo.connected
        stop_error: MisterError | None = None
        confirmed = False
        if via_zaparoo:
            try:
                await self.zaparoo.call("stop")  # ASSUMPTION Z-STOP-MENU
            except MisterError as exc:  # an error reply, no reply, or a lost connection
                stop_error = exc
                if self.shell is None:
                    if isinstance(exc, ZaparooError):
                        raise MisterError(f"Zaparoo on {self.name} couldn't stop {running}: {exc}") from None
                    raise
            else:
                confirmed = await self._confirm(self._in_menu)
        ways = ["Zaparoo's stop"] if via_zaparoo and stop_error is None else []
        pipe_error: MisterError | None = None
        if not confirmed and (self.shell is not None or not via_zaparoo):
            if self.shell is None and self.zaparoo.refusal:
                self.zaparoo.require()  # raises with the setting to change, which beats "set up SSH"
            try:
                await self._ssh("Returning to the menu without Zaparoo").run(Command.MENU)  # ASSUMPTION M-CMD
            except MisterError as exc:
                if not ways:  # nothing reached the MiSTer
                    if stop_error is None:
                        raise
                    raise MisterError(
                        f"Zaparoo on {self.name} couldn't stop {running}: {stop_error}. The menu command over SSH "
                        f"failed too: {exc}"
                    ) from None
                pipe_error = exc
            else:
                ways.append("the menu command over SSH")
                confirmed = await self._confirm(self._in_menu)
        return self._menu_outcome(running, ways, confirmed, via_zaparoo, pipe_error)

    def _menu_outcome(
        self, running: str, ways: list[str], confirmed: bool, via_zaparoo: bool, pipe_error: MisterError | None
    ) -> Outcome:
        """return_to_menu's answer. ``ways`` is what reached the MiSTer; only ``confirmed`` may claim the menu."""
        fell_back = via_zaparoo and "the menu command over SSH" in ways
        if confirmed:
            detail = f"Stopped {running} with {ways[-1]}; {self.name} is back in the menu."
            warn = f"Zaparoo's stop did not return {self.name} to the menu; the menu command over SSH did."
            return _outcome(self.name, "done", detail, warn if fell_back else "")
        detail = f"Sent {' and '.join(ways)} to end {running} on {self.name}, but couldn't confirm it is in the menu."
        warnings = [
            f"Could not confirm that {self.name} is back in the menu; look at the TV, or call mister_get_status."
        ]
        if fell_back:
            warnings.append(
                f"Zaparoo's stop did not return {self.name} to the menu as far as this server could see, so the "
                "menu command was also sent over SSH."
            )
        if pipe_error is not None:
            warnings.append(f"The menu command over SSH could not be sent: {pipe_error}")
        return _outcome(self.name, "done", detail, *warnings)

    async def _in_menu(self) -> bool:
        return await self.busy() is None

    async def screenshot(self) -> tuple[bytes, str]:
        self._limit(self.screenshot_bucket, "take a screenshot")
        result = await self.zaparoo.call("screenshot", timeout=20.0)  # ASSUMPTION Z-SCREENSHOT
        if not isinstance(result, dict) or not isinstance(result.get("data"), str):
            raise MisterError(f"Zaparoo on {self.name} returned no image.")
        try:
            data = base64.b64decode(result["data"], validate=True)
        except (binascii.Error, ValueError):
            raise MisterError(f"Zaparoo on {self.name} returned an image that isn't valid base64.") from None
        return data, str(result.get("path") or "")

    # --- MiSTer.ini --------------------------------------------------------------------------
    async def ini_files(self) -> list[str]:
        return await self._ssh("Reading MiSTer.ini").list_inis()

    async def _ini_path(self, file: str) -> str:
        if not is_ini_name(file):
            raise MisterError(
                f"{file!r} isn't an ini file name this server accepts: MiSTer.ini, MiSTer_<name>.ini, or "
                "INI/<name>.ini. In INI/, the name uses only letters, digits, spaces, and _ - . ( ) +, doesn't "
                "start with a dot, and is at most 50 characters before .ini."
            )
        files = await self.ini_files()
        if file not in files and file != "MiSTer.ini":
            raise MisterError(f"{self.name} has no {file}. It has: {', '.join(files) or '(none)'}.")
        return f"{SD}/{file}"

    async def read_ini(self, file: str) -> IniFile:
        path = await self._ini_path(file)
        shell = self._ssh("Reading MiSTer.ini")
        if not await shell.exists(path):
            return IniFile("")  # no MiSTer.ini yet: MiSTer runs on defaults
        return IniFile((await shell.read(path)).decode("utf-8", errors="replace"))

    async def set_ini(
        self, key: str, value: str | int | float | bool | None, section: str, file: str, dry_run: bool
    ) -> tuple[Outcome, Change, str | None]:
        info = key_info(key)
        name = check_section(section)
        new = None if value is None else check_value(info, value)
        if value is None and not info.settable:
            check_value(info, "")  # raises the "can't be set" error for denied and array keys
        path = await self._ini_path(file)
        ini = await self.read_ini(file)
        change = ini.set(name, info.name.lower(), new)
        what = f"{info.name.lower()} in [{name}] of {file} on {self.name}"
        warn = await self._section_warning(name)
        # Which file is selected is only readable through /dev/mem, so we don't know it: say so instead.
        choices = ["MiSTer.ini", *(f for f in await self.ini_files() if f != "MiSTer.ini")]
        alternates = ""
        if len(choices) > 1:
            alternates = (
                f"{self.name} has more than one INI file: {', '.join(choices)}. A change to {file} counts only "
                "while it is the selected one."
            )
        if not change.changed:
            unchanged = f"{what} is already {new if new is not None else 'unset'}."
            return _outcome(self.name, "unchanged", unchanged, warn, alternates), change, None
        if dry_run or self.dry_run:
            return (
                _outcome(self.name, "dry_run", f"DRY RUN: would set {what} to {new}.", warn, alternates),
                change,
                None,
            )
        self._limit(self.ini_bucket, f"change {what}")
        shell = self._ssh("Editing MiSTer.ini")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = check_path(f"{path}.{stamp}.bak", "write")
        await shell.write_replace(path, change.text.encode(), backup)
        await self._prune_ini_backups(shell, path)
        detail = f"Removed {what}." if new is None else f"Set {what} to {new} (was {change.old or 'unset'})."
        if not alternates:
            detail += " It takes effect the next time a core loads."  # ASSUMPTION M-INI-APPLY
        return _outcome(self.name, "done", detail, warn, alternates), change, backup

    async def _section_warning(self, section: str) -> str:
        """A warning when a core section names no core installed on this MiSTer (it may be a typo)."""
        if section in ("MiSTer", "arcade", "arcade_vertical") or section.startswith("video=") or section.endswith("*"):
            return ""
        if not self.zaparoo.connected:
            return ""
        with contextlib.suppress(MisterError):
            names = {name.lower() for name, _ in (await self.cores()).values()}
            if names and section.lower() not in names:
                return (
                    f"No installed core on {self.name} is called {section}; check the spelling (it's case-insensitive)."
                )
        return ""

    async def _prune_ini_backups(self, shell: MisterShell, path: str) -> None:
        # Exactly this file's: INI/ names may contain dots, so "a.ini." also starts "a.ini.b.ini.<time>.bak".
        ours = re.compile(re.escape(path) + r"\.[0-9]{8}T[0-9]{6}Z\.bak")
        mine = [b for b in await shell.list_backups() if ours.fullmatch(b)]
        for old in mine[: -limits.INI_BACKUPS_KEPT]:
            with contextlib.suppress(MisterError):
                await shell.remove(old)

    # --- saves -------------------------------------------------------------------------------
    async def backup(self, dry_run: bool, progress: Progress | None = None) -> BackupResult:
        shell = self._ssh("Backing up saves")
        if self.app.backup_dir is None:
            raise Unavailable(
                "backup_saves needs a folder to write to: set backup_dir in config.json, or MISTERFPGA_BACKUP_DIR."
            )
        if self._backup_lock.locked():
            raise MisterError(f"A backup of {self.name} is already running.")
        self._limit(self.backup_bucket, "backup saves")
        async with self._backup_lock:
            return await backup_saves(
                shell,
                self.name,
                self.app.backup_dir,
                self.app.backup_keep,
                dry_run=dry_run or self.dry_run,
                progress=progress,
            )

    # --- updates -----------------------------------------------------------------------------
    async def run_update(self) -> Outcome:
        self.zaparoo.require()
        running = await self.busy()
        if running:
            raise MisterError(
                f"{self.name} is running {running}. Update All can reboot the MiSTer, so return to the menu first."
            )
        if self.dry_run:
            return _outcome(self.name, "dry_run", f"DRY RUN: would start Update All on {self.name}.")
        self._limit(self.update_bucket, "start Update All")
        try:
            await self.zaparoo.call("run", {"text": UPDATE_SCRIPT}, timeout=RUN_TIMEOUT)  # ASSUMPTION Z-SCRIPT
        except ZaparooError as exc:
            raise MisterError(f"Zaparoo on {self.name} couldn't start Update All: {exc}") from None
        return _outcome(
            self.name,
            "done",
            f"Update All is running on {self.name}'s screen. It takes a few minutes, and the MiSTer may reboot "
            "when it finishes.",  # ASSUMPTION U-REBOOT
            self.unseen_core_warning(),
        )

    # --- NFC ---------------------------------------------------------------------------------
    async def readers(self) -> list[dict[str, Any]]:
        result = await self.zaparoo.call("readers")
        rows = result.get("readers") if isinstance(result, dict) else None
        return [r for r in rows or [] if isinstance(r, dict)]

    async def mappings(self) -> list[dict[str, Any]]:
        result = await self.zaparoo.call("mappings")
        rows = result.get("mappings") if isinstance(result, dict) else None
        return [r for r in rows or [] if isinstance(r, dict)]

    async def last_card(self) -> tuple[str, datetime] | None:
        """The card on the reader now, else the last one scanned: (uid, when)."""
        result = await self.zaparoo.call("tokens")
        if not isinstance(result, dict):
            return None
        candidates = [t for t in result.get("active") or [] if isinstance(t, dict)]
        if isinstance(result.get("last"), dict):
            candidates.append(result["last"])
        for token in candidates:
            uid = normalize_uid(str(token.get("uid") or ""))
            when = _parse_time(token.get("scanTime"))
            if uid and when is not None:
                return uid, when
        return None

    async def write_card(self, media_id: int, reader: str | None) -> Outcome:
        what, script = await self.game(media_id)
        writable = [
            r for r in await self.readers() if r.get("connected", True) and "write" in (r.get("capabilities") or [])
        ]
        if reader is not None:
            writable = [r for r in writable if reader in (r.get("readerId"), r.get("id"))]
        if not writable:
            raise MisterError(
                f"No NFC reader that can write is connected to {self.name}"
                + (f" with id {reader!r}" if reader else "")
                + ". Plug one in (a PN532 works), or use map_nfc_card with a read-only card."
            )
        if self.dry_run:
            return _outcome(self.name, "dry_run", f"DRY RUN: would write {what} to the card on {self.name}'s reader.")
        self._limit(self.nfc_bucket, f"write {what} to a card")
        params: dict[str, Any] = {"text": script}
        if reader is not None:
            params["readerId"] = writable[0].get("readerId")
        try:
            await self.zaparoo.call("readers.write", params, timeout=WRITE_TIMEOUT)  # ASSUMPTION Z-NFC
        except ZaparooError as exc:
            raise MisterError(f"Writing the card on {self.name} failed: {exc}. Is a card on the reader?") from None
        return _outcome(self.name, "done", f"Wrote {what} to the card on {self.name}'s reader.")

    async def map_card(self, media_id: int, uid: str | None) -> Outcome:
        what, script = await self.game(media_id)
        if uid is not None:
            card = normalize_uid(uid)
            if not card:
                raise MisterError(f"{uid!r} doesn't look like a card UID (hex digits, e.g. 04a2b3c4d5e680).")
        else:
            last = await self.last_card()
            if last is None or datetime.now(UTC) - last[1] > CARD_FRESH:
                raise MisterError(
                    f"No card has been scanned on {self.name} in the last 2 minutes. Scan the card on "
                    f"{self.name}'s reader, then try again (or pass uid)."
                )
            card = last[0]
        for m in await self.mappings():
            if m.get("type") == "uid" and normalize_uid(str(m.get("pattern") or "")) == card:
                label = m.get("label") or m.get("override") or "something"
                raise MisterError(
                    f"Card {card} is already mapped on {self.name} ({label}). Remove that mapping in "
                    "the Zaparoo app first if you want to reuse the card."
                )
        if self.dry_run:
            return _outcome(self.name, "dry_run", f"DRY RUN: would map card {card} to {what} on {self.name}.")
        self._limit(self.nfc_bucket, f"map a card to {what}")
        await self.zaparoo.call(
            "mappings.new",
            {
                "label": f"mcp: {what}"[:100],
                "enabled": True,
                "type": "uid",
                "match": "exact",
                "pattern": card,
                "override": script,
            },
        )
        return _outcome(self.name, "done", f"Card {card} now launches {what} on {self.name}.")


def normalize_uid(uid: str) -> str:
    """Zaparoo's UID normal form: no spaces or colons, lower case (ASSUMPTION Z-NFC); '' if it isn't hex."""
    s = uid.replace(" ", "").replace(":", "").replace("-", "").lower()
    return s if _UID.fullmatch(s) else ""


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)
