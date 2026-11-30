"""Tests for qcom_cmp180_mcp.qmsl with a fake QMSL DLL (tests/fake_qmsl.py); the real DLL is never loaded."""

import ctypes
import os
import struct
from pathlib import Path
from typing import Any

import pytest

from qcom_cmp180_mcp import qmsl
from qcom_cmp180_mcp.qmsl import OP_TX, Qmsl, QmslError, QutsDevice, dll_file_version, load_qmsl
from tests.fake_qmsl import HANDLE, FakeQmslLibrary, bench_device


@pytest.fixture(name="fake_dll")
def fixture_fake_dll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, FakeQmslLibrary, list[str]]:
    """Make load_qmsl load the fake library from a dummy DLL file of a supported version.

    Args:
        tmp_path: pytest temporary folder.
        monkeypatch: Replaces ctypes.CDLL, the version reader, os.add_dll_directory and the load cache.

    Returns:
        tuple[Path, FakeQmslLibrary, list[str]]: DLL path, the fake library, and the paths CDLL was asked to load.
    """
    dll_path = tmp_path / "QMSL_MSVC10R.dll"
    dll_path.write_bytes(b"MZ")
    library = FakeQmslLibrary()
    loaded: list[str] = []

    def fake_cdll(path: str) -> FakeQmslLibrary:
        """Return the fake instead of loading a DLL.

        Args:
            path: DLL path.

        Returns:
            FakeQmslLibrary: The fake.
        """
        loaded.append(path)
        return library

    monkeypatch.setattr(qmsl, "_LOADED", {})
    monkeypatch.setattr(ctypes, "CDLL", fake_cdll)
    monkeypatch.setattr(qmsl, "dll_file_version", lambda path: "6.1.713.2")
    monkeypatch.setattr(os, "add_dll_directory", lambda path: None)
    return dll_path, library, loaded


def test_load_once_in_quts_mode(fake_dll: tuple[Path, FakeQmslLibrary, list[str]]) -> None:
    """The DLL is loaded once per process, signatures are declared and QUTS mode is set like the official demo."""
    dll_path, library, loaded = fake_dll
    first = load_qmsl(dll_path)
    second = load_qmsl(dll_path)
    assert first is second and loaded == [str(dll_path)]
    assert first.version == "6.1.713.2"
    assert library.called("QLIB_SetLibraryMode") == [(2,)]
    assert library.called("QLIB_SetTargetType") == [(1,)]
    assert library.called("QLIB_QUTS_Set_ClientRecvTimeout")[0][0] == 30000
    assert library.QLIB_FTM_WLAN_TLV2_Complete.restype is ctypes.c_char  # type: ignore[attr-defined]
    assert library.QLIB_ConnectServerWithWaitByHandleID.restype is ctypes.c_void_p  # type: ignore[attr-defined]


def test_other_dll_after_load(fake_dll: tuple[Path, FakeQmslLibrary, list[str]], tmp_path: Path) -> None:
    """Once loaded, another DLL path asks for a restart instead of loading a second QMSL."""
    load_qmsl(fake_dll[0])
    with pytest.raises(QmslError, match=r"already loaded from .*restart the agent"):
        load_qmsl(tmp_path / "other" / "QMSL_MSVC10R.dll")


def test_dll_not_found(fake_dll: tuple[Path, FakeQmslLibrary, list[str]], tmp_path: Path) -> None:
    """A missing DLL names the path and the dll_path setting."""
    with pytest.raises(QmslError, match=r"QMSL DLL not found: .*missing\.dll.*dll_path in the \[qmsl\] section"):
        load_qmsl(tmp_path / "missing.dll")
    assert not fake_dll[2]


@pytest.mark.parametrize(("version", "shown"), [("6.1.373.1", "6.1.373.1"), (None, "unknown")])
def test_unsupported_version(fake_dll: tuple[Path, FakeQmslLibrary, list[str]], monkeypatch: pytest.MonkeyPatch,
                             version: str | None, shown: str) -> None:
    """Another DLL version is refused with the supported list, before the DLL is loaded.

    Args:
        fake_dll: Fake DLL setup.
        monkeypatch: Changes the version reader.
        version: File version the DLL reports.
        shown: How the message shows it.
    """
    monkeypatch.setattr(qmsl, "dll_file_version", lambda path: version)
    with pytest.raises(QmslError, match=rf"is version {shown}; this server supports 6\.1\.713\.2"):
        load_qmsl(fake_dll[0])
    assert not fake_dll[2]


def test_bitness_mismatch(fake_dll: tuple[Path, FakeQmslLibrary, list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows error 193 (bad image format) says which server build or DLL bitness to use."""
    def wrong_bitness(path: str) -> Any:
        """Fail like loading a DLL of the other bitness.

        Args:
            path: DLL path.

        Raises:
            OSError: winerror 193.
        """
        raise OSError(22, "%1 is not a valid Win32 application", path, 193)

    monkeypatch.setattr(ctypes, "CDLL", wrong_bitness)
    bits = struct.calcsize("P") * 8
    other_build = "x64" if bits == 32 else "x86"
    with pytest.raises(QmslError, match=rf"does not match this {bits}-bit server\. Use the {other_build} build"):
        load_qmsl(fake_dll[0])
    assert not qmsl._LOADED  # pylint: disable=protected-access  # nothing cached after a failure


def test_other_load_error(fake_dll: tuple[Path, FakeQmslLibrary, list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    """Another load failure (e.g. a missing dependency) points at the QDART installation."""
    def missing_dependency(path: str) -> Any:
        """Fail like a DLL whose dependency is missing.

        Args:
            path: DLL path.

        Raises:
            OSError: winerror 126.
        """
        raise OSError(22, "The specified module could not be found", path, 126)

    monkeypatch.setattr(ctypes, "CDLL", missing_dependency)
    with pytest.raises(QmslError, match=r"Cannot load QMSL DLL .*QDART is installed completely"):
        load_qmsl(fake_dll[0])


def test_dll_file_version() -> None:
    """The version resource of a Windows DLL is read; a file without one gives None."""
    kernel32 = Path(os.environ["SYSTEMROOT"]) / "System32" / "kernel32.dll"
    version = dll_file_version(kernel32)
    assert version is not None and len(version.split(".")) == 4


def test_dll_file_version_without_resource(tmp_path: Path) -> None:
    """A file that is not a DLL has no version."""
    plain = tmp_path / "plain.dll"
    plain.write_bytes(b"not a dll")
    assert dll_file_version(plain) is None


@pytest.fixture(name="library")
def fixture_library() -> FakeQmslLibrary:
    """Return a fake library listing the bench DUT.

    Returns:
        FakeQmslLibrary: The fake.
    """
    library = FakeQmslLibrary()
    library.devices = [QutsDevice(3, 1, "COM5 other device"), bench_device()]
    return library


def test_list_and_find_devices(library: FakeQmslLibrary) -> None:
    """Devices are read from the arrays QMSL fills; find_device matches a part of the description."""
    api = Qmsl(library, Path("QMSL.dll"), "6.1.713.2")
    assert api.list_devices() == [QutsDevice(3, 1, "COM5 other device"), bench_device()]
    assert api.find_device("192.168.1.250") == bench_device()
    assert api.find_device("10.0.0.9") is None


def test_list_devices_empty(library: FakeQmslLibrary) -> None:
    """No device: QMSL returns False with error code 0 (bench) and the list is empty."""
    library.devices = []
    assert not Qmsl(library, Path("QMSL.dll"), "6.1.713.2").list_devices()


def test_long_description_is_cut(library: FakeQmslLibrary) -> None:
    """A description longer than the buffer is cut, not written past it."""
    library.devices = [QutsDevice(1, 1, "x" * 500)]
    devices = Qmsl(library, Path("QMSL.dll"), "6.1.713.2").list_devices()
    assert devices[0].description == "x" * (qmsl.DESCRIPTION_LENGTH - 1)


def test_open_tlv_and_close(library: FakeQmslLibrary) -> None:
    """open connects and loads the DUT library; TLV2 parameters go in order; close unloads and disconnects once."""
    api = Qmsl(library, Path("QMSL.dll"), "6.1.713.2")
    with api.open(bench_device(), "QCN9224") as link:
        link.set_instance(1)
        assert link.tlv(OP_TX, [("channel", b"5180"), ("txMode", b"0"), ("phyId", b"0")])
        library.ftm_running = False
        assert not link.tlv(OP_TX, [("channel", b"5180")])
    assert library.called("QLIB_ConnectServerWithWaitByHandleID") == [(0, 7, 3, 2000)]
    assert library.called("QLIB_FTM_WLAN_Atheros_LoadDUT") == [(HANDLE, b"QCN9224", b"", 5, 0x40)]
    assert [(tlv.instance, tlv.opcode, tlv.params, tlv.accepted) for tlv in library.tlvs] == [
        (1, OP_TX, [("channel", b"5180"), ("txMode", b"0"), ("phyId", b"0")], True),
        (1, OP_TX, [("channel", b"5180")], False)]
    assert library.called("QLIB_FTM_WLAN_Atheros_UNLoadDUT") == [(HANDLE,)]
    assert library.called("QLIB_DisconnectServer") == [(HANDLE,)]
    link.close()
    assert len(library.called("QLIB_DisconnectServer")) == 1


def test_open_connect_fails(library: FakeQmslLibrary) -> None:
    """A NULL resource context tells the user to free the DUT (e.g. QRCT Disconnect)."""
    library.connect_ok = False
    with pytest.raises(QmslError, match=r"QUTS lists the DUT .*could not connect.*QRCT: Disconnect"):
        Qmsl(library, Path("QMSL.dll"), "6.1.713.2").open(bench_device(), "QCN9224")
    assert not library.called("QLIB_FTM_WLAN_Atheros_LoadDUT")


def test_open_load_dut_fails(library: FakeQmslLibrary) -> None:
    """LoadDUT failure disconnects again and points at dll_id."""
    library.load_dut_ok = False
    with pytest.raises(QmslError, match=r'LoadDUT\("QCN8888"\) failed\. Check dll_id in the \[qmsl\] section'):
        Qmsl(library, Path("QMSL.dll"), "6.1.713.2").open(bench_device(), "QCN8888")
    assert library.called("QLIB_DisconnectServer") == [(HANDLE,)]


def test_set_instance_fails(library: FakeQmslLibrary) -> None:
    """A refused instance points at the [radio.*] section."""
    library.set_instance_ok = False
    with Qmsl(library, Path("QMSL.dll"), "6.1.713.2").open(bench_device(), "QCN9224") as link:
        with pytest.raises(QmslError, match=r"SetInstance\(4\) failed\. Check instance in the \[radio\.\*\]"):
            link.set_instance(4)
