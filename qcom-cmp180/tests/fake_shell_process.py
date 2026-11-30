"""Stand-in for ssh.exe / adb.exe in the shell tests; started as `python fake_shell_process.py <client args>`.

Behaviour comes from environment variables so a test can pick it:
- `adb devices` prints FAKE_ADB_DEVICES (lines "serial<TAB>state"); `adb connect` prints FAKE_ADB_CONNECT.
- Any other call is a shell session; FAKE_SHELL_MODE picks it:
  ok (default) shell with prompt "root@DUT:~# " that echoes each line like a pty; commands: "hang" (no prompt),
  "die" (exits with code 3), "bg" (prints after the prompt like a background program), "exit";
  denied / hostkey / unreachable print the ssh error on stderr and exit 255; silent never shows a prompt.
- FAKE_ARGV_FILE, when set, receives the client arguments (one per line).
"""

import os
import sys

PROMPT = b"root@DUT:~# "
SSH_ERRORS = {
    "denied": "root@10.0.0.9: Permission denied (publickey).",
    "hostkey": "Host key verification failed.",
    "unreachable": "ssh: connect to host 10.0.0.9 port 22: Connection timed out",
}


def write(data: bytes) -> None:
    """Write to stdout at once.

    Args:
        data: Bytes to write.
    """
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def shell() -> int:
    """Act as a pty shell until stdin ends or "exit".

    Returns:
        int: Exit code.
    """
    write(b"Welcome to the fake DUT\r\n" + PROMPT)
    for raw in sys.stdin.buffer:
        line = raw.rstrip(b"\n")
        write(line + b"\r\n")  # pty echo
        if line.endswith(b"\r"):
            write(b"CR received\r\n")
        if line == b"hang":
            continue
        if line == b"die":
            sys.stderr.write("connection lost\n")
            return 3
        if line == b"exit":
            return 0
        if line == b"bg":
            write(b"started\r\n" + PROMPT + b"log printed after the prompt\r\n")
        elif line:
            write(b"ran " + line + b"\r\n" + PROMPT)
        else:
            write(PROMPT)
    return 0


def main() -> int:
    """Dispatch on the client arguments and FAKE_SHELL_MODE.

    Returns:
        int: Exit code.
    """
    args = sys.argv[1:]
    if os.environ.get("FAKE_ARGV_FILE"):
        with open(os.environ["FAKE_ARGV_FILE"], "a", encoding="utf-8") as argv_file:
            argv_file.write("\n".join(args) + "\n")
    if args[:1] == ["devices"]:
        print("List of devices attached")
        print(os.environ.get("FAKE_ADB_DEVICES", "").replace("\\t", "\t"))
        return 0
    if args[:1] == ["connect"]:
        print(os.environ.get("FAKE_ADB_CONNECT", ""))
        return 0
    mode = os.environ.get("FAKE_SHELL_MODE", "ok")
    if mode in SSH_ERRORS:
        sys.stderr.write(SSH_ERRORS[mode] + "\r\n")
        return 255
    if mode == "silent":
        sys.stdin.buffer.read()
        return 0
    return shell()


if __name__ == "__main__":
    sys.exit(main())
