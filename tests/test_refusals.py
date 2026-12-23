"""When Zaparoo turns this server away (kiosk mode, encryption, or an API key), every surface says which."""

from __future__ import annotations

import pytest

from misterfpga_mcp import doctor, server, zaparoo
from misterfpga_mcp.config import load_settings
from misterfpga_mcp.sim.fake_zaparoo import RpcError
from misterfpga_mcp.sim.harness import Simulation

from .conftest import connect, error, office, ok, wait_until
from .test_cli import run

pytestmark = pytest.mark.anyio


async def status_of(client, host: str = "Office") -> dict:
    return ok(await client.call_tool("mister_get_status", {"host": host}))["hosts"][0]


async def test_an_api_key_is_named_by_status_and_by_the_failing_tool(configured: Simulation):
    office(configured).zaparoo.api_key = True
    c = await connect()
    try:
        status = await status_of(c)
        said = [status["zaparoo"]["detail"], *status["limitations"]]
        said.append(error(await c.call_tool("mister_search_games", {"query": "a", "host": "Office"})))
        for text in (said[0], said[1], said[-1]):
            assert "API key" in text and "401" in text and "auth.toml" in text
        assert not any("is this Zaparoo Core?" in text or "Install it from" in text for text in said)
        assert "search" not in status["capabilities"]
    finally:
        await c.__aexit__(None, None, None)


async def test_the_lock_switched_on_and_off_while_connected(configured: Simulation, monkeypatch):
    monkeypatch.setattr(zaparoo, "BACKOFF_MAX", 0.1)
    fake = office(configured).zaparoo
    c = await connect()
    try:
        assert "search" in (await status_of(c))["capabilities"]
        await fake.set_kiosk(True)
        await wait_until(lambda: fake.refusals >= 2)
        status = await status_of(c)
        assert not status["zaparoo"]["connected"] and "search" not in status["capabilities"]
        assert any("kiosk mode" in line and "encryption" in line for line in status["limitations"])
        assert "kiosk mode" in error(await c.call_tool("mister_launch", {"game": "Office/101"}))

        await fake.set_kiosk(False)
        await wait_until(lambda: server.registry().hosts[0].zaparoo.connected)
        status = await status_of(c)
        assert "search" in status["capabilities"]
        assert not any("kiosk" in line for line in status["limitations"])
    finally:
        await c.__aexit__(None, None, None)


async def test_without_ssh_the_actions_still_name_the_setting(sim: Simulation, tmp_path):
    sim.write_config(tmp_path / "config", ssh=False)
    office(sim).zaparoo.encryption = True
    c = await connect()
    try:
        for tool in ("mister_return_to_menu", "mister_run_update"):
            args = {"host": "Office", **({"confirm": True} if tool == "mister_run_update" else {})}
            assert "kiosk mode" in error(await c.call_tool(tool, args))
    finally:
        await c.__aexit__(None, None, None)


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        ("kiosk_locked", "kiosk mode is on"),
        ("role", "unpaired client"),
        ("localhost_only", "on the MiSTer itself"),
        (None, "kiosk mode"),
    ],
)
@pytest.mark.parametrize(
    ("method", "tool", "args"),
    [
        ("run", "mister_launch", {"game": "Office/101"}),
        # media.meta's own handler reads an error as "that game is gone", which this is not.
        ("media.meta", "mister_launch", {"game": "Office/101"}),
    ],
)
async def test_forbidden_from_any_call_says_why(configured: Simulation, method, tool, args, reason, words):
    fake = office(configured).zaparoo
    real = fake._call

    async def forbid(name: str, params: dict[str, object]) -> object:
        if name == method:
            data = {"category": "forbidden", **({"reason": reason} if reason else {})}
            raise RpcError("the device is locked", data=data)
        return await real(name, params)

    fake._call = forbid  # type: ignore[method-assign]
    c = await connect()
    try:
        why = error(await c.call_tool(tool, args))
        assert method in why and words in why and "library" not in why
        assert reason is None or reason in why
    finally:
        await c.__aexit__(None, None, None)


async def steps_for_office(configured: Simulation) -> dict[str, doctor.Step]:
    reports = await doctor.run(load_settings(), "Office", 5.0, None)
    return {s.check: s for r in reports if r.host == "Office" for s in r.steps}


async def test_doctor_prints_the_access_zaparoo_granted(configured: Simulation):
    step = (await steps_for_office(configured))["access"]
    assert step.level == "ok"
    assert step.detail == "legacy; capabilities: input, profiles.manage, screenshot, settings.write"


async def test_doctor_warns_when_legacy_access_lacks_screenshot(configured: Simulation):
    office(configured).zaparoo.capabilities = ["input"]
    step = (await steps_for_office(configured))["access"]
    assert step.level == "warn" and "screenshot" in step.detail


@pytest.mark.parametrize(
    ("version", "level", "words"),
    [("2.15.0", "skip", "2.16.0"), ("2.16.0", "ok", "not reported")],
)
async def test_doctor_on_an_older_zaparoo(configured: Simulation, version, level, words):
    office(configured).zaparoo.version = version
    step = (await steps_for_office(configured))["access"]
    assert step.level == level and words in step.detail
    assert ("clients.current" in office(configured).zaparoo.methods) == (level == "ok")


@pytest.mark.parametrize(
    ("switch", "words", "fix"),
    [("api_key", "API key", "auth.toml"), ("encryption", "encryption", "kiosk mode")],
)
async def test_doctor_and_check_name_the_refusal(configured: Simulation, tmp_path, switch, words, fix):
    fake = office(configured).zaparoo
    setattr(fake, switch, True)
    step = (await steps_for_office(configured))["access"]
    assert step.level == "fail" and words in step.detail and fix in step.fix
    _, out, err = await run(
        "check", "--host", "127.0.0.1", "--zaparoo-port", str(fake.port), env_dir=tmp_path / "config"
    )
    assert words in out, out + err
