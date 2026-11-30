"""Cross-process locks: one Windows named mutex for the DUT and one for the CMP180 channel (DESIGN §8).

BusyGuard (server.py) keeps one call at a time inside one server process; these mutexes keep two server processes
(e.g. two agent windows on the same PC) from driving the same DUT or CMP180 at once. A held mutex is not waited
for: the call is refused at once, like BusyGuard, so it cannot run past the agent tool timeout.
The mutexes live in the session namespace (`Local\\`): the agents of one Windows user share them.
A Windows mutex belongs to the thread that took it, so it is taken and released in the same tool worker thread.
"""

import ctypes
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes

from qcom_cmp180_mcp import SERVER_NAME

LOGGER = logging.getLogger(__name__)

WAIT_OBJECT_0 = 0x0
WAIT_ABANDONED = 0x80
WAIT_TIMEOUT = 0x102
ERROR_ACCESS_DENIED = 5

_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
_KERNEL32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_KERNEL32.CreateMutexW.restype = wintypes.HANDLE
_KERNEL32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_KERNEL32.WaitForSingleObject.restype = wintypes.DWORD
_KERNEL32.ReleaseMutex.argtypes = [wintypes.HANDLE]
_KERNEL32.ReleaseMutex.restype = wintypes.BOOL
_KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
_KERNEL32.CloseHandle.restype = wintypes.BOOL


class LockError(Exception):
    """Another server process holds the lock, or the lock cannot be created; the message says what to do."""


def mutex_name(kind: str, identity: str) -> str:
    """Return the mutex name for one device.

    Args:
        kind: "dut" or "cmp180".
        identity: DUT: the [quts] match text; CMP180: "<host>:<port>".

    Returns:
        str: e.g. `Local\\qcom-cmp180-mcp.dut.192.168.1.250` (a backslash is not allowed after the namespace).
    """
    return f"Local\\{SERVER_NAME}.{kind}.{identity.strip().lower().replace(chr(92), '/')}"


@contextmanager
def hold(kind: str, identity: str, what: str) -> Iterator[None]:
    """Hold the named mutex of one device while the block runs; refuse at once when another process holds it.

    Args:
        kind: "dut" or "cmp180".
        identity: Device identity (see mutex_name).
        what: Device as the user knows it, for the message, e.g. "DUT 192.168.1.250".

    Yields:
        None: The block runs while the mutex is held.

    Raises:
        LockError: Another server process holds the mutex, or Windows refuses to create or wait on it.

    Depends on: kernel32 CreateMutexW / WaitForSingleObject / ReleaseMutex / CloseHandle.
    """
    name = mutex_name(kind, identity)
    handle = _KERNEL32.CreateMutexW(None, False, name)
    if not handle:
        error = ctypes.get_last_error()
        if error == ERROR_ACCESS_DENIED:  # created by a process of another user
            raise LockError(_held_message(what))
        raise LockError(f"Cannot create the lock {name} for the {what}: Windows error {error}.")
    try:
        result = _KERNEL32.WaitForSingleObject(handle, 0)
        if result == WAIT_TIMEOUT:
            raise LockError(_held_message(what))
        if result == WAIT_ABANDONED:
            LOGGER.warning("Lock %s was left by a server process that ended without releasing it; taking it over",
                           name)
        elif result != WAIT_OBJECT_0:
            raise LockError(f"Cannot take the lock {name} for the {what}: wait result {result:#x}, Windows error "
                            f"{ctypes.get_last_error()}.")
        try:
            yield
        finally:
            _KERNEL32.ReleaseMutex(handle)
    finally:
        _KERNEL32.CloseHandle(handle)


def _held_message(what: str) -> str:
    """Return the message for a lock held by another server process.

    Args:
        what: Device as the user knows it.

    Returns:
        str: What happened and what to do.
    """
    return (f"Another {SERVER_NAME} server on this computer (for example in a second agent window) is using the "
            f"{what} right now. This call was not executed; wait until that call has finished, or close the other "
            "agent session, then call again.")
