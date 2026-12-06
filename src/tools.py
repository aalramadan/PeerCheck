"""Locations of the data in external/ and of the cache that the checks read, and the switch for a run without
downloads."""

from __future__ import annotations

import os
from pathlib import Path

# The variable that keeps PeerCheck from every download of its own, such as on a machine without a network.
OFFLINE = "PEERCHECK_OFFLINE"


class ToolError(RuntimeError):
    """A file or a download that a check needs is missing."""


_PACKAGE = Path(__file__).resolve().parent
# A clone keeps the tools and data of other authors in external/ beside src/. A wheel holds the files of external/
# that the checks need in peercheck/external/, as pyproject.toml lists them.
EXTERNAL = _PACKAGE / "external" if (_PACKAGE / "external").is_dir() else _PACKAGE.parent / "external"


def external(relative: str) -> Path:
    """Return the path of a file under external/."""
    return EXTERNAL / relative


def census_surnames() -> Path:
    """Return the path of the surnames of the 2010 US Census, from which the canary check draws its citations."""
    return external("census-surnames/census_surnames.txt")


def offline() -> bool:
    """Tell whether the environment keeps PeerCheck from the downloads that it starts by itself."""
    return os.environ.get(OFFLINE, "").strip().lower() not in ("", "0", "false", "no")


def cache_dir() -> Path:
    """Return the folder where PeerCheck keeps downloaded models, databases, and tools."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "peercheck"
