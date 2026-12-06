"""Locations of the programs and the tools in external/ that the checks run."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

INSTALL_HINTS = {
    "perl": "install Perl (Debian/Ubuntu: apt install perl; macOS: it ships with the system)",
    "pdftohtml": "install poppler (Debian/Ubuntu: apt install poppler-utils; macOS: brew install poppler)",
    "java": "install Java 11 or newer (Debian/Ubuntu: apt install default-jre; macOS: brew install openjdk)",
}


# The variable that keeps PeerCheck from every download of its own, such as on a machine without a network.
OFFLINE = "PEERCHECK_OFFLINE"


class ToolError(RuntimeError):
    """A program or a file of external/ that a check needs is missing."""


_PACKAGE = Path(__file__).resolve().parent
# A clone keeps the tools and data of other authors in external/ beside src/. A wheel holds the files of external/
# that the checks need in peercheck/external/, as pyproject.toml lists them.
EXTERNAL = _PACKAGE / "external" if (_PACKAGE / "external").is_dir() else _PACKAGE.parent / "external"


def external(relative: str) -> Path:
    """Return the path of a file under external/."""
    return EXTERNAL / relative


def banal() -> Path:
    """Return the path of the banal script of HotCRP."""
    return external("hotcrp/banal")


def submission_checker() -> Path:
    """Return the path of the jar of the revised SIGSOFT submission checker."""
    return external("submission-checker/submission-checker.jar")


def census_surnames() -> Path:
    """Return the path of the surnames of the 2010 US Census, from which the canary check draws its citations."""
    return external("census-surnames/census_surnames.txt")


def program(name: str) -> str:
    """Return the full path of a program on the PATH, or raise with an install hint."""
    found = shutil.which(name)
    if not found:
        raise ToolError(f"{name} not found: {INSTALL_HINTS.get(name, 'install it and add it to the PATH')}")
    return found


def offline() -> bool:
    """Tell whether the environment keeps PeerCheck from the downloads that it starts by itself."""
    return os.environ.get(OFFLINE, "").strip().lower() not in ("", "0", "false", "no")


def cache_dir() -> Path:
    """Return the folder where PeerCheck keeps downloaded models, databases, and tools."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "peercheck"
