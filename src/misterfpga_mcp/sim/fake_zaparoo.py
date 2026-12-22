"""A fake Zaparoo Core: the real JSON-RPC-over-WebSocket protocol on a real socket.

The server's own ZaparooClient connects to it exactly as it would to a MiSTer,
so tests exercise framing, id matching, notifications, errors and reconnects,
not a mock of our own code. It follows Zaparoo's documented contract
(docs/api/*.md in zaparoo-core): response and notification shapes, the
``data.category`` on run errors, ``ping``/``pong``, and the legacy-access
rules (methods a remote unauthenticated client may not call are refused).
Its switches turn an unauthenticated client away as Core's settings do
(ASSUMPTION Z-REFUSED): ``api_key``, ``encryption``, and ``set_kiosk``.

It also records every method it receives, so tests can assert what the server
did *not* send.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any

from aiohttp import WSMsgType, web

from .. import versions
from .device import SAVE_STATE_CORES, FakeDevice, now, tiny_png

log = logging.getLogger(__name__)

# Methods a legacy (unauthenticated, remote) client is refused on MiSTer (ASSUMPTION Z-LEGACY-CAPS).
LEGACY_REFUSED = {
    "device.status",
    "device.power.reboot",
    "device.power.shutdown",
    "update.check",
    "update.apply",
    "settings.update",
    "settings.backup",
    "clients",
}


# The first release with each method and field a real Core gained over time, read from its tags. Kept apart
# from versions.py on purpose: a simulator built from the table under test would agree with any mistake in it.
METHODS_SINCE = {
    "media.history": (2, 10, 0),
    "media.history.top": (2, 10, 0),
    "media.control": (2, 10, 0),
    "screenshot": (2, 10, 0),
    "media.meta": (2, 12, 0),
    "media.image": (2, 12, 0),
    "launchers": (2, 12, 0),
    "clients.current": (2, 16, 0),
}


# Fixture keys that media.meta and media.image answer from; search results don't carry them.
_META_ONLY = {"titleTags", "description", "cover"}


class RpcError(Exception):
    def __init__(self, message: str, code: int = 1, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class FakeZaparoo:
    def __init__(self, device: FakeDevice, host: str = "127.0.0.1", port: int = 0) -> None:
        self.device = device
        self.host = host
        self.port = port
        self.received: list[tuple[str, Any]] = []  # (method, params), in order
        self.pings = 0
        self.version = "2.25.0"  # set before a client connects: the client reads it once per connection
        self.background: dict[str, Any] | None = None  # the track in the background audio slot
        self.silent = False  # True: accept frames but never answer (a hung Core)
        self.api_key = False  # True: the upgrade is answered with 401
        self.encryption = False  # True: a plaintext frame is answered with -32002, and the socket closed
        self.kiosk = False  # set_kiosk() changes it
        self.refusal_has_null_id = True  # as Core sends -32002; False puts the request's id on it
        self.refusals = 0
        self.capabilities = ["input", "profiles.manage", "screenshot", "settings.write"]  # MiSTer's legacy grant
        # method -> result to answer with instead of the simulated one: replays a real MiSTer's recorded
        # answers (doctor --dump) through the server's parsing code (tests/test_recorded.py).
        self.recorded: dict[str, Any] = {}
        self._sockets: set[web.WebSocketResponse] = set()
        self._tasks: set[asyncio.Task[None]] = set()  # in-flight answers (kept so they aren't garbage collected)
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    @property
    def methods(self) -> list[str]:
        return [m for m, _ in self.received]

    async def start(self) -> int:
        app = web.Application()
        app.router.add_get("/api/v0.1", self._ws)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        server = self._site._server
        assert server is not None
        self.port = int(server.sockets[0].getsockname()[1])  # type: ignore[attr-defined]
        return self.port

    async def stop(self) -> None:
        for ws in list(self._sockets):
            await ws.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def set_kiosk(self, on: bool) -> None:
        """The lock. Turning it on also closes the unpaired clients already connected."""
        self.kiosk = on
        if on:
            await self.drop_connections()

    async def drop_connections(self) -> None:
        """Close every client connection, as a Core restart would."""
        for ws in list(self._sockets):
            await ws.close()

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        frame = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
        for ws in list(self._sockets):
            if not ws.closed:
                await ws.send_str(frame)

    async def play(self, media_id: int) -> None:
        """Someone picks a game from the MiSTer's own menu; Zaparoo notices (ASSUMPTION Z-TRACKS-MENU)."""
        media = self.device.by_id(media_id)
        if media is None:
            raise KeyError(media_id)
        await self._started(self.device.start_game(media))

    async def play_background(self, name: str) -> None:
        """A track or radio station starts behind whatever is on screen; one already there is replaced.

        It isn't the active media, and it gets no history entry of its own. A real Core also splits the
        running game's history row here (ASSUMPTION Z-BG-HISTORY), which the fake doesn't model.
        """
        if self.background:
            await self.stop_background("replaced")
        self.background = {
            "systemId": "MusicTrack",
            "systemName": "Music",
            "mediaName": name,
            "mediaPath": f"/media/fat/music/{name}.mp3",
            "launcherId": "native-audio",
        }
        await self._started(self.background, slot="background")

    async def stop_background(self, reason: str = "stopped") -> None:
        track, self.background = self.background, None
        if track:
            await self._stopped({**track, "elapsed": 0}, reason, slot="background")

    async def _started(self, media: dict[str, Any], slot: str = "primary") -> None:
        params = {k: media[k] for k in ("systemId", "systemName", "mediaPath", "mediaName")}
        if not self._older((2, 15, 0)):
            params["slot"] = slot
        await self.notify("media.started", params)  # ASSUMPTION Z-NOTIFY: the documented payload

    async def _stopped(self, params: dict[str, Any], reason: str, slot: str = "primary") -> None:
        if not self._older((2, 15, 0)):
            params["slot"] = slot
        if not self._older((2, 21, 0)):
            params["reason"] = reason
        await self.notify("media.stopped", params)

    async def quit_game(self, reason: str = "exited") -> None:
        """Back to the menu (Zaparoo's stop, or the player quitting); recorded in history, then notified."""
        stopped = self.device.to_menu()
        if stopped and self._older((2, 7, 0)):
            await self.notify("media.stopped", {})  # no params yet, so no elapsed
        elif stopped:
            await self._stopped(
                {
                    **{k: stopped[k] for k in ("systemId", "systemName", "mediaName", "mediaPath", "launcherId")},
                    "elapsed": self.device.history[0]["playTime"],  # ASSUMPTION Z-NOTIFY: seconds played
                },
                reason,
            )

    async def scan_card(self, uid: str) -> None:
        token = self.device.scan(uid)
        await self.notify("tokens.added", token)

    @property
    def _pairing_required(self) -> bool:
        return self.encryption or self.kiosk

    async def _refuse(self, ws: web.WebSocketResponse, frame: str) -> None:
        self.refusals += 1
        req_id = None
        if not self.refusal_has_null_id and frame != "ping":
            req_id = json.loads(frame).get("id")
        err = {"code": -32002, "message": "encryption required for remote connections"}
        await ws.send_str(json.dumps({"jsonrpc": "2.0", "id": req_id, "error": err}))
        await ws.close()

    async def _ws(self, request: web.Request) -> web.StreamResponse:
        if self.api_key and not self._pairing_required:  # with pairing required, the first frame decides instead
            return web.Response(status=401, text="Unauthorized: API key required")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._sockets.add(ws)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                if self._pairing_required:
                    await self._refuse(ws, msg.data)
                    break
                if msg.data == "ping":
                    self.pings += 1
                    await ws.send_str("pong")
                    continue
                task = asyncio.create_task(self._answer(ws, msg.data))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        finally:
            self._sockets.discard(ws)
        return ws

    async def _answer(self, ws: web.WebSocketResponse, text: str) -> None:
        try:
            req = json.loads(text)
        except ValueError:
            await ws.send_str(json.dumps({"jsonrpc": "2.0", "error": {"code": -32700, "message": "parse error"}}))
            return
        method, params, req_id = req.get("method"), req.get("params"), req.get("id")
        self.received.append((method, params))
        if self.silent:
            return
        try:
            result = await self._call(str(method), params if isinstance(params, dict) else {})
            result = self._as_version(str(method), result)
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "result": result}
        except RpcError as exc:
            err: dict[str, Any] = {"code": exc.code, "message": str(exc)}
            if exc.data:
                err["data"] = exc.data
            reply = {"jsonrpc": "2.0", "id": req_id, "error": err}
        if not ws.closed:
            await ws.send_str(json.dumps(reply))

    def _older(self, than: tuple[int, int, int]) -> bool:
        parsed = versions.parse(self.version)
        return parsed is not None and parsed < than

    def _as_version(self, method: str, result: Any) -> Any:
        """Drop the fields this version doesn't send yet (copies: the device's own records stay whole)."""
        drop: set[str] = set()
        if self._older((2, 12, 0)):
            drop.add("mediaId")
        if method == "media.meta" and self._older((2, 20, 0)):
            drop.add("zapScript")
        if self._older((2, 14, 0)):
            drop.add("availableImageTypes")
        if method == "launchers" and self._older((2, 17, 0)):
            drop.add("misterCore")
        if self._older((2, 21, 0)):
            drop.add("launcherControls")  # the field is older, but no MiSTer core had controls to list
        if self._older((2, 7, 0)):
            drop |= {"totalMedia", "zapScript"}
            if method == "media.active" and result:
                result = {**result, "started": "0001-01-01T00:00:00Z"}

        def strip(value: Any) -> Any:
            if isinstance(value, dict):
                return {k: strip(v) for k, v in value.items() if k not in drop}
            return [strip(v) for v in value] if isinstance(value, list) else value

        return strip(result) if drop else result

    # --- methods ---------------------------------------------------------------------------------
    async def _call(self, method: str, p: dict[str, Any]) -> Any:
        d = self.device
        if method in self.recorded:
            return self.recorded[method]
        if method in LEGACY_REFUSED:
            raise RpcError("not permitted for this client", data={"category": "forbidden", "reason": "role"})
        if method in METHODS_SINCE and self._older(METHODS_SINCE[method]):
            raise RpcError("Method not found", code=-32601)
        if method == "version":
            return {"version": self.version, "platform": "mister"}
        if method == "clients.current":
            access = {} if self._older((2, 17, 0)) else {"access": "legacy"}
            return {**access, "paired": False, "role": None, "capabilities": list(self.capabilities)}
        if method == "media":
            return {
                "database": {"exists": True, "indexing": False, "optimizing": False, "totalMedia": len(d.media)},
                "active": [d.active] if d.active else [],
            }
        if method == "media.active":
            return d.active
        if method == "media.control":
            return self._control(p)
        if method == "media.search":
            words = str(p.get("query") or "").lower().split()
            systems = {s.lower() for s in p.get("systems") or []}
            rows = [
                m
                for m in d.media
                if all(w in m["name"].lower() or w in m["path"].lower() for w in words)
                and (not systems or m["system"]["id"].lower() in systems)
                and self._has_tags(m, p.get("tags"))
            ]
            limit = int(p.get("maxResults") or 100)
            return {
                "results": [{k: v for k, v in m.items() if k not in _META_ONLY} for m in rows[:limit]],
                "total": min(len(rows), limit),
                "pagination": {"hasNextPage": len(rows) > limit, "pageSize": limit},
            }
        if method == "media.meta":
            m = self._row(p)
            properties: dict[str, Any] = {}
            if m.get("description"):
                properties["property:description"] = {"text": m["description"], "contentType": ""}
            return {
                "media": {
                    "path": m["path"],
                    "relativePath": m.get("relativePath"),
                    "zapScript": m["zapScript"],
                    "parentDir": m["path"].rsplit("/", 1)[0],
                    "isMissing": bool(m.get("isMissing")),
                    "tags": m.get("tags", []),
                    "properties": {},
                    "availableImageTypes": ["boxart"] if m.get("cover") else [],
                    "title": {
                        "slug": m["name"].lower(),
                        "name": m["name"],
                        "system": m["system"],
                        "tags": m.get("titleTags", []),
                        "properties": properties,
                    },
                }
            }
        if method == "media.image":
            return self._image(p)
        if method == "media.history":
            return {"entries": d.history[: int(p.get("limit") or 25)]}
        if method == "media.history.top":
            totals: dict[int, dict[str, Any]] = {}
            for e in d.history:
                t = totals.setdefault(
                    e["mediaId"],
                    {
                        **{k: e[k] for k in ("mediaId", "systemId", "systemName", "mediaName", "mediaPath")},
                        "totalPlayTime": 0,
                        "sessionCount": 0,
                        "lastPlayedAt": e["startedAt"],
                    },
                )
                t["totalPlayTime"] += e["playTime"]
                t["sessionCount"] += 1
            ranked = sorted(totals.values(), key=lambda t: -t["totalPlayTime"])
            return {"entries": ranked[: int(p.get("limit") or 25)]}
        if method == "systems":
            return {"systems": d.systems()}
        if method == "launchers":
            return {"launchers": d.launchers()}
        if method == "run":
            return await self._run(str(p.get("text") or ""))
        if method == "stop":
            await self.quit_game("stopped")
            return None
        if method == "screenshot":
            data = tiny_png()
            path = "/media/fat/screenshots/MiSTer_sim.png"
            (d.sd / path.lstrip("/")).write_bytes(data)
            return {"path": path, "data": base64.b64encode(data).decode(), "size": len(data)}
        if method == "readers":
            return {"readers": d.fixture.get("readers", [])}
        if method == "readers.write":
            if not any("write" in r.get("capabilities", []) for r in d.fixture.get("readers", [])):
                raise RpcError("no writable reader")
            d.cards_written.append(str(p.get("text")))
            return None
        if method == "mappings":
            return {"mappings": d.mappings}
        if method == "mappings.new":
            d.mappings.append({"id": str(len(d.mappings) + 1), "added": now(), **p})
            return None
        if method == "tokens":
            return {"active": d.tokens_active, "last": d.last_token}
        raise RpcError(f"method not found: {method}", code=-32601)

    def _has_tags(self, media: dict[str, Any], wanted: Any) -> bool:
        if not wanted or self._older((2, 7, 0)):  # an older Core ignores the parameter
            return True
        has = {f"{t['type']}:{t['tag']}" for t in media.get("tags", [])}
        return all(tag in has for tag in wanted)

    def _row(self, p: dict[str, Any]) -> dict[str, Any]:
        m = self.device.by_id(int(p.get("mediaId") or -1))
        if m is None:
            raise RpcError("media not found", data={"category": "media_not_found"})
        return m

    def _image(self, p: dict[str, Any]) -> dict[str, Any]:
        """media.image (ASSUMPTION Z-META): 2.13.0 began refusing unknown params, 2.14.0 added maxSize."""
        known = {"mediaId", "system", "path", "imageTypes"}
        if not self._older((2, 14, 0)):
            known.add("maxSize")
        if not self._older((2, 17, 0)):
            known.add("delivery")
        if not self._older((2, 13, 0)) and set(p) - known:
            raise RpcError("invalid params: unknown field", data={"category": "invalid_params"})
        m = self._row(p)
        if not m.get("cover"):
            raise RpcError(f"no image found for media: path={m['path']!r}", data={"category": "not_found"})
        data = base64.b64encode(tiny_png()).decode()
        return {"contentType": "image/png", "data": data, "typeTag": "property:image-boxart"}

    def _control(self, p: dict[str, Any]) -> None:
        """media.control (ASSUMPTION Z-CONTROL). Its errors carry a category only since 2.25.0."""

        def error(message: str, category: str) -> RpcError:
            return RpcError(message, data=None if self._older((2, 25, 0)) else {"category": category})

        action, args = p.get("action"), p.get("args") or {}
        if not isinstance(action, str) or not all(isinstance(v, str) for v in args.values()):
            raise error("invalid params: args must be string", "invalid_params")
        media = self.background if p.get("slot") == "background" else self.device.active
        if media is None:
            raise error("no active media", "not_found")
        controls = [] if self._older((2, 21, 0)) else media.get("launcherControls", [])
        if not controls:
            raise error(f"launcher {media['launcherId']}: no control capabilities", "unsupported")
        if action not in controls:
            raise error(f'action "{action}" not supported by launcher {media["launcherId"]}', "unsupported")
        if action in ("save_state", "load_state"):
            slot = args.get("slot") or "1"
            if slot not in ("1", "2", "3", "4"):
                raise error(f'control action "{action}" failed: invalid control argument', "invalid_params")
            if self.device.core not in SAVE_STATE_CORES:
                raise error(
                    f'control action "{action}" failed: the running core does not support save states '
                    f"({self.device.core}): control not available for the running media",
                    "internal",
                )
        self.device.controls_sent.append((action, args))

    async def _run(self, text: str) -> None:
        d = self.device
        if text.startswith("**launch.system:"):
            system = text.split(":", 1)[1]
            if d.core_for(system) is None:
                raise RpcError(
                    "this launcher's plugin for this system is not installed",
                    data={"category": "launch_repair", "reason": "launcher_plugin_missing"},
                )
            d.start_core(system)
            return None
        if text.startswith("**mister.script:"):
            d.scripts_run.append(text.split(":", 1)[1])
            return None
        media = d.by_script(text)
        if media is None:
            raise RpcError("media not found", data={"category": "media_not_found"})
        if media.get("coreMissing"):
            raise RpcError(
                "this launcher's plugin for this system is not installed",
                data={"category": "launch_repair", "reason": "launcher_plugin_missing"},
            )
        await self._started(d.start_game(media))
        return None
