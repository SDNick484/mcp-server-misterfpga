"""The CLI, run as a separate process against simulated MiSTers: call, doctor and check."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from misterfpga_mcp import cli
from misterfpga_mcp.cli import normalize
from misterfpga_mcp.doctor import _scrub_meta
from misterfpga_mcp.sim.fake_mister import sd_path

from .conftest import family, office
from .test_tools import TOOL_NAMES

pytestmark = pytest.mark.anyio

EXE = shutil.which("mcp-server-misterfpga", path=os.path.dirname(sys.executable))
needs_exe = pytest.mark.skipif(EXE is None, reason="entry point not installed (pip install -e .)")


async def run(*args: str, env_dir: Path) -> tuple[int, str, str]:
    assert EXE is not None
    env = {**os.environ, "MISTERFPGA_CONFIG_DIR": str(env_dir)}
    proc = await asyncio.create_subprocess_exec(
        EXE,
        *args,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,  # never the terminal pytest runs in: a costly call would wait for it
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), 60)
    assert proc.returncode is not None
    return proc.returncode, out.decode(), err.decode()


def test_no_subcommand_means_serve():
    assert normalize([]) == ["serve"]
    assert normalize(["--http"]) == ["serve", "--http"]
    assert normalize(["doctor"]) == ["doctor"]


@needs_exe
async def test_call_lists_and_calls_tools(configured, tmp_path):
    code, out, _ = await run("call", "tools", env_dir=tmp_path / "config")
    assert code == 0 and {line.split()[0] for line in out.splitlines()} == TOOL_NAMES
    code, out, err = await run("call", "search_games", "query=gunstar", env_dir=tmp_path / "config")
    assert code == 0, err
    assert json.loads(out)["results"][0]["ref"] == "Family Room/4901"
    code_ns, out_ns, err_ns = await run("call", "mister_search_games", "query=gunstar", env_dir=tmp_path / "config")
    assert code_ns == 0, err_ns
    assert json.loads(out_ns)["results"][0]["ref"] == "Family Room/4901"
    code, _, err = await run("call", "launch", "game=Nowhere/1", env_dir=tmp_path / "config")
    assert code == 1 and "names no configured MiSTer" in err


class Terminal:
    """A stdin that is a terminal, where the person types ``line``."""

    def __init__(self, line: str) -> None:
        self.line = line

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return self.line


async def test_call_asks_a_person_at_the_terminal(monkeypatch, capsys):
    prompt = type("Params", (), {"message": "Run Update All on the MiSTer?"})()
    monkeypatch.setattr(cli.sys, "stdin", Terminal("yes\n"))
    answer = await cli.ask_terminal(None, prompt)
    assert answer.action == "accept" and answer.content == {"confirm": True}
    assert "Run Update All on the MiSTer?" in capsys.readouterr().err
    monkeypatch.setattr(cli.sys, "stdin", Terminal("\n"))
    assert (await cli.ask_terminal(None, prompt)).action == "decline"


@needs_exe
async def test_call_a_costly_tool_without_a_terminal_is_refused(configured, tmp_path):
    # Only a person at a terminal can confirm; a piped or closed stdin is a no, and nothing runs.
    code, _, err = await run("call", "run_update", "host=Office", "confirm=true", env_dir=tmp_path / "config")
    assert code == 1 and "Not confirmed; nothing was done." in err
    assert family(configured).device.scripts_run == [] and configured.misters[0].device.scripts_run == []


@needs_exe
async def test_doctor_reports_each_layer(configured, tmp_path):
    dump = tmp_path / "dump"
    code, out, err = await run("doctor", "--json", "--dump", str(dump), env_dir=tmp_path / "config")
    assert code == 0, out + err
    reports = {r["host"]: {(s["layer"], s["check"]): s["level"] for s in r["steps"]} for r in json.loads(out)}
    office_steps = reports["Office"]
    assert office_steps[("zaparoo", "WebSocket API")] == "ok" and office_steps[("ssh", "login")] == "ok"
    assert office_steps[("ssh", "tracking settings")] == "warn"  # log_file_entry=0 in Office's fixture
    assert reports["Family Room"][("zaparoo", "media library")] == "ok"
    assert reports["Office"][("backups", "backup_dir")] == "ok"
    recorded = json.loads((dump / "office.json").read_text())
    assert recorded["version"]["platform"] == "mister" and "media.search" in recorded
    meta = recorded["media.meta"]["media"]  # a game with cover art was picked
    assert meta["title"]["name"] == "Super Metroid" and meta["path"] == "/redacted/Super Metroid (USA).sfc"


def test_the_recorded_media_meta_keeps_its_shape_and_loses_folders_and_text():
    scrubbed = _scrub_meta(
        {
            "media": {
                "path": "/media/usb0/Alex's games/SNES/Game.sfc",
                "parentDir": "/media/usb0/Alex's games/SNES",
                "relativePath": "SNES/Alex's picks/Game.sfc",
                "zapScript": "/media/usb0/Alex's games/SNES/Game.sfc",
                "tags": [{"type": "region", "tag": "us"}],
                "properties": {"property:image-boxart": {"text": "/media/usb0/Alex/x.png", "contentType": ""}},
                "title": {"properties": {"property:description": {"text": "Scraped words.", "contentType": ""}}},
            }
        }
    )["media"]
    assert "Alex" not in json.dumps(scrubbed) and "Scraped" not in json.dumps(scrubbed)
    assert scrubbed["relativePath"] == "SNES/Game.sfc" and scrubbed["tags"] == [{"type": "region", "tag": "us"}]
    assert scrubbed["title"]["properties"]["property:description"]["text"] == "(14 characters)"


@needs_exe
@pytest.mark.parametrize(
    ("ini", "level", "detail"),
    [
        ("[MiSTer]\nvideo_mode=0\n", "ok", "video_mode=0 in [MiSTer]"),
        ("[MiSTer]\nVIDEO_MODE=0\n", "ok", "video_mode=0 in [MiSTer]"),  # keys are case-insensitive
        ("[MiSTer]\nvscale_mode=0\n", "warn", "sets no video_mode"),
        ("[SNES]\nvideo_mode=8\n", "warn", "sets no video_mode"),  # video_mode in another section doesn't count
        (None, "warn", "sets no video_mode"),  # no MiSTer.ini at all
    ],
)
async def test_doctor_hints_when_no_video_mode_is_set(configured, tmp_path, ini, level, detail):
    path = sd_path(office(configured).device, "/media/fat/MiSTer.ini")
    if ini is None:
        path.unlink()
    else:
        path.write_text(ini)
    code, out, err = await run("doctor", "--json", "--host", "Office", env_dir=tmp_path / "config")
    assert code == 0, out + err  # a warn never fails doctor's exit code
    (office_report,) = (r for r in json.loads(out) if r["host"] == "Office")  # (install) comes first
    steps = {s["check"]: s for s in office_report["steps"]}
    assert steps["video mode"]["level"] == level and detail in steps["video mode"]["detail"]
    if level == "warn":
        assert "set_ini key=video_mode value=0 (720p60)" in steps["video mode"]["fix"]


@needs_exe
async def test_check_pins_the_ssh_host_key_and_saves_the_model(sim, tmp_path):
    m = family(sim)
    sim.root.mkdir(parents=True, exist_ok=True)
    sim.client_key.write_private_key(str(sim.key_path))
    code, out, err = await run(
        "check", "--host", m.address, "--zaparoo-port", str(m.zaparoo.port), "--ssh", "--ssh-key",
        str(sim.key_path), "--ssh-port", str(m.ssh.port), "--model", "SuperStation One", "--name", "Family Room",
        "--yes", env_dir=tmp_path / "config",
    )  # fmt: skip
    assert code == 0, out + err
    assert "Zaparoo Core 2.25.0: ok" in out and "SSH host key: SHA256:" in out and "SSH login as root: ok" in out
    # The key type goes with the fingerprint, and the compare line names that type (the simulator has only Ed25519).
    assert "(ssh-ed25519)" in out
    assert f"ssh-keyscan -t ed25519 -p {m.ssh.port} {m.address} | ssh-keygen -lf -" in out
    saved = json.loads((tmp_path / "config" / "config.json").read_text())["hosts"][0]
    assert saved["name"] == "Family Room" and saved["model"] == "SuperStation One"
    assert saved["ssh"]["host_key"] == m.ssh.public_host_key


@needs_exe
async def test_check_refuses_a_different_host_key(sim, tmp_path):
    m = family(sim)
    config = tmp_path / "config"
    sim.write_config(config)
    data = json.loads((config / "config.json").read_text())
    data["hosts"][1]["ssh"]["host_key"] = sim.misters[0].ssh.public_host_key  # Office's key, not Family Room's
    (config / "config.json").write_text(json.dumps(data))
    code, _, err = await run(
        "check", "--host", m.address, "--zaparoo-port", str(m.zaparoo.port), "--ssh", "--ssh-port",
        str(m.ssh.port), env_dir=config,
    )  # fmt: skip
    assert code == 1 and "NOT the host key pinned" in err
