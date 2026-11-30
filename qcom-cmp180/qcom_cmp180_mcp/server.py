"""MCP stdio server: tool registration, logging and the command-line entry point.

stdout carries the MCP protocol, so logs go to a file (and stderr, which agents keep in their MCP logs).
"""

import argparse
import logging
import os
import tempfile
import threading
import time
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from qcom_cmp180_mcp import __version__
from qcom_cmp180_mcp.cmp180 import (MEASURE_TX_MAX_S, RELIABILITY_MEANINGS, ScpiClient, ScpiError, TxMeasurement,
                                    measure_wlan_tx)
from qcom_cmp180_mcp.config import ConfigError, Settings, load_settings
from qcom_cmp180_mcp.wlan import (MIN_DATA_SYMBOLS, Check, TxSettings, judge_tx, overall_verdict,
                                  resolve_tx_settings)

logger = logging.getLogger(__name__)

SERVER_NAME = "qcom-cmp180-mcp"
SHOW_GUI_DESCRIPTION = (
    "Open the R&S CMP180 web GUI (Workspace page) in the default browser of this computer and return its URL. "
    "Use it when the user wants to see the instrument. Squares added in the GUI are stored per browser; "
    "the result explains which squares show the TX measurement and the RX generator."
)
GUI_HINTS = [
    "TX measurement: Squares > WLAN > WLAN TX Meas 1 MEV > check TX Measurement.",
    "RX generator: Squares > GPRF > GPRF Gen 1 > check ARB Sequencer (finite bursts, shows the repetition count) "
    "and Generator (continuous playback, shows the ARB file).",
    "Squares are stored in the browser that added them; a new browser or profile starts with an empty Workspace.",
]
MEASURE_TX_DESCRIPTION = (
    "Measure the WLAN signal the DUT is transmitting now with the R&S CMP180 and judge it against "
    "IEEE 802.11-2024: EVM (limit by modulation and coding rate), center frequency error and symbol clock error "
    "(ppm). Burst and peak power are reported, not judged; all powers are at the DUT (cable loss compensated). "
    "The DUT must already transmit continuously with exactly these settings: this tool does not control the DUT. "
    "One spatial stream; 11a/11g take rate_mbps, 11n/11ac/11ax (HE SU) take mcs. 11ax MCS 12/13 (4096-QAM) is a "
    "vendor extension outside IEEE 802.11-2024 (HE MCS 0-11): its EVM is reported but not judged, so the overall "
    "verdict is at best NOT JUDGED; frequency and symbol clock errors are judged. channel is the IEEE channel "
    "number of the channel center (5 GHz 40 MHz: 38, 46, ...; 80 MHz: 42, 58, 106, 122, 138, 155, 171). "
    "Takes about 2-20 s; other calls are refused while it runs. Settings changed in the CMP180 web GUI during "
    "the measurement change the instrument. The first CMP180 call opens the CMP180 web GUI."
)


class BusyGuard:  # pylint: disable=too-few-public-methods  # one context-manager method by design
    """Run one DUT / instrument operation at a time and refuse a second one at once (DESIGN §4).

    The MCP SDK runs tool calls concurrently in worker threads, so the server has to do this itself.
    A refused call is not queued: waiting could push it past the agent tool timeout.
    """

    def __init__(self) -> None:
        """Start idle."""
        self._lock = threading.Lock()
        self._operation = ""
        self._ends_at = 0.0

    @contextmanager
    def run(self, operation: str, max_duration_s: float) -> Iterator[None]:
        """Hold the guard while the block runs.

        Args:
            operation: Tool name shown to a refused caller.
            max_duration_s: Longest expected duration, for the "s left" estimate.

        Yields:
            None: The block runs while the guard is held.

        Raises:
            ToolError: Another operation is running; the message names it and the time left.
        """
        if not self._lock.acquire(blocking=False):
            left = max(0.0, self._ends_at - time.monotonic())
            raise ToolError(
                f"{self._operation} is still running (at most about {left:.0f} s left). This call was not "
                "executed; call it again after that finishes."
            )
        self._operation, self._ends_at = operation, time.monotonic() + max_duration_s
        try:
            yield
        finally:
            self._lock.release()


class GuiResult(TypedDict):
    """Result of show_cmp180_gui.

    Attributes:
        url: CMP180 web GUI Workspace URL.
        browser_opened: True when the default browser accepted the URL.
        note: What to do next (open the URL manually when the browser did not open).
        hints: Where to find the squares for the TX measurement and the RX generator.
    """

    url: str
    browser_opened: bool
    note: str
    hints: list[str]


def gui_url(settings: Settings) -> str:
    """Return the CMP180 web GUI Workspace URL.

    Args:
        settings: Checked settings (uses cmp180_host).

    Returns:
        str: `http://<host>/deviceui/workspace` (path seen on CMP180 FW 2026.40.0.96, DESIGN §12).
    """
    return f"http://{settings.cmp180_host}/deviceui/workspace"


def open_gui(url: str) -> GuiResult:
    """Open the CMP180 web GUI in the default browser.

    Args:
        url: Workspace URL.

    Returns:
        GuiResult: URL, whether the browser opened, a note and the square hints.

    Depends on: webbrowser (standard library); the GUI needs no login (DESIGN §12).
    """
    try:
        opened = webbrowser.open(url)
    except webbrowser.Error as error:
        logger.warning("Opening %s in the browser failed: %s", url, error)
        opened = False
    note = "Opened in the default browser." if opened else (
        "Could not open a browser on this computer (for example no desktop session); open the URL manually."
    )
    logger.info("CMP180 web GUI %s, browser_opened=%s", url, opened)
    return GuiResult(url=url, browser_opened=opened, note=note, hints=GUI_HINTS)


def tx_result(settings: TxSettings, measurement: TxMeasurement) -> dict[str, Any]:
    """Judge a TX measurement and build the tool result.

    A reliability indicator other than 0 means the CMP180 values are not trustworthy: every item is NOT JUDGED.

    Args:
        settings: Checked TX settings.
        measurement: CMP180 measurement.

    Returns:
        dict[str, Any]: verdict, settings, measured values, checks, signal path, expected power and notes.
    """
    result = measurement.result
    meaning = RELIABILITY_MEANINGS.get(result.reliability, "see 'Reliability indicator values' in the CMP180 manual")
    checks = judge_tx(settings, result.modulation, result.evm_all_db, result.freq_error_hz, result.clock_error_ppm)
    if result.reliability != 0:
        checks = [Check(check.item, check.value, check.unit, check.limit, "NOT JUDGED", check.reference,
                        f"CMP180 reliability {result.reliability}: {meaning}.") for check in checks]
    notes = []
    if result.reliability in (4, 6, 8):
        notes.append(f"Level ranging set the expected power to {measurement.expected_power_dbm:.1f} dBm; a value near "
                     "the noise floor means no DUT signal reached the CMP180.")
    if result.payload_symbols is not None and result.payload_symbols < MIN_DATA_SYMBOLS:
        notes.append(f"IEEE asks for at least {MIN_DATA_SYMBOLS} data symbols per PPDU; the DUT sent "
                     f"{result.payload_symbols}. Use a longer packet for a valid EVM test.")
    if settings.modulation.startswith("1KQ"):
        notes.append("1024-QAM: the -35 dB limit applies with amplitude drift compensation disabled in the test "
                     "equipment (IEEE 802.11-2024 27.3.21.4.3); this CMP180 setting is not checked.")
    rate = {"mcs": settings.mcs} if settings.mcs is not None else {"rate_mbps": settings.rate_mbps}
    return {
        "verdict": overall_verdict(checks),
        "settings": {"band_ghz": settings.band, "channel": settings.channel, "bandwidth_mhz": settings.bandwidth_mhz,
                     "standard": settings.standard, **rate, "nss": 1,
                     "center_frequency_mhz": settings.center_frequency_mhz,
                     "expected_modulation": settings.modulation},
        "measured": {"reliability": result.reliability, "reliability_meaning": meaning,
                     "modulation": result.modulation, "mcs_index": result.mcs_index,
                     "guard_interval": result.guard_interval, "payload_symbols": result.payload_symbols,
                     "burst_power_dbm": result.burst_power_dbm, "peak_power_dbm": result.peak_power_dbm,
                     "evm_all_db": result.evm_all_db, "evm_data_db": result.evm_data_db,
                     "evm_pilot_db": result.evm_pilot_db, "freq_error_hz": result.freq_error_hz,
                     "clock_error_ppm": result.clock_error_ppm},
        "checks": [asdict(check) for check in checks],
        "signal_path": {"connector": measurement.path.connector,
                        "cable_loss_db": measurement.path.cable_loss_db,
                        "note": "Powers are at the DUT: the CMP180 compensates the cable loss (EATTenuation)."},
        "expected_nominal_power_dbm": measurement.expected_power_dbm,
        "notes": notes,
    }


def create_server(config_path: Path | None) -> MCPServer:
    """Build the MCP server and register its tools.

    Args:
        config_path: Settings file from `--config`, read again on every tool call; None when not given.

    Returns:
        MCPServer: Server ready for `run()` (stdio).

    Depends on: mcp (MCPServer, ToolError), qcom_cmp180_mcp.config.
    """
    server = MCPServer(name=SERVER_NAME, version=__version__)

    def settings_or_tool_error() -> Settings:
        """Load the settings, turning a ConfigError into a ToolError the agent can show to the user.

        Returns:
            Settings: The checked settings.

        Raises:
            ToolError: The settings file is missing or wrong (message says how to fix it).
        """
        try:
            return load_settings(config_path)
        except ConfigError as error:
            raise ToolError(str(error)) from error

    guard = BusyGuard()
    gui_shown = threading.Event()

    @server.tool(description=SHOW_GUI_DESCRIPTION)
    def show_cmp180_gui() -> GuiResult:
        """Open the CMP180 web GUI in the default browser (not blocked by a running operation).

        Returns:
            GuiResult: URL, whether the browser opened, a note and the square hints.

        Raises:
            ToolError: The settings file is missing or wrong.
        """
        gui_shown.set()
        return open_gui(gui_url(settings_or_tool_error()))

    @server.tool(description=MEASURE_TX_DESCRIPTION)
    def cmp180_measure_tx(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # tool inputs
        band: Annotated[Literal["2.4", "5", "6"], Field(description="Band in GHz.")],
        channel: Annotated[int, Field(description="IEEE channel number of the channel center.")],
        bandwidth_mhz: Annotated[Literal[20, 40, 80, 160], Field(description="Channel bandwidth in MHz.")],
        standard: Annotated[Literal["11a", "11g", "11n", "11ac", "11ax"],
                            Field(description="11a (5 GHz) / 11g (2.4 GHz) OFDM, 11n HT, 11ac VHT, 11ax HE SU.")],
        mcs: Annotated[int | None, Field(
            description="11n 0-7, 11ac 0-9, 11ax 0-13 (12/13 = 4096-QAM, EVM not judged); empty for 11a/11g.")] = None,
        rate_mbps: Annotated[float | None, Field(
            description="11a/11g: 6, 9, 12, 18, 24, 36, 48 or 54; empty for the others.")] = None,
    ) -> dict[str, Any]:
        """Measure the DUT TX on the CMP180 and judge it against IEEE 802.11-2024.

        Args:
            band: "2.4", "5" or "6" (GHz).
            channel: IEEE channel number of the channel center.
            bandwidth_mhz: 20, 40, 80 or 160.
            standard: "11a", "11g", "11n", "11ac" or "11ax".
            mcs: MCS for 11n / 11ac / 11ax.
            rate_mbps: Data rate for 11a / 11g.

        Returns:
            dict[str, Any]: tx_result() plus "gui" (URL; the browser opens on the first CMP180 call).

        Raises:
            ToolError: Wrong settings file or parameters, another operation running, or a CMP180 error.

        Depends on: qcom_cmp180_mcp.wlan (checks, limits), qcom_cmp180_mcp.cmp180 (SCPI).
        """
        settings = settings_or_tool_error()
        url = gui_url(settings)
        try:
            tx_settings = resolve_tx_settings(band, channel, bandwidth_mhz, standard, mcs, rate_mbps)
        except ValueError as error:
            raise ToolError(str(error)) from error
        with guard.run("cmp180_measure_tx", MEASURE_TX_MAX_S):
            try:
                with ScpiClient(settings.cmp180_host, settings.cmp180_port) as client:
                    measurement = measure_wlan_tx(client, tx_settings, settings.meas_connector,
                                                  settings.meas_cable_loss_db)
            except ScpiError as error:
                raise ToolError(f"{error} CMP180 web GUI: {url}") from error
        result = tx_result(tx_settings, measurement)
        logger.info("cmp180_measure_tx %s -> %s", tx_settings, result["verdict"])
        if gui_shown.is_set():
            result["gui"] = {"url": url}
        else:
            gui_shown.set()
            result["gui"] = open_gui(url)
        return result

    return server


def log_file_path() -> Path:
    """Return today's log file path, creating its folder.

    Returns:
        Path: `%LOCALAPPDATA%\\qcom-cmp180-mcp\\logs\\server_YYYYMMDD.log`; the temp folder is used when the
        agent starts the server without LOCALAPPDATA.
    """
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    log_dir = Path(base) / SERVER_NAME / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"server_{date.today():%Y%m%d}.log"


def setup_logging(log_path: Path) -> None:
    """Send logs to the log file and stderr; never to stdout (MCP protocol channel).

    Args:
        log_path: Log file; several server processes may append to the same file (lines carry the PID).

    Depends on: must run before MCPServer() so its logging.basicConfig call does not add its own handler.
    """
    log_format = logging.Formatter("%(asctime)s pid=%(process)d %(levelname)s %(name)s: %(message)s")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    stderr_handler = logging.StreamHandler()
    for handler in (file_handler, stderr_handler):
        handler.setFormatter(log_format)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, stderr_handler], force=True)


def main(argv: list[str] | None = None) -> None:
    """Parse the command line, set up logging and serve MCP over stdio until the agent closes stdin.

    A missing or wrong settings file does not stop the server: each tool call returns the error,
    so the agent can tell the user how to fix it.

    Args:
        argv: Arguments without the program name; None reads sys.argv.
    """
    parser = argparse.ArgumentParser(prog=SERVER_NAME, description="MCP server for Qualcomm DUT + R&S CMP180 tests.")
    parser.add_argument("--config", type=Path, help="Settings file (TOML).")
    args = parser.parse_args(argv)
    log_path = log_file_path()
    setup_logging(log_path)
    logger.info("%s %s starting; settings file: %s; log: %s", SERVER_NAME, __version__, args.config, log_path)
    try:
        load_settings(args.config)
    except ConfigError as error:
        logger.warning("Settings not usable yet (tool calls will report it): %s", error)
    create_server(args.config).run()
    logger.info("%s stopped", SERVER_NAME)
