"""Fixtures that every test of PeerCheck runs under."""

from __future__ import annotations

import pytest

from peercheck import tools
from peercheck.papers import reference_setup


@pytest.fixture(autouse=True)
def no_download_of_its_own(monkeypatch):
    """Keep every test, and every command that a test starts, from the downloads that a first run starts."""
    monkeypatch.setenv(tools.OFFLINE, "1")
    monkeypatch.setattr(reference_setup, "missing", lambda cache=None: [])
