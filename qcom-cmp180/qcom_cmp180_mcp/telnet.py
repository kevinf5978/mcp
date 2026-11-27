"""Minimal telnet shell client for sending the FTM commands to the DUT (DESIGN §5.2).

Python 3.13 removed telnetlib, so this is a small client on a raw socket: it refuses every telnet option,
sends lines ending in LF only (busybox takes CR LF as two Enter presses, bench), and decides that a line has
finished when the prompt appears after the echoed command (background programs keep printing after the prompt).
"""

import logging
import socket
import time

LOGGER = logging.getLogger(__name__)

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
CONNECT_TIMEOUT_S = 5.0
POLL_S = 0.2
DRAIN_S = 0.5


class TelnetError(Exception):
    """The DUT shell could not be reached or closed the connection; the message says how to fix it."""


class TelnetShell:
    """One telnet connection to the DUT shell."""

    def __init__(self, host: str, port: int, prompt: str) -> None:
        """Remember where to connect.

        Args:
            host: DUT address.
            port: telnet port.
            prompt: Shell prompt text, matched as a substring.
        """
        self.host = host
        self.port = port
        self.prompt = prompt
        self.sock: socket.socket | None = None

    def __enter__(self) -> "TelnetShell":
        """Connect and wait for the first prompt.

        Returns:
            TelnetShell: self.
        """
        self.open()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Close the connection; programs started with `&` keep running on the DUT (bench).

        Args:
            *exc_info: Exception information (not used).
        """
        self.close()

    def open(self, timeout_s: float = 10.0) -> str:
        """Connect and wait until the prompt is the last line of the output.

        Args:
            timeout_s: Longest wait for the prompt.

        Returns:
            str: Banner text received before the prompt.

        Raises:
            TelnetError: No connection, or no prompt (wrong prompt in the DUT file or a login is asked).
        """
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_S)
        except OSError as error:
            raise TelnetError(f"Cannot open telnet to the DUT at {self.host}:{self.port}: {error}. Check the DUT "
                              "power, the network cable and host / port in the [transport] section of the DUT "
                              "file.") from error
        self.sock.settimeout(POLL_S)
        text = self._read_until_idle_prompt(timeout_s / 2)
        if not self._prompt_is_last_line(text):
            self.send_line("")
            text += self._read_until_idle_prompt(timeout_s / 2)
        if not self._prompt_is_last_line(text):
            self.close()
            raise TelnetError(f'The DUT shell did not show the prompt "{self.prompt}" within {timeout_s:g} s. '
                              f"Last output: {text[-200:]!r}. Check prompt in the [transport] section of the DUT file.")
        return text

    def run(self, line: str, timeout_s: float) -> tuple[str, bool]:
        """Send one command line and wait for the prompt after its echo.

        Args:
            line: Command line.
            timeout_s: Longest wait.

        Returns:
            tuple[str, bool]: Output (echo included) and whether the prompt came back in time.

        Raises:
            TelnetError: The DUT closed the connection.
        """
        self.send_line(line)
        deadline = time.monotonic() + timeout_s
        text = ""
        while time.monotonic() < deadline:
            text += self._receive()
            if self.prompt in text.partition("\n")[2]:
                return text + self._drain(DRAIN_S), True
        return text, False

    def send_line(self, line: str) -> None:
        """Send one line ending in LF.

        Args:
            line: Text to send.
        """
        assert self.sock is not None
        self.sock.sendall(line.encode("utf-8") + b"\n")

    def close(self) -> None:
        """Close the connection if it is open."""
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def _prompt_is_last_line(self, text: str) -> bool:
        """Tell whether the last non-empty line holds the prompt.

        Args:
            text: Received text.

        Returns:
            bool: True when the shell waits for input.
        """
        return self.prompt in text.rstrip().rpartition("\n")[2]

    def _read_until_idle_prompt(self, timeout_s: float) -> str:
        """Read until the output stops with the prompt in its last line, or the time is up.

        Args:
            timeout_s: Longest wait.

        Returns:
            str: Received text.
        """
        deadline = time.monotonic() + timeout_s
        text = ""
        while time.monotonic() < deadline:
            data = self._receive()
            if not data and self._prompt_is_last_line(text):
                break
            text += data
        return text

    def _drain(self, duration_s: float) -> str:
        """Read whatever arrives within the given time.

        Args:
            duration_s: How long to keep reading.

        Returns:
            str: Received text.
        """
        deadline = time.monotonic() + duration_s
        text = ""
        while time.monotonic() < deadline:
            text += self._receive()
        return text

    def _receive(self) -> str:
        """Read what arrives within one poll interval, without telnet commands.

        Returns:
            str: Decoded text; "" when nothing arrived.

        Raises:
            TelnetError: The DUT closed the connection.
        """
        assert self.sock is not None
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return ""
        if not data:
            raise TelnetError(f"The DUT closed the telnet connection ({self.host}:{self.port}).")
        return self._strip_negotiation(data).decode("utf-8", errors="replace")

    def _strip_negotiation(self, data: bytes) -> bytes:
        """Remove telnet commands from received data and refuse every option.

        Args:
            data: Raw bytes from the socket.

        Returns:
            bytes: Payload without telnet commands.
        """
        assert self.sock is not None
        payload = bytearray()
        index = 0
        while index < len(data):
            if data[index] != IAC or index + 1 >= len(data):
                payload.append(data[index])
                index += 1
                continue
            command = data[index + 1]
            if command in (DO, DONT, WILL, WONT) and index + 2 < len(data):
                if command in (DO, WILL):
                    self.sock.sendall(bytes([IAC, WONT if command == DO else DONT, data[index + 2]]))
                index += 3
            elif command == SB:
                end = data.find(bytes([IAC, SE]), index)
                index = len(data) if end < 0 else end + 2
            else:
                if command == IAC:
                    payload.append(IAC)
                index += 2
        return bytes(payload)
