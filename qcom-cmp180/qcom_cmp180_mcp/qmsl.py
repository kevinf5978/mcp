"""Load the Qualcomm QMSL DLL and drive the DUT through the QUTS service (DESIGN §5.1).

The calls follow the official QDART demo `QMSL\\QLibDemo_WLAN` (`QLibDemo_WLAN_Core.cpp` ConnectStandaloneWlanCardQUTS,
`QLibDemo_WLAN_QCN9224.cpp`). The DLL is loaded once per process because QMSL keeps global state (library mode).
Calls run in the tool worker thread; the server runs one tool call at a time (BusyGuard), so QMSL is never used
from two threads at once.
"""

import ctypes
import logging
import os
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

SUPPORTED_VERSIONS = ("6.1.713.2",)
LIBRARY_MODE_QUTS = 2
TARGET_TYPE_APQ = 1
CLIENT_RECV_TIMEOUT_MS = 30000  # QMSL default; the demo uses -1 (wait forever), which could hang a tool call
CONNECT_WAIT_MS = 2000  # demo value for QLIB_ConnectServerWithWaitByHandleID
MAX_DEVICES = 10
DESCRIPTION_LENGTH = 200
LOAD_DUT_NV_MEM = 5  # LoadDUT iNVMem, demo value
LOAD_DUT_SSID = 0x40  # LoadDUT ssid (chip ID); QCN9224 demo: "Any value could be accepted for QCN9224"
OP_TX = 1  # TLV2 _OP_TX

_LOADED: dict[str, "Qmsl"] = {}
_LOAD_LOCK = threading.Lock()


class QmslError(Exception):
    """A QMSL / QUTS call failed; the message says what failed and how to fix it."""


@dataclass(frozen=True)
class QutsDevice:
    """One device listed by QUTS.

    Attributes:
        handle_id: QUTS device handle ID.
        protocol_id: QUTS protocol ID.
        description: QUTS description, e.g. "2500->::ffff:192.168.1.250[::ffff:192.168.1.88:2500]<--[...]".
    """

    handle_id: int
    protocol_id: int
    description: str


def dll_file_version(dll_path: Path) -> str | None:
    """Return the file version of a DLL from its version resource.

    Args:
        dll_path: DLL file.

    Returns:
        str | None: "major.minor.build.revision", or None when the file has no version resource.

    Depends on: Windows version.dll (GetFileVersionInfoSizeW, GetFileVersionInfoW, VerQueryValueW).
    """
    version_dll = ctypes.WinDLL("version")
    size = version_dll.GetFileVersionInfoSizeW(str(dll_path), None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not version_dll.GetFileVersionInfoW(str(dll_path), 0, size, buffer):
        return None
    info = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not version_dll.VerQueryValueW(buffer, "\\", ctypes.byref(info), ctypes.byref(length)) or not info.value:
        return None
    # VS_FIXEDFILEINFO: dwSignature, dwStrucVersion, dwFileVersionMS, dwFileVersionLS, ...
    fixed = ctypes.cast(info, ctypes.POINTER(ctypes.c_uint32 * 4)).contents
    return f"{fixed[2] >> 16}.{fixed[2] & 0xFFFF}.{fixed[3] >> 16}.{fixed[3] & 0xFFFF}"


def load_qmsl(dll_path: Path) -> "Qmsl":
    """Load the QMSL DLL once per process, after checking that it exists, its version and its bitness.

    Args:
        dll_path: QMSL DLL from the settings ([qmsl] dll_path or the QDART default).

    Returns:
        Qmsl: The loaded library, in QUTS mode.

    Raises:
        QmslError: Not found, unsupported version, other bitness than this server, or another DLL already loaded.
    """
    with _LOAD_LOCK:
        if _LOADED:
            loaded = next(iter(_LOADED.values()))
            if os.path.normcase(str(loaded.dll_path)) != os.path.normcase(str(dll_path)):
                raise QmslError(f"QMSL is already loaded from {loaded.dll_path} in this server; restart the agent "
                                f"(or its MCP server) to use {dll_path}.")
            return loaded
        if not dll_path.is_file():
            raise QmslError(f"QMSL DLL not found: {dll_path}. Install QDART, or set dll_path in the [qmsl] section "
                            "of the settings file to the QMSL_MSVC10R.dll of your QDART.")
        version = dll_file_version(dll_path)
        if version not in SUPPORTED_VERSIONS:
            raise QmslError(f"QMSL DLL {dll_path} is version {version or 'unknown'}; this server supports "
                            f"{', '.join(SUPPORTED_VERSIONS)}. Install a supported QDART or ask for a server update.")
        try:
            os.add_dll_directory(str(dll_path.parent))
            library = ctypes.CDLL(str(dll_path))
        except OSError as error:
            bits = struct.calcsize("P") * 8
            if getattr(error, "winerror", None) == 193:
                raise QmslError(f"QMSL DLL {dll_path} does not match this {bits}-bit server. Use the "
                                f"{'x64' if bits == 32 else 'x86'} build of qcom-cmp180-mcp, or the QMSL DLL with "
                                f"the same bitness ({bits}-bit).") from error
            raise QmslError(f"Cannot load QMSL DLL {dll_path}: {error}. Check that QDART is installed "
                            "completely.") from error
        qmsl = Qmsl(library, dll_path, version)
        qmsl.start_quts_mode()
        _LOADED[str(dll_path)] = qmsl
        LOGGER.info("QMSL %s loaded from %s", version, dll_path)
        return qmsl


def declare_signatures(library: Any) -> None:
    """Declare the ctypes argument and return types of the QMSL functions used (QLibDemo_WLAN_Core.h).

    Args:
        library: ctypes.CDLL of the QMSL DLL.
    """
    signatures: dict[str, tuple[list[Any], Any]] = {
        "QLIB_SetLibraryMode": ([ctypes.c_ubyte], None),
        "QLIB_SetTargetType": ([ctypes.c_ubyte], None),
        "QLIB_QUTS_Set_ClientRecvTimeout": ([ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], ctypes.c_ubyte),
        "QLIB_GetAvailablePhonesHandleIDList": (
            [ctypes.c_uint, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_longlong),
             ctypes.POINTER(ctypes.c_longlong), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_char_p),
             ctypes.POINTER(ctypes.c_uint)], ctypes.c_ubyte),
        "QLIB_ConnectServerWithWaitByHandleID": (
            [ctypes.c_uint, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_ulong], ctypes.c_void_p),
        "QLIB_DisconnectServer": ([ctypes.c_void_p], None),
        "QLIB_FTM_WLAN_Atheros_LoadDUT": (
            [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint], ctypes.c_ubyte),
        "QLIB_FTM_WLAN_Atheros_UNLoadDUT": ([ctypes.c_void_p], ctypes.c_ubyte),
        "QLIB_FTM_WLAN_SetInstance": ([ctypes.c_void_p, ctypes.c_uint], ctypes.c_ubyte),
        "QLIB_FTM_WLAN_TLV2_Create": ([ctypes.c_void_p, ctypes.c_ubyte], ctypes.c_char),
        "QLIB_FTM_WLAN_TLV2_AddParam": ([ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p], ctypes.c_char),
        "QLIB_FTM_WLAN_TLV2_Complete": ([ctypes.c_void_p], ctypes.c_char),
    }
    for name, (argtypes, restype) in signatures.items():
        function = getattr(library, name)
        function.argtypes = argtypes
        function.restype = restype


class Qmsl:
    """The loaded QMSL library in QUTS mode."""

    def __init__(self, library: Any, dll_path: Path, version: str) -> None:
        """Keep the library; signatures are declared here.

        Args:
            library: ctypes.CDLL of the QMSL DLL (a fake with the same function names in tests).
            dll_path: Where it was loaded from.
            version: DLL file version.
        """
        declare_signatures(library)
        self.library = library
        self.dll_path = dll_path
        self.version = version

    def start_quts_mode(self) -> None:
        """Select QUTS mode, the APQ target type and the client receive timeout, as the official demo does."""
        self.library.QLIB_SetLibraryMode(LIBRARY_MODE_QUTS)
        self.library.QLIB_SetTargetType(TARGET_TYPE_APQ)
        error_code = ctypes.c_uint(0)
        self.library.QLIB_QUTS_Set_ClientRecvTimeout(CLIENT_RECV_TIMEOUT_MS, ctypes.byref(error_code))

    def list_devices(self) -> list[QutsDevice]:
        """List the devices QUTS shows (QLIB_GetAvailablePhonesHandleIDList).

        Returns:
            list[QutsDevice]: Devices; empty when QUTS has none (QMSL then returns False with error code 0, bench).
        """
        list_size = ctypes.c_uint(MAX_DEVICES)
        handles = (ctypes.c_longlong * MAX_DEVICES)()
        protocols = (ctypes.c_longlong * MAX_DEVICES)()
        description_length = ctypes.c_uint(DESCRIPTION_LENGTH)
        buffers = [ctypes.create_string_buffer(DESCRIPTION_LENGTH) for _ in range(MAX_DEVICES)]
        pointers = (ctypes.c_char_p * MAX_DEVICES)(*[ctypes.cast(buffer, ctypes.c_char_p) for buffer in buffers])
        error_code = ctypes.c_uint(0)
        found = self.library.QLIB_GetAvailablePhonesHandleIDList(
            0, ctypes.byref(list_size), handles, protocols, ctypes.byref(description_length), pointers,
            ctypes.byref(error_code))
        if not found:
            LOGGER.info("QUTS device list empty (error code %d)", error_code.value)
            return []
        count = min(list_size.value, MAX_DEVICES)
        devices = [QutsDevice(handles[index], protocols[index], buffers[index].value.decode(errors="replace"))
                   for index in range(count)]
        LOGGER.info("QUTS devices: %s", [device.description for device in devices])
        return devices

    def find_device(self, match: str) -> QutsDevice | None:
        """Return the first QUTS device whose description contains the match text (official demo rule).

        Args:
            match: [quts] match of the DUT file, e.g. the DUT IP address.

        Returns:
            QutsDevice | None: The device, or None when QUTS does not list it.
        """
        return next((device for device in self.list_devices() if match in device.description), None)

    def open(self, device: QutsDevice, dll_id: str) -> "DutLink":
        """Connect to the device through QUTS and load the DUT library (LoadDUT).

        Args:
            device: Device from list_devices().
            dll_id: LoadDUT dllID from the DUT file, e.g. "QCN9224".

        Returns:
            DutLink: Open link; close it with close() or a with block.

        Raises:
            QmslError: The connection or LoadDUT failed.
        """
        handle = self.library.QLIB_ConnectServerWithWaitByHandleID(0, device.handle_id, device.protocol_id,
                                                                   CONNECT_WAIT_MS)
        if not handle:
            raise QmslError(f"QUTS lists the DUT ({device.description}) but QMSL could not connect to it. Close other "
                            "programs that use the DUT (for example QRCT: Disconnect) and try again.")
        if not self.library.QLIB_FTM_WLAN_Atheros_LoadDUT(handle, dll_id.encode(), b"", LOAD_DUT_NV_MEM,
                                                          LOAD_DUT_SSID):
            self.library.QLIB_DisconnectServer(handle)
            raise QmslError(f'QMSL LoadDUT("{dll_id}") failed. Check dll_id in the [qmsl] section of the DUT file '
                            '(QCN9224: "QCN9224").')
        return DutLink(self.library, handle)


class DutLink:
    """One QMSL connection to the DUT with the DUT library loaded."""

    def __init__(self, library: Any, handle: int) -> None:
        """Keep the library and the resource context.

        Args:
            library: Loaded QMSL library.
            handle: Resource context from QLIB_ConnectServerWithWaitByHandleID.
        """
        self.library = library
        self.handle = handle

    def __enter__(self) -> "DutLink":
        """Return the link for a with block.

        Returns:
            DutLink: self.
        """
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Close the link.

        Args:
            *exc_info: Exception information (not used).
        """
        self.close()

    def set_instance(self, instance: int) -> None:
        """Select the WLAN instance (radio) for the next TLV2 commands.

        Args:
            instance: [radio.*] instance of the DUT file.

        Raises:
            QmslError: QMSL refused the instance.
        """
        if not self.library.QLIB_FTM_WLAN_SetInstance(self.handle, instance):
            raise QmslError(f"QMSL SetInstance({instance}) failed. Check instance in the [radio.*] section of the "
                            "DUT file.")

    def tlv(self, opcode: int, params: list[tuple[str, bytes]]) -> bool:
        """Send one TLV2 command and wait for its completion.

        Args:
            opcode: TLV2 opcode, e.g. OP_TX.
            params: Parameter name / value pairs, values as ASCII text (QMSL converts them).

        Returns:
            bool: True when TLV2_Complete reports success (the DUT ftm daemon answered).
        """
        self.library.QLIB_FTM_WLAN_TLV2_Create(self.handle, opcode)
        for key, value in params:
            self.library.QLIB_FTM_WLAN_TLV2_AddParam(self.handle, key.encode(), value)
        result = bool(self.library.QLIB_FTM_WLAN_TLV2_Complete(self.handle) == b"\x01")
        LOGGER.info("TLV2 op %d %s -> %s", opcode, " ".join(f"{key}={value!r}" for key, value in params), result)
        return result

    def close(self) -> None:
        """Unload the DUT library and disconnect. The DUT keeps transmitting (bench, DESIGN §8)."""
        if self.handle:
            self.library.QLIB_FTM_WLAN_Atheros_UNLoadDUT(self.handle)
            self.library.QLIB_DisconnectServer(self.handle)
            self.handle = 0
