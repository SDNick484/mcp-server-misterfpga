"""Old Zaparoo versions: what is listed, what says "update Zaparoo", and that newer ones are left alone."""

from __future__ import annotations

import json
import logging

import pytest

from misterfpga_mcp import doctor, track, versions
from misterfpga_mcp.config import load_settings
from misterfpga_mcp.host import MisterHost
from misterfpga_mcp.sim import fake_zaparoo
from misterfpga_mcp.sim.harness import Simulation

from .conftest import connect, error, family, office, ok, wait_until

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("text", "parsed"),
    [
        ("2.6.2", (2, 6, 2)),
        ("v2.25.0", (2, 25, 0)),
        ("2.20.0-beta.1", (2, 20, 0)),
        ("2.7.1-nightly.20251218.0357", (2, 7, 1)),
        ("DEVELOPMENT", None),
        ("2.20", None),
        ("", None),
        (None, None),
    ],
)
def test_parse(text, parsed):
    assert versions.parse(text) == parsed


@pytest.mark.parametrize(
    ("version", "capabilities"),
    [
        ("2.9.1", set()),
        ("2.10.0", {"history", "screenshot"}),
        ("2.19.0", {"history", "screenshot"}),
        ("2.20.0", {"history", "screenshot", "launch", "nfc_write", "nfc_map"}),
        ("2.21.0", {"history", "screenshot", "launch", "nfc_write", "nfc_map", "save_state"}),
    ],
)
def test_the_boundaries(version, capabilities):
    lacking = {c for f in versions.missing(version) for c in f.capabilities}
    assert {"history", "screenshot", "launch", "nfc_write", "nfc_map", "save_state"} - lacking == capabilities


def test_the_minimum_is_the_newest_thing_a_tool_needs():
    """Otherwise too_old would say "2.20.0 is older than 2.20.0"."""
    assert max(f.since for f in versions.FEATURES) == versions.MINIMUM


async def test_2_6_2_lists_only_what_works_and_says_update(configured: Simulation):
    family(configured).zaparoo.version = "2.6.2"
    c = await connect()
    try:
        status = ok(await c.call_tool("mister_get_status", {"host": "Family Room"}))["hosts"][0]
        assert not {"launch", "history", "screenshot", "nfc_write", "nfc_map"} & set(status["capabilities"])
        assert {"search", "nfc_read", "update", "ini_write", "backup_saves"} <= set(status["capabilities"])
        (limitation,) = status["limitations"]
        for part in ("2.6.2", "2.21.0", "play history", "screenshots", "launching a game", "Update All"):
            assert part in limitation

        for tool in ("mister_play_history", "mister_list_systems", "mister_take_screenshot"):
            why = error(await c.call_tool(tool, {"host": "Family Room"}))
            assert "2.6.2" in why and "2.21.0" in why and "Update All" in why and "Method not found" not in why

        # A game it has: the rows come back without refs, and the note says why.
        found = ok(await c.call_tool("mister_search_games", {"query": "metroid", "host": "Family Room"}))
        assert found["results"] and all(r["ref"] is None for r in found["results"])
        assert "2.6.2" in found["note"] and "no mediaId" in found["note"]
        empty = ok(await c.call_tool("mister_search_games", {"query": "zzz", "host": "Family Room"}))
        assert "2.6.2" in empty["note"] and "Nothing matched" not in empty["note"]
        # With a current MiSTer beside it, "nothing matched" is said of that one only.
        both = ok(await c.call_tool("mister_search_games", {"query": "zzz"}))
        assert "Nothing matched 'zzz' on Office." in both["note"] and "2.6.2 on Family Room" in both["note"]
    finally:
        await c.__aexit__(None, None, None)


async def test_2_20_0_loses_only_save_states(configured: Simulation):
    m = office(configured)
    m.zaparoo.version = "2.20.0"
    c = await connect()
    try:
        assert ok(await c.call_tool("mister_launch", {"game": "Office/101"}))["outcome"] == "done"
        both = ok(await c.call_tool("mister_get_status", {}))["hosts"]
        assert set(both[1]["capabilities"]) - set(both[0]["capabilities"]) == {"save_state"}
        assert both[0]["now_playing"]["controls"] == []
        (limitation,) = both[0]["limitations"]
        assert "2.20.0 on Office is older than 2.21.0" in limitation
        assert "these don't work: saving and loading a running game's state. Update it" in limitation
        for tool in ("mister_save_state", "mister_load_state"):
            assert "Update All" in error(await c.call_tool(tool, {"slot": 1, "host": "Office"}))
        assert "media.control" not in m.zaparoo.methods
        assert "mister_save_state" not in error(await c.call_tool("mister_launch", {"game": "Office/102"}))
    finally:
        await c.__aexit__(None, None, None)


@pytest.mark.parametrize("version", ["2.6.2", "2.19.0"])
async def test_a_stale_ref_does_not_read_as_a_deleted_game(configured: Simulation, version: str):
    """media.meta is missing before 2.12.0 and lacks zapScript before 2.20.0: neither means "gone"."""
    office(configured).zaparoo.version = version
    media_id = office(configured).device.fixture["media"][0]["mediaId"]
    c = await connect()
    try:
        why = error(await c.call_tool("mister_launch", {"game": f"Office/{media_id}"}))
        assert version in why and "launching a game by ref" in why and "library" not in why
        assert "run" not in office(configured).zaparoo.methods
    finally:
        await c.__aexit__(None, None, None)


async def test_method_not_found_on_a_new_enough_version_is_still_a_sentence(configured: Simulation):
    """The reply decides, not the table: a Core that says it has no such method is told to update too."""
    host = MisterHost(load_settings().hosts[0], load_settings())
    office(configured).zaparoo.version = "DEVELOPMENT"

    async def no_such_method(method: str, params: dict[str, object]) -> object:
        if method == "version":
            return {"version": "DEVELOPMENT"}
        raise fake_zaparoo.RpcError("Method not found", code=-32601)

    office(configured).zaparoo._call = no_such_method  # type: ignore[method-assign]
    await host.start()
    try:
        await host.zaparoo.tried.wait()
        with pytest.raises(Exception, match=r"no media\.meta method.*DEVELOPMENT.*Update All"):
            await host.game(1)
    finally:
        await host.stop()


@pytest.mark.parametrize(
    ("version", "level", "words"),
    [
        ("2.6.2", "fail", "older than 2.21.0"),
        ("2.19.0", "fail", "launching a game"),
        ("2.20.0", "warn", "don't work: saving and loading a running game's state."),
        ("2.20.0", "warn", "without loading"),  # still what it warned of before
        ("2.24.0", "warn", "without loading"),
        ("2.25.0", "ok", "2.25.0"),
        ("DEVELOPMENT", "ok", "treated as new enough"),
    ],
)
async def test_doctor_has_a_version_line(configured: Simulation, tmp_path, version, level, words):
    office(configured).zaparoo.version = version
    reports = await doctor.run(load_settings(), "Office", 5.0, tmp_path / "dump")
    (report,) = (r for r in reports if r.host == "Office")
    steps = {s.check: s for s in report.steps}
    assert steps["version"].level == level and words in steps["version"].detail
    # A missing method is not a refusal, and the calls that do exist are still made and recorded.
    assert "legacy access" not in steps
    assert "mappings" in json.loads((tmp_path / "dump" / "office.json").read_text())


async def test_doctor_still_calls_a_refusal_a_refusal(configured: Simulation):
    office_fake = office(configured).zaparoo
    real = office_fake._call

    async def refuse(method: str, params: dict[str, object]) -> object:
        if method == "systems":
            raise fake_zaparoo.RpcError("not permitted for this client")
        return await real(method, params)

    office_fake._call = refuse  # type: ignore[method-assign]
    reports = await doctor.run(load_settings(), "Office", 5.0, None)
    steps = {s.check: s for r in reports if r.host == "Office" for s in r.steps}
    assert steps["legacy access"].level == "fail"


@pytest.mark.parametrize("version", ["2.25.0", "DEVELOPMENT"])
async def test_current_and_unknown_versions_lose_nothing(configured: Simulation, version: str):
    office(configured).zaparoo.version = version
    c = await connect()
    try:
        status = ok(await c.call_tool("mister_get_status", {"host": "Office"}))["hosts"][0]
        assert {"search", "launch", "history", "screenshot", "nfc_write", "nfc_map"} <= set(status["capabilities"])
        assert status["limitations"] == []
    finally:
        await c.__aexit__(None, None, None)


async def test_2_24_0_lists_everything(configured: Simulation):
    office(configured).zaparoo.version = "2.24.0"
    c = await connect()
    try:
        status = ok(await c.call_tool("mister_get_status", {"host": "Office"}))["hosts"][0]
        assert {"launch", "history", "screenshot"} <= set(status["capabilities"]) and status["limitations"] == []
    finally:
        await c.__aexit__(None, None, None)


def test_gos_zero_time_is_no_time():
    assert track.parse_time("0001-01-01T00:00:00Z") is None


async def test_the_tracker_on_2_6_2_says_so_once_and_keeps_tracking(
    configured: Simulation, caplog: pytest.LogCaptureFixture
):
    old = office(configured)
    old.zaparoo.version = "2.6.2"
    settings = load_settings()
    cfg = track.TrackSettings(mqtt_host="192.0.2.1", state_file=configured.root / "state.json", min_session_s=0)
    tracker = track.Tracker(settings, cfg)
    status = [f"{ht.base}/status" for ht, _, _ in tracker.hosts]
    with caplog.at_level(logging.WARNING, logger="misterfpga_mcp.track"):
        for ht, client, events in tracker.hosts:
            tracker._tasks.append(track.asyncio.create_task(tracker._work(ht, client, events)))
            await client.start()
        try:
            await wait_until(lambda: all(tracker.outbox.retained.get(t) == "online" for t in status))
            ht = tracker.hosts[0][0]
            media_id = old.device.fixture["media"][0]["mediaId"]
            await old.zaparoo.play(media_id)
            await wait_until(lambda: ht.session is not None)
            assert ht.session is not None and ht.session.started.year > 2000
            await old.zaparoo.quit_game()
            await wait_until(lambda: ht.session is None)
        finally:
            await tracker.stop()
    (line,) = [r.getMessage() for r in caplog.records]
    assert "Office" in line and "not catching up" in line and "2.6.2" in line
    last = json.loads(tracker.outbox.retained[f"{ht.base}/last_session"])
    assert last["duration_s"] < 60


@pytest.mark.parametrize(
    ("version", "capabilities"),
    [
        ("2.11.0", set()),
        ("2.12.0", {"details", "favorites"}),
        ("2.13.0", {"details", "favorites"}),
        ("2.14.0", {"details", "favorites", "cover_art"}),
    ],
)
def test_the_library_boundaries(version, capabilities):
    lacking = {c for f in versions.missing(version) for c in f.capabilities}
    assert {"details", "favorites", "cover_art"} - lacking == capabilities


async def test_an_old_zaparoo_gets_the_update_sentence_for_details_covers_and_favorites(configured: Simulation):
    family(configured).zaparoo.version = "2.11.0"  # before user:favorite and media.meta
    office(configured).zaparoo.version = "2.13.0"  # refuses maxSize; 2.12 ignores it
    c = await connect()
    try:
        why = error(await c.call_tool("mister_search_games", {"favorites_only": True, "host": "Family Room"}))
        assert "2.11.0" in why and "searching only favorites" in why and "Update All" in why
        both = ok(await c.call_tool("mister_search_games", {"favorites_only": True}))
        assert [u for u in both["unavailable"] if "2.11.0" in u] and both["results"]
        assert "media.search" not in family(configured).zaparoo.methods

        result = await c.call_tool("mister_game_details", {"game": "Office/101", "cover": True})
        body = ok(result)
        assert body["description"] and "cover art" in body["note"] and "2.13.0" in body["note"]
        assert [part.type for part in result.content] == ["text"]
        assert "media.image" not in office(configured).zaparoo.methods
        assert body["image_types"] is None  # 2.14.0 and later say
    finally:
        await c.__aexit__(None, None, None)


async def test_before_2_14_0_the_image_types_are_unknown_not_empty(configured: Simulation):
    office(configured).zaparoo.version = "2.13.0"
    c = await connect()
    try:
        assert ok(await c.call_tool("mister_game_details", {"game": "Office/101"}))["image_types"] is None
    finally:
        await c.__aexit__(None, None, None)
