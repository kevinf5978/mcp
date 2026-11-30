"""Checks on this PC before the DUT is put into FTM (DESIGN §5.2): QUTS service, QUTS Status app, TCP port 2500.

Everything goes through Windows APIs (ctypes), not through the text of netstat / sc / tasklist, whose wording
depends on the Windows language. Bench facts behind the checks (findings, 2026-11-27 incident):
- The QUTS diag TCP server on port 2500 is opened when QUTSStatusApp runs; after a PC restart without the app,
  QUTS lists no DUT although the DUT may still be in FTM.
- The DUT's diag_socket_log connects to port 2500 of the PC given with `-a <PC IP>`.
"""

import ctypes
import logging
import os
import socket
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

LOGGER = logging.getLogger(__name__)

QUTS_SERVICE = "QUTS"
QUTS_STATUS_APP = Path(r"C:\Program Files (x86)\Qualcomm\QUTSStatusApp\QUTSStatusApp.exe")
QUTS_DIAG_PORT = 2500

SC_MANAGER_CONNECT = 0x0001
SERVICE_QUERY_STATUS = 0x0004
SERVICE_START = 0x0010
ERROR_ACCESS_DENIED = 5
ERROR_SERVICE_DOES_NOT_EXIST = 1060
ERROR_SERVICE_ALREADY_RUNNING = 1056
ERROR_INSUFFICIENT_BUFFER = 122
SERVICE_STATES = {1: "stopped", 2: "start pending", 3: "stop pending", 4: "running", 5: "continue pending",
                  6: "pause pending", 7: "paused"}
TH32CS_SNAPPROCESS = 0x2
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
TCP_TABLE_OWNER_PID_ALL = 5
MIB_TCP_STATE_LISTEN = 2
MIB_TCP_STATE_ESTAB = 5

_ADVAPI32 = ctypes.WinDLL("advapi32", use_last_error=True)
_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
_IPHLPAPI = ctypes.WinDLL("iphlpapi")


class PcError(Exception):
    """A check on this PC failed in a way the user has to fix; the message says how."""


class ServiceStatus(ctypes.Structure):  # pylint: disable=too-few-public-methods  # Windows SERVICE_STATUS
    """SERVICE_STATUS (winsvc.h)."""

    _fields_ = [("dwServiceType", wintypes.DWORD), ("dwCurrentState", wintypes.DWORD),
                ("dwControlsAccepted", wintypes.DWORD), ("dwWin32ExitCode", wintypes.DWORD),
                ("dwServiceSpecificExitCode", wintypes.DWORD), ("dwCheckPoint", wintypes.DWORD),
                ("dwWaitHint", wintypes.DWORD)]


class ProcessEntry(ctypes.Structure):  # pylint: disable=too-few-public-methods  # Windows PROCESSENTRY32W
    """PROCESSENTRY32W (tlhelp32.h)."""

    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260)]


class TcpRow(ctypes.Structure):  # pylint: disable=too-few-public-methods  # Windows MIB_TCPROW_OWNER_PID
    """MIB_TCPROW_OWNER_PID (tcpmib.h): addresses and ports in network byte order."""

    _fields_ = [("dwState", wintypes.DWORD), ("dwLocalAddr", wintypes.DWORD), ("dwLocalPort", wintypes.DWORD),
                ("dwRemoteAddr", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD), ("dwOwningPid", wintypes.DWORD)]


class Tcp6Row(ctypes.Structure):  # pylint: disable=too-few-public-methods  # Windows MIB_TCP6ROW_OWNER_PID
    """MIB_TCP6ROW_OWNER_PID (tcpmib.h): ports in network byte order."""

    _fields_ = [("ucLocalAddr", ctypes.c_ubyte * 16), ("dwLocalScopeId", wintypes.DWORD),
                ("dwLocalPort", wintypes.DWORD), ("ucRemoteAddr", ctypes.c_ubyte * 16),
                ("dwRemoteScopeId", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD), ("dwState", wintypes.DWORD),
                ("dwOwningPid", wintypes.DWORD)]


_ADVAPI32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
_ADVAPI32.OpenSCManagerW.restype = wintypes.HANDLE
_ADVAPI32.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
_ADVAPI32.OpenServiceW.restype = wintypes.HANDLE
_ADVAPI32.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(ServiceStatus)]
_ADVAPI32.QueryServiceStatus.restype = wintypes.BOOL
_ADVAPI32.StartServiceW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
_ADVAPI32.StartServiceW.restype = wintypes.BOOL
_ADVAPI32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
_ADVAPI32.CloseServiceHandle.restype = wintypes.BOOL
_KERNEL32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_KERNEL32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_KERNEL32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
_KERNEL32.Process32FirstW.restype = wintypes.BOOL
_KERNEL32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
_KERNEL32.Process32NextW.restype = wintypes.BOOL
_KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
_KERNEL32.CloseHandle.restype = wintypes.BOOL
_IPHLPAPI.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                          wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
_IPHLPAPI.GetExtendedTcpTable.restype = wintypes.DWORD


@dataclass(frozen=True)
class PortState:
    """TCP state of one local port.

    Attributes:
        listening: True when a socket listens on the port (IPv4 or IPv6).
        connections: Remote addresses of the established connections to the port, e.g. "::ffff:192.168.1.250".
    """

    listening: bool
    connections: list[str]


def service_state(name: str) -> str:
    """Return the state of a Windows service.

    Args:
        name: Service name, e.g. "QUTS".

    Returns:
        str: "running", "stopped", "start pending", ... (SERVICE_STATES) or "not installed".

    Raises:
        PcError: The service manager or the service cannot be queried.

    Depends on: advapi32 OpenSCManagerW / OpenServiceW / QueryServiceStatus.
    """
    manager = _open_service_manager()
    try:
        service = _ADVAPI32.OpenServiceW(manager, name, SERVICE_QUERY_STATUS)
        if not service:
            error = ctypes.get_last_error()
            if error == ERROR_SERVICE_DOES_NOT_EXIST:
                return "not installed"
            raise PcError(f"Cannot query the Windows service {name}: Windows error {error}.")
        try:
            status = ServiceStatus()
            if not _ADVAPI32.QueryServiceStatus(service, ctypes.byref(status)):
                raise PcError(f"Cannot query the Windows service {name}: Windows error {ctypes.get_last_error()}.")
            return SERVICE_STATES.get(status.dwCurrentState, f"state {status.dwCurrentState}")
        finally:
            _ADVAPI32.CloseServiceHandle(service)
    finally:
        _ADVAPI32.CloseServiceHandle(manager)


def start_service(name: str) -> None:
    """Ask Windows to start a service (it then starts in the background).

    Args:
        name: Service name.

    Raises:
        PcError: Not allowed (starting a service needs administrator rights) or Windows refused; the message says
            how to start it by hand.

    Depends on: advapi32 OpenServiceW / StartServiceW.
    """
    by_hand = (f"Start it by hand: open the Windows Services app (services.msc), right-click {name} and choose "
               "Start (needs administrator rights; ask your IT administrator if you have none), then call again.")
    manager = _open_service_manager()
    try:
        service = _ADVAPI32.OpenServiceW(manager, name, SERVICE_START)
        if not service:
            error = ctypes.get_last_error()
            reason = "this Windows user may not start services" if error == ERROR_ACCESS_DENIED else (
                f"Windows error {error}")
            raise PcError(f"The {name} service is stopped and could not be started ({reason}). {by_hand}")
        try:
            if not _ADVAPI32.StartServiceW(service, 0, None):
                error = ctypes.get_last_error()
                if error != ERROR_SERVICE_ALREADY_RUNNING:
                    raise PcError(f"The {name} service is stopped and could not be started (Windows error "
                                  f"{error}). {by_hand}")
        finally:
            _ADVAPI32.CloseServiceHandle(service)
    finally:
        _ADVAPI32.CloseServiceHandle(manager)
    LOGGER.info("Asked Windows to start the %s service", name)


def _open_service_manager() -> int:
    """Open the service control manager for queries.

    Returns:
        int: Service manager handle; close it with CloseServiceHandle.

    Raises:
        PcError: The service manager cannot be opened.
    """
    manager = _ADVAPI32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not manager:
        raise PcError(f"Cannot open the Windows service manager: Windows error {ctypes.get_last_error()}.")
    return int(manager)


def process_running(exe_name: str) -> bool:
    """Tell whether a program with this file name runs in any session.

    Args:
        exe_name: File name, e.g. "QUTSStatusApp.exe" (compared without case).

    Returns:
        bool: True when at least one process has this name.

    Raises:
        PcError: The process list cannot be read.

    Depends on: kernel32 CreateToolhelp32Snapshot / Process32FirstW / Process32NextW.
    """
    snapshot = _KERNEL32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        raise PcError(f"Cannot list the running programs: Windows error {ctypes.get_last_error()}.")
    try:
        entry = ProcessEntry(dwSize=ctypes.sizeof(ProcessEntry))
        more = _KERNEL32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.szExeFile.lower() == exe_name.lower():
                return True
            more = _KERNEL32.Process32NextW(snapshot, ctypes.byref(entry))
        return False
    finally:
        _KERNEL32.CloseHandle(snapshot)


def open_program(path: Path) -> None:
    """Start a desktop program the way a double-click does; it keeps running after the server ends.

    Args:
        path: Program file.

    Raises:
        PcError: The file is missing or Windows cannot start it.
    """
    if not path.is_file():
        raise PcError(f"{path} was not found.")
    try:
        os.startfile(path)
    except OSError as error:
        raise PcError(f"Cannot start {path}: {error}.") from error
    LOGGER.info("Started %s", path)


def tcp_port_state(port: int) -> PortState:
    """Read the TCP tables (IPv4 and IPv6) for one local port.

    Args:
        port: Local TCP port, e.g. 2500.

    Returns:
        PortState: Whether something listens on it and the remote addresses connected to it.

    Raises:
        PcError: Windows cannot return the TCP table.

    Depends on: iphlpapi GetExtendedTcpTable (TCP_TABLE_OWNER_PID_ALL).
    """
    listening = False
    connections = []
    for family, row_type in ((socket.AF_INET, TcpRow), (socket.AF_INET6, Tcp6Row)):
        for row in _tcp_rows(family, row_type):
            if socket.ntohs(row.dwLocalPort & 0xFFFF) != port:
                continue
            if row.dwState == MIB_TCP_STATE_LISTEN:
                listening = True
            elif row.dwState == MIB_TCP_STATE_ESTAB:
                connections.append(_remote_address(row))
    return PortState(listening, connections)


def _tcp_rows(family: int, row_type: type[TcpRow] | type[Tcp6Row]) -> list[TcpRow] | list[Tcp6Row]:
    """Return every row of the TCP table of one address family.

    Args:
        family: socket.AF_INET or socket.AF_INET6.
        row_type: TcpRow (IPv4) or Tcp6Row (IPv6).

    Returns:
        list[TcpRow] | list[Tcp6Row]: Copies of the rows.

    Raises:
        PcError: Windows returned an error.
    """
    size = wintypes.DWORD(0)
    for _ in range(5):  # the table can grow between the size query and the read
        buffer = ctypes.create_string_buffer(max(size.value, 4))
        result = _IPHLPAPI.GetExtendedTcpTable(buffer, ctypes.byref(size), False, family, TCP_TABLE_OWNER_PID_ALL,
                                               0)
        if result == 0:
            count = wintypes.DWORD.from_buffer(buffer).value
            rows = (row_type * count).from_buffer(buffer, ctypes.sizeof(wintypes.DWORD))
            return [row_type.from_buffer_copy(row) for row in rows]  # type: ignore[return-value]
        if result != ERROR_INSUFFICIENT_BUFFER:
            raise PcError(f"Cannot read the TCP table of this PC: Windows error {result}.")
    raise PcError("Cannot read the TCP table of this PC: it kept changing size.")


def _remote_address(row: TcpRow | Tcp6Row) -> str:
    """Return the remote address of one TCP row as text.

    Args:
        row: IPv4 or IPv6 row.

    Returns:
        str: e.g. "192.168.1.250" or "::ffff:192.168.1.250".
    """
    if isinstance(row, TcpRow):
        return socket.inet_ntoa(row.dwRemoteAddr.to_bytes(4, "little"))
    return socket.inet_ntop(socket.AF_INET6, bytes(row.ucRemoteAddr))


def local_ipv4_addresses() -> list[str]:
    """Return the IPv4 addresses of this PC (not 127.x).

    Returns:
        list[str]: Sorted addresses; empty when none is found.
    """
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError as error:
        LOGGER.warning("Cannot list the IPv4 addresses of this PC: %s", error)
        return []
    return sorted({str(info[4][0]) for info in infos if not str(info[4][0]).startswith("127.")})
