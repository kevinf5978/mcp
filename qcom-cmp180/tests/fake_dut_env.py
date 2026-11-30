"""Fakes around the DUT flow: a clock that jumps on sleep, a scripted DUT shell and this PC's checks.

FakeShell is a real `shell.Shell` subclass, so the shared line sending and prompt matching run unchanged.
FakePc replaces the functions of qcom_cmp180_mcp.pc (monkeypatched by the tests), so no Windows service,
program or TCP table is touched. Bench installs all of them plus a fake QMSL library (tests/fake_qmsl.py).
"""

import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from qcom_cmp180_mcp import dut, pc, shell
from qcom_cmp180_mcp.dut import DutState
from qcom_cmp180_mcp.qmsl import Qmsl
from qcom_cmp180_mcp.shell import Shell, ShellError
from tests.fake_qmsl import FakeQmslLibrary

PROMPT = "root@DUT:"


class FakeClock:
    """Monotonic time that only moves when the code sleeps (or a fake advances it)."""

    def __init__(self) -> None:
        """Start at 1000 s."""
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """Return the fake time.

        Returns:
            float: Seconds.
        """
        return self.now

    def sleep(self, seconds: float) -> None:
        """Jump ahead instead of waiting.

        Args:
            seconds: How long the code wanted to wait.
        """
        self.sleeps.append(seconds)
        self.now += seconds


class FakeShell(Shell):
    """Scripted DUT shell: echoes each line and shows the prompt, except for the special lines.

    Special lines: "hang" never returns to the prompt; "drop" closes the connection.

    Attributes:
        sent: Lines received.
        opened: Number of connections made.
        connect_error: Raised by the connection when set.
        clock / seconds_per_line: When set, every line moves the fake clock ahead (a slow DUT).
    """

    transport = "fake"

    def __init__(self, clock: FakeClock | None = None, seconds_per_line: float = 0.0) -> None:
        """Start disconnected.

        Args:
            clock: Fake clock moved by every line, or None.
            seconds_per_line: How far each line moves it.
        """
        super().__init__(PROMPT)
        self.sent: list[str] = []
        self.opened = 0
        self.connect_error: ShellError | None = None
        self.clock = clock
        self.seconds_per_line = seconds_per_line
        self._output = ""
        self._dropped = False

    def close(self) -> None:
        """Nothing to close."""

    def _connect(self) -> None:
        """Show a banner and the prompt, or fail.

        Raises:
            ShellError: connect_error is set.
        """
        if self.connect_error is not None:
            raise self.connect_error
        self.opened += 1
        self._output = "BusyBox v1.33\r\nroot@DUT:~# "

    def _send(self, data: bytes) -> None:
        """Take one line and queue the DUT's answer.

        Args:
            data: Line with LF.
        """
        line = data.decode().removesuffix("\n")
        if line:
            self.sent.append(line)
        if self.clock is not None:
            self.clock.now += self.seconds_per_line
        if line == "drop":
            self._dropped = True
            return
        self._output += line + "\r\n" + ("" if line == "hang" else f"ran {line}\r\nroot@DUT:~# ")

    def _receive(self) -> str:
        """Return the queued output.

        Returns:
            str: Text, "" when nothing is queued.

        Raises:
            ShellError: The connection was dropped.
        """
        if self._dropped:
            raise ShellError("The DUT closed the fake connection.")
        output, self._output = self._output, ""
        if not output:
            time.sleep(0.005)
        return output


@dataclass
class FakePc:  # pylint: disable=too-many-instance-attributes  # each attribute is a test knob
    """Scripted state of this PC; install() puts it in place of the qcom_cmp180_mcp.pc functions.

    Attributes:
        service: Answers of service_state, one per call (the last one repeats).
        start_error: Raised by start_service when set.
        app_running: QUTSStatusApp runs.
        open_error: Raised by open_program when set.
        listening: Answers of tcp_port_state().listening, one per call (the last one repeats).
        connections: Remote addresses connected to port 2500.
        local_ipv4: This PC's IPv4 addresses.
        started: Services start_service was asked to start.
        opened: Programs open_program was asked to start.
    """

    service: list[str] = field(default_factory=lambda: ["running"])
    start_error: pc.PcError | None = None
    app_running: bool = True
    open_error: pc.PcError | None = None
    listening: list[bool] = field(default_factory=lambda: [True])
    connections: list[str] = field(default_factory=list)
    local_ipv4: list[str] = field(default_factory=lambda: ["192.168.1.88"])
    started: list[str] = field(default_factory=list)
    opened: list[Path] = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "FakePc":
        """Replace the pc functions with this fake.

        Args:
            monkeypatch: pytest monkeypatch.

        Returns:
            FakePc: self.
        """
        monkeypatch.setattr(pc, "service_state", self.service_state)
        monkeypatch.setattr(pc, "start_service", self.start_service)
        monkeypatch.setattr(pc, "process_running", lambda name: self.app_running)
        monkeypatch.setattr(pc, "open_program", self.open_program)
        monkeypatch.setattr(pc, "tcp_port_state", self.tcp_port_state)
        monkeypatch.setattr(pc, "local_ipv4_addresses", lambda: self.local_ipv4)
        return self

    def service_state(self, name: str) -> str:
        """Return the next scripted service state.

        Args:
            name: Service name (must be QUTS).

        Returns:
            str: State.
        """
        assert name == pc.QUTS_SERVICE
        return self.service.pop(0) if len(self.service) > 1 else self.service[0]

    def start_service(self, name: str) -> None:
        """Record the start request or fail.

        Args:
            name: Service name.

        Raises:
            pc.PcError: start_error is set.
        """
        if self.start_error is not None:
            raise self.start_error
        self.started.append(name)

    def open_program(self, path: Path) -> None:
        """Record the program or fail.

        Args:
            path: Program file.

        Raises:
            pc.PcError: open_error is set.
        """
        if self.open_error is not None:
            raise self.open_error
        self.opened.append(path)
        self.app_running = True

    def tcp_port_state(self, port: int) -> pc.PortState:
        """Return the next scripted port state.

        Args:
            port: Port (must be 2500).

        Returns:
            pc.PortState: State.
        """
        assert port == pc.QUTS_DIAG_PORT
        listening = self.listening.pop(0) if len(self.listening) > 1 else self.listening[0]
        return pc.PortState(listening, list(self.connections))


class Bench:  # pylint: disable=too-few-public-methods  # bundle of fakes
    """The fakes of one test.

    Attributes:
        clock: Fake clock (dut.CLOCK).
        library: Fake QMSL library.
        qmsl: Qmsl on the fake library.
        pc: Fake PC checks.
        shell: Fake DUT shell (dut.make_shell returns it).
        state: DUT state.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Install the fakes.

        Args:
            monkeypatch: pytest monkeypatch.
        """
        self.clock = FakeClock()
        monkeypatch.setattr(dut, "CLOCK", self.clock)
        monkeypatch.setattr(shell, "DRAIN_S", 0.0)
        self.library = FakeQmslLibrary()
        self.qmsl = Qmsl(self.library, Path("QMSL.dll"), "6.1.713.2")
        self.pc = FakePc().install(monkeypatch)
        self.shell = FakeShell()
        monkeypatch.setattr(dut, "make_shell", lambda config: self.shell)
        self.state = DutState()

    def tx_off_radios(self) -> list[tuple[int | None, bytes]]:
        """Return (instance, channel) of every TX-off TLV sent.

        Returns:
            list[tuple[int | None, bytes]]: One entry per TX off.
        """
        return [(tlv.instance, tlv.value("channel")) for tlv in self.library.tlvs if tlv.value("txMode") == b"0"]
