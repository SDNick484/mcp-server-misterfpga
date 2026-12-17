"""Which build is running, and whether it is the one the service runs.

A host in release mode has two copies of this package: the release the services run
(``<prefix>/current`` -> ``<prefix>/releases/<id>``) and the plain install's virtualenv
(``<prefix>/venv``), which deploys never update. Run ``doctor`` or ``call`` from the old one and
you test older code than the service (hardware run 1 did: a ``return_to_menu`` ran with no
confirmation, because the plain install predated it). Nothing said which code was answering.

Pure and small: every function takes the virtualenv folder as a parameter (default
``sys.prefix``), so tests build a layout under ``tmp_path``. Nothing here raises.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .remote import running_commit

SHORT_SHA = 7


@dataclass(frozen=True)
class Build:
    """What is running: the package version, the commit if the COMMIT file names one, and the venv."""

    version: str
    commit: str | None
    venv: Path

    @property
    def short(self) -> str:
        """``0.1.0 (abc1234)``, or just ``0.1.0`` when the commit is unknown."""
        return f"{self.version} ({self.commit[:SHORT_SHA]})" if self.commit else self.version

    @property
    def described(self) -> str:
        """For people: says "commit unknown" instead of leaving it out."""
        return f"{self.version}, commit {self.commit[:SHORT_SHA]}" if self.commit else f"{self.version}, commit unknown"


def running_build(prefix: Path | None = None) -> Build:
    """The running build. ``prefix`` is the virtualenv folder (default ``sys.prefix``)."""
    return Build(__version__, running_commit().get("commit"), Path(sys.prefix if prefix is None else prefix))


def stale_install(prefix: Path | None = None) -> str | None:
    """A sentence when this virtualenv sits beside a ``current`` release it is not part of, else None.

    The layout is ``<prefix>/venv`` (plain install) beside ``<prefix>/current`` (a symlink to a
    release). A release's own venv has no ``current`` beside it (``releases/<id>/venv``), and
    running through ``current/run.sh`` puts the venv inside what ``current`` resolves to. A
    development checkout, a pip install, a plain install with no release, a dangling ``current``
    and anything unreadable all give None: this only warns when it is sure.
    """
    try:
        venv = Path(sys.prefix if prefix is None else prefix)
        current = venv.parent / "current"
        release = current.resolve(strict=True)  # strict: a dangling link raises, and that is "no release"
        if not release.is_dir() or venv.resolve().is_relative_to(release):
            return None
        return (
            f"this command runs from {venv}, not from the deployed release {release} ({current}), "
            f"so it may be older code than the service: run it through {current}/run.sh instead"
        )
    except (OSError, RuntimeError, ValueError):  # unreadable, a symlink loop, odd paths
        return None
