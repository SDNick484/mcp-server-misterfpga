"""The safety model (docs/DESIGN.md §8): what this server can never do, however a tool is called.

- Zaparoo: only allow-listed methods are ever sent, and no tool argument becomes ZapScript.
- SSH: only the fixed commands run; SFTP stays inside its paths; the host key is pinned.
- Rate limits refuse runaway loops whole.
"""

from __future__ import annotations

import json
from pathlib import Path

import asyncssh
import pytest

from misterfpga_mcp import server
from misterfpga_mcp.config import SshSettings
from misterfpga_mcp.errors import MisterError, Unavailable
from misterfpga_mcp.host import CONTROLS
from misterfpga_mcp.ratelimit import TokenBucket
from misterfpga_mcp.ssh import Command, MisterShell, check_path, is_ini_name, key_type, keyscan_type
from misterfpga_mcp.zaparoo import ALLOWED_METHODS

from . import test_tools
from .conftest import connect, error, office, ok

pytestmark = pytest.mark.anyio


def test_the_zaparoo_allow_list_is_exactly_this():
    # Widening this is a deliberate, reviewed change: update DESIGN.md §8 and this test together.
    expected = {
        "version",
        "clients.current",
        "media",
        "media.search",
        "media.meta",
        "media.image",
        "media.active",
        "media.control",
        "media.history",
        "media.history.top",
        "systems",
        "launchers",
        "run",
        "stop",
        "screenshot",
        "readers",
        "readers.write",
        "mappings",
        "mappings.new",
        "tokens",
    }
    assert expected == ALLOWED_METHODS
    for never in ("settings.update", "device.power.reboot", "update.apply", "input.keyboard", "media.generate"):
        assert never not in ALLOWED_METHODS


def test_the_ssh_commands_are_exactly_these():
    assert {c.value for c in Command} == {
        "cat /tmp/CORENAME",
        "ps -o args",
        "/media/fat/Scripts/.MiSTer_SAM/samd status",
        "df -k /media/fat",
        "hostname",
        "echo load_core /media/fat/menu.rbf > /dev/MiSTer_cmd",
    }


async def test_a_full_session_sends_only_allowed_methods_and_commands(mcp_client, configured):
    """Every tool, then: did anything outside the allow-lists reach the MiSTers?"""
    calls = [
        ("mister_get_status", {}),
        ("mister_list_systems", {}),
        ("mister_search_games", {"query": "a"}),
        ("mister_search_games", {"favorites_only": True}),
        ("mister_game_details", {"game": "Office/101", "cover": True}),
        ("mister_play_history", {"mode": "top"}),
        ("mister_get_ini", {"host": "Office"}),
        ("mister_list_nfc", {"host": "Office"}),
        ("mister_launch", {"game": "Office/101"}),
        ("mister_save_state", {"slot": 2}),
        ("mister_load_state", {"slot": 2}),
        ("mister_take_screenshot", {}),
        ("mister_return_to_menu", {}),
        ("mister_set_ini", {"host": "Office", "key": "recents", "value": 0}),
        ("mister_backup_saves", {"host": "Office"}),
        ("mister_map_nfc_card", {"game": "Office/103", "uid": "04112233"}),
        ("mister_write_nfc_card", {"game": "Office/102"}),
        ("mister_run_update", {"host": "Office", "confirm": True}),
    ]
    assert {name for name, _ in calls} == test_tools.TOOL_NAMES
    office(configured).device.sam_engine = "samd"  # so that get_status also sends SAM_STATUS
    for name, args in calls:
        ok(await mcp_client.call_tool(name, args))
    for m in configured.misters:
        assert set(m.zaparoo.methods) <= ALLOWED_METHODS
        assert m.ssh.rejected == []
    assert Command.SAM_STATUS.value in office(configured).ssh.commands


@pytest.mark.parametrize(
    "game",
    ["**execute:reboot", "Office/101; reboot", "@SNES/Super Metroid", "Office/../101", "Office/-1", "Office/1e3"],
)
async def test_a_game_must_be_a_ref_never_zapscript_or_a_path(mcp_client, configured, game):
    assert "isn't a game ref" in error(await mcp_client.call_tool("mister_launch", {"game": game}))
    assert "run" not in office(configured).zaparoo.methods


async def test_system_ids_cant_carry_zapscript(mcp_client, configured):
    msg = error(await mcp_client.call_tool("mister_launch", {"system": "SNES||**execute:reboot", "host": "Office"}))
    assert "has no system" in msg
    assert "run" not in office(configured).zaparoo.methods


async def test_launch_runs_exactly_the_libraries_own_zapscript(mcp_client, configured):
    ok(await mcp_client.call_tool("mister_launch", {"game": "Office/107"}))
    runs = [p for m, p in office(configured).zaparoo.received if m == "run"]
    assert runs == [{"text": "@Arcade/Street Fighter II (region:jp)"}]  # from media.meta, never from the caller


# --- media.control: three actions and a slot, nothing else ---------------------------------------
def controls_sent(sim) -> list:
    return [p for m, p in office(sim).zaparoo.received if m == "media.control"]


def test_the_controls_are_exactly_these():
    # Not among them: stop, reset, and toggle_menu, which every core has, and cheat, which takes free text.
    assert CONTROLS == ("save_state", "load_state", "save_ram")


@pytest.mark.parametrize("tool", ["mister_save_state", "mister_load_state"])
@pytest.mark.parametrize("slot", [0, 5, -1, "stop", "1; reset", 1.5, {"slot": "1"}])
async def test_only_a_slot_from_1_to_4_reaches_media_control(mcp_client, configured, tool, slot):
    await office(configured).zaparoo.play(101)
    error(await mcp_client.call_tool(tool, {"slot": slot, "host": "Office"}))
    assert controls_sent(configured) == []


@pytest.mark.parametrize("slot", [0, 5])
async def test_the_slot_is_checked_below_the_tools_too(mcp_client, configured, slot):
    await office(configured).zaparoo.play(101)
    host = server.registry().one("Office", "x")
    with pytest.raises(MisterError, match="pass slot 1 to 4"):
        await host.control("save_state", slot)
    assert controls_sent(configured) == []


@pytest.mark.parametrize("extra", [{"action": "stop"}, {"args": {"name": "x"}}, {"mode": "on"}, {"name": "x"}])
async def test_no_other_argument_can_reach_media_control(mcp_client, configured, extra):
    """An argument the tools don't have is refused or dropped; either way only the fixed request goes out."""
    await office(configured).zaparoo.play(101)
    listed = {t.name: t for t in (await mcp_client.list_tools()).tools}
    for tool in ("mister_save_state", "mister_load_state"):
        assert set(listed[tool].input_schema["properties"]) == {"slot", "host"}
        await mcp_client.call_tool(tool, {"slot": 2, "host": "Office", **extra})
    allowed = [{"action": a, "args": {"slot": "2"}} for a in ("save_state", "load_state")]
    assert all(p in allowed for p in controls_sent(configured))


async def test_dry_run_presses_no_key(configured, monkeypatch):
    monkeypatch.setenv("MISTERFPGA_DRY_RUN", "1")
    await office(configured).zaparoo.play(101)
    c = await connect()
    try:
        for tool in ("mister_save_state", "mister_load_state"):
            body = ok(await c.call_tool(tool, {"slot": 2}))
            assert body["outcome"] == "dry_run" and "would send" in body["detail"]
    finally:
        await c.__aexit__(None, None, None)
    assert controls_sent(configured) == []


async def test_controls_are_rate_limited(mcp_client, configured):
    await office(configured).zaparoo.play(101)
    for _ in range(6):
        ok(await mcp_client.call_tool("mister_save_state", {"slot": 1}))
    assert "Office" in error(await mcp_client.call_tool("mister_save_state", {"slot": 1}))
    assert len(controls_sent(configured)) == 6


@pytest.mark.parametrize(
    ("path", "purpose"),
    [
        ("/media/fat/MiSTer.ini/../linux/u-boot.txt", "read"),
        ("/media/fat/linux/user-startup.sh", "write"),
        ("/media/fat/MiSTer_example.ini", "write"),
        ("/media/fat/MiSTer.ini", "remove"),
        ("/media/fat/saves/../Scripts/x.sh", "read"),
        ("/media/fat/saves/SNES/x.sav", "write"),
        ("/etc/shadow", "read"),
        ("/media/fat//MiSTer.ini", "read"),
    ],
)
def test_sftp_paths_outside_the_policy_are_refused(path, purpose):
    with pytest.raises(MisterError, match="refusing"):
        check_path(path, purpose)


@pytest.mark.parametrize("purpose", ["read", "write", "remove"])
@pytest.mark.parametrize(
    "path",
    [
        "/media/fat/INI",  # the folder itself
        "/media/fat/INI/",
        "/media/fat/INI/../x.ini",
        "/media/fat/INI/../linux/u-boot.ini",
        "/media/fat/INI/a/b.ini",
        "/media/fat/INI//a.ini",
        "/media/fat/INI/./a.ini",
        "/media/fat/INI/.hidden.ini",  # MiSTer skips dotfiles
        "/media/fat/INI/..ini",
        "/media/fat/INI/.ini",
        "/media/fat/ini/a.ini",  # one spelling of the folder, even though the card ignores case
        "/media/fat/Ini/a.ini",
        "/media/fat/linux/a.ini",
        "/media/fat/a.ini",  # the root takes only MiSTer*.ini
        "/media/fat/INI/a.txt",
        "/media/fat/INI/a.ini.bak",
        "/media/fat/INI/a.ini.tmp.tmp",
        "/media/fat/INI/a.ini\n",
        "/media/fat/INI/a\nb.ini",
        "/media/fat/INI/a\x00.ini",
        "/media/fat/INI/a\tb.ini",
        "/media/fat/INI/a\x1b.ini",
        "/media/fat/INI/a\\b.ini",
        "/media/fat/INI/a;reboot.ini",
        f"/media/fat/INI/{'a' * 51}.ini",
    ],
)
def test_the_ini_folder_policy_refuses(path, purpose):
    with pytest.raises(MisterError, match="refusing"):
        check_path(path, purpose)


@pytest.mark.parametrize(
    "name",
    [
        "INI/../x.ini",
        "INI/a/b.ini",
        "INI/.x.ini",
        "ini/x.ini",
        "INI/x.ini.20261013T201500Z.bak",
        "INI/x.ini.tmp",
        "MiSTer.ini.20261013T201500Z.bak",
        "MiSTer.ini.tmp",
    ],
)
def test_backups_tmp_files_and_paths_are_not_ini_names(name):
    assert not is_ini_name(name)


@pytest.mark.parametrize("name", ["INI/crt.ini", "INI/CRT (PVM) v1.2.INI", "INI/MiSTer_crt.ini", f"INI/{'a' * 50}.ini"])
def test_the_ini_folder_policy_allows(name):
    assert is_ini_name(name)
    for purpose in ("read", "write"):
        assert check_path(f"/media/fat/{name}", purpose)
    assert check_path(f"/media/fat/{name}.tmp", "write")
    backup = f"/media/fat/{name}.20261013T201500Z.bak"
    for purpose in ("read", "write", "remove"):
        assert check_path(backup, purpose) == backup
    with pytest.raises(MisterError, match="refusing"):
        check_path(f"/media/fat/{name}", "remove")


@pytest.mark.parametrize(
    ("path", "purpose"),
    [
        ("/media/fat/MiSTer.ini", "read"),
        ("/media/fat/MiSTer_crt.ini", "write"),
        ("/media/fat/MiSTer.ini.20261013T201500Z.bak", "remove"),
        ("/media/fat/saves/SNES/Super Metroid (USA).sav", "read"),
    ],
)
def test_sftp_paths_inside_the_policy(path, purpose):
    assert check_path(path, purpose) == path


@pytest.mark.parametrize(
    ("line", "kind", "scan"),
    [
        ("ssh-ed25519 AAAA", "ssh-ed25519", "ed25519"),
        ("ssh-rsa AAAA comment", "ssh-rsa", "rsa"),
        ("ecdsa-sha2-nistp256 AAAA", "ecdsa-sha2-nistp256", "ecdsa"),
        ("ssh-dss AAAA", "ssh-dss", "dsa"),
    ],
)
def test_host_key_types_map_to_ssh_keyscan_names(line, kind, scan):
    assert key_type(line) == kind and keyscan_type(line) == scan


async def test_a_changed_host_key_is_refused(configured):
    m = office(configured)
    wrong = asyncssh.generate_private_key("ssh-ed25519").export_public_key("openssh").decode()
    shell = MisterShell("Office", m.address, SshSettings(port=m.ssh.port, key=str(configured.key_path), host_key=wrong))
    configured.client_key.write_private_key(str(configured.key_path))
    with pytest.raises(Unavailable, match="doesn't match the one pinned"):
        await shell.run(Command.CORENAME)
    assert m.ssh.commands == []


async def test_no_pinned_host_key_means_no_connection(configured):
    m = office(configured)
    shell = MisterShell("Office", m.address, SshSettings(port=m.ssh.port, key="/nonexistent"))
    with pytest.raises(Unavailable, match="no pinned host key"):
        await shell.run(Command.CORENAME)


async def test_a_key_the_mister_doesnt_know_is_refused(configured, tmp_path: Path):
    m = office(configured)
    stranger = tmp_path / "stranger"
    asyncssh.generate_private_key("ssh-ed25519").write_private_key(str(stranger))
    shell = MisterShell(
        "Office", m.address, SshSettings(port=m.ssh.port, key=str(stranger), host_key=m.ssh.public_host_key)
    )
    with pytest.raises(Unavailable, match="refused the SSH key") as refused:
        await shell.run(Command.CORENAME)
    # Both causes seen on a stock MiSTer (issue #27), each with its fix.
    msg = str(refused.value)
    assert "group-writable" in msg and "chmod 700 /root/.ssh" in msg
    assert "Linux update removed the key" in msg and f"ssh-copy-id -i {tmp_path / 'stranger'}.pub" in msg


async def test_a_refused_key_shows_up_as_a_limitation_in_get_status(configured, tmp_path: Path):
    stranger = tmp_path / "stranger"
    asyncssh.generate_private_key("ssh-ed25519").write_private_key(str(stranger))
    data = json.loads((tmp_path / "config" / "config.json").read_text())
    for h in data["hosts"]:
        h["ssh"]["key"] = str(stranger)
    (tmp_path / "config" / "config.json").write_text(json.dumps(data))
    c = await connect()  # after the config edit: the server reads config.json when it starts
    try:
        status = ok(await c.call_tool("mister_get_status", {"host": "Office"}))["hosts"][0]
    finally:
        await c.__aexit__(None, None, None)
    assert status["ssh"]["connected"] is False
    assert "chmod 700 /root/.ssh" in status["ssh"]["detail"]
    assert any("refused the SSH key" in x and "chmod 700 /root/.ssh" in x for x in status["limitations"])
    assert "ini_read" not in status["capabilities"]


async def test_runaway_launches_are_refused_whole(mcp_client, configured):
    from misterfpga_mcp import server

    now = [0.0]
    h = server.registry().candidates("Office")[0]
    h.launch_bucket = TokenBucket(2, 1 / 15, clock=lambda: now[0])
    ok(await mcp_client.call_tool("mister_launch", {"game": "Office/101"}))
    ok(await mcp_client.call_tool("mister_return_to_menu", {}))
    msg = error(await mcp_client.call_tool("mister_launch", {"game": "Office/102"}))
    assert "Rate limit on Office: refusing to launch Chrono Trigger" in msg
    assert office(configured).device.active is None  # refused before anything was sent
    now[0] = 15.0
    ok(await mcp_client.call_tool("mister_launch", {"game": "Office/102"}))


async def test_dry_run_changes_nothing(configured, monkeypatch):
    from .conftest import connect

    monkeypatch.setenv("MISTERFPGA_DRY_RUN", "1")
    c = await connect()
    try:
        assert ok(await c.call_tool("mister_get_status", {}))["dry_run"] is True
        for name, args in [
            ("mister_launch", {"game": "Office/101"}),
            ("mister_set_ini", {"host": "Office", "key": "recents", "value": 0}),
            ("mister_map_nfc_card", {"game": "Office/103", "uid": "04112233"}),
            ("mister_write_nfc_card", {"game": "Office/102"}),
            ("mister_run_update", {"host": "Office", "confirm": True}),
            ("mister_backup_saves", {"host": "Office"}),
        ]:
            body = ok(await c.call_tool(name, args))
            assert body.get("outcome") == "dry_run", (name, body)
    finally:
        await c.__aexit__(None, None, None)
    d = office(configured).device
    assert d.active is None and d.scripts_run == [] and d.cards_written == [] and len(d.mappings) == 1
    assert {"run", "mappings.new", "readers.write"}.isdisjoint(office(configured).zaparoo.methods)
