"""MCP stdio server: tool registration, logging and the command-line entry point.

stdout carries the MCP protocol, so logs go to a file (and stderr, which agents keep in their MCP logs).
"""

import argparse
import ctypes
import json
import logging
import os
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

from qcom_cmp180_mcp import SERVER_NAME, __version__, data_dir, locks
from qcom_cmp180_mcp.cmp180 import (MEASURE_TX_MAX_S, RELIABILITY_MEANINGS, ScpiClient, ScpiError, TxMeasurement,
                                    measure_wlan_tx)
from qcom_cmp180_mcp.config import ConfigError, DutConfig, Settings, load_dut_config, load_settings
from qcom_cmp180_mcp.dut import DUT_TX_MAX_S, ENTER_FTM_MAX_S, DutError, DutState, enter_ftm, tx_start, tx_stop
from qcom_cmp180_mcp.locks import LockError
from qcom_cmp180_mcp.pc import PcError
from qcom_cmp180_mcp.qmsl import QmslError, load_qmsl
from qcom_cmp180_mcp.shell import ShellError
from qcom_cmp180_mcp.wlan import (MIN_DATA_SYMBOLS, Check, TxSettings, judge_tx, overall_verdict,
                                  resolve_tx_settings)

logger = logging.getLogger(__name__)

SHOW_GUI_DESCRIPTION = (
    "Open the R&S CMP180 web GUI (Workspace page) in the default browser of this computer and return its URL. "
    "Use it when the user wants to see the instrument. Squares added in the GUI are stored per browser; "
    "the result explains which squares show the TX measurement and the RX generator. It always opens a new tab, "
    "also when the GUI was opened before (for example after the user closed it)."
)
GUI_ALREADY_OPENED_NOTE = (
    "The CMP180 web GUI of this instrument was already opened since this computer started, so it was not opened "
    "again. If the user closed it, call show_cmp180_gui to open it again."
)
# Two boot-time computations of one Windows start differ by clock adjustments (NTP) only.
SAME_BOOT_TOLERANCE_S = 120.0

_KERNEL32 = ctypes.WinDLL("kernel32")
_KERNEL32.GetTickCount64.argtypes = []
_KERNEL32.GetTickCount64.restype = ctypes.c_ulonglong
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
    "the measurement change the instrument. The first measurement on an instrument after this computer starts "
    "opens its CMP180 web GUI, once (also when the server restarts in between); show_cmp180_gui opens it again."
)
ENTER_FTM_DESCRIPTION = (
    "Prepare the Qualcomm DUT for testing: put it into FTM (factory test mode) and wait until QUTS lists it. Call it "
    "when the user wants to prepare the DUT or start testing, before dut_tx_start. It first checks this PC: QUTS "
    "service running, QUTS Status app open (opened if needed), QUTS listening on TCP port 2500. If QUTS already lists "
    "the DUT, the FTM commands are NOT sent again; instead the DUT must accept TX off on every radio of the DUT file "
    "(skipped while this server has the DUT transmitting, because TX off would stop it). Otherwise the FTM commands "
    "of the DUT file are sent over its telnet / ssh / adb connection, then the tool waits for QUTS to list the DUT. "
    "One call takes at most about 45 s and never resends by itself: status 'waiting' means the commands were sent "
    "and the DUT is not listed yet; call dut_enter_ftm again without resend to keep waiting. resend=true sends the "
    "FTM commands again even if QUTS lists the DUT or they were sent before: it reloads the WLAN driver and restarts "
    "diag_socket_log / ftm, which duplicates those programs if the DUT is already in FTM. Ask the user before "
    "using resend=true. Result: status (ready, not_ready, waiting, not_listed, commands_incomplete), message with the "
    "next step, QUTS device, per-line command output, readiness check, PC checks, diagnostics when the DUT is not "
    "listed, and the DUT state. Other calls are refused while it runs."
)
TX_START_DESCRIPTION = (
    "Start continuous WLAN transmission on the Qualcomm DUT (QMSL TLV2, the parameter set QRCT sends with TX power "
    "control TxPowerForce_CLPC). Call dut_enter_ftm first. The radio (instance, rf_mode, phy_id; returned) comes "
    "from the DUT file section of the channel's band: [radio.2g], [radio.5g] or [radio.6g]. One spatial stream; "
    "11a/11g take rate_mbps, 11n/11ac/11ax (HE SU) take mcs (11ax 0-13; 12/13 = 4096-QAM). Fixed settings, listed "
    "in the result: chain 0, PN9 data, 2048-byte packets, LDPC for 11ax and BCC for the others, long GI 0.8 us for "
    "11a/11n/11ac. channel is the IEEE channel number of the channel center. Refused while the DUT TX state is "
    "unknown (after the server starts or after a failed DUT command): then ask the user whether to stop TX "
    "(dut_tx_stop) first. Refused while the DUT already transmits: stop first to change settings. The DUT keeps "
    "transmitting until dut_tx_stop, also after the conversation or the agent ends. Measure with cmp180_measure_tx "
    "using the same band, channel, bandwidth_mhz, standard and mcs / rate_mbps."
)
TX_STOP_DESCRIPTION = (
    "Stop DUT transmission: sends TX off to every radio in the DUT file. Allowed in any state, also when the TX "
    "state is unknown. Stop only when the user asks (a failed measurement is no reason to stop). If a radio does not "
    "accept TX off, the call returns an error and the TX state becomes unknown; it is never reported as stopped "
    "from the server's memory. Result: per-radio outcome and the DUT state."
)
DUT_ERRORS = (ConfigError, DutError, LockError, PcError, QmslError, ShellError)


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


def boot_time() -> float:
    """Return when Windows started, as a time.time() value (same within SAME_BOOT_TOLERANCE_S for one start).

    Returns:
        float: Seconds since the epoch.

    Depends on: kernel32 GetTickCount64 (milliseconds since start, sleep and hibernation included).
    """
    uptime_ms: int = _KERNEL32.GetTickCount64()
    return time.time() - uptime_ms / 1000


def gui_record_path() -> Path:
    """Return the file where the server notes which CMP180 web GUIs it opened since this computer started.

    Returns:
        Path: `<data_dir>/gui_opened.json`, shared by every server process of this Windows user.
    """
    return data_dir() / "gui_opened.json"


def gui_records_this_boot() -> dict[str, float]:
    """Read the GUI record and keep the entries written since this computer started.

    A missing, unreadable or damaged file counts as empty (the GUI just opens once more).

    Returns:
        dict[str, float]: Workspace URL -> boot time noted when it was opened.
    """
    path = gui_record_path()
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning("Cannot read %s (%s); the CMP180 web GUI counts as not opened", path, error)
        return {}
    if not isinstance(records, dict):
        logger.warning("Ignoring %s: not a JSON object", path)
        return {}
    now_boot = boot_time()
    return {url: opened_boot for url, opened_boot in records.items()
            if isinstance(opened_boot, (int, float)) and abs(opened_boot - now_boot) < SAME_BOOT_TOLERANCE_S}


def gui_opened_this_boot(url: str) -> bool:
    """Tell whether a server process already opened this CMP180 web GUI since this computer started.

    Args:
        url: Workspace URL (one per instrument).

    Returns:
        bool: True when the record lists the URL for this start of Windows.
    """
    return url in gui_records_this_boot()


def record_gui_opened(url: str) -> None:
    """Note that the GUI was opened; entries of earlier starts of Windows are dropped.

    A write error is logged only: the GUI then opens again on the next measurement.

    Args:
        url: Workspace URL that the browser opened.
    """
    path = gui_record_path()
    records = gui_records_this_boot()
    records[url] = boot_time()
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(json.dumps(records, indent=1), encoding="utf-8")
        os.replace(temp_path, path)  # readers never see a half-written file
    except OSError as error:
        logger.warning("Cannot write %s (%s); the CMP180 web GUI will open again on the next measurement",
                       path, error)
        temp_path.unlink(missing_ok=True)


def open_gui(url: str) -> GuiResult:
    """Open the CMP180 web GUI in the default browser and note it when the browser opened.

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
    if opened:
        record_gui_opened(url)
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


def create_server(config_path: Path | None) -> MCPServer:  # pylint: disable=too-many-statements  # nested tools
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
    dut_states: dict[str, DutState] = {}

    def dut_context() -> tuple[Settings, DutConfig, DutState]:
        """Load the settings and the DUT file, and return this server's state of that DUT.

        Returns:
            tuple[Settings, DutConfig, DutState]: Settings, DUT file and the DUT state (keyed by the QUTS match).

        Raises:
            ToolError: The settings file or the DUT file is missing or wrong.
        """
        settings = settings_or_tool_error()
        try:
            dut_config = load_dut_config(settings)
        except ConfigError as error:
            raise ToolError(str(error)) from error
        return settings, dut_config, dut_states.setdefault(dut_config.quts_match, DutState())

    def dut_state_or_none(settings: Settings) -> dict[str, Any] | None:
        """Return the DUT state for a CMP180 result when a usable DUT file is set.

        Args:
            settings: Checked settings.

        Returns:
            dict[str, Any] | None: DutState.report(), or None without a usable DUT file.
        """
        try:
            dut_config = load_dut_config(settings)
        except ConfigError:
            return None
        return dut_states.setdefault(dut_config.quts_match, DutState()).report()

    @server.tool(description=SHOW_GUI_DESCRIPTION)
    def show_cmp180_gui() -> GuiResult:
        """Open the CMP180 web GUI in the default browser (not blocked by a running operation).

        Returns:
            GuiResult: URL, whether the browser opened, a note and the square hints.

        Raises:
            ToolError: The settings file is missing or wrong.
        """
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
            dict[str, Any]: tx_result() plus "gui": open_gui() on the first measurement on this instrument since
            this computer started, otherwise the URL and GUI_ALREADY_OPENED_NOTE.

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
        channel_id = f"{settings.cmp180_host}:{settings.cmp180_port}"
        with guard.run("cmp180_measure_tx", MEASURE_TX_MAX_S):
            try:
                with locks.hold("cmp180", channel_id, f"CMP180 {channel_id}"), \
                        ScpiClient(settings.cmp180_host, settings.cmp180_port) as client:
                    measurement = measure_wlan_tx(client, tx_settings, settings.meas_connector,
                                                  settings.meas_cable_loss_db)
            except (ScpiError, LockError) as error:
                raise ToolError(f"{error} CMP180 web GUI: {url}") from error
        result = tx_result(tx_settings, measurement)
        dut_state = dut_state_or_none(settings)
        if dut_state is not None:
            result["dut_state"] = dut_state
        logger.info("cmp180_measure_tx %s -> %s", tx_settings, result["verdict"])
        if gui_opened_this_boot(url):
            result["gui"] = {"url": url, "note": GUI_ALREADY_OPENED_NOTE}
        else:
            result["gui"] = open_gui(url)
        return result

    @server.tool(description=ENTER_FTM_DESCRIPTION)
    def dut_enter_ftm(
        resend: Annotated[bool, Field(description=(
            "Send the FTM commands again although they were sent before or QUTS lists the DUT. Only after the "
            "user agreed: it restarts the DUT's WLAN driver and FTM programs."))] = False,
    ) -> dict[str, Any]:
        """Put the DUT into FTM and wait for QUTS to list it (DESIGN §5.2).

        Args:
            resend: Send the FTM commands even if sent before or the DUT is listed.

        Returns:
            dict[str, Any]: dut.enter_ftm() result.

        Raises:
            ToolError: Wrong settings / DUT file, another call or server using the DUT, a failed PC check, or a
                QMSL / DUT shell error.

        Depends on: qcom_cmp180_mcp.dut, qcom_cmp180_mcp.qmsl, qcom_cmp180_mcp.locks.
        """
        settings, dut_config, state = dut_context()
        with guard.run("dut_enter_ftm", ENTER_FTM_MAX_S):
            try:
                with locks.hold("dut", dut_config.quts_match, f"DUT {dut_config.quts_match}"):
                    return enter_ftm(load_qmsl(settings.qmsl_dll_path), dut_config, state, resend)
            except DUT_ERRORS as error:
                raise ToolError(str(error)) from error

    @server.tool(description=TX_START_DESCRIPTION)
    def dut_tx_start(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # tool inputs
        band: Annotated[Literal["2.4", "5", "6"], Field(description="Band in GHz.")],
        channel: Annotated[int, Field(description="IEEE channel number of the channel center.")],
        bandwidth_mhz: Annotated[Literal[20, 40, 80, 160], Field(description="Channel bandwidth in MHz.")],
        standard: Annotated[Literal["11a", "11g", "11n", "11ac", "11ax"],
                            Field(description="11a (5 GHz) / 11g (2.4 GHz) OFDM, 11n HT, 11ac VHT, 11ax HE SU.")],
        tx_power_dbm: Annotated[int, Field(description="Target TX power in whole dBm (QRCT TxPowerForce_CLPC).")],
        mcs: Annotated[int | None, Field(
            description="11n 0-7, 11ac 0-9, 11ax 0-13 (12/13 = 4096-QAM); empty for 11a/11g.")] = None,
        rate_mbps: Annotated[float | None, Field(
            description="11a/11g: 6, 9, 12, 18, 24, 36, 48 or 54; empty for the others.")] = None,
        he_gi_ltf: Annotated[Literal["1x_0.8", "2x_0.8", "2x_1.6", "4x_0.8", "4x_3.2"] | None, Field(
            description="11ax only: HE LTF size and GI in us; empty = 2x_0.8.")] = None,
    ) -> dict[str, Any]:
        """Start continuous DUT TX with the QRCT parameter set.

        Args:
            band: "2.4", "5" or "6" (GHz).
            channel: IEEE channel number of the channel center.
            bandwidth_mhz: 20, 40, 80 or 160.
            standard: "11a", "11g", "11n", "11ac" or "11ax".
            tx_power_dbm: Target power, whole dBm.
            mcs: MCS for 11n / 11ac / 11ax.
            rate_mbps: Data rate for 11a / 11g.
            he_gi_ltf: 11ax LTF / GI (keys of dut.HE_GI_LTF); None = 2x_0.8.

        Returns:
            dict[str, Any]: dut.tx_start() result (settings, radio, tlv_params, device, note, dut_state).

        Raises:
            ToolError: Wrong settings / DUT file or parameters, the DUT state does not allow it, another call or
                server using the DUT, or a QMSL error.
        """
        settings, dut_config, state = dut_context()
        try:
            tx_settings = resolve_tx_settings(band, channel, bandwidth_mhz, standard, mcs, rate_mbps)
        except ValueError as error:
            raise ToolError(str(error)) from error
        with guard.run("dut_tx_start", DUT_TX_MAX_S):
            try:
                with locks.hold("dut", dut_config.quts_match, f"DUT {dut_config.quts_match}"):
                    return tx_start(load_qmsl(settings.qmsl_dll_path), dut_config, state, tx_settings,
                                    tx_power_dbm, he_gi_ltf)
            except DUT_ERRORS as error:
                raise ToolError(str(error)) from error

    @server.tool(description=TX_STOP_DESCRIPTION)
    def dut_tx_stop() -> dict[str, Any]:
        """Send TX off to every radio of the DUT file.

        Returns:
            dict[str, Any]: dut.tx_stop() result (stopped, radios, device, dut_state).

        Raises:
            ToolError: Wrong settings / DUT file, DUT not listed, a radio refused TX off (state unknown), another
                call or server using the DUT, or a QMSL error.
        """
        settings, dut_config, state = dut_context()
        with guard.run("dut_tx_stop", DUT_TX_MAX_S):
            try:
                with locks.hold("dut", dut_config.quts_match, f"DUT {dut_config.quts_match}"):
                    return tx_stop(load_qmsl(settings.qmsl_dll_path), dut_config, state)
            except DUT_ERRORS as error:
                raise ToolError(str(error)) from error

    return server


def log_file_path() -> Path:
    """Return today's log file path, creating its folder.

    Returns:
        Path: `%LOCALAPPDATA%\\qcom-cmp180-mcp\\logs\\server_YYYYMMDD.log`; the temp folder is used when the
        agent starts the server without LOCALAPPDATA.
    """
    log_dir = data_dir() / "logs"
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
