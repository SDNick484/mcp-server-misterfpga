"""Which build is running (build.py), and where doctor, call and --version say so."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from misterfpga_mcp import __version__, build, cli, doctor

pytestmark = pytest.mark.anyio

SHA = "0123456789abcdef0123456789abcdef01234567"


def make_release(root: Path, release_id: str = "r1") -> Path:
    """<root>/releases/<id>/venv, the shape deploy/release/build.sh builds; returns its venv."""
    venv = root / "releases" / release_id / "venv"
    venv.mkdir(parents=True)
    return venv


# --- stale_install: one test per layout the issue names ---------------------------------------
def test_a_plain_install_beside_a_current_release_is_stale(tmp_path):
    plain = tmp_path / "venv"
    plain.mkdir()
    release = make_release(tmp_path).parent
    (tmp_path / "current").symlink_to(release)
    sentence = build.stale_install(plain)
    assert sentence is not None
    assert str(plain) in sentence and str(release.resolve()) in sentence  # names both
    assert f"{tmp_path / 'current'}/run.sh" in sentence


def test_running_through_current_is_not_stale(tmp_path):
    release = make_release(tmp_path).parent
    (tmp_path / "current").symlink_to(release)
    assert build.stale_install(tmp_path / "current" / "venv") is None  # run.sh's own path, via the link
    assert build.stale_install(release / "venv") is None  # or the real one


def test_a_release_s_own_venv_has_no_current_beside_it(tmp_path):
    assert build.stale_install(make_release(tmp_path)) is None  # releases/r1/venv: nothing at releases/r1/current


def test_an_older_release_beside_no_current_is_not_stale(tmp_path):
    old = make_release(tmp_path, "r1")
    new = make_release(tmp_path, "r2").parent
    (tmp_path / "current").symlink_to(new)
    assert build.stale_install(old) is None  # after a rollback the services may run it; only the plain venv warns


def test_no_current_means_a_plain_install_and_no_warning(tmp_path):
    plain = tmp_path / "venv"
    plain.mkdir()
    assert build.stale_install(plain) is None


def test_a_dangling_current_is_not_stale(tmp_path):
    plain = tmp_path / "venv"
    plain.mkdir()
    (tmp_path / "current").symlink_to(tmp_path / "releases" / "gone")
    assert build.stale_install(plain) is None


def test_a_symlink_loop_or_a_file_for_current_is_not_stale(tmp_path):
    plain = tmp_path / "venv"
    plain.mkdir()
    (tmp_path / "current").symlink_to(tmp_path / "current")  # a loop
    assert build.stale_install(plain) is None
    (tmp_path / "current").unlink()
    (tmp_path / "current").write_text("not a release")
    assert build.stale_install(plain) is None


def test_stale_install_defaults_to_this_process_and_never_raises(monkeypatch):
    monkeypatch.setattr(build.sys, "prefix", "/nonexistent/venv")
    assert build.stale_install() is None


# --- what is running ----------------------------------------------------------------------------
def test_the_build_names_version_commit_and_venv(tmp_path, monkeypatch):
    commit = tmp_path / "COMMIT"
    commit.write_text(f"{SHA}\n")
    monkeypatch.setenv("MCP_COMMIT_FILE", str(commit))
    b = build.running_build(tmp_path / "venv")
    assert (b.version, b.commit, b.venv) == (__version__, SHA, tmp_path / "venv")
    assert b.short == f"{__version__} ({SHA[:7]})"
    assert b.described == f"{__version__}, commit {SHA[:7]}"


def test_without_a_commit_file_the_commit_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_COMMIT_FILE", str(tmp_path / "missing"))
    b = build.running_build(tmp_path / "venv")
    assert b.commit is None and b.short == __version__ and b.described == f"{__version__}, commit unknown"


# --- --version ----------------------------------------------------------------------------------
def version_output(env_commit: Path | None) -> str:
    env = {k: v for k, v in os.environ.items() if k != "MCP_COMMIT_FILE"}
    if env_commit is not None:
        env["MCP_COMMIT_FILE"] = str(env_commit)
    done = subprocess.run(
        [sys.executable, "-m", "misterfpga_mcp", "--version"], capture_output=True, text=True, timeout=60, env=env
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_version_adds_the_commit_when_known(tmp_path):
    commit = tmp_path / "COMMIT"
    commit.write_text(f"{SHA}\n")
    assert version_output(commit) == f"mcp-server-misterfpga {__version__} ({SHA[:7]})"


def test_version_is_unchanged_when_no_commit_is_known(tmp_path):
    # deploy/docker/smoke-test.sh matches "* <version>": the bare form must stay exactly that.
    assert version_output(tmp_path / "missing") == f"mcp-server-misterfpga {__version__}"


# --- doctor -------------------------------------------------------------------------------------
STALE = "this command runs from /opt/x/venv, not from the deployed release /opt/x/releases/r1"


def test_doctor_install_line_in_text_and_json(monkeypatch, tmp_path):
    commit = tmp_path / "COMMIT"
    commit.write_text(f"{SHA}\n")
    monkeypatch.setenv("MCP_COMMIT_FILE", str(commit))
    monkeypatch.setattr(build, "stale_install", lambda prefix=None: None)
    reports = [doctor.install_report()]
    text = doctor.render(reports, as_json=False)
    assert f"install  build: {__version__}, commit {SHA[:7]}, from {sys.prefix}" in text
    assert "[ok  ]" in text and "fix:" not in text
    (entry,) = json.loads(doctor.render(reports, as_json=True))
    assert entry["host"] == "(install)"
    (step,) = entry["steps"]
    assert (step["layer"], step["check"], step["level"]) == ("install", "build", "ok")
    assert doctor.exit_code(reports) == 0


def test_doctor_install_line_without_a_commit(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_COMMIT_FILE", str(tmp_path / "missing"))
    monkeypatch.setattr(build, "stale_install", lambda prefix=None: None)
    assert f"{__version__}, commit unknown" in doctor.render([doctor.install_report()], as_json=False)


def test_doctor_warns_with_a_fix_when_the_install_is_stale(monkeypatch, tmp_path):
    monkeypatch.setattr(build.sys, "prefix", str(tmp_path / "venv"))
    (tmp_path / "venv").mkdir()
    release = make_release(tmp_path).parent
    (tmp_path / "current").symlink_to(release)
    reports = [doctor.install_report()]
    text = doctor.render(reports, as_json=False)
    assert "[WARN]" in text and "not from the deployed release" in text
    assert f"fix: {tmp_path / 'current' / 'run.sh'} doctor" in text
    (step,) = json.loads(doctor.render(reports, as_json=True))[0]["steps"]
    assert step["level"] == "warn" and step["fix"].endswith("/current/run.sh doctor")
    assert doctor.exit_code(reports) == 0  # a warning never fails doctor


async def test_doctor_run_puts_the_install_report_first(configured, monkeypatch, tmp_path):
    monkeypatch.setenv("MISTERFPGA_CONFIG_DIR", str(tmp_path / "config"))
    from misterfpga_mcp.config import load_settings

    reports = await doctor.run(load_settings(), "Office", 4.0, None)
    assert [r.host for r in reports] == ["(install)", "Office"]


# --- call ---------------------------------------------------------------------------------------
async def test_call_warns_on_stderr_and_still_prints_json(configured, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MISTERFPGA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(build, "stale_install", lambda prefix=None: STALE)
    code = await cli._cmd_call("search_games", ["query=gunstar"])
    out, err = capsys.readouterr()
    assert code == 0, err
    assert err.startswith("warning: " + STALE)
    assert json.loads(out)["results"][0]["ref"] == "Family Room/4901"  # stdout is the tool's JSON, nothing else


async def test_call_is_silent_when_the_install_is_current(configured, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MISTERFPGA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(build, "stale_install", lambda prefix=None: None)
    assert await cli._cmd_call("search_games", ["query=gunstar"]) == 0
    out, err = capsys.readouterr()
    assert "warning" not in err and json.loads(out)["results"]


async def test_call_tools_listing_warns_too(configured, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MISTERFPGA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(build, "stale_install", lambda prefix=None: STALE)
    assert await cli._cmd_call("tools", []) == 0
    assert STALE in capsys.readouterr().err
