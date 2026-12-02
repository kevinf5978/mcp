"""Tests for qcom_cmp180_mcp.server: tools through an in-process MCP client, and the real stdio start-up."""

import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver.exceptions import ToolError

from qcom_cmp180_mcp import locks
from qcom_cmp180_mcp import server as server_module
from qcom_cmp180_mcp.cmp180 import SignalPath, TxMeasurement, parse_modulation
from qcom_cmp180_mcp.qmsl import QutsDevice
from qcom_cmp180_mcp.wlan import resolve_tx_settings
from tests.fake_cmp180 import BENCH_MODULATION, FakeCmp180, ready_for_tx
from tests.fake_dut_env import Bench

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TOOL_NAMES = ["cmp180_measure_tx", "dut_enter_ftm", "dut_tx_start", "dut_tx_stop", "show_cmp180_gui"]

pytestmark = pytest.mark.anyio


@pytest.fixture(name="anyio_backend")
def fixture_anyio_backend() -> str:
    """Run the async tests on asyncio only (the backend the server uses).

    Returns:
        str: anyio backend name.
    """
    return "asyncio"


@pytest.fixture(name="app_data", autouse=True)
def fixture_app_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point LOCALAPPDATA at a temporary folder so the tests' GUI record stays out of the user's folder.

    Args:
        tmp_path: pytest temporary folder.
        monkeypatch: Sets LOCALAPPDATA for the test.

    Returns:
        Path: The folder used as LOCALAPPDATA (not created).
    """
    app_data = tmp_path / "appdata"
    monkeypatch.setenv("LOCALAPPDATA", str(app_data))
    return app_data


@pytest.fixture(name="settings_file")
def fixture_settings_file(tmp_path: Path) -> Path:
    """Write a valid settings file.

    Args:
        tmp_path: pytest temporary folder.

    Returns:
        Path: The settings file.
    """
    config_path = tmp_path / "settings.toml"
    config_path.write_text(
        '[cmp180]\nhost = "10.0.0.5"\nmeas_connector = "1.RF2.4"\ngen_connector = "1.RF2.4"\n'
        "meas_cable_loss_db = 22.0\ngen_cable_loss_db = 22.0\n",
        encoding="utf-8",
    )
    return config_path


async def test_tool_list() -> None:
    """The server lists every tool with a description for the agent."""
    async with Client(server_module.create_server(None)) as client:
        tools = (await client.list_tools()).tools
    assert sorted(tool.name for tool in tools) == TOOL_NAMES
    assert all(tool.description for tool in tools)


async def test_show_gui_opens_browser(settings_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """show_cmp180_gui opens the Workspace URL and returns it with the square hints.

    Args:
        settings_file: Valid settings file.
        monkeypatch: Replaces webbrowser.open so no browser starts.
    """
    opened_urls: list[str] = []

    def fake_open(url: str) -> bool:
        """Record the URL instead of starting a browser.

        Args:
            url: URL the tool opens.

        Returns:
            bool: True, like a desktop session with a default browser.
        """
        opened_urls.append(url)
        return True

    monkeypatch.setattr(server_module.webbrowser, "open", fake_open)
    async with Client(server_module.create_server(settings_file)) as client:
        result = await client.call_tool("show_cmp180_gui")
    assert not result.is_error
    assert opened_urls == ["http://10.0.0.5/deviceui/workspace"]
    assert result.structured_content is not None
    assert result.structured_content["url"] == "http://10.0.0.5/deviceui/workspace"
    assert result.structured_content["browser_opened"] is True
    assert any("ARB Sequencer" in hint for hint in result.structured_content["hints"])


async def test_show_gui_without_browser(settings_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When no browser opens, the URL is still returned with a note to open it manually.

    Args:
        settings_file: Valid settings file.
        monkeypatch: Makes webbrowser.open report failure.
    """
    monkeypatch.setattr(server_module.webbrowser, "open", lambda url: False)
    async with Client(server_module.create_server(settings_file)) as client:
        result = await client.call_tool("show_cmp180_gui")
    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["browser_opened"] is False
    assert "manually" in result.structured_content["note"]


async def test_settings_error_is_tool_error(tmp_path: Path) -> None:
    """A wrong settings file comes back as a tool error the agent can read, not a crash.

    Args:
        tmp_path: pytest temporary folder.
    """
    async with Client(server_module.create_server(tmp_path / "missing.toml")) as client:
        result = await client.call_tool("show_cmp180_gui")
    assert result.is_error
    assert "Settings file not found" in result.content[0].text  # type: ignore[union-attr]


async def test_stdio_start_up(tmp_path: Path) -> None:
    """The server starts as a stdio subprocess, answers MCP and writes its log file (not stdout).

    The settings file is missing on purpose, so the tool call returns an error and no browser opens.

    Args:
        tmp_path: pytest temporary folder, used as LOCALAPPDATA for the log file.
    """
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "qcom_cmp180_mcp", "--config", str(tmp_path / "missing.toml")],
        env={"LOCALAPPDATA": str(tmp_path)},
        cwd=PROJECT_ROOT,
    )
    async with Client(parameters) as client:
        tools = (await client.list_tools()).tools
        result = await client.call_tool("show_cmp180_gui")
    assert sorted(tool.name for tool in tools) == TOOL_NAMES
    assert result.is_error
    log_files = list((tmp_path / "qcom-cmp180-mcp" / "logs").glob("server_*.log"))
    assert len(log_files) == 1
    log_text = log_files[0].read_text(encoding="utf-8")
    assert "starting" in log_text
    assert "Settings not usable yet" in log_text


@pytest.fixture(name="fake")
def fixture_fake() -> Iterator[FakeCmp180]:
    """Run a fake CMP180 ready for a TX measurement.

    Yields:
        FakeCmp180: The running fake.
    """
    with FakeCmp180() as fake:
        ready_for_tx(fake)
        yield fake


@pytest.fixture(name="fake_settings")
def fixture_fake_settings(tmp_path: Path, fake: FakeCmp180) -> Path:
    """Write a settings file that points at the fake CMP180.

    Args:
        tmp_path: pytest temporary folder.
        fake: Running fake.

    Returns:
        Path: The settings file.
    """
    config_path = tmp_path / "settings.toml"
    config_path.write_text(
        f'[cmp180]\nhost = "127.0.0.1"\nport = {fake.port}\nmeas_connector = "1.RF2.4"\ngen_connector = "1.RF2.4"\n'
        "meas_cable_loss_db = 22.0\ngen_cable_loss_db = 22.0\n",
        encoding="utf-8",
    )
    return config_path


async def test_measure_tx_tool(fake_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """cmp180_measure_tx returns the IEEE verdict, opens the GUI on the first call only, and lists the URL.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        monkeypatch: Replaces webbrowser.open so no browser starts.
    """
    opened_urls: list[str] = []

    def fake_open(url: str) -> bool:
        """Record the URL instead of starting a browser.

        Args:
            url: URL the tool opens.

        Returns:
            bool: True, like a desktop session with a default browser.
        """
        opened_urls.append(url)
        return True

    monkeypatch.setattr(server_module.webbrowser, "open", fake_open)
    arguments ={"band": "5", "channel": 157, "bandwidth_mhz": 20, "standard": "11ax", "mcs": 0}
    async with Client(server_module.create_server(fake_settings)) as client:
        first = await client.call_tool("cmp180_measure_tx", arguments)
        second = await client.call_tool("cmp180_measure_tx", arguments)
    assert not first.is_error and first.structured_content is not None
    content = first.structured_content
    assert content["verdict"] == "PASS"
    assert content["settings"]["center_frequency_mhz"] == 5785
    assert [check["item"] for check in content["checks"]] == [
        "EVM (all carriers)", "Center frequency error", "Symbol clock error"]
    assert content["signal_path"] == {"connector": "1.RF2.4", "cable_loss_db": 22.0,
                                      "note": "Powers are at the DUT: the CMP180 compensates the cable loss "
                                              "(EATTenuation)."}
    assert content["gui"]["browser_opened"] is True
    assert opened_urls == ["http://127.0.0.1/deviceui/workspace"]
    assert second.structured_content is not None
    assert second.structured_content["gui"] == {"url": "http://127.0.0.1/deviceui/workspace",
                                                "note": server_module.GUI_ALREADY_OPENED_NOTE}


async def test_measure_tx_invalid_parameters(fake_settings: Path, fake: FakeCmp180) -> None:
    """An invalid channel is refused before anything is sent to the CMP180.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        fake: Running fake (checked for traffic).
    """
    async with Client(server_module.create_server(fake_settings)) as client:
        result = await client.call_tool(
            "cmp180_measure_tx", {"band": "5", "channel": 36, "bandwidth_mhz": 80, "standard": "11ax", "mcs": 0})
    assert result.is_error
    assert "not a 80 MHz channel center" in result.content[0].text  # type: ignore[union-attr]
    assert not fake.received


async def test_measure_tx_cmp180_error_lists_gui_url(fake_settings: Path, fake: FakeCmp180) -> None:
    """A CMP180 error comes back as a tool error that still gives the GUI URL.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        fake: Running fake with the generator on.
    """
    fake.replies["SOURce:GPRF:GEN1:STATe?"] = "ON"
    async with Client(server_module.create_server(fake_settings)) as client:
        result = await client.call_tool(
            "cmp180_measure_tx", {"band": "5", "channel": 157, "bandwidth_mhz": 20, "standard": "11ax", "mcs": 0})
    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert "generator is on" in text and "http://127.0.0.1/deviceui/workspace" in text


def test_tx_result_not_judged_on_reliability() -> None:
    """A trigger timeout makes every item NOT JUDGED and explains the level ranging value."""
    reply = ",".join(["6"] + ["NCAP"] * 26)
    measurement = TxMeasurement(SignalPath("1.RF2.4", 22.0), -25.9, parse_modulation(reply))
    result = server_module.tx_result(resolve_tx_settings("5", 157, 20, "11ax", 0, None), measurement)
    assert result["verdict"] == "NOT JUDGED"
    assert all("trigger timeout" in check["note"] for check in result["checks"])
    assert "-25.9 dBm" in result["notes"][0]


def test_tx_result_sync_error_mentions_no_signal() -> None:
    """Bench: with the DUT off the CMP180 reports a sync error; the result points at the missing signal too."""
    reply = ",".join(["8"] + ["NAV"] * 26)
    measurement = TxMeasurement(SignalPath("1.RF2.4", 22.0), -24.5, parse_modulation(reply))
    result = server_module.tx_result(resolve_tx_settings("5", 157, 20, "11ax", 0, None), measurement)
    assert result["verdict"] == "NOT JUDGED"
    assert all("DUT not transmitting" in check["note"] for check in result["checks"])
    assert "-24.5 dBm" in result["notes"][0]
    assert result["measured"]["modulation"] is None


def test_tx_result_4096_qam() -> None:
    """HE MCS 12: the CMP180 code 4KQ34 matches, EVM is reported but NOT JUDGED, frequency items PASS."""
    reply = BENCH_MODULATION.replace(",BPSK12,", ",4KQ34,", 1)
    measurement = TxMeasurement(SignalPath("1.RF2.4", 22.0), 16.9, parse_modulation(reply))
    result = server_module.tx_result(resolve_tx_settings("5", 157, 20, "11ax", 12, None), measurement)
    assert result["verdict"] == "NOT JUDGED"
    assert result["settings"]["expected_modulation"] == "4KQ34"
    assert result["measured"]["modulation"] == "4KQ34"
    assert [check["verdict"] for check in result["checks"]] == ["NOT JUDGED", "PASS", "PASS"]
    assert "no EVM limit" in result["checks"][0]["note"]
    assert "sent modulation" not in result["checks"][0]["note"]


async def test_show_gui_while_measurement_runs(fake_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """show_cmp180_gui is exempt from the one-call-at-a-time guard (user 2026-11-30); another measurement is refused.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        monkeypatch: Holds the measurement until the GUI call is done and replaces webbrowser.open.
    """
    started, release = threading.Event(), threading.Event()
    real_measure = server_module.measure_wlan_tx

    def held_measure(*args: object) -> TxMeasurement:
        """Signal that the measurement runs, wait for the test, then measure on the fake.

        Args:
            *args: measure_wlan_tx arguments.

        Returns:
            TxMeasurement: The fake CMP180 measurement.
        """
        started.set()
        release.wait(10)
        return real_measure(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(server_module, "measure_wlan_tx", held_measure)
    monkeypatch.setattr(server_module.webbrowser, "open", lambda url: True)
    arguments = {"band": "5", "channel": 157, "bandwidth_mhz": 20, "standard": "11ax", "mcs": 0}
    results = {}
    async with Client(server_module.create_server(fake_settings)) as client:

        async def measure() -> None:
            """Run the held measurement."""
            results["measure"] = await client.call_tool("cmp180_measure_tx", arguments)

        async with anyio.create_task_group() as group:
            group.start_soon(measure)
            assert await anyio.to_thread.run_sync(started.wait, 10)
            gui = await client.call_tool("show_cmp180_gui")
            second = await client.call_tool("cmp180_measure_tx", arguments)
            release.set()
    assert not gui.is_error and gui.structured_content is not None
    assert gui.structured_content["url"] == "http://127.0.0.1/deviceui/workspace"
    assert second.is_error
    assert "cmp180_measure_tx is still running" in second.content[0].text  # type: ignore[union-attr]
    assert not results["measure"].is_error


def test_busy_guard_refuses_second_call() -> None:
    """While one operation holds the guard, another is refused at once with its name and time left."""
    guard = server_module.BusyGuard()
    with guard.run("cmp180_measure_tx", 20):
        with pytest.raises(ToolError, match=r"cmp180_measure_tx is still running \(at most about 20 s left\)"):
            with guard.run("cmp180_generate_burst", 5):
                pass
    with guard.run("cmp180_generate_burst", 5):
        pass


# --- DUT tools (fake QMSL, PC checks, shell and clock; tests/fake_dut_env.py) ----------------------------------------

DUT_MATCH = "192.0.2.10"  # TEST-NET address, so the DUT lock never meets a real server's lock
DUT_FILE = f"""[transport]
type = "telnet"
host = "{DUT_MATCH}"
prompt = "root@DUT:"

[ftm]
command_timeout_s = 30
commands = '''
wifi down
/usr/sbin/diag_socket_log -a 192.168.1.88 &
'''

[quts]
match = "{DUT_MATCH}"
wait_timeout_s = 120

[qmsl]
dll_id = "QCN9224"

[radio.5g]
instance = 1
rf_mode = 0
phy_id = 0
"""
HE20 = {"band": "5", "channel": 157, "bandwidth_mhz": 20, "standard": "11ax", "mcs": 0}


def hold_lock_in_thread(kind: str, identity: str, release: threading.Event) -> threading.Thread:
    """Hold a device lock from another thread, as another server process would.

    Args:
        kind: "dut" or "cmp180".
        identity: Device identity.
        release: Set it to release the lock.

    Returns:
        threading.Thread: The thread; the lock is held when this returns.
    """
    held = threading.Event()

    def run() -> None:
        """Hold the lock until released."""
        with locks.hold(kind, identity, kind):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert held.wait(10)
    return thread


@pytest.fixture(name="dut_bench")
def fixture_dut_bench(monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Install the DUT fakes and make the tools load the fake QMSL.

    Args:
        monkeypatch: pytest monkeypatch.

    Returns:
        Bench: The fakes; the bench DUT is listed by QUTS (description with DUT_MATCH).
    """
    bench = Bench(monkeypatch)
    bench.library.devices = [QutsDevice(7, 3, f"2500->::ffff:{DUT_MATCH}[::ffff:192.168.1.88:2500]")]
    monkeypatch.setattr(server_module, "load_qmsl", lambda path: bench.qmsl)
    return bench


@pytest.fixture(name="dut_settings")
def fixture_dut_settings(tmp_path: Path, fake: FakeCmp180) -> Path:
    """Write a settings file with the fake CMP180 and a DUT file next to it.

    Args:
        tmp_path: pytest temporary folder.
        fake: Running fake CMP180.

    Returns:
        Path: The settings file.
    """
    (tmp_path / "dut.toml").write_text(DUT_FILE, encoding="utf-8")
    config_path = tmp_path / "settings.toml"
    config_path.write_text(
        f'[cmp180]\nhost = "127.0.0.1"\nport = {fake.port}\nmeas_connector = "1.RF2.4"\ngen_connector = "1.RF2.4"\n'
        'meas_cable_loss_db = 22.0\ngen_cable_loss_db = 22.0\n\n[dut]\nconfig = "dut.toml"\n\n'
        '[qmsl]\ndll_path = "QMSL_MSVC10R.dll"\n',
        encoding="utf-8",
    )
    return config_path


async def test_dut_tools_flow(dut_settings: Path, dut_bench: Bench) -> None:
    """dut_enter_ftm (DUT listed -> readiness) -> dut_tx_start -> repeated start refused -> dut_tx_stop.

    Args:
        dut_settings: Settings file with a DUT file.
        dut_bench: DUT fakes.
    """
    async with Client(server_module.create_server(dut_settings)) as client:
        ready = await client.call_tool("dut_enter_ftm")
        started = await client.call_tool("dut_tx_start", {**HE20, "tx_power_dbm": 15})
        again = await client.call_tool("dut_tx_start", {**HE20, "tx_power_dbm": 12})
        stopped = await client.call_tool("dut_tx_stop")
    assert ready.structured_content is not None and ready.structured_content["status"] == "ready"
    assert ready.structured_content["pc_checks"]["quts_service"] == "running"
    assert started.structured_content is not None and not started.is_error
    assert started.structured_content["radio"]["instance"] == 1
    assert started.structured_content["dut_state"]["tx"]["state"] == "on"
    assert again.is_error and "already transmitting" in again.content[0].text  # type: ignore[union-attr]
    assert stopped.structured_content is not None and stopped.structured_content["stopped"] is True
    assert stopped.structured_content["dut_state"]["tx"]["state"] == "off"
    assert dut_bench.shell.opened == 0


async def test_dut_tx_start_after_server_start(dut_settings: Path, dut_bench: Bench) -> None:
    """A new server knows nothing about the DUT TX: start is refused until the user stops TX.

    Args:
        dut_settings: Settings file with a DUT file.
        dut_bench: DUT fakes.
    """
    async with Client(server_module.create_server(dut_settings)) as client:
        result = await client.call_tool("dut_tx_start", {**HE20, "tx_power_dbm": 15})
    assert result.is_error and "TX state is unknown" in result.content[0].text  # type: ignore[union-attr]
    assert not dut_bench.library.tlvs


async def test_dut_tx_start_invalid_channel(dut_settings: Path, dut_bench: Bench) -> None:
    """RF settings are checked like cmp180_measure_tx before the DUT is touched.

    Args:
        dut_settings: Settings file with a DUT file.
        dut_bench: DUT fakes.
    """
    async with Client(server_module.create_server(dut_settings)) as client:
        result = await client.call_tool("dut_tx_start", {**HE20, "channel": 36, "bandwidth_mhz": 80,
                                                         "tx_power_dbm": 15})
    assert result.is_error and "not a 80 MHz channel center" in result.content[0].text  # type: ignore[union-attr]
    assert dut_bench.library.list_calls == 0


async def test_dut_tool_without_dut_file(settings_file: Path, dut_bench: Bench) -> None:
    """Without [dut] in the settings the DUT tools say how to add it.

    Args:
        settings_file: Settings file without [dut].
        dut_bench: DUT fakes.
    """
    async with Client(server_module.create_server(settings_file)) as client:
        result = await client.call_tool("dut_enter_ftm")
    assert result.is_error and "No DUT file is set" in result.content[0].text  # type: ignore[union-attr]
    assert dut_bench.library.list_calls == 0


async def test_dut_enter_ftm_pc_check_error(dut_settings: Path, dut_bench: Bench) -> None:
    """A failed PC check comes back as a tool error that says how to fix it.

    Args:
        dut_settings: Settings file with a DUT file.
        dut_bench: DUT fakes.
    """
    dut_bench.pc.listening = [False]
    async with Client(server_module.create_server(dut_settings)) as client:
        result = await client.call_tool("dut_enter_ftm")
    assert result.is_error and "not listening on TCP port 2500" in result.content[0].text  # type: ignore[union-attr]


async def test_dut_lock_held_by_another_server(dut_settings: Path, dut_bench: Bench) -> None:
    """When another server process holds the DUT lock, the call is refused at once and nothing is sent.

    Args:
        dut_settings: Settings file with a DUT file.
        dut_bench: DUT fakes.
    """
    release = threading.Event()
    thread = hold_lock_in_thread("dut", DUT_MATCH, release)
    try:
        async with Client(server_module.create_server(dut_settings)) as client:
            result = await client.call_tool("dut_tx_stop")
    finally:
        release.set()
        thread.join(10)
    assert result.is_error
    assert f"is using the DUT {DUT_MATCH} right now" in result.content[0].text  # type: ignore[union-attr]
    assert dut_bench.library.list_calls == 0


async def test_measure_tx_lock_held_by_another_server(fake_settings: Path, fake: FakeCmp180) -> None:
    """cmp180_measure_tx takes the CMP180 lock: held elsewhere, the call is refused before any SCPI traffic.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        fake: Running fake CMP180.
    """
    release = threading.Event()
    thread = hold_lock_in_thread("cmp180", f"127.0.0.1:{fake.port}", release)
    try:
        async with Client(server_module.create_server(fake_settings)) as client:
            result = await client.call_tool("cmp180_measure_tx", HE20)
    finally:
        release.set()
        thread.join(10)
    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert f"is using the CMP180 127.0.0.1:{fake.port} right now" in text
    assert "http://127.0.0.1/deviceui/workspace" in text and not fake.received


async def test_measure_tx_reports_dut_state(dut_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With a DUT file set, the measurement result carries the DUT state (DESIGN §7.2).

    Args:
        dut_settings: Settings file with the fake CMP180 and a DUT file.
        monkeypatch: Replaces webbrowser.open so no browser starts.
    """
    monkeypatch.setattr(server_module.webbrowser, "open", lambda url: True)
    async with Client(server_module.create_server(dut_settings)) as client:
        result = await client.call_tool("cmp180_measure_tx", HE20)
    assert result.structured_content is not None and not result.is_error
    assert result.structured_content["dut_state"]["tx"]["state"] == "unknown"


def record_browser(monkeypatch: pytest.MonkeyPatch, opens: bool = True) -> list[str]:
    """Replace webbrowser.open with a recorder so no browser starts.

    Args:
        monkeypatch: Replaces webbrowser.open.
        opens: What the fake browser reports (False: no desktop session).

    Returns:
        list[str]: URLs the server asked the browser to open, in order.
    """
    opened_urls: list[str] = []

    def fake_open(url: str) -> bool:
        """Record the URL.

        Args:
            url: URL the server opens.

        Returns:
            bool: The configured outcome.
        """
        opened_urls.append(url)
        return opens

    monkeypatch.setattr(server_module.webbrowser, "open", fake_open)
    return opened_urls


async def test_measure_tx_gui_opens_once_across_servers(fake_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new server (bench: one process per measurement) does not open the GUI again on the same Windows start.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        monkeypatch: Replaces webbrowser.open.
    """
    opened_urls = record_browser(monkeypatch)
    results = []
    for _ in range(3):
        async with Client(server_module.create_server(fake_settings)) as client:
            results.append(await client.call_tool("cmp180_measure_tx", HE20))
    assert opened_urls == ["http://127.0.0.1/deviceui/workspace"]
    assert all(not result.is_error and result.structured_content is not None for result in results)
    assert [result.structured_content["gui"].get("note") for result in results] == [
        "Opened in the default browser.", server_module.GUI_ALREADY_OPENED_NOTE,
        server_module.GUI_ALREADY_OPENED_NOTE]


async def test_measure_tx_gui_opens_again_after_restart(fake_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After Windows starts again the browser is gone, so the first measurement opens the GUI again.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        monkeypatch: Replaces webbrowser.open and the boot time.
    """
    opened_urls = record_browser(monkeypatch)
    for boot in (1_000_000.0, 1_000_050.0, 1_090_000.0):  # start, same start after a clock adjustment, restart
        monkeypatch.setattr(server_module, "boot_time", lambda boot=boot: boot)
        async with Client(server_module.create_server(fake_settings)) as client:
            await client.call_tool("cmp180_measure_tx", HE20)
    assert opened_urls == ["http://127.0.0.1/deviceui/workspace"] * 2
    assert server_module.gui_records_this_boot() == {"http://127.0.0.1/deviceui/workspace": 1_090_000.0}


async def test_measure_tx_gui_retried_when_browser_fails(fake_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A browser that did not open is not noted, so the next measurement tries again.

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        monkeypatch: Replaces webbrowser.open.
    """
    failed_urls = record_browser(monkeypatch, opens=False)
    async with Client(server_module.create_server(fake_settings)) as client:
        first = await client.call_tool("cmp180_measure_tx", HE20)
    assert first.structured_content is not None and first.structured_content["gui"]["browser_opened"] is False
    assert failed_urls == ["http://127.0.0.1/deviceui/workspace"]
    opened_urls = record_browser(monkeypatch)
    async with Client(server_module.create_server(fake_settings)) as client:
        second = await client.call_tool("cmp180_measure_tx", HE20)
    assert second.structured_content is not None and second.structured_content["gui"]["browser_opened"] is True
    assert opened_urls == ["http://127.0.0.1/deviceui/workspace"]


async def test_show_gui_reopens_after_measurement(fake_settings: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """show_cmp180_gui opens the GUI although a measurement opened it before (the user closed the tab).

    Args:
        fake_settings: Settings file pointing at the fake CMP180.
        monkeypatch: Replaces webbrowser.open.
    """
    opened_urls = record_browser(monkeypatch)
    async with Client(server_module.create_server(fake_settings)) as client:
        await client.call_tool("cmp180_measure_tx", HE20)
    async with Client(server_module.create_server(fake_settings)) as client:
        shown = await client.call_tool("show_cmp180_gui")
        await client.call_tool("cmp180_measure_tx", HE20)
    assert shown.structured_content is not None and shown.structured_content["browser_opened"] is True
    assert opened_urls == ["http://127.0.0.1/deviceui/workspace"] * 2


def test_gui_record_per_instrument(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each CMP180 has its own entry: opening one GUI does not count for another instrument.

    Args:
        monkeypatch: Replaces webbrowser.open.
    """
    opened_urls = record_browser(monkeypatch)
    server_module.open_gui("http://10.0.0.5/deviceui/workspace")
    assert server_module.gui_opened_this_boot("http://10.0.0.5/deviceui/workspace")
    assert not server_module.gui_opened_this_boot("http://10.0.0.6/deviceui/workspace")
    server_module.open_gui("http://10.0.0.6/deviceui/workspace")
    assert sorted(server_module.gui_records_this_boot()) == ["http://10.0.0.5/deviceui/workspace",
                                                            "http://10.0.0.6/deviceui/workspace"]
    assert len(opened_urls) == 2


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", '{"http://10.0.0.5/deviceui/workspace": "yes"}'])
def test_gui_record_damaged(content: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A damaged record counts as "not opened" and is replaced by a valid one when the GUI opens.

    Args:
        content: Damaged file content.
        monkeypatch: Replaces webbrowser.open.
    """
    record_browser(monkeypatch)
    path = server_module.gui_record_path()
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    assert not server_module.gui_opened_this_boot("http://10.0.0.5/deviceui/workspace")
    server_module.open_gui("http://10.0.0.5/deviceui/workspace")
    assert server_module.gui_opened_this_boot("http://10.0.0.5/deviceui/workspace")
    assert [item.name for item in path.parent.iterdir()] == ["gui_opened.json"]


def test_gui_record_write_error_is_not_fatal(monkeypatch: pytest.MonkeyPatch, app_data: Path) -> None:
    """When the record cannot be written, the GUI result is still returned (it opens again next time).

    Args:
        monkeypatch: Replaces webbrowser.open.
        app_data: Folder used as LOCALAPPDATA; a file is put where the server folder belongs.
    """
    record_browser(monkeypatch)
    app_data.mkdir()
    (app_data / "qcom-cmp180-mcp").write_text("not a folder", encoding="utf-8")
    result = server_module.open_gui("http://10.0.0.5/deviceui/workspace")
    assert result["browser_opened"] is True
    assert not server_module.gui_opened_this_boot("http://10.0.0.5/deviceui/workspace")


def test_boot_time_is_stable() -> None:
    """The boot time lies in the past and two readings agree within the same-start tolerance."""
    first = server_module.boot_time()
    second = server_module.boot_time()
    assert first < server_module.time.time()
    assert abs(first - second) < server_module.SAME_BOOT_TOLERANCE_S
