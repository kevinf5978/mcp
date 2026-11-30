"""DUT shell connections for sending the FTM commands (DESIGN §5.2): the common part of telnet, ssh and adb.

Every transport sends lines ending in LF only (busybox takes CR LF as two Enter presses, bench) and decides that a
line has finished when the prompt appears after the echoed command (background programs keep printing after the
prompt). Subclasses only connect, send bytes, receive what arrives within one poll interval and close.
ssh uses paramiko (`ssh.SshShell`); adb runs the customer's adb.exe as a child process (`ProcessShell`).
"""

import logging
import queue
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import IO

LOGGER = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 5.0
POLL_S = 0.2
DRAIN_S = 0.5
MAX_LINE_OUTPUT_CHARS = 500
EXIT_WAIT_S = 2.0


class ShellError(Exception):
    """The DUT shell could not be reached or closed the connection; the message says how to fix it."""


@dataclass(frozen=True)
class LineResult:
    """Outcome of one command line.

    Attributes:
        line: The command line sent.
        output: Output with the echo, cut to its last MAX_LINE_OUTPUT_CHARS characters.
        prompt_returned: True when the prompt came back within the line timeout.
        error: Why the connection ended during this line; "" when it did not.
    """

    line: str
    output: str
    prompt_returned: bool
    error: str = ""


class Shell(ABC):
    """One connection to the DUT shell; use it as a context manager (`with TelnetShell(...) as shell:`)."""

    transport = "shell"

    def __init__(self, prompt: str) -> None:
        """Remember the prompt.

        Args:
            prompt: Shell prompt text, matched as a substring.
        """
        self.prompt = prompt

    def __enter__(self) -> "Shell":
        """Connect and wait for the first prompt.

        Returns:
            Shell: self.
        """
        self.open()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Close the connection.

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
            ShellError: No connection, or no prompt (wrong prompt in the DUT file or a login is asked).
        """
        self._connect()
        try:
            text = self._read_until_idle_prompt(timeout_s / 2)
            if not self._prompt_is_last_line(text):
                self.send_line("")
                text += self._read_until_idle_prompt(timeout_s / 2)
        except ShellError:
            self.close()
            raise
        if not self._prompt_is_last_line(text):
            self.close()
            raise ShellError(f'The DUT shell did not show the prompt "{self.prompt}" within {timeout_s:g} s. '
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
            ShellError: The DUT closed the connection.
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

        Raises:
            ShellError: The connection is gone.
        """
        self._send(line.encode("utf-8") + b"\n")

    @abstractmethod
    def close(self) -> None:
        """Close the connection if it is open."""

    @abstractmethod
    def _connect(self) -> None:
        """Open the connection.

        Raises:
            ShellError: The DUT or the client program cannot be reached; the message says how to fix it.
        """

    @abstractmethod
    def _send(self, data: bytes) -> None:
        """Send raw bytes.

        Args:
            data: Bytes to send.

        Raises:
            ShellError: The connection is gone.
        """

    @abstractmethod
    def _receive(self) -> str:
        """Read what arrives within one poll interval.

        Returns:
            str: Decoded text; "" when nothing arrived.

        Raises:
            ShellError: The DUT closed the connection.
        """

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


def run_commands(shell: Shell, commands: Iterable[str], timeout_s: float,
                 remaining_s: Callable[[], float] | None = None) -> list[LineResult]:
    """Send the command lines one by one; stop at the first line whose prompt does not come back.

    Lines are not judged one by one (e.g. `rmmod` of a module that is not loaded prints an error, which is normal).
    Stopping at a timed-out line keeps the next commands out of a program that did not return (DESIGN §5.2).

    Args:
        shell: Open shell.
        commands: Lines to send (blank and `#` lines already left out by the DUT file check).
        timeout_s: Longest wait for the prompt after each line.
        remaining_s: Time left for the whole run (the tool call limit); a line waits at most that long and no
            line is sent once it is used up. None: no overall limit.

    Returns:
        list[LineResult]: One entry per line sent; the last one tells why the run stopped early, if it did.
            Lines after the last entry were not sent.
    """
    results = []
    for line in commands:
        line_timeout_s = timeout_s if remaining_s is None else min(timeout_s, remaining_s())
        if line_timeout_s <= 0:
            LOGGER.warning("%s: time is up before %r; it and the next lines are not sent", shell.transport, line)
            break
        try:
            output, prompt_returned = shell.run(line, line_timeout_s)
        except ShellError as error:
            LOGGER.warning("%s: connection ended during %r: %s", shell.transport, line, error)
            results.append(LineResult(line, "", False, str(error)))
            break
        results.append(LineResult(line, output[-MAX_LINE_OUTPUT_CHARS:], prompt_returned))
        if not prompt_returned:
            LOGGER.warning("%s: no prompt within %g s after %r", shell.transport, line_timeout_s, line)
            break
    return results


class ProcessShell(Shell):
    """A shell reached through a client program (adb.exe) whose stdin / stdout are pipes."""

    def __init__(self, prompt: str) -> None:
        """Start without a process.

        Args:
            prompt: Shell prompt text, matched as a substring.
        """
        super().__init__(prompt)
        self.process: subprocess.Popen[bytes] | None = None
        self._chunks: queue.Queue[bytes] = queue.Queue()
        self._stderr: list[bytes] = []
        self._readers: list[threading.Thread] = []

    def close(self) -> None:
        """End the client program: close its stdin, then stop it if it does not exit by itself."""
        process, self.process = self.process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            process.wait(EXIT_WAIT_S)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait(EXIT_WAIT_S)

    def _start(self, argv: list[str]) -> None:
        """Start the client program and the threads that read its output.

        Args:
            argv: Program and arguments.

        Raises:
            ShellError: The program cannot be started.
        """
        LOGGER.info("%s: starting %s", self.transport, " ".join(argv))
        try:
            self.process = subprocess.Popen(  # pylint: disable=consider-using-with  # closed in close()
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as error:
            raise ShellError(f"Cannot start {argv[0]}: {error}.") from error
        assert self.process.stdout is not None and self.process.stderr is not None
        self._chunks = queue.Queue()
        self._stderr = []
        self._readers = [threading.Thread(target=self._read_stdout, args=(self.process.stdout,), daemon=True),
                         threading.Thread(target=self._read_stderr, args=(self.process.stderr,), daemon=True)]
        for reader in self._readers:
            reader.start()

    def _read_stdout(self, stream: IO[bytes]) -> None:
        """Move stdout chunks to the queue; an empty chunk marks the end of the output.

        Args:
            stream: The program's stdout.
        """
        while chunk := stream.read1(4096):  # type: ignore[attr-defined]  # BufferedReader
            self._chunks.put(chunk)
        self._chunks.put(b"")

    def _read_stderr(self, stream: IO[bytes]) -> None:
        """Keep the program's stderr for the error message.

        Args:
            stream: The program's stderr.
        """
        while chunk := stream.read1(4096):  # type: ignore[attr-defined]  # BufferedReader
            self._stderr.append(chunk)

    def _send(self, data: bytes) -> None:
        """Write to the program's stdin.

        Args:
            data: Bytes to send.

        Raises:
            ShellError: The program has exited.
        """
        assert self.process is not None and self.process.stdin is not None
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except OSError as error:
            raise self._exit_error() from error

    def _receive(self) -> str:
        """Read what the program printed within one poll interval.

        Returns:
            str: Decoded text; "" when nothing arrived.

        Raises:
            ShellError: The program has exited (connection closed, login refused, ...).
        """
        try:
            chunk = self._chunks.get(timeout=POLL_S)
        except queue.Empty:
            return ""
        if not chunk:
            self._chunks.put(b"")  # later reads see the end too
            raise self._exit_error()
        return chunk.decode("utf-8", errors="replace")

    def _exit_error(self) -> ShellError:
        """Build the error for a program that has exited, from its exit code and stderr.

        Returns:
            ShellError: Error whose message says what happened and how to fix it.
        """
        assert self.process is not None
        try:
            code: int | None = self.process.wait(EXIT_WAIT_S)
        except subprocess.TimeoutExpired:
            code = None
        for reader in self._readers:
            reader.join(EXIT_WAIT_S)
        stderr = b"".join(self._stderr).decode("utf-8", errors="replace").strip()
        LOGGER.warning("%s: client exited with code %s, stderr %r", self.transport, code, stderr[-500:])
        return self._explain_exit(code, stderr)

    @abstractmethod
    def _explain_exit(self, code: int | None, stderr: str) -> ShellError:
        """Turn the exit code and stderr into an error that says how to fix it.

        Args:
            code: Exit code; None when the program has not exited yet.
            stderr: What the program printed on stderr.

        Returns:
            ShellError: The error to raise.
        """
