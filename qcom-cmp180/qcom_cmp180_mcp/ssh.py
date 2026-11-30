"""SSH shell to the DUT through paramiko (DESIGN §5.2; paramiko approved by the user 2026-11-30).

One code path for key and password login: an interactive channel with a pty (so the shell shows a prompt), then the
lines are sent like every other transport (`shell.Shell`). The password is never logged or put in an error message.
Host keys: the server keeps its own known_hosts (`%LOCALAPPDATA%\\qcom-cmp180-mcp\\known_hosts`). An unknown DUT key
is trusted on first use and saved; a changed key (e.g. after reflashing the DUT) is refused with the line to delete.
Implemented 2026-11-30, not yet bench-verified on a DUT.
"""

import logging
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import paramiko

from qcom_cmp180_mcp import data_dir
from qcom_cmp180_mcp.config import DEFAULT_SSH_PORT
from qcom_cmp180_mcp.shell import CONNECT_TIMEOUT_S, POLL_S, Shell, ShellError

LOGGER = logging.getLogger(__name__)

PTY_WIDTH = 200  # wider than the 80-column default so long FTM command lines are not wrapped by the DUT line editor
NO_AUTH_METHODS = "No authentication methods available"  # paramiko's message when no default key is found


def known_hosts_path() -> Path:
    """Return the server-owned known_hosts file (it is not created here).

    Returns:
        Path: `<data_dir>/known_hosts`, next to the logs folder.
    """
    return data_dir() / "known_hosts"


class TrustOnFirstUse(paramiko.MissingHostKeyPolicy):  # pylint: disable=too-few-public-methods  # paramiko hook
    """Accept a DUT key that is not yet in known_hosts, save it and log its fingerprint."""

    def __init__(self, known_hosts: Path) -> None:
        """Remember where to save new keys.

        Args:
            known_hosts: The server-owned known_hosts file.
        """
        self.known_hosts = known_hosts

    def missing_host_key(self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey) -> None:
        """Add the key to the client's host keys and save them (called by paramiko during connect).

        Args:
            client: The connecting client.
            hostname: known_hosts entry name ("<host>" or "[<host>]:<port>").
            key: Host key the DUT sent.

        Raises:
            ShellError: known_hosts cannot be written.
        """
        client.get_host_keys().add(hostname, key.get_name(), key)
        try:
            self.known_hosts.parent.mkdir(parents=True, exist_ok=True)
            client.save_host_keys(str(self.known_hosts))
        except OSError as error:
            raise ShellError(f"Cannot save the SSH host key of the DUT to {self.known_hosts}: {error}. Check that "
                             "this folder is writable.") from error
        LOGGER.info("ssh: trusted the new host key of %s on first use (%s %s); saved to %s", hostname,
                    key.get_name(), key.fingerprint, self.known_hosts)


class SourcesStrategy(paramiko.AuthStrategy):
    """paramiko auth strategy that tries a fixed list of sources in order."""

    def __init__(self, sources: list[Any]) -> None:
        """Remember the sources.

        Args:
            sources: paramiko AuthSource objects (key, no-password, password), tried in this order.
        """
        super().__init__(ssh_config=None)
        self.sources = sources

    def get_sources(self) -> Iterator[Any]:
        """Yield the sources in order.

        Yields:
            Any: paramiko AuthSource objects.
        """
        yield from self.sources


class SshShell(Shell):
    """One SSH session with a pty to the DUT shell."""

    transport = "ssh"

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # = [transport] keys
        self, host: str, port: int, username: str, password: str | None, identity_file: Path | None, prompt: str
    ) -> None:
        """Remember where and how to log in.

        Args:
            host: DUT address.
            port: SSH port.
            username: Login user.
            password: Login password; "" logs in with no password; None does not try a password.
            identity_file: Private key file; None does not use a key file.
                With neither password nor identity_file, paramiko's defaults are used (ssh-agent, ~/.ssh/id_*).
            prompt: Shell prompt text, matched as a substring.
        """
        super().__init__(prompt)
        self.host = host
        self.port = port
        self.username = username
        self._password = password
        self.identity_file = identity_file
        self.client: paramiko.SSHClient | None = None
        self.channel: paramiko.Channel | None = None

    def close(self) -> None:
        """Close the session and the connection if they are open."""
        channel, self.channel = self.channel, None
        client, self.client = self.client, None
        if channel is not None:
            channel.close()
        if client is not None:
            client.close()

    def _connect(self) -> None:
        """Load the key file, connect, check the host key, log in and start a shell with a pty.

        Raises:
            ShellError: Key file problem, DUT unreachable, host key changed, login refused or no shell; each
                message says how to fix it and never contains the password.
        """
        pkey = self._load_key()
        known_hosts = known_hosts_path()
        client = paramiko.SSHClient()
        if known_hosts.is_file():
            try:
                client.load_host_keys(str(known_hosts))
            except OSError as error:
                raise ShellError(f"Cannot read the SSH known_hosts file {known_hosts}: {error}. Check that the file "
                                 "is readable, or delete it (DUT keys are then trusted again on first use).") from error
        client.set_missing_host_key_policy(TrustOnFirstUse(known_hosts))
        strategy = self._strategy(pkey)
        LOGGER.info("ssh: connecting to %s@%s:%s (login with %s)", self.username, self.host, self.port,
                    self._methods())
        connected = False
        try:
            client.connect(self.host, self.port, self.username, timeout=CONNECT_TIMEOUT_S,
                           banner_timeout=CONNECT_TIMEOUT_S, auth_timeout=CONNECT_TIMEOUT_S,
                           channel_timeout=CONNECT_TIMEOUT_S, allow_agent=strategy is None,
                           look_for_keys=strategy is None, auth_strategy=strategy)
            channel = client.invoke_shell(width=PTY_WIDTH)
            connected = True
        except paramiko.BadHostKeyException as error:
            raise self._host_key_changed(error, known_hosts) from error
        except paramiko.AuthenticationException as error:
            raise self._login_refused(error) from error
        except paramiko.SSHException as error:
            if str(error) == NO_AUTH_METHODS:
                raise self._login_refused(error) from error
            raise ShellError(f"The SSH connection to the DUT at {self.host}:{self.port} failed: {error}. Check that "
                             "port in the [transport] section of the DUT file is the DUT's SSH port (22 by default) "
                             "and that the SSH server (dropbear / sshd) runs on the DUT.") from error
        except OSError as error:  # paramiko NoValidConnectionsError lists the refusal per address in errors
            detail = "; ".join(str(reason) for reason in getattr(error, "errors", {}).values()) or str(error)
            raise ShellError(f"Cannot reach the DUT at {self.host}:{self.port} over SSH: {detail or 'timed out'}. "
                             "Check the DUT power, the network cable and host / port in the [transport] section of "
                             "the DUT file.") from error
        finally:
            if not connected:
                client.close()
        channel.settimeout(POLL_S)
        self.client, self.channel = client, channel

    def _load_key(self) -> paramiko.PKey | None:
        """Read identity_file before connecting, so a key file problem is reported on its own.

        Returns:
            paramiko.PKey | None: The private key; None when identity_file is not set.

        Raises:
            ShellError: The file is missing, unreadable, passphrase-protected or not a supported private key.
        """
        if self.identity_file is None:
            return None
        fix = "Check identity_file in the [transport] section of the DUT file."
        try:
            return paramiko.PKey.from_path(self.identity_file)
        except FileNotFoundError as error:
            raise ShellError(f"SSH key file not found: {self.identity_file}. {fix}") from error
        except OSError as error:
            raise ShellError(f"Cannot read the SSH key file {self.identity_file}: {error.strerror or error}. "
                             f"{fix}") from error
        except (TypeError, paramiko.PasswordRequiredException) as error:  # cryptography: TypeError when encrypted
            raise ShellError(f"The SSH key file {self.identity_file} is protected by a passphrase; passphrase keys "
                             "are not supported in this version. Use a key without a passphrase, or log in with "
                             "password in the [transport] section of the DUT file.") from error
        except (ValueError, paramiko.SSHException, paramiko.UnknownKeyType) as error:
            raise ShellError(f"{self.identity_file} is not a private key file this version can read (RSA, ECDSA or "
                             f"Ed25519 in OpenSSH or PEM format): {error}. {fix}") from error

    def _strategy(self, pkey: paramiko.PKey | None) -> SourcesStrategy | None:
        """Pick the login methods: the key, then the password (an empty password tries "none" first).

        Args:
            pkey: Key from identity_file, or None.

        Returns:
            SourcesStrategy | None: The methods to try; None uses paramiko's defaults (ssh-agent, ~/.ssh/id_*).
        """
        sources: list[Any] = []
        if pkey is not None:
            sources.append(paramiko.InMemoryPrivateKey(self.username, pkey))
        if self._password == "":
            sources.append(paramiko.NoneAuth(self.username))  # dropbear lets a user with no password in this way
        if self._password is not None:
            password = self._password
            sources.append(paramiko.Password(self.username, lambda: password))
        return SourcesStrategy(sources) if sources else None

    def _methods(self) -> str:
        """Describe the login methods for the log and the error messages, without the password.

        Returns:
            str: e.g. "the key file C:/keys/id_ed25519 and the password from the DUT file".
        """
        methods = []
        if self.identity_file is not None:
            methods.append(f"the key file {self.identity_file}")
        if self._password == "":
            methods.append("no password (password = \"\")")
        elif self._password is not None:
            methods.append("the password from the DUT file")
        return " and ".join(methods) or "the ssh-agent keys and ~/.ssh/id_* keys (no password or identity_file set)"

    def _login_refused(self, error: Exception) -> ShellError:
        """Build the login error: which methods were tried and which ones the DUT accepts.

        Args:
            error: paramiko's authentication error (AuthFailure lists one result per method tried).

        Returns:
            ShellError: The error to raise.
        """
        results = [item.result for item in getattr(error, "result", [])] or [error]
        accepted = sorted({kind for result in results for kind in getattr(result, "allowed_types", [])})
        accepts = f" The DUT accepts: {', '.join(accepted)}." if accepted else ""
        return ShellError(
            f"SSH login to {self.username}@{self.host} was refused; tried {self._methods()}.{accepts} Check username "
            "and password in the [transport] section of the DUT file; for key login put your public key on the DUT "
            "(~/.ssh/authorized_keys; dropbear: /etc/dropbear/authorized_keys) and set identity_file to the matching "
            "private key.")

    def _host_key_changed(self, error: paramiko.BadHostKeyException, known_hosts: Path) -> ShellError:
        """Build the error for a DUT whose host key differs from the saved one.

        Args:
            error: paramiko's error with the new and the saved key.
            known_hosts: The server-owned known_hosts file.

        Returns:
            ShellError: Error that names the known_hosts line to delete.
        """
        entry = self.host if self.port == DEFAULT_SSH_PORT else f"[{self.host}]:{self.port}"
        line = known_hosts_line(known_hosts, entry)
        where = f"line {line} of {known_hosts}" if line else f"the line for {entry} in {known_hosts}"
        LOGGER.warning("ssh: host key of %s changed: saved %s, got %s", entry, error.expected_key.fingerprint,
                       error.key.fingerprint)
        return ShellError(
            f"The SSH host key of the DUT at {entry} has changed since it was first trusted (saved "
            f"{error.expected_key.get_name()} {error.expected_key.fingerprint}, now {error.key.get_name()} "
            f"{error.key.fingerprint}). This is expected after reflashing the DUT; otherwise another device may be "
            f"answering at this address. To accept the new key, delete {where} (the line starting with \"{entry} \"), "
            "then call this tool again.")

    def _send(self, data: bytes) -> None:
        """Send raw bytes on the channel.

        Args:
            data: Bytes to send.

        Raises:
            ShellError: The DUT closed the session.
        """
        assert self.channel is not None
        try:
            self.channel.sendall(data)
        except OSError as error:
            raise self._closed_error() from error

    def _receive(self) -> str:
        """Read what arrives within one poll interval.

        Returns:
            str: Decoded text; "" when nothing arrived.

        Raises:
            ShellError: The DUT closed the session.
        """
        assert self.channel is not None
        try:
            data = self.channel.recv(4096)
        except socket.timeout:
            return ""
        if not data:
            raise self._closed_error()
        return str(data.decode("utf-8", errors="replace"))

    def _closed_error(self) -> ShellError:
        """Build the error for a session the DUT closed.

        Returns:
            ShellError: Error that says what to check.
        """
        return ShellError(f"The DUT closed the SSH session ({self.username}@{self.host}:{self.port}). Check that the "
                          "DUT is still running (it may have rebooted) and that the line did not end the shell "
                          "(e.g. exit).")


def known_hosts_line(known_hosts: Path, entry: str) -> int | None:
    """Find the known_hosts line of a host, to tell the user which line to delete.

    Args:
        known_hosts: known_hosts file.
        entry: Host field as paramiko writes it ("<host>" or "[<host>]:<port>").

    Returns:
        int | None: 1-based line number; None when the file cannot be read or has no such line.
    """
    try:
        lines = known_hosts.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for number, text in enumerate(lines, start=1):
        if entry in text.partition(" ")[0].split(","):
            return number
    return None
