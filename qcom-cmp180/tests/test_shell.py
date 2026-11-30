"""Tests for the DUT shells (telnet, ssh, adb) and the shared line sending, without a real DUT, ssh.exe or adb.exe.

telnet talks to a socket server in a thread; ssh and adb run tests/fake_shell_process.py in place of the client
program, so the real pipes, reader threads and process exit handling are exercised.
"""

import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from qcom_cmp180_mcp import adb as adb_module
from qcom_cmp180_mcp import ssh as ssh_module
from qcom_cmp180_mcp.adb import AdbShell
from qcom_cmp180_mcp.shell import MAX_LINE_OUTPUT_CHARS, ShellError, run_commands
from qcom_cmp180_mcp.ssh import SshShell
from qcom_cmp180_mcp.telnet import DO, IAC, WONT, TelnetShell

FAKE_PROCESS = Path(__file__).with_name("fake_shell_process.py")
PROMPT = "root@DUT:"
ECHO_OPTION = 1


class FakeTelnetServer:
    """One-connection telnet server: asks for an option, shows a prompt and answers each line."""

    def __init__(self) -> None:
        """Listen on a free local port."""
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.received = bytearray()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> "FakeTelnetServer":
        """Start serving.

        Returns:
            FakeTelnetServer: self.
        """
        self.thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Stop listening.

        Args:
            *exc_info: Exception information (not used).
        """
        self.listener.close()
        self.thread.join(5)

    def _serve(self) -> None:
        """Answer lines: "hang" gets no prompt, "close" closes the connection, others get output and the prompt."""
        connection, _ = self.listener.accept()
        with connection:
            connection.sendall(bytes([IAC, DO, ECHO_OPTION]) + b"BusyBox\r\nroot@DUT:~# ")
            pending = b""
            while data := connection.recv(4096):
                self.received += data
                pending += data
                while b"\n" in pending:
                    line, _, pending = pending.partition(b"\n")
                    line = line.replace(bytes([IAC, WONT, ECHO_OPTION]), b"")
                    if line == b"close":
                        return
                    reply = line + b"\r\n"
                    if line != b"hang":
                        reply += b"ran " + line + b"\r\nroot@DUT:~# "
                    connection.sendall(reply)


def test_telnet_runs_lines_and_refuses_options() -> None:
    """telnet refuses the option, sends LF only and finds the prompt after the echo."""
    with FakeTelnetServer() as server, TelnetShell("127.0.0.1", server.port, PROMPT) as shell:
        output, prompt_returned = shell.run("wifi down", 2.0)
    assert prompt_returned and "ran wifi down" in output
    assert bytes([IAC, WONT, ECHO_OPTION]) in server.received
    assert b"wifi down\n" in server.received and b"\r\n" not in server.received


def test_telnet_line_timeout_and_close() -> None:
    """A line without prompt times out; a connection closed by the DUT is a ShellError."""
    with FakeTelnetServer() as server, TelnetShell("127.0.0.1", server.port, PROMPT) as shell:
        assert shell.run("hang", 0.5) == ("hang\r\n", False)
        with pytest.raises(ShellError, match=r"The DUT closed the telnet connection"):
            shell.run("close", 2.0)


def test_telnet_cannot_connect() -> None:
    """A closed port is reported with what to check."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    with pytest.raises(ShellError, match=r"Cannot open telnet to the DUT at 127\.0\.0\.1:\d+.*host / port"):
        TelnetShell("127.0.0.1", port, PROMPT).open()


@pytest.fixture(name="client")
def fixture_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Run tests/fake_shell_process.py whenever the code starts ssh.exe / adb.exe.

    Args:
        tmp_path: pytest temporary folder.
        monkeypatch: Replaces subprocess.Popen (subprocess.run uses it too) and sets FAKE_ARGV_FILE.

    Yields:
        Path: A dummy client program path to pass as ssh_path / adb_path; its arguments go to `<tmp>/argv.txt`.
    """
    real_popen = subprocess.Popen

    def fake_popen(argv: list[str], *args: Any, **kwargs: Any) -> "subprocess.Popen[Any]":
        """Start the fake with the client arguments.

        Args:
            argv: Client program and arguments.
            *args: Other Popen arguments.
            **kwargs: Other Popen arguments.

        Returns:
            subprocess.Popen[Any]: The fake process.
        """
        return real_popen([sys.executable, str(FAKE_PROCESS), *argv[1:]], *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setenv("FAKE_ARGV_FILE", str(tmp_path / "argv.txt"))
    program = tmp_path / "client.exe"
    program.write_bytes(b"")
    yield program


def client_args(tmp_path: Path) -> list[str]:
    """Return every argument the fake client received, in order.

    Args:
        tmp_path: pytest temporary folder.

    Returns:
        list[str]: Arguments.
    """
    return (tmp_path / "argv.txt").read_text(encoding="utf-8").split()


def ssh_shell(program: Path, identity_file: Path | None = None) -> SshShell:
    """Return an SshShell that starts the fake client.

    Args:
        program: Dummy ssh.exe.
        identity_file: Key file or None.

    Returns:
        SshShell: Not yet open.
    """
    return SshShell("10.0.0.9", 2222, "root", identity_file, program, PROMPT)


def test_ssh_runs_commands(client: Path, tmp_path: Path) -> None:
    """ssh starts with -tt, BatchMode and the key; lines run until the first one without prompt."""
    key = tmp_path / "id_ed25519"
    key.write_text("key", encoding="utf-8")
    with ssh_shell(client, key) as shell:
        results = run_commands(shell, ["uname -a", "bg", "hang", "never sent"], 1.0)
    assert [(result.line, result.prompt_returned) for result in results] == [
        ("uname -a", True), ("bg", True), ("hang", False)]
    assert "ran uname -a" in results[0].output
    assert "log printed after the prompt" in results[1].output
    assert all("CR received" not in result.output for result in results)
    assert client_args(tmp_path) == ["-tt", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-p", "2222",
                                     "-i", str(key), "root@10.0.0.9"]


def test_run_commands_truncates_output(client: Path) -> None:
    """Each line's output keeps only its last MAX_LINE_OUTPUT_CHARS characters."""
    with ssh_shell(client) as shell:
        results = run_commands(shell, ["x" * (2 * MAX_LINE_OUTPUT_CHARS)], 2.0)
    assert results[0].prompt_returned and len(results[0].output) == MAX_LINE_OUTPUT_CHARS
    assert results[0].output.endswith("root@DUT:~# ")


def test_ssh_exit_during_command(client: Path) -> None:
    """When ssh exits during a line, the run stops there and tells why."""
    with ssh_shell(client) as shell:
        results = run_commands(shell, ["die", "never sent"], 2.0)
    assert len(results) == 1 and not results[0].prompt_returned
    assert "exit code 3" in results[0].error and "connection lost" in results[0].error


@pytest.mark.parametrize(("mode", "message"), [
    ("denied", r"SSH login to root@10\.0\.0\.9 was refused \(only key login is supported"),
    ("hostkey", r"host key check.*Connect once by hand.*ssh -p 2222 root@10\.0\.0\.9"),
    ("unreachable", r"Cannot reach the DUT at 10\.0\.0\.9:2222 over SSH: .*Connection timed out"),
])
def test_ssh_login_errors(client: Path, monkeypatch: pytest.MonkeyPatch, mode: str, message: str) -> None:
    """Login refused, unknown host key and unreachable host are told apart.

    Args:
        client: Dummy ssh.exe.
        monkeypatch: Sets FAKE_SHELL_MODE.
        mode: Fake failure.
        message: Expected part of the error message.
    """
    monkeypatch.setenv("FAKE_SHELL_MODE", mode)
    with pytest.raises(ShellError, match=message):
        ssh_shell(client).open()


def test_wrong_prompt(client: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell that never shows the prompt is reported with the prompt setting to check."""
    monkeypatch.setenv("FAKE_SHELL_MODE", "silent")
    shell = ssh_shell(client)
    with pytest.raises(ShellError, match=r'did not show the prompt "root@DUT:" within 1 s'):
        shell.open(timeout_s=1.0)
    assert shell.process is None


def test_ssh_missing_programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing ssh.exe (at ssh_path or on PATH) and a missing key file are reported."""
    with pytest.raises(ShellError, match=r"ssh\.exe not found at .*OpenSSH Client"):
        ssh_shell(tmp_path / "ssh.exe").open()
    monkeypatch.setattr(ssh_module.shutil, "which", lambda name: None)
    with pytest.raises(ShellError, match=r"ssh\.exe was not found on PATH"):
        SshShell("10.0.0.9", 22, "root", None, None, PROMPT).open()
    program = tmp_path / "ssh.exe"
    program.write_bytes(b"")
    with pytest.raises(ShellError, match=r"SSH key file not found"):
        ssh_shell(program, tmp_path / "missing_key").open()


def test_adb_single_device(client: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With one device the shell starts on its serial with -tt and runs lines."""
    monkeypatch.setenv("FAKE_ADB_DEVICES", "abc123\tdevice")
    with AdbShell(client, None, None, PROMPT) as shell:
        output, prompt_returned = shell.run("rmmod wifi_3_0", 2.0)
    assert prompt_returned and "ran rmmod wifi_3_0" in output
    assert client_args(tmp_path) == ["devices", "-s", "abc123", "shell", "-tt"]


def test_adb_network_connect(client: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With connect, adb connect runs first and the address is used as the serial."""
    monkeypatch.setenv("FAKE_ADB_CONNECT", "connected to 10.0.0.2:5555")
    monkeypatch.setenv("FAKE_ADB_DEVICES", "abc123\tdevice\n10.0.0.2:5555\tdevice")
    with AdbShell(client, None, "10.0.0.2:5555", PROMPT):
        pass
    assert client_args(tmp_path) == ["connect", "10.0.0.2:5555", "devices", "-s", "10.0.0.2:5555", "shell", "-tt"]
    monkeypatch.setenv("FAKE_ADB_CONNECT", "failed to connect to '10.0.0.2:5555': Connection refused")
    with pytest.raises(ShellError, match=r"adb connect 10\.0\.0\.2:5555 failed: failed to connect"):
        AdbShell(client, None, "10.0.0.2:5555", PROMPT).open()


@pytest.mark.parametrize(("devices", "serial", "message"), [
    ("", None, r"adb finds no device"),
    ("abc123\tdevice\ndef456\tdevice", None, r"several devices: abc123 \(device\), def456 \(device\)\. Set serial"),
    ("abc123\tdevice", "zzz", r"does not list the device zzz; it lists: abc123 \(device\)"),
    ("abc123\tunauthorized", None, r"has not authorized this computer.*Allow USB debugging"),
    ("abc123\toffline", "abc123", r"is offline in adb"),
    ("abc123\trecovery", None, r"adb state 'recovery'"),
])
def test_adb_device_errors(client: Path, monkeypatch: pytest.MonkeyPatch, devices: str, serial: str | None,
                           message: str) -> None:
    """Each device problem is reported separately with how to fix it.

    Args:
        client: Dummy adb.exe.
        monkeypatch: Sets FAKE_ADB_DEVICES.
        devices: `adb devices` lines.
        serial: serial from the DUT file.
        message: Expected part of the error message.
    """
    monkeypatch.setenv("FAKE_ADB_DEVICES", devices)
    shell = AdbShell(client, serial, None, PROMPT)
    with pytest.raises(ShellError, match=message):
        shell.open()
    assert shell.process is None


def test_adb_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """adb.exe missing at adb_path or on PATH tells how to install or point to it."""
    with pytest.raises(ShellError, match=r"adb\.exe not found at .*Platform-Tools"):
        AdbShell(tmp_path / "adb.exe", None, None, PROMPT).open()
    monkeypatch.setattr(adb_module.shutil, "which", lambda name: None)
    with pytest.raises(ShellError, match=r"adb\.exe was not found on PATH.*adb_path"):
        AdbShell(None, None, None, PROMPT).open()


def test_adb_exit_during_command(client: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When adb shell exits during a line, the error names the device and the exit code."""
    monkeypatch.setenv("FAKE_ADB_DEVICES", "abc123\tdevice")
    with AdbShell(client, "abc123", None, PROMPT) as shell:
        results = run_commands(shell, ["die"], 2.0)
    assert "adb shell to the DUT abc123 ended (exit code 3): connection lost" in results[0].error
