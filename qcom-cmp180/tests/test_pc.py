"""Tests for qcom_cmp180_mcp.pc against this PC's real Windows APIs, read-only.

QUTS itself is not touched: the service tests use the always-running RpcSs service and a name that does not exist,
the port tests open their own local sockets, and no program is started.
"""

import socket
import sys
from pathlib import Path

import pytest

from qcom_cmp180_mcp import pc
from qcom_cmp180_mcp.pc import PcError


def test_service_state() -> None:
    """A running system service reads "running"; an unknown name reads "not installed"."""
    assert pc.service_state("RpcSs") == "running"
    assert pc.service_state("NoSuchService-qcom-cmp180") == "not installed"


def test_start_unknown_service() -> None:
    """Starting a service that cannot be opened says how to start it by hand."""
    with pytest.raises(PcError, match=r"could not be started \(Windows error 1060\)\. Start it by hand: .*services"):
        pc.start_service("NoSuchService-qcom-cmp180")


def test_process_running() -> None:
    """This Python process is found by its file name (without case); an unknown name is not."""
    assert pc.process_running(Path(sys.executable).name.upper())
    assert not pc.process_running("no-such-program-qcom-cmp180.exe")


def test_open_missing_program(tmp_path: Path) -> None:
    """A missing program file is reported without starting anything."""
    with pytest.raises(PcError, match=r"QUTSStatusApp\.exe was not found"):
        pc.open_program(tmp_path / "QUTSStatusApp.exe")


def test_tcp_port_state_ipv4() -> None:
    """A listening IPv4 socket and one established connection to it are found in the TCP table."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        assert pc.tcp_port_state(port) == pc.PortState(True, [])
        with socket.create_connection(("127.0.0.1", port)):
            accepted, _ = listener.accept()
            with accepted:
                assert pc.tcp_port_state(port) == pc.PortState(True, ["127.0.0.1"])
    assert pc.tcp_port_state(port) == pc.PortState(False, [])


def test_tcp_port_state_ipv6() -> None:
    """QUTS shows IPv6 (::ffff:) addresses, so the IPv6 table is read too."""
    with socket.create_server(("::1", 0), family=socket.AF_INET6) as listener:
        port = listener.getsockname()[1]
        with socket.create_connection(("::1", port)):
            accepted, _ = listener.accept()
            with accepted:
                assert pc.tcp_port_state(port) == pc.PortState(True, ["::1"])


def test_local_ipv4_addresses() -> None:
    """The PC's IPv4 addresses are text and leave out the loopback addresses."""
    addresses = pc.local_ipv4_addresses()
    assert all(socket.inet_aton(address) and not address.startswith("127.") for address in addresses)
