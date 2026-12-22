"""`doctor`: check each MiSTer layer by layer, and say what failed and what to do. Read-only.

The layers, in the order a failure in one explains the next:

  config     config.json parses; hosts, ssh and backup_dir settings make sense
  zaparoo    TCP to the Zaparoo port -> the WebSocket API -> version -> the media library
  ssh        key and pinned host key set -> login -> /tmp/CORENAME -> MiSTer.ini tracking settings
  backups    backup_dir exists and is writable

Nothing here changes a MiSTer: no launches, no screenshots (they write a file),
no INI writes. `--dump DIR` also writes each MiSTer's read-only answers
(redacted) to DIR/<host>.json; those recordings can go in
tests/fixtures/recorded/ so test_recorded.py replays real answers against the
parsing code.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import build, versions
from .assumptions import ASSUMPTIONS
from .backup import slug
from .config import Settings
from .errors import Forbidden, MethodMissing, MisterError, ZaparooError
from .host import MisterHost
from .ini import IniFile
from .logsafe import redact
from .ssh import SD, Command
from .zaparoo import KIOSK_OFF, Refusal

Level = Literal["ok", "warn", "fail", "skip"]

REFUSAL_FIX: dict[Refusal, str] = {
    "api_key": "Remove api_keys from Zaparoo's auth.toml on the MiSTer (docs/DESIGN.md §1.4).",
    "pairing": f"{KIOSK_OFF[0].upper()}{KIOSK_OFF[1:]}, or set encryption off in Zaparoo's settings "
    "(docs/DESIGN.md §1.4).",
}


@dataclass
class Step:
    layer: str
    check: str
    level: Level
    detail: str
    fix: str = ""


@dataclass
class Report:
    host: str
    steps: list[Step] = field(default_factory=list)

    def add(self, layer: str, check: str, level: Level, detail: str, fix: str = "") -> Level:
        self.steps.append(Step(layer, check, level, detail, fix))
        return level


async def _tcp(host: str, port: int, timeout: float) -> str | None:
    """None when something accepts TCP on host:port, else why not."""
    try:
        async with asyncio.timeout(timeout):
            _, writer = await asyncio.open_connection(host, port)
        writer.close()
        await writer.wait_closed()
        return None
    except TimeoutError:
        return "timed out: is the MiSTer switched on and on the network?"
    except OSError as exc:
        if exc.errno == errno.ECONNREFUSED:
            return (
                "connection refused: the MiSTer is up, but Zaparoo Core isn't listening (not installed, or not started)"
            )
        return f"{exc.__class__.__name__}: {exc}"


def _check_version(r: Report, host: str, version: str | None) -> None:
    """Where launching a game, the main thing this server does, can't work is a fail; anything else missing warns."""
    old = versions.too_old(host, version)
    if versions.older_than(version, versions.LAUNCH_BY_REF):
        r.add("zaparoo", "version", "fail", old or "", versions.UPDATE)
    elif versions.older_than(version, versions.SLOT_FIX):  # ASSUMPTION Z-SLOT
        start = f"{old} Also" if old else f"Zaparoo Core {version}"
        r.add(
            "zaparoo",
            "version",
            "warn",
            f"{start}: on MiSTer firmware 20261203 or later, some games (NES, SNES, and GBA among them) may open "
            f"their core without loading. {versions.dotted(versions.SLOT_FIX)} has the newer "
            "launcher catalog.",
            versions.UPDATE,
        )
    elif versions.parse(version) is None:
        detail = f"{version or 'unknown'} isn't a release number (a development build?): treated as new enough"
        r.add("zaparoo", "version", "ok", detail)
    else:
        r.add("zaparoo", "version", "ok", f"Zaparoo Core {version}")


async def _check_access(r: Report, h: MisterHost, recorded: dict[str, Any]) -> None:
    """What Zaparoo actually granted this unauthenticated client (ASSUMPTION Z-LEGACY-CAPS)."""
    if versions.older_than(h.zaparoo.version, versions.ACCESS):
        r.add("zaparoo", "access", "skip", f"Zaparoo Core reports it from {versions.dotted(versions.ACCESS)}")
        return
    try:
        answer = await h.zaparoo.call("clients.current")
    except MethodMissing as exc:
        r.add("zaparoo", "access", "skip", str(exc))
        return
    recorded["clients.current"] = answer
    info = answer if isinstance(answer, dict) else {}
    access = str(info.get("access") or "not reported")
    granted = [str(c) for c in info.get("capabilities") or []]
    detail = f"{access}; capabilities: {', '.join(granted) or 'none'}"
    if access == "legacy" and "screenshot" not in granted:
        r.add(
            "zaparoo",
            "access",
            "warn",
            f"{detail}. screenshot isn't among them, so mister_take_screenshot will be refused",
            versions.UPDATE,
        )
    else:
        r.add("zaparoo", "access", "ok", detail)


async def _record_meta(h: MisterHost, recorded: dict[str, Any]) -> None:
    """One game's media.meta, so a hardware run captures its real shape (ASSUMPTION Z-META).

    Taken from the search above, a row with cover art first: it has the most fields to show.
    """
    search = recorded.get("media.search")
    rows = search.get("results") if isinstance(search, dict) else None
    ids = [r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("mediaId"), int)]
    if not ids:
        return
    row = next((r for r in ids if r.get("hasCover")), ids[0])
    with contextlib.suppress(MethodMissing):
        recorded["media.meta"] = _scrub_meta(await h.zaparoo.call("media.meta", {"mediaId": row["mediaId"]}))


def _scrub_meta(value: Any, key: str = "") -> Any:
    """media.meta without what doesn't belong in a public fixture; the shape stays.

    Folders are the owner's own (a USB drive, a network share, a folder named after a person), and properties
    hold file paths and scraped descriptions, which are somebody else's text. Only their length is kept.
    """
    if isinstance(value, dict):
        if key == "properties":
            return {
                k: {**v, "text": f"({len(str(v.get('text') or ''))} characters)"} if isinstance(v, dict) else None
                for k, v in value.items()
            }
        return {k: _scrub_meta(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_meta(v) for v in value]
    if not isinstance(value, str) or not value:
        return value
    parts = value.replace("\\", "/").rstrip("/").split("/")
    if key == "path":
        return f"/redacted/{parts[-1]}"
    if key == "parentDir":
        return "/redacted"
    if key == "relativePath":
        return f"{parts[0]}/{parts[-1]}" if len(parts) > 1 else value
    if key == "zapScript" and (value.startswith("/") or value.count("/") > 1):
        return "(a path)"
    return value


async def check_host(h: MisterHost, settings: Settings, timeout: float, dump: Path | None) -> Report:
    r = Report(h.name)
    s = h.settings
    recorded: dict[str, Any] = {}

    # --- zaparoo ---------------------------------------------------------------------------------
    why = await _tcp(s.host, s.zaparoo_port, timeout)
    if why is not None:
        r.add(
            "zaparoo",
            f"TCP {s.zaparoo_port}",
            "fail",
            why,
            "Install Zaparoo from Update All (Tools & Scripts), then Scripts → zaparoo → enable the service.",
        )
    else:
        r.add("zaparoo", f"TCP {s.zaparoo_port}", "ok", "something is listening")
        await h.zaparoo.start()
        try:
            async with asyncio.timeout(timeout + 2):
                await h.zaparoo.tried.wait()
        except TimeoutError:
            pass
        if h.zaparoo.refusal is not None:  # it is Zaparoo, and it is saying no
            r.add("zaparoo", "access", "fail", h.zaparoo.error or "refused", REFUSAL_FIX[h.zaparoo.refusal])
        elif not h.zaparoo.connected:
            r.add(
                "zaparoo",
                "WebSocket API",
                "fail",
                h.zaparoo.error or "no answer",
                "Check zaparoo_port, and that this is Zaparoo Core (http://<mister>:7497/app/ should open).",
            )
        else:
            r.add("zaparoo", "WebSocket API", "ok", f"Zaparoo Core {h.zaparoo.version or '(version unknown)'}")
            _check_version(r, h.name, h.zaparoo.version)
            try:
                await _check_access(r, h, recorded)
                media = await h.zaparoo.call("media")
                recorded["media"] = media
                db = media.get("database", {}) if isinstance(media, dict) else {}
                if db.get("exists"):
                    r.add("zaparoo", "media library", "ok", f"{db.get('totalMedia', '?')} games indexed")
                else:
                    r.add(
                        "zaparoo",
                        "media library",
                        "warn",
                        "no games indexed yet",
                        "Open Zaparoo's web UI and update the media database, or search_games finds nothing.",
                    )
                for method, params in (
                    ("version", None),
                    ("systems", None),
                    ("launchers", None),
                    ("readers", None),
                    ("mappings", None),
                    ("media.search", {"query": "", "maxResults": 5}),
                ):
                    # An old Zaparoo lacks some of these: the version line has said so, and the rest still run.
                    with contextlib.suppress(MethodMissing):
                        recorded[method] = await h.zaparoo.call(method, params)
                await _record_meta(h, recorded)
            except (Forbidden, ZaparooError) as exc:
                # An error with another category is a failed call, not a refusal. Core before 2.20.0 sends none.
                if isinstance(exc, ZaparooError) and exc.category is not None:
                    r.add("zaparoo", "read-only calls", "fail", str(exc))
                else:
                    r.add(
                        "zaparoo",
                        "legacy access",
                        "fail",
                        str(exc),
                        "Zaparoo refused this unauthenticated client. Check that kiosk mode and encryption are off "
                        "and that no API key is configured (docs/DESIGN.md §1.4).",
                    )
            except MisterError as exc:  # a timeout or a lost connection is not a refusal
                r.add("zaparoo", "read-only calls", "fail", str(exc))
        await h.zaparoo.stop()

    # --- ssh -------------------------------------------------------------------------------------
    if h.shell is None:
        r.add(
            "ssh",
            "configured",
            "skip",
            "no ssh entry: INI, backups, attract detection and core name are off",
            "ssh-copy-id root@<mister> (password 1), then mcp-server-misterfpga check --host <address> --ssh",
        )
    else:
        try:
            core = (await h.shell.run(Command.CORENAME)).strip()
            r.add("ssh", "login", "ok", f"logged in as {h.shell.settings.user}; running core: {core or '?'}")
            text = (
                (await h.shell.read(f"{SD}/MiSTer.ini")).decode("utf-8", "replace")
                if await h.shell.exists(f"{SD}/MiSTer.ini")
                else ""
            )
            ini = IniFile(text).sections()
            main = next((v for k, v in ini.items() if k.lower() == "mister"), {})
            missing = [k for k in ("recents", "log_file_entry") if main.get(k) != "1"]
            if missing:
                r.add(
                    "ssh",
                    "tracking settings",
                    "warn",
                    f"{', '.join(missing)} not 1 in [MiSTer]: Zaparoo may not identify games launched from the menu",
                    "set_ini key=recents value=1 and key=log_file_entry value=1 (Zaparoo's own advice).",
                )
            else:
                r.add("ssh", "tracking settings", "ok", "recents=1 and log_file_entry=1")
            # IniFile lower-cases keys, so this matches VIDEO_MODE or Video_Mode too. A missing MiSTer.ini
            # reaches here as an empty [MiSTer], which is the same answer: no mode is set.
            video = main.get("video_mode", "").strip()
            if video:
                r.add("ssh", "video mode", "ok", f"video_mode={video} in [MiSTer]")
            else:
                r.add(
                    "ssh",
                    "video mode",
                    "warn",
                    "MiSTer.ini sets no video_mode, so MiSTer picks the display's preferred mode from its EDID. "
                    "On one setup (an AV receiver to a 4K TV) that gave no picture. On most setups nothing is wrong.",
                    "If the screen stays black: set_ini key=video_mode value=0 (720p60).",
                )
        except MisterError as exc:
            r.add("ssh", "login", "fail", str(exc))
        finally:
            await h.shell.close()

    # --- backups ---------------------------------------------------------------------------------
    if settings.backup_dir is None:
        r.add(
            "backups",
            "backup_dir",
            "skip",
            "not set: backup_saves is off",
            "Set backup_dir in config.json or MISTERFPGA_BACKUP_DIR to any writable folder.",
        )
    elif not settings.backup_dir.is_dir():
        r.add("backups", "backup_dir", "fail", f"{settings.backup_dir} doesn't exist or isn't mounted")
    else:
        try:
            with tempfile.NamedTemporaryFile(dir=settings.backup_dir):
                pass
            r.add("backups", "backup_dir", "ok", f"{settings.backup_dir} is writable")
        except OSError as exc:
            r.add("backups", "backup_dir", "fail", f"can't write to {settings.backup_dir}: {exc}")

    if dump is not None and recorded:
        dump.mkdir(parents=True, exist_ok=True)
        (dump / f"{slug(h.name)}.json").write_text(redact(json.dumps(recorded, indent=1)) + "\n")
    return r


def install_report() -> Report:
    """The run-level line: which build answers, and a warning when it is not the deployed release.

    It is a report of its own, named ``(install)`` like ``(config)``, so the per-MiSTer ``Report``
    shape and the ``--json`` list stay as they were: it comes first, before the MiSTers.
    """
    r = Report("(install)")
    b = build.running_build()
    stale = build.stale_install()
    detail = f"{b.described}, from {b.venv}"
    if stale is None:
        r.add("install", "build", "ok", detail)
    else:
        r.add("install", "build", "warn", f"{detail}; {stale}", f"{b.venv.parent / 'current' / 'run.sh'} doctor")
    return r


async def run(settings: Settings, only: str | None, timeout: float, dump: Path | None) -> list[Report]:
    reports: list[Report] = [install_report()]
    if settings.problems or not settings.hosts:
        cfg = Report("(config)")
        for p in settings.problems:
            cfg.add("config", "config.json", "warn", p)
        if not settings.hosts:
            cfg.add(
                "config",
                "hosts",
                "fail",
                "no MiSTer configured",
                "mcp-server-misterfpga check --host <address> (see the README's 'Set up your MiSTer')",
            )
        reports.append(cfg)
    for hs in settings.hosts:
        h = MisterHost(hs, settings)
        if only is None or h.answers_to(only):
            reports.append(await check_host(h, settings, timeout, dump))
    return reports


def render(reports: list[Report], as_json: bool) -> str:
    if as_json:
        return json.dumps([{"host": r.host, "steps": [asdict(s) for s in r.steps]} for r in reports], indent=1)
    marks = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL", "skip": "--  "}
    lines: list[str] = []
    for r in reports:
        lines.append(f"\n{r.host}")
        for s in r.steps:
            lines.append(f"  [{marks[s.level]}] {s.layer:<8} {s.check}: {s.detail}")
            if s.fix and s.level != "ok":
                lines.append(f"         fix: {s.fix}")
    pending = [a for a in ASSUMPTIONS if a.status != "hardware-verified"]
    if pending:
        lines.append(f"\n{len(pending)} protocol assumptions not yet checked on hardware (HARDWARE_VALIDATION.md):")
        lines += [f"  {a.id:<15} {a.confidence:<6} {a.status}" for a in pending]
    return "\n".join(lines).lstrip("\n")


def exit_code(reports: list[Report]) -> int:
    return 1 if any(s.level == "fail" for r in reports for s in r.steps) else 0
