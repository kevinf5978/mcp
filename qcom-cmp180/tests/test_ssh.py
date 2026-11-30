"""Tests for the paramiko SSH shell without a network or a DUT.

The real paramiko SSHClient runs (host key check, known_hosts, auth strategy); only its socket and Transport are
replaced by fakes, and the Transport opens a fake pty channel that behaves like a busybox shell.
"""

import errno
import logging
import queue
import socket
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import paramiko
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from qcom_cmp180_mcp.shell import MAX_LINE_OUTPUT_CHARS, ShellError, run_commands
from qcom_cmp180_mcp.ssh import PTY_WIDTH, SshShell, known_hosts_path

PROMPT = "root@DUT:"
SHELL_PROMPT = b"root@DUT:~# "
HOST = "10.0.0.9"
PORT = 2222
ENTRY = f"[{HOST}]:{PORT}"
PASSWORD = "S3cret pw!"


def write_key(path: Path, passphrase: bytes | None = None) -> paramiko.PKey | None:
    """Write a new Ed25519 private key file in OpenSSH format.

    Args:
        path: File to write.
        passphrase: Encrypt the file with it; None writes it unencrypted.

    Returns:
        paramiko.PKey | None: The key as paramiko loads it; None for an encrypted file.
    """
    encryption: serialization.KeySerializationEncryption = serialization.NoEncryption()
    if passphrase is not None:
        encryption = serialization.BestAvailableEncryption(passphrase)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, encryption))
    return None if passphrase is not None else paramiko.PKey.from_path(path)


@dataclass
class FakeDut:  # pylint: disable=too-many-instance-attributes  # one attribute per behaviour a test picks
    """What the fake SSH server does; tests change the fields before connecting.

    Attributes:
        host_key: Host key the DUT sends.
        password: Password the DUT accepts; None accepts none.
        allow_none: Accept the "none" method (dropbear user with no password).
        authorized_key: Public key login accepted for this key; None accepts none.
        allowed_types: Methods the DUT offers (for BadAuthenticationType).
        connect_error: Raised by the socket connect (unreachable DUT).
        handshake_error: Raised by the SSH handshake (not an SSH server).
        silent: The shell never prints anything.
        auth_calls: Methods tried, in order ("none", "password", "publickey").
        passwords: Passwords received, in order.
        connected: True once a socket connect was tried.
        transports: Every fake transport created.
        channel: The last channel opened.
    """

    host_key: paramiko.PKey
    password: str | None = None
    allow_none: bool = False
    authorized_key: paramiko.PKey | None = None
    allowed_types: list[str] = field(default_factory=lambda: ["publickey", "password"])
    connect_error: OSError | None = None
    handshake_error: Exception | None = None
    silent: bool = False
    auth_calls: list[str] = field(default_factory=list)
    passwords: list[str] = field(default_factory=list)
    connected: bool = False
    transports: list["FakeTransport"] = field(default_factory=list)
    channel: "FakeChannel | None" = None


class FakeChannel:
    """pty channel to a busybox-like shell: echoes each line; "hang" gives no prompt, "die" closes the session,
    "bg" prints after the prompt like a background program."""

    def __init__(self, silent: bool) -> None:
        """Start empty.

        Args:
            silent: Never print anything.
        """
        self.silent = silent
        self.chunks: queue.Queue[bytes] = queue.Queue()
        self.sent = b""
        self.pending = b""
        self.timeout: float | None = None
        self.closed = False
        self.pty: tuple[Any, ...] = ()

    def get_pty(self, *args: Any) -> None:
        """Record the pty request.

        Args:
            *args: term, width, height, width_pixels, height_pixels.
        """
        self.pty = args

    def invoke_shell(self) -> None:
        """Show the banner and the prompt."""
        if not self.silent:
            self.chunks.put(b"BusyBox v1.35 built-in shell (ash)\r\n" + SHELL_PROMPT)

    def settimeout(self, timeout: float) -> None:
        """Set the recv timeout.

        Args:
            timeout: Seconds.
        """
        self.timeout = timeout

    def recv(self, size: int) -> bytes:
        """Return the next chunk; b"" once the session is closed.

        Args:
            size: Largest chunk (not used).

        Returns:
            bytes: Received data.

        Raises:
            socket.timeout: Nothing arrived within the timeout.
        """
        del size
        try:
            chunk = self.chunks.get(timeout=self.timeout)
        except queue.Empty as error:
            raise socket.timeout("timed out") from error
        if not chunk:
            self.chunks.put(b"")
        return chunk

    def sendall(self, data: bytes) -> None:
        """Take the bytes and answer each complete line.

        Args:
            data: Bytes sent.

        Raises:
            OSError: The session is closed.
        """
        if self.closed:
            raise OSError("Socket is closed")
        self.sent += data
        self.pending += data
        while b"\n" in self.pending and not self.silent:
            line, _, self.pending = self.pending.partition(b"\n")
            self._answer(line)

    def _answer(self, line: bytes) -> None:
        """Queue the shell's answer to one line.

        Args:
            line: Line without the LF.
        """
        reply = line + b"\r\n"  # pty echo
        if line.endswith(b"\r"):
            reply += b"CR received\r\n"
        if line == b"die":
            self.closed = True
            self.chunks.put(reply)
            self.chunks.put(b"")
            return
        if line == b"bg":
            reply += b"started\r\n" + SHELL_PROMPT + b"log printed after the prompt\r\n"
        elif line == b"hang":
            pass
        elif line:
            reply += b"ran " + line + b"\r\n" + SHELL_PROMPT
        else:
            reply += SHELL_PROMPT
        self.chunks.put(reply)

    def close(self) -> None:
        """Close the session."""
        self.closed = True


class FakeTransport:
    """Stands in for paramiko.Transport: the handshake, the auth methods and opening the session."""

    def __init__(self, dut: FakeDut) -> None:
        """Start unauthenticated.

        Args:
            dut: Behaviour.
        """
        self.dut = dut
        self.authenticated = False
        self.closed = False
        self.security_options = SimpleNamespace(key_types=["ssh-ed25519"])

    def use_compression(self, compress: bool) -> None:
        """Accept the compression setting.

        Args:
            compress: Not used.
        """
        del compress

    def get_security_options(self) -> SimpleNamespace:
        """Return the key type preference that paramiko reorders when a host key is known.

        Returns:
            SimpleNamespace: Object with key_types.
        """
        return self.security_options

    def start_client(self, timeout: float) -> None:
        """Do the handshake.

        Args:
            timeout: Not used.

        Raises:
            Exception: The DUT's handshake_error.
        """
        del timeout
        if self.dut.handshake_error is not None:
            raise self.dut.handshake_error

    def get_remote_server_key(self) -> paramiko.PKey:
        """Return the DUT host key.

        Returns:
            paramiko.PKey: Host key.
        """
        return self.dut.host_key

    def _check_type(self, method: str) -> None:
        """Record the method and refuse it when the DUT does not offer it.

        Args:
            method: Auth method name.

        Raises:
            paramiko.BadAuthenticationType: The DUT does not offer the method.
        """
        self.dut.auth_calls.append(method)
        if method not in self.dut.allowed_types and method != "none":
            raise paramiko.BadAuthenticationType("Bad authentication type", self.dut.allowed_types)

    def _result(self, accepted: bool) -> list[str]:
        """Finish one auth attempt.

        Args:
            accepted: Whether the DUT accepts it.

        Returns:
            list[str]: Empty list (no further methods needed).

        Raises:
            paramiko.AuthenticationException: Not accepted.
        """
        if not accepted:
            raise paramiko.AuthenticationException("Authentication failed.")
        self.authenticated = True
        return []

    def auth_none(self, username: str) -> list[str]:
        """Try the "none" method.

        Args:
            username: Login user.

        Returns:
            list[str]: Empty list on success.

        Raises:
            paramiko.BadAuthenticationType: The user needs a password or key.
        """
        del username
        self._check_type("none")
        if not self.dut.allow_none:
            raise paramiko.BadAuthenticationType("Bad authentication type", self.dut.allowed_types)
        return self._result(True)

    def auth_password(self, username: str, password: str) -> list[str]:
        """Try a password.

        Args:
            username: Login user.
            password: Password.

        Returns:
            list[str]: Empty list on success.
        """
        del username
        self._check_type("password")
        self.dut.passwords.append(password)
        return self._result(password == self.dut.password)

    def auth_publickey(self, username: str, key: paramiko.PKey) -> list[str]:
        """Try a key.

        Args:
            username: Login user.
            key: Private key.

        Returns:
            list[str]: Empty list on success.
        """
        del username
        self._check_type("publickey")
        return self._result(self.dut.authorized_key is not None and key == self.dut.authorized_key)

    def open_session(self) -> FakeChannel:
        """Open the shell channel.

        Returns:
            FakeChannel: New channel.
        """
        assert self.authenticated
        self.dut.channel = FakeChannel(self.dut.silent)
        return self.dut.channel

    def close(self) -> None:
        """Close the connection."""
        self.closed = True

    def _log(self, level: int, message: str) -> None:
        """Take SSHClient's debug messages (paramiko calls this private Transport method).

        Args:
            level: Log level.
            message: Text.
        """
        del level, message


class FakeSocket:
    """Socket that connects without a network, or raises the DUT's connect_error."""

    def __init__(self, dut: FakeDut) -> None:
        """Remember the behaviour.

        Args:
            dut: Behaviour.
        """
        self.dut = dut

    def settimeout(self, timeout: float) -> None:
        """Accept the timeout.

        Args:
            timeout: Not used.
        """
        del timeout

    def connect(self, address: Any) -> None:
        """Connect or fail.

        Args:
            address: Not used.

        Raises:
            OSError: The DUT's connect_error.
        """
        del address
        self.dut.connected = True
        if self.dut.connect_error is not None:
            raise self.dut.connect_error

    def close(self) -> None:
        """Nothing to close."""


class NoAgent:
    """ssh-agent without keys, so the tests never reach the real agent."""

    def get_keys(self) -> tuple[()]:
        """Return no keys.

        Returns:
            tuple[()]: Empty.
        """
        return ()

    def close(self) -> None:
        """Nothing to close."""


@pytest.fixture(name="dut")
def fixture_dut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDut]:
    """Route paramiko's socket and Transport to the fakes; known_hosts and ~ go to tmp_path.

    Args:
        tmp_path: pytest temporary folder (LOCALAPPDATA and home folder).
        monkeypatch: Replaces paramiko.client.socket / Transport / Agent and the folder environment variables.

    Yields:
        FakeDut: The behaviour to change before connecting.
    """
    host_key = write_key(tmp_path / "host_key")
    assert host_key is not None
    dut = FakeDut(host_key=host_key)

    def new_transport(sock: Any, **kwargs: Any) -> FakeTransport:
        """Create a fake transport.

        Args:
            sock: Not used.
            **kwargs: Not used.

        Returns:
            FakeTransport: New transport.
        """
        del sock, kwargs
        dut.transports.append(FakeTransport(dut))
        return dut.transports[-1]

    fake_socket = SimpleNamespace(
        getaddrinfo=lambda host, port, *args: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))],
        AF_UNSPEC=socket.AF_UNSPEC, SOCK_STREAM=socket.SOCK_STREAM, error=OSError,
        socket=lambda family, kind: FakeSocket(dut))
    monkeypatch.setattr(paramiko.client, "socket", fake_socket)
    monkeypatch.setattr(paramiko.client, "Transport", new_transport)
    monkeypatch.setattr(paramiko.client, "Agent", NoAgent)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    yield dut


def ssh_shell(password: str | None = None, identity_file: Path | None = None) -> SshShell:
    """Return an SshShell for the fake DUT.

    Args:
        password: Password or None.
        identity_file: Key file or None.

    Returns:
        SshShell: Not yet open.
    """
    return SshShell(HOST, PORT, "root", password, identity_file, PROMPT)


def test_password_login_runs_commands(dut: FakeDut, caplog: pytest.LogCaptureFixture) -> None:
    """Password login opens a wide pty; lines run until the first one without prompt; LF only; key trusted once."""
    dut.password = PASSWORD
    caplog.set_level(logging.DEBUG)
    with ssh_shell(PASSWORD) as shell:
        results = run_commands(shell, ["uname -a", "bg", "hang", "never sent"], 1.0)
    assert [(result.line, result.prompt_returned) for result in results] == [
        ("uname -a", True), ("bg", True), ("hang", False)]
    assert "ran uname -a" in results[0].output
    assert "log printed after the prompt" in results[1].output
    assert dut.auth_calls == ["password"] and dut.passwords == [PASSWORD]
    assert dut.channel is not None and dut.channel.pty[1] == PTY_WIDTH and dut.channel.closed
    assert dut.channel.sent == b"uname -a\nbg\nhang\n"
    assert all("CR received" not in result.output for result in results)
    assert dut.transports[0].closed
    assert known_hosts_path().read_text(encoding="utf-8").startswith(f"{ENTRY} ssh-ed25519 ")
    assert f"trusted the new host key of {ENTRY} on first use (ssh-ed25519 {dut.host_key.fingerprint})" in caplog.text
    assert PASSWORD not in caplog.text


def test_empty_password_tries_none_first(dut: FakeDut) -> None:
    """password = "" logs in with the "none" method, or with an empty password when "none" is refused."""
    dut.allow_none = True
    with ssh_shell(""):
        pass
    assert dut.auth_calls == ["none"]
    dut.allow_none, dut.password, dut.auth_calls = False, "", []
    with ssh_shell(""):
        pass
    assert dut.auth_calls == ["none", "password"] and dut.passwords == [""]


def test_key_login(dut: FakeDut, tmp_path: Path) -> None:
    """identity_file logs in with that key; with a password too, the key is tried first."""
    dut.authorized_key = write_key(tmp_path / "keys" / "id_ed25519")
    with ssh_shell(identity_file=tmp_path / "keys" / "id_ed25519") as shell:
        output, prompt_returned = shell.run("wifi down", 1.0)
    assert prompt_returned and "ran wifi down" in output
    assert dut.auth_calls == ["publickey"]
    other_key = tmp_path / "keys" / "other"
    write_key(other_key)
    dut.password, dut.auth_calls = PASSWORD, []
    with ssh_shell(PASSWORD, other_key):
        pass
    assert dut.auth_calls == ["publickey", "password"]


def test_default_keys(dut: FakeDut, tmp_path: Path) -> None:
    """Without password and identity_file, ~/.ssh/id_* keys are tried; none found is a login error."""
    with pytest.raises(ShellError, match=r"refused; tried the ssh-agent keys and ~/\.ssh/id_\* keys"):
        ssh_shell().open()
    dut.authorized_key = write_key(tmp_path / "home" / ".ssh" / "id_ed25519")
    with ssh_shell():
        pass
    assert dut.auth_calls == ["publickey"]


@pytest.mark.parametrize(("setup", "password", "message"), [
    ({"password": "other"}, PASSWORD,
     r"SSH login to root@10\.0\.0\.9 was refused; tried the password from the DUT file\. Check username"),
    ({"allowed_types": ["publickey"]}, PASSWORD,
     r"tried the password from the DUT file\. The DUT accepts: publickey\."),
    ({"allowed_types": ["publickey"]}, "", r'tried no password \(password = ""\)\. The DUT accepts: publickey\.'),
    ({"connect_error": ConnectionRefusedError(errno.ECONNREFUSED, "refused")}, PASSWORD,
     r"Cannot reach the DUT at 10\.0\.0\.9:2222 over SSH: .*refused.*Check the DUT power"),
    ({"connect_error": TimeoutError("timed out")}, PASSWORD,
     r"Cannot reach the DUT at 10\.0\.0\.9:2222 over SSH: timed out"),
    ({"handshake_error": paramiko.SSHException("Error reading SSH protocol banner")}, PASSWORD,
     r"SSH connection to the DUT at 10\.0\.0\.9:2222 failed: Error reading SSH protocol banner\. .*SSH port"),
])
def test_connect_errors(dut: FakeDut, caplog: pytest.LogCaptureFixture, setup: dict[str, Any], password: str,
                        message: str) -> None:
    """Login refused, unreachable DUT and a failed handshake are told apart; the password never shows.

    Args:
        dut: Fake DUT.
        caplog: Captures every log line.
        setup: FakeDut fields to change.
        password: Password in the DUT file.
        message: Expected part of the error message.
    """
    for name, value in setup.items():
        setattr(dut, name, value)
    caplog.set_level(logging.DEBUG)
    shell = ssh_shell(password)
    with pytest.raises(ShellError, match=message) as raised:
        shell.open()
    assert shell.client is None and all(transport.closed for transport in dut.transports)
    if password:
        assert password not in str(raised.value) and password not in caplog.text


def test_key_not_accepted(dut: FakeDut, tmp_path: Path) -> None:
    """A key the DUT does not accept names the key file and how to install the public key."""
    write_key(tmp_path / "id_ed25519")
    with pytest.raises(ShellError, match=r"refused; tried the key file .*id_ed25519\. Check username.*"
                                         r"authorized_keys"):
        ssh_shell(identity_file=tmp_path / "id_ed25519").open()
    assert dut.auth_calls == ["publickey"]


def test_key_file_errors(dut: FakeDut, tmp_path: Path) -> None:
    """Missing, unreadable, passphrase-protected and invalid key files are reported before connecting."""
    write_key(tmp_path / "encrypted", passphrase=b"phrase")
    (tmp_path / "not_a_key").write_text("hello", encoding="utf-8")
    cases = [(tmp_path / "missing", r"SSH key file not found: .*missing\. Check identity_file"),
             (tmp_path, r"Cannot read the SSH key file"),
             (tmp_path / "encrypted", r"protected by a passphrase; passphrase keys are not supported in this version"),
             (tmp_path / "not_a_key", r"not_a_key is not a private key file this version can read")]
    for identity_file, message in cases:
        with pytest.raises(ShellError, match=message):
            ssh_shell(identity_file=identity_file).open()
    assert not dut.connected


def test_host_key_trusted_then_changed(dut: FakeDut, tmp_path: Path) -> None:
    """The first key is saved and accepted again; a changed key is refused with the line to delete."""
    known_hosts = known_hosts_path()
    known_hosts.parent.mkdir(parents=True)
    other_host_key = write_key(tmp_path / "other_host_key")
    assert other_host_key is not None
    known_hosts.write_text(f"10.0.0.1 {other_host_key.get_name()} {other_host_key.get_base64()}\n", encoding="utf-8")
    dut.password = PASSWORD
    with ssh_shell(PASSWORD):
        pass
    with ssh_shell(PASSWORD):
        pass
    saved = known_hosts.read_text(encoding="utf-8")
    assert saved.count(ENTRY) == 1 and saved.startswith("10.0.0.1 ")
    dut.host_key, dut.auth_calls = other_host_key, []
    shell = ssh_shell(PASSWORD)
    with pytest.raises(ShellError) as raised:
        shell.open()
    message = str(raised.value)
    assert f"host key of the DUT at {ENTRY} has changed" in message and "reflashing" in message
    assert f'delete line 2 of {known_hosts} (the line starting with "{ENTRY} ")' in message
    assert other_host_key.fingerprint in message
    assert dut.auth_calls == [] and shell.client is None
    assert known_hosts.read_text(encoding="utf-8") == saved


def test_session_closed_during_command(dut: FakeDut) -> None:
    """When the DUT closes the session during a line, the run stops there and tells why."""
    dut.password = PASSWORD
    with ssh_shell(PASSWORD) as shell:
        results = run_commands(shell, ["die", "never sent"], 2.0)
        with pytest.raises(ShellError, match=r"The DUT closed the SSH session"):
            shell.send_line("late")
    assert len(results) == 1 and not results[0].prompt_returned
    assert "The DUT closed the SSH session (root@10.0.0.9:2222)" in results[0].error


def test_output_truncated_and_wrong_prompt(dut: FakeDut) -> None:
    """Each line keeps its last MAX_LINE_OUTPUT_CHARS characters; a silent shell names the prompt setting."""
    dut.password = PASSWORD
    with ssh_shell(PASSWORD) as shell:
        results = run_commands(shell, ["x" * (2 * MAX_LINE_OUTPUT_CHARS)], 2.0)
    assert results[0].prompt_returned and len(results[0].output) == MAX_LINE_OUTPUT_CHARS
    dut.silent = True
    shell = ssh_shell(PASSWORD)
    with pytest.raises(ShellError, match=r'did not show the prompt "root@DUT:" within 1 s'):
        shell.open(timeout_s=1.0)
    assert shell.client is None and dut.transports[-1].closed
