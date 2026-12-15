"""ssh_connect against accounts with an empty password.

OpenSSH's client opens every login with the "none" auth method, which is how
it gets straight in to an account with an empty password. paramiko's default
auth never sends "none": it spends the server's attempt budget on agent and
~/.ssh keys first, the server drops the connection, and the login fails with
"No existing session". These tests use fake paramiko clients and transports;
nothing opens a socket.
"""
from __future__ import annotations

import asyncio

import paramiko
import pytest

from mcp_remote_access import server

KBD_PROMPTS = [("Password: ", False)]


class FakeTransport:
    """Scripted stand-in for paramiko.Transport's auth API."""

    def __init__(self, none_offers=None, accepts_empty_kbd=False, active=True, kex_done=True):
        # none_offers=None: the server accepts "none" outright.
        # Otherwise "none" is rejected and the list is what the server offers.
        self.none_offers = none_offers
        self.accepts_empty_kbd = accepts_empty_kbd
        self.active = active
        self.initial_kex_done = kex_done
        self.authenticated = False
        self.calls: list[str] = []
        self.kbd_answers: list[str] | None = None

    def auth_none(self, username):
        self.calls.append("none")
        if self.none_offers is None:
            self.authenticated = True
            return []
        raise paramiko.BadAuthenticationType("Bad authentication type", self.none_offers)

    def auth_interactive(self, username, handler, submethods=""):
        self.calls.append("keyboard-interactive")
        self.kbd_answers = list(handler("", "", KBD_PROMPTS))
        if self.accepts_empty_kbd and self.kbd_answers == [""]:
            self.authenticated = True
            return []
        raise paramiko.AuthenticationException("Authentication failed.")

    def is_authenticated(self):
        return self.authenticated

    def is_active(self):
        return self.active

    def set_keepalive(self, interval):
        pass

    def send_ignore(self):
        pass

    def close(self):
        self.active = False


class FakeSSHClient:
    """Stand-in for paramiko.SSHClient.

    The default auth flow (no ``auth_strategy``) raises ``default_error``,
    the way paramiko does when the server cuts the session during key
    attempts. With an ``auth_strategy`` it runs the strategy against a fresh
    ``FakeTransport``, which is what paramiko's ``connect`` does.
    """

    instances: list[FakeSSHClient] = []
    default_error: Exception = paramiko.SSHException("No existing session")
    default_kex_done = True
    fallback_transport_kwargs: dict = {}

    def __init__(self):
        self.connect_kwargs: dict | None = None
        self._transport: FakeTransport | None = None
        self.closed = False
        FakeSSHClient.instances.append(self)

    def set_missing_host_key_policy(self, policy):
        pass

    def connect(self, **kwargs):
        self.connect_kwargs = kwargs
        strategy = kwargs.get("auth_strategy")
        if strategy is None:
            self._transport = FakeTransport(active=False, kex_done=self.default_kex_done)
            raise self.default_error
        self._transport = FakeTransport(**self.fallback_transport_kwargs)
        return strategy.authenticate(transport=self._transport)

    def get_transport(self):
        return self._transport

    def close(self):
        self.closed = True
        self._transport = None


@pytest.fixture
def fake_ssh(monkeypatch):
    FakeSSHClient.instances = []
    FakeSSHClient.default_error = paramiko.SSHException("No existing session")
    FakeSSHClient.default_kex_done = True
    FakeSSHClient.fallback_transport_kwargs = {}
    monkeypatch.setattr(server.paramiko, "SSHClient", FakeSSHClient)
    monkeypatch.setattr(server, "ssh_connections", {})
    return FakeSSHClient


def connect(**args):
    base = {"host": "dut.example", "username": "tester"}
    base.update(args)
    return asyncio.run(server.handle_ssh_connect(base))


# EmptyPasswordAuth on its own


def test_empty_password_auth_logs_in_with_none_method():
    transport = FakeTransport(none_offers=None)
    strategy = server.EmptyPasswordAuth("tester")

    strategy.authenticate(transport)

    assert transport.is_authenticated()
    assert transport.calls == ["none"]
    assert strategy.tried == ["none"]


def test_empty_password_auth_answers_keyboard_interactive_with_empty_strings():
    transport = FakeTransport(none_offers=["publickey", "keyboard-interactive"], accepts_empty_kbd=True)
    strategy = server.EmptyPasswordAuth("tester")

    strategy.authenticate(transport)

    assert transport.is_authenticated()
    assert transport.calls == ["none", "keyboard-interactive"]
    assert transport.kbd_answers == [""]
    assert strategy.offered == ["publickey", "keyboard-interactive"]


def test_empty_password_auth_skips_keyboard_interactive_when_not_offered():
    transport = FakeTransport(none_offers=["publickey", "password"])
    strategy = server.EmptyPasswordAuth("tester")

    with pytest.raises(paramiko.AuthenticationException):
        strategy.authenticate(transport)

    assert transport.calls == ["none"]
    assert strategy.offered == ["publickey", "password"]


# handle_ssh_connect


@pytest.mark.parametrize("password_args", [{}, {"password": ""}], ids=["omitted", "empty"])
def test_ssh_connect_falls_back_to_none_auth_after_no_existing_session(fake_ssh, password_args):
    result = connect(**password_args)

    assert "Connected successfully" in result[0].text
    assert server.ssh_connections["tester@dut.example:22"] is fake_ssh.instances[-1]
    first, fallback = fake_ssh.instances
    assert first.connect_kwargs.get("password") == password_args.get("password")
    assert first.closed
    assert isinstance(fallback.connect_kwargs["auth_strategy"], server.EmptyPasswordAuth)
    assert fallback.get_transport().calls == ["none"]


def test_ssh_connect_falls_back_after_key_auth_fails(fake_ssh):
    fake_ssh.default_error = paramiko.AuthenticationException("Authentication failed.")

    result = connect(key_path="~/.ssh/id_test")

    assert "Connected successfully" in result[0].text
    assert len(fake_ssh.instances) == 2


def test_ssh_connect_error_lists_tried_and_offered_methods(fake_ssh):
    fake_ssh.fallback_transport_kwargs = {"none_offers": ["publickey", "keyboard-interactive"]}

    with pytest.raises(paramiko.AuthenticationException) as excinfo:
        connect(password="")

    message = str(excinfo.value)
    for method in ("publickey", "password", "none", "keyboard-interactive"):
        assert method in message
    assert "Server offered: publickey, keyboard-interactive" in message
    assert "No existing session" in message
    assert server.ssh_connections == {}


def test_ssh_connect_keeps_paramiko_error_for_non_empty_password(fake_ssh):
    fake_ssh.default_error = paramiko.AuthenticationException("Authentication failed.")

    with pytest.raises(paramiko.AuthenticationException, match="^Authentication failed.$"):
        connect(password="not-empty")

    assert len(fake_ssh.instances) == 1


def test_ssh_connect_does_not_fall_back_when_handshake_failed(fake_ssh):
    fake_ssh.default_error = paramiko.SSHException("Error reading SSH protocol banner")
    fake_ssh.default_kex_done = False

    with pytest.raises(paramiko.SSHException, match="protocol banner"):
        connect()

    assert len(fake_ssh.instances) == 1
