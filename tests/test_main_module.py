"""``python -m misterfpga_mcp`` is the command line the services are started with."""

from __future__ import annotations

import subprocess
import sys

from misterfpga_mcp import build


def test_python_dash_m_runs_the_cli() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "misterfpga_mcp", "--version"], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    # The same interpreter, so the same COMMIT file if there is one: an installed copy (the Alpine CI job)
    # prints "0.1.0 (abc1234)", a development checkout prints "0.1.0".
    assert done.stdout.strip() == f"mcp-server-misterfpga {build.running_build().short}"
