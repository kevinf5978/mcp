"""Minimal telnet shell client for sending the FTM commands to the DUT (DESIGN §5.2).

Python 3.13 removed telnetlib, so this is a small client on a raw socket: it refuses every telnet option.
Line sending and prompt matching are shared with the other transports (`shell.Shell`).
"""

import socket

from qcom_cmp180_mcp.shell import CONNECT_TIMEOUT_S, POLL_S, Shell, ShellError

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240


class TelnetShell(Shell):
    """One telnet connection to the DUT shell; programs started with `&` keep running after close (bench)."""

    transport = "telnet"

    def __init__(self, host: str, port: int, prompt: str) -> None:
        """Remember where to connect.

        Args:
            host: DUT address.
            port: telnet port.
            prompt: Shell prompt text, matched as a substring.
        """
        super().__init__(prompt)
        self.host = host
        self.port = port
        self.sock: socket.socket | None = None

    def close(self) -> None:
        """Close the connection if it is open."""
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def _connect(self) -> None:
        """Open the TCP connection.

        Raises:
            ShellError: No connection; the message points at power, cable and host / port.
        """
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_S)
        except OSError as error:
            raise ShellError(f"Cannot open telnet to the DUT at {self.host}:{self.port}: {error}. Check the DUT "
                             "power, the network cable and host / port in the [transport] section of the DUT "
                             "file.") from error
        self.sock.settimeout(POLL_S)

    def _send(self, data: bytes) -> None:
        """Send raw bytes.

        Args:
            data: Bytes to send.
        """
        assert self.sock is not None
        self.sock.sendall(data)

    def _receive(self) -> str:
        """Read what arrives within one poll interval, without telnet commands.

        Returns:
            str: Decoded text; "" when nothing arrived.

        Raises:
            ShellError: The DUT closed the connection.
        """
        assert self.sock is not None
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return ""
        if not data:
            raise ShellError(f"The DUT closed the telnet connection ({self.host}:{self.port}).")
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
