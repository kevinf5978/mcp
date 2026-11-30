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

from qcom_cmp180_mcp import server as server_module
from qcom_cmp180_mcp.cmp180 import SignalPath, TxMeasurement, parse_modulation
from qcom_cmp180_mcp.wlan import resolve_tx_settings
from tests.fake_cmp180 import BENCH_MODULATION, FakeCmp180, ready_for_tx

PROJECT_ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.anyio


@pytest.fixture(name="anyio_backend")
def fixture_anyio_backend() -> str:
    """Run the async tests on asyncio only (the backend the server uses).

    Returns:
        str: anyio backend name.
    """
    return "asyncio"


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
    """The server lists show_cmp180_gui with a description for the agent."""
    async with Client(server_module.create_server(None)) as client:
        tools = (await client.list_tools()).tools
    assert sorted(tool.name for tool in tools) == ["cmp180_measure_tx", "show_cmp180_gui"]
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
    assert sorted(tool.name for tool in tools) == ["cmp180_measure_tx", "show_cmp180_gui"]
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
    assert second.structured_content["gui"] == {"url": "http://127.0.0.1/deviceui/workspace"}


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
