"""adb shell to the DUT through the customer's adb.exe (Android SDK Platform-Tools; DESIGN §2, §5.2).

`adb [-s <serial>] shell -tt` forces a pty so the shell shows a prompt; the lines are then sent like every other
transport (`shell.Shell`). Before the shell starts, `adb devices` is read so that a missing device, several devices
without `serial`, an unauthorized or an offline device are reported separately with how to fix them.
Implemented 2026-11-30, not yet bench-verified on a DUT.
"""

import shutil
import subprocess
from pathlib import Path

from qcom_cmp180_mcp.shell import ProcessShell, ShellError

ADB_COMMAND_TIMEOUT_S = 15.0
FIX_ADB_PATH = ("Install Android SDK Platform-Tools and add its folder to PATH, or set adb_path in the [transport] "
                "section of the DUT file to the full path of adb.exe.")


class AdbShell(ProcessShell):
    """One `adb shell -tt` session to the DUT."""

    transport = "adb"

    def __init__(self, adb_path: Path | None, serial: str | None, connect: str | None, prompt: str) -> None:
        """Remember how to reach the device.

        Args:
            adb_path: adb.exe; None searches PATH.
            serial: Device serial as `adb devices` lists it; None when only one device is attached.
            connect: "<IP>:<port>" for network adb: `adb connect` runs first and this becomes the serial.
            prompt: Shell prompt text, matched as a substring.
        """
        super().__init__(prompt)
        self.adb_path = adb_path
        self.serial = connect or serial
        self.connect = connect

    def _connect(self) -> None:
        """Find adb.exe, connect over the network if asked, check the device state and start the shell.

        Raises:
            ShellError: adb.exe not found, `adb connect` failed, no device, several devices without serial,
                device unauthorized or offline; each message says how to fix it.
        """
        adb = self._find_adb()
        if self.connect:
            reply = self._adb(adb, "connect", self.connect)
            if not reply.lower().startswith(("connected to", "already connected to")):
                raise ShellError(f"adb connect {self.connect} failed: {reply or 'no reply'}. Check the DUT IP / port "
                                 "in connect, that the DUT is on the network and that adb over TCP is enabled on it.")
        serial = self._check_device(adb)
        self._start([adb, "-s", serial, "shell", "-tt"])

    def _find_adb(self) -> str:
        """Return the adb.exe to run.

        Returns:
            str: Path of adb.exe.

        Raises:
            ShellError: adb.exe is not at adb_path, or not on PATH when adb_path is left out.
        """
        if self.adb_path is not None:
            if not self.adb_path.is_file():
                raise ShellError(f"adb.exe not found at {self.adb_path}. {FIX_ADB_PATH}")
            return str(self.adb_path)
        found = shutil.which("adb")
        if found is None:
            raise ShellError(f"adb.exe was not found on PATH. {FIX_ADB_PATH}")
        return found

    def _adb(self, adb: str, *args: str) -> str:
        """Run one adb command and return its output.

        Args:
            adb: Path of adb.exe.
            *args: adb arguments.

        Returns:
            str: stdout and stderr, stripped.

        Raises:
            ShellError: adb cannot be started or does not finish in time.
        """
        try:
            done = subprocess.run([adb, *args], capture_output=True, text=True, errors="replace",
                                  timeout=ADB_COMMAND_TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired as error:
            raise ShellError(f"adb {' '.join(args)} did not finish within {ADB_COMMAND_TIMEOUT_S:g} s. Close other "
                             "programs that use adb, or run 'adb kill-server' in a command window and try again.") \
                from error
        except OSError as error:
            raise ShellError(f"Cannot run {adb}: {error}. {FIX_ADB_PATH}") from error
        return (done.stdout + done.stderr).strip()

    def _check_device(self, adb: str) -> str:
        """Read `adb devices` and pick the device.

        Args:
            adb: Path of adb.exe.

        Returns:
            str: Serial of a device in the "device" state.

        Raises:
            ShellError: No device, the serial is not listed, several devices without serial, or the device is
                unauthorized, offline or in another state.
        """
        devices = {}
        for line in self._adb(adb, "devices").splitlines():
            name, separator, state = line.partition("\t")
            if separator:
                devices[name.strip()] = state.strip()
        listed = ", ".join(f"{name} ({state})" for name, state in devices.items())
        if not devices:
            raise ShellError("adb finds no device ('adb devices' lists none). Check the USB cable or network, that "
                             "the DUT is powered and booted, and that USB debugging is enabled on it.")
        serial = self.serial
        if serial is None:
            if len(devices) > 1:
                raise ShellError(f"adb lists several devices: {listed}. Set serial in the [transport] section of "
                                 "the DUT file to the one to use.")
            serial = next(iter(devices))
        elif serial not in devices:
            raise ShellError(f"adb does not list the device {serial}; it lists: {listed}. Check serial (or connect) "
                             "in the [transport] section of the DUT file, the cable and the DUT power.")
        state = devices[serial]
        if state == "unauthorized":
            raise ShellError(f"The DUT {serial} has not authorized this computer for USB debugging. Accept the "
                             "'Allow USB debugging?' prompt on the DUT, then call this tool again.")
        if state == "offline":
            raise ShellError(f"The DUT {serial} is offline in adb. Reconnect the cable (or run 'adb reconnect'), "
                             "wait until the DUT has booted, then call this tool again.")
        if state != "device":
            raise ShellError(f"The DUT {serial} is in adb state '{state}', not 'device'. Boot it normally, then "
                             "call this tool again.")
        return serial

    def _explain_exit(self, code: int | None, stderr: str) -> ShellError:
        """Explain why adb shell ended.

        Args:
            code: Exit code; None when adb has not exited yet.
            stderr: What adb printed on stderr.

        Returns:
            ShellError: The error to raise.
        """
        return ShellError(f"adb shell to the DUT {self.serial} ended (exit code {code}): "
                          f"{stderr[-300:] or 'no message'}. Check the cable / network and that the DUT is still "
                          "running ('adb devices').")
