"""A fake QMSL DLL for tests: the function names qmsl.py calls, taking the same ctypes arguments.

It stands in for `ctypes.CDLL(QMSL_MSVC10R.dll)`: qmsl.py sets argtypes / restype on its functions and calls them
with real ctypes objects (byref, arrays), and the fake answers like the bench DLL (QMSL 6.1.713.2, findings):
an empty device list returns False, TLV2_Complete returns b"\\x01" when the DUT ftm program answers, else b"\\x00".
"""

import ctypes
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from qcom_cmp180_mcp.qmsl import QutsDevice

BENCH_DESCRIPTION = "2500->::ffff:192.168.1.250[::ffff:192.168.1.88:2500]<--[::ffff:192.168.1.250:48494]"
HANDLE = 0x5A5A


class FakeFunction:  # pylint: disable=too-few-public-methods  # stands in for a ctypes function pointer
    """One DLL function: accepts argtypes / restype like a ctypes function and forwards calls."""

    def __init__(self, name: str, behaviour: Callable[..., Any], calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        """Keep the behaviour.

        Args:
            name: Function name, recorded with every call.
            behaviour: Python function doing the work.
            calls: Shared call log.
        """
        self.name = name
        self.behaviour = behaviour
        self.calls = calls
        self.argtypes: list[Any] | None = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> Any:
        """Record the call and run the behaviour.

        Args:
            *args: ctypes arguments.

        Returns:
            Any: What the real function would return through its restype.
        """
        self.calls.append((self.name, args))
        return self.behaviour(*args)


@dataclass
class Tlv:  # pylint: disable=too-few-public-methods  # record of one command
    """One completed TLV2 command.

    Attributes:
        instance: SetInstance value in force when it was sent.
        opcode: TLV2 opcode.
        params: Parameter name / value pairs in the order added.
        accepted: What TLV2_Complete returned.
    """

    instance: int | None
    opcode: int
    params: list[tuple[str, bytes]] = field(default_factory=list)
    accepted: bool = False

    def value(self, name: str) -> bytes:
        """Return the value of one parameter.

        Args:
            name: Parameter name.

        Returns:
            bytes: Its value.
        """
        return dict(self.params)[name]


class FakeQmslLibrary:  # pylint: disable=too-many-instance-attributes,too-few-public-methods  # DLL stand-in
    """Fake QMSL library with a scripted QUTS device list and DUT.

    Attributes:
        devices: Devices QUTS lists.
        devices_after_lists: The devices are listed only from this list call on (1 = first call).
        ftm_running: The DUT ftm program answers TLV2 commands.
        accept: Optional rule (instance, opcode, params) -> accepted, used instead of ftm_running.
        connect_ok / load_dut_ok / set_instance_ok: Results of those calls.
        calls: Every call (name, args).
        tlvs: Every completed TLV2 command.
        list_calls: Number of device list calls.
    """

    def __init__(self) -> None:
        """Start with no device, the ftm program running and every call succeeding."""
        self.devices: list[QutsDevice] = []
        self.devices_after_lists = 1
        self.ftm_running = True
        self.accept: Callable[[int | None, int, list[tuple[str, bytes]]], bool] | None = None
        self.connect_ok = True
        self.load_dut_ok = True
        self.set_instance_ok = True
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.tlvs: list[Tlv] = []
        self.list_calls = 0
        self._instance: int | None = None
        self._pending: Tlv | None = None
        behaviours: dict[str, Callable[..., Any]] = {
            "QLIB_SetLibraryMode": lambda mode: None,
            "QLIB_SetTargetType": lambda target: None,
            "QLIB_QUTS_Set_ClientRecvTimeout": lambda timeout, error: 1,
            "QLIB_GetAvailablePhonesHandleIDList": self._list,
            "QLIB_ConnectServerWithWaitByHandleID": self._connect,
            "QLIB_DisconnectServer": lambda handle: None,
            "QLIB_FTM_WLAN_Atheros_LoadDUT": lambda handle, dll_id, bdf, nv_mem, ssid: int(self.load_dut_ok),
            "QLIB_FTM_WLAN_Atheros_UNLoadDUT": lambda handle: 1,
            "QLIB_FTM_WLAN_SetInstance": self._set_instance,
            "QLIB_FTM_WLAN_TLV2_Create": self._create,
            "QLIB_FTM_WLAN_TLV2_AddParam": self._add_param,
            "QLIB_FTM_WLAN_TLV2_Complete": self._complete,
        }
        for name, behaviour in behaviours.items():
            setattr(self, name, FakeFunction(name, behaviour, self.calls))

    def called(self, name: str) -> list[tuple[Any, ...]]:
        """Return the arguments of every call of one function.

        Args:
            name: Function name.

        Returns:
            list[tuple[Any, ...]]: Arguments per call.
        """
        return [args for called_name, args in self.calls if called_name == name]

    def _list(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # = the DLL function's arguments
        self, protocol: int, size_ref: Any, handles: Any, protocols: Any, description_length_ref: Any,
        descriptions: Any, error_ref: Any
    ) -> int:
        """Fill the caller's arrays like QLIB_GetAvailablePhonesHandleIDList.

        Args:
            protocol: Protocol type (0).
            size_ref: byref(c_uint) with the array size; set to the device count.
            handles: c_longlong array for the handle IDs.
            protocols: c_longlong array for the protocol IDs.
            description_length_ref: byref(c_uint) with the size of each description buffer.
            descriptions: c_char_p array pointing at the description buffers.
            error_ref: byref(c_uint) error code (left 0).

        Returns:
            int: 1 when devices are listed, 0 (False with error code 0, bench) when none.
        """
        assert protocol == 0 and error_ref._obj.value == 0  # pylint: disable=protected-access  # ctypes byref
        self.list_calls += 1
        devices = self.devices if self.list_calls >= self.devices_after_lists else []
        capacity = size_ref._obj.value  # pylint: disable=protected-access
        length = description_length_ref._obj.value  # pylint: disable=protected-access
        addresses = ctypes.cast(descriptions, ctypes.POINTER(ctypes.c_void_p))
        for index, device in enumerate(devices[:capacity]):
            handles[index] = device.handle_id
            protocols[index] = device.protocol_id
            text = device.description.encode()[:length - 1] + b"\0"
            ctypes.memmove(addresses[index], text, len(text))
        size_ref._obj.value = min(len(devices), capacity)  # pylint: disable=protected-access
        return int(bool(devices))

    def _connect(self, mode: int, handle_id: int, protocol_id: int, wait_ms: int) -> int | None:
        """Return a resource context, or None (NULL) when connect_ok is False.

        Args:
            mode: First argument (0 in the demo).
            handle_id: QUTS handle ID.
            protocol_id: QUTS protocol ID.
            wait_ms: Wait time.

        Returns:
            int | None: Handle.
        """
        assert mode == 0 and wait_ms > 0 and any(device.handle_id == handle_id and device.protocol_id == protocol_id
                                                 for device in self.devices)
        return HANDLE if self.connect_ok else None

    def _set_instance(self, handle: int, instance: int) -> int:
        """Select the instance.

        Args:
            handle: Resource context.
            instance: WLAN instance.

        Returns:
            int: 1 or 0.
        """
        assert handle == HANDLE
        if self.set_instance_ok:
            self._instance = instance
        return int(self.set_instance_ok)

    def _create(self, handle: int, opcode: int) -> bytes:
        """Start a TLV2 command.

        Args:
            handle: Resource context.
            opcode: TLV2 opcode.

        Returns:
            bytes: b"\\x01".
        """
        assert handle == HANDLE and self._pending is None
        self._pending = Tlv(self._instance, opcode)
        return b"\x01"

    def _add_param(self, handle: int, key: bytes, value: bytes) -> bytes:
        """Add a parameter to the pending TLV2 command.

        Args:
            handle: Resource context.
            key: Parameter name.
            value: Value.

        Returns:
            bytes: b"\\x01".
        """
        assert handle == HANDLE and self._pending is not None
        self._pending.params.append((key.decode(), value))
        return b"\x01"

    def _complete(self, handle: int) -> bytes:
        """Send the pending TLV2 command to the fake DUT.

        Args:
            handle: Resource context.

        Returns:
            bytes: b"\\x01" when accepted, b"\\x00" when not (c_char restype).
        """
        assert handle == HANDLE and self._pending is not None
        tlv, self._pending = self._pending, None
        rule = self.accept
        tlv.accepted = rule(tlv.instance, tlv.opcode, tlv.params) if rule is not None else self.ftm_running
        self.tlvs.append(tlv)
        return b"\x01" if tlv.accepted else b"\x00"


def bench_device() -> QutsDevice:
    """Return the DUT as QUTS listed it on the bench.

    Returns:
        QutsDevice: Handle 7, protocol 3, bench description.
    """
    return QutsDevice(7, 3, BENCH_DESCRIPTION)
