"""Tests for qcom_cmp180_mcp.locks with real Windows named mutexes (unique names, so a running server is not hit)."""

import ctypes
import logging
import subprocess
import sys
import threading
import uuid
from ctypes import wintypes
from pathlib import Path

import pytest

from qcom_cmp180_mcp.locks import LockError, hold, mutex_name

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HOLDER = """
import sys
from qcom_cmp180_mcp import locks
with locks.hold("dut", sys.argv[1], "DUT"):
    print("held", flush=True)
    sys.stdin.readline()
"""
ABANDONER = """
import ctypes, os, sys
from ctypes import wintypes
kernel32 = ctypes.WinDLL("kernel32")
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
handle = kernel32.CreateMutexW(None, False, sys.argv[1])
assert kernel32.WaitForSingleObject(handle, 0) == 0
os._exit(0)  # end while holding the mutex
"""


def unique_identity() -> str:
    """Return a device identity no other test or server uses.

    Returns:
        str: Identity text.
    """
    return f"test-{uuid.uuid4()}"


def hold_in_thread(identity: str, release: threading.Event) -> threading.Thread:
    """Hold the DUT lock in another thread (another owner, like another process) until release is set.

    Args:
        identity: Device identity.
        release: Set it to let the thread release the lock.

    Returns:
        threading.Thread: The running thread; the lock is held when this returns.
    """
    held = threading.Event()

    def run() -> None:
        """Hold the lock until released."""
        with hold("dut", identity, "DUT"):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert held.wait(10)
    return thread


def test_mutex_name() -> None:
    """Names are per kind and device, in the session namespace, without case or backslash differences."""
    assert mutex_name("dut", " 192.168.1.250 ") == "Local\\qcom-cmp180-mcp.dut.192.168.1.250"
    assert mutex_name("cmp180", "CMP180-A:5025") == "Local\\qcom-cmp180-mcp.cmp180.cmp180-a:5025"
    assert mutex_name("dut", "COM5\\x") == "Local\\qcom-cmp180-mcp.dut.com5/x"


def test_refused_while_another_owner_holds_it() -> None:
    """A second owner is refused at once with the device and what to do; it can take the lock after release."""
    identity, release = unique_identity(), threading.Event()
    thread = hold_in_thread(identity, release)
    with pytest.raises(LockError, match=r"Another qcom-cmp180-mcp server on this computer .* is using the DUT 1 "
                                        r"right now\. This call was not executed"):
        with hold("dut", identity, "DUT 1"):
            pass
    with hold("dut", unique_identity(), "DUT 2"):  # another device is free
        pass
    release.set()
    thread.join(10)
    with hold("dut", identity, "DUT 1"):
        pass


def test_released_after_an_error() -> None:
    """An exception in the block releases the lock."""
    identity = unique_identity()
    with pytest.raises(ValueError):
        with hold("cmp180", identity, "CMP180"):
            raise ValueError("boom")
    release = threading.Event()
    thread = threading.Thread(target=lambda: _hold_and_signal(identity, release), daemon=True)
    thread.start()
    assert release.wait(10)
    thread.join(10)


def _hold_and_signal(identity: str, done: threading.Event) -> None:
    """Take the CMP180 lock in this thread and signal success.

    Args:
        identity: Device identity.
        done: Set when the lock was taken.
    """
    with hold("cmp180", identity, "CMP180"):
        done.set()


def test_abandoned_lock_is_taken_over(caplog: pytest.LogCaptureFixture) -> None:
    """A lock whose owner ended without releasing it (a crashed server process) is taken over with a warning.

    The owner is a child process that exits while holding the mutex: subprocess.run returns only after the process
    has ended, so the mutex is abandoned for sure (a thread's join() can return before the OS thread has ended).
    This process keeps a handle open meanwhile, as the other server processes do; otherwise the mutex would be
    deleted with the child's last handle instead of being abandoned.
    """
    identity = unique_identity()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateMutexW(None, False, mutex_name("dut", identity))
    try:
        child = subprocess.run([sys.executable, "-c", ABANDONER, mutex_name("dut", identity)], cwd=PROJECT_ROOT,
                               capture_output=True, text=True, timeout=30, check=False)
        assert child.returncode == 0, child.stderr
        with caplog.at_level(logging.WARNING), hold("dut", identity, "DUT"):
            pass
    finally:
        kernel32.CloseHandle(handle)
    assert "ended without releasing it" in caplog.text


def test_held_by_another_process() -> None:
    """A lock held by another server process (a real child process) refuses this process."""
    identity = unique_identity()
    with subprocess.Popen([sys.executable, "-c", HOLDER, identity], cwd=PROJECT_ROOT, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as child:
        assert child.stdout is not None and child.stdin is not None
        assert child.stdout.readline().strip() == "held"
        with pytest.raises(LockError, match="is using the DUT"):
            with hold("dut", identity, "DUT"):
                pass
        child.stdin.write("\n")
        child.stdin.flush()
        assert child.wait(10) == 0
    with hold("dut", identity, "DUT"):
        pass
