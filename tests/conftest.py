"""Fixtures that every test of PeerCheck runs under."""

from __future__ import annotations

import pytest

from peercheck.papers import reference_setup


@pytest.fixture(autouse=True)
def reference_data_counts_as_present(monkeypatch):
    """Keep every test from the download that the first run of the reference check starts."""
    monkeypatch.setattr(reference_setup, "missing", lambda cache=None: [])
