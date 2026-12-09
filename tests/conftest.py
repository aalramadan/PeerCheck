"""Fixtures that every test of PeerCheck runs under."""

from __future__ import annotations

import socket

import pytest

from peercheck.papers import reference_setup

LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Keep every test off the network and from the downloads that a first run starts."""
    monkeypatch.setattr(reference_setup, "missing", lambda cache=None: [])
    # The Hugging Face Hub reads this switch of its own, which also reaches a command that a test starts.
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    resolve, connect = socket.getaddrinfo, socket.socket.connect

    def local_name(host, *args, **kwargs):
        if host not in LOCAL_HOSTS:
            raise OSError(f"the tests reach no host beyond this machine, such as {host}")
        return resolve(host, *args, **kwargs)

    def local_connection(sock, address):
        if isinstance(address, tuple) and address[0] not in LOCAL_HOSTS:
            raise OSError(f"the tests reach no host beyond this machine, such as {address[0]}")
        return connect(sock, address)

    monkeypatch.setattr(socket, "getaddrinfo", local_name)
    monkeypatch.setattr(socket.socket, "connect", local_connection)
