"""Which Zaparoo Core versions can do what this server asks of them.

One table, read by get_status, the central "method not found" error, search's note and doctor, so they
all say the same thing. The numbers are the first release tag whose source has the method or field
(ASSUMPTION Z-VERSIONS; docs/DESIGN.md §1 says how they were read). Why fields too, not only methods:
`media.meta` exists from 2.12.0, but only 2.20.0 puts `zapScript` in its answer, and without that
nothing can be launched by ref. Checking method names alone would have called 2.12.0 enough.

A version that can't be parsed (a development build) counts as new enough: better to try and report the
real error than to hide tools from someone running newer code than any release.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

Version = tuple[int, int, int]

HISTORY = (2, 10, 0)  # media.history, media.history.top, screenshot, fuzzySystem
REFS = (2, 12, 0)  # mediaId in results, media.meta, launchers
IMAGE_TYPES = (2, 14, 0)  # availableImageTypes in media.meta; without it the answer says nothing
COVERS = (2, 14, 0)  # maxSize on media.image; 2.12 ignores it and sends the full-size art, 2.13 refuses it
CORE_NAMES = (2, 17, 0)  # misterCore, distinctMedia
LAUNCH_BY_REF = (2, 20, 0)  # zapScript in media.meta
# The first with save_state and load_state on MiSTer (ASSUMPTION Z-CONTROL). media.control itself is 2.10.0, but
# before this no MiSTer core had an action for it. save_ram came in 2.22.0 and is not in FEATURES: it also needs
# Zaparoo's build of Main, so updating Zaparoo alone may not bring it. A game that has it lists it.
SAVE_STATES = (2, 21, 0)
MINIMUM = SAVE_STATES  # the oldest version on which every tool works; games launch from LAUNCH_BY_REF on
ACCESS = (2, 16, 0)  # clients.current, which only doctor asks; its `access` field came in 2.17.0
SLOT_FIX = (2, 25, 0)  # ASSUMPTION Z-SLOT: the launcher catalog for MiSTer firmware 20261203

UPDATE = "Update it by running Update All on the MiSTer."

_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?")


@dataclass(frozen=True)
class Feature:
    since: Version
    what: str  # completes "these don't work: ..."
    capabilities: tuple[str, ...] = ()  # left out of get_status
    refines: Version | None = None  # only worth saying when the thing it refines exists


FEATURES = (
    Feature(HISTORY, "play history", ("history",)),
    Feature(HISTORY, "screenshots", ("screenshot",)),
    Feature(HISTORY, "loosely spelled system ids in search"),
    Feature(REFS, "refs in search results and play history"),
    Feature(REFS, "listing systems"),
    Feature(REFS, "game details", ("details",)),
    Feature(REFS, "searching only favorites", ("favorites",)),
    Feature(COVERS, "cover art", ("cover_art",)),
    Feature(CORE_NAMES, "core names for MiSTer.ini sections", refines=REFS),
    Feature(CORE_NAMES, "one play history row per game", refines=HISTORY),
    Feature(LAUNCH_BY_REF, "launching a game by ref", ("launch",)),
    Feature(LAUNCH_BY_REF, "writing or mapping an NFC card to a game", ("nfc_write", "nfc_map")),
    Feature(SAVE_STATES, "saving and loading a running game's state", ("save_state",)),
)


def parse(version: str | None) -> Version | None:
    """(major, minor, patch), or None. A pre-release suffix ("2.20.0-beta.1") counts as that release."""
    m = _VERSION.fullmatch((version or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def older_than(version: str | None, needed: Version) -> bool:
    parsed = parse(version)
    return parsed is not None and parsed < needed


def dotted(version: Version) -> str:
    return ".".join(map(str, version))


def missing(version: str | None) -> list[Feature]:
    return [
        f
        for f in FEATURES
        if older_than(version, f.since) and not (f.refines is not None and older_than(version, f.refines))
    ]


def too_old(host: str, version: str | None) -> str | None:
    """What that version can't do and how to fix it, or None when it is new enough (or unknown)."""
    lacking = missing(version)
    if not lacking:
        return None
    return (
        f"Zaparoo Core {version} on {host} is older than {dotted(MINIMUM)}, the oldest version this server fully "
        f"works with. Until it is updated, these don't work: {'; '.join(f.what for f in lacking)}. {UPDATE}"
    )


def method_missing(host: str, version: str | None, method: str) -> str:
    """The sentence for JSON-RPC -32601, whatever tool caused it."""
    what = f"Zaparoo on {host} has no {method} method."
    old = too_old(host, version)
    if old is not None:
        return f"{what} {old}"
    return (
        f"{what} It reports version {version or 'unknown'}, and this server needs Zaparoo Core {dotted(MINIMUM)} or "
        f"later. {UPDATE}"
    )
