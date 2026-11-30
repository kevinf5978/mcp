"""SSH shell to the DUT through the Windows built-in OpenSSH client ssh.exe (DESIGN §5.2).

No Python SSH package (paramiko would be a new third-party dependency): ssh.exe runs as a child process with
`-tt` (forces a pty so the shell shows a prompt) and `BatchMode=yes` (never waits for a password or a host key
question on the hidden console). Only key login is supported. Implemented 2026-11-30, not yet bench-verified on a DUT.
"""

import shutil
from pathlib import Path

from qcom_cmp180_mcp.shell import CONNECT_TIMEOUT_S, ProcessShell, ShellError

FIX_SSH_PATH = ("Install the Windows OpenSSH client (Settings > System > Optional features > OpenSSH Client), or set "
                "ssh_path in the [transport] section of the DUT file to the full path of ssh.exe.")
UNREACHABLE_MARKERS = ("could not resolve hostname", "connection timed out", "operation timed out",
                       "connection refused", "no route to host", "network is unreachable", "timed out")


class SshShell(ProcessShell):
    """One `ssh -tt` session to the DUT shell."""

    transport = "ssh"

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # = [transport] keys
        self, host: str, port: int, username: str, identity_file: Path | None, ssh_path: Path | None, prompt: str
    ) -> None:
        """Remember where and how to log in.

        Args:
            host: DUT address.
            port: SSH port.
            username: Login user.
            identity_file: Private key; None uses the ssh defaults (~/.ssh/id_*, ssh-agent).
            ssh_path: ssh.exe; None searches PATH.
            prompt: Shell prompt text, matched as a substring.
        """
        super().__init__(prompt)
        self.host = host
        self.port = port
        self.username = username
        self.identity_file = identity_file
        self.ssh_path = ssh_path

    def _connect(self) -> None:
        """Find ssh.exe and start the session.

        Raises:
            ShellError: ssh.exe or the key file not found.
        """
        command = [self._find_ssh(), "-tt", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={CONNECT_TIMEOUT_S:.0f}",
                   "-p", str(self.port)]
        if self.identity_file is not None:
            if not self.identity_file.is_file():
                raise ShellError(f"SSH key file not found: {self.identity_file}. Check identity_file in the "
                                 "[transport] section of the DUT file.")
            command += ["-i", str(self.identity_file)]
        self._start([*command, f"{self.username}@{self.host}"])

    def _find_ssh(self) -> str:
        """Return the ssh.exe to run.

        Returns:
            str: Path of ssh.exe.

        Raises:
            ShellError: ssh.exe is not at ssh_path, or not on PATH when ssh_path is left out.
        """
        if self.ssh_path is not None:
            if not self.ssh_path.is_file():
                raise ShellError(f"ssh.exe not found at {self.ssh_path}. {FIX_SSH_PATH}")
            return str(self.ssh_path)
        found = shutil.which("ssh")
        if found is None:
            raise ShellError(f"ssh.exe was not found on PATH. {FIX_SSH_PATH}")
        return found

    def _explain_exit(self, code: int | None, stderr: str) -> ShellError:
        """Tell login refused, unknown host key and unreachable host apart from a closed session.

        Args:
            code: Exit code; None when ssh has not exited yet.
            stderr: What ssh printed on stderr.

        Returns:
            ShellError: The error to raise.
        """
        target = f"{self.username}@{self.host}"
        text = stderr.lower()
        if "host key verification failed" in text or "remote host identification has changed" in text:
            return ShellError(
                f"SSH to {target} stopped at the host key check: the DUT's key is not yet trusted, or it changed. "
                f"Connect once by hand in a command window (ssh -p {self.port} {target}) and answer 'yes' to accept "
                f"the key; if ssh says the key has changed, first run ssh-keygen -R {self.host}. Then call this tool "
                "again.")
        if "permission denied" in text:
            return ShellError(
                f"SSH login to {target} was refused (only key login is supported; password login is not). Add your "
                "public key to the DUT (~/.ssh/authorized_keys; dropbear: /etc/dropbear/authorized_keys) and set "
                "identity_file in the [transport] section of the DUT file to the matching private key; check "
                "username.")
        if any(marker in text for marker in UNREACHABLE_MARKERS):
            return ShellError(
                f"Cannot reach the DUT at {self.host}:{self.port} over SSH: {stderr[-200:]}. Check the DUT power, the "
                "network cable and host / port in the [transport] section of the DUT file.")
        return ShellError(f"The SSH session to {target} ended (exit code {code}): {stderr[-300:] or 'no message'}.")
