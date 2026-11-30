"""DUT control through QMSL + QUTS: enter FTM, TX start / stop and the DUT state (DESIGN §5.2, §7.2, §8).

- dut_enter_ftm (§5.2): PC checks -> QUTS device list -> DUT listed: FTM readiness check (TX off on every radio of
  the DUT file; LoadDUT and _OP2_SYNC answer even when ftm is not running, bench) and no resend -> not listed:
  send the [ftm] commands once per server process (again only with resend=true) -> wait for QUTS to list the DUT.
  One call takes at most about ENTER_FTM_MAX_S (user 2026-11-30); a later call keeps waiting without resending.
- TX: the parameter set of the QRCT 4.0.204.1 QMSL log (findings): SetInstance -> StopTx -> about 0.2 s -> _OP_TX.
  TxPowerForce_CLPC = tpcm 0 + txPower0. The MAC addresses are passed with AddParam as in the official demo
  (QMSL 6.1.713.2 has no TLV2_AddParamBlock, so QRCT's 00:03:7F:... addresses cannot be sent).
- DUT state (§8): unknown at server start; changed only by a command the DUT accepted. QMSL disconnect does not
  stop the DUT TX (bench), so ending the session does not change the real state.
"""

import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from collections.abc import Callable
from typing import Any, TypeVar

from qcom_cmp180_mcp import pc
from qcom_cmp180_mcp.adb import AdbShell
from qcom_cmp180_mcp.config import RADIO_BANDS, DutConfig, Radio, SshTransport, TelnetTransport
from qcom_cmp180_mcp.qmsl import OP_TX, DutLink, Qmsl, QutsDevice
from qcom_cmp180_mcp.shell import Shell, run_commands
from qcom_cmp180_mcp.ssh import SshShell
from qcom_cmp180_mcp.telnet import TelnetShell
from qcom_cmp180_mcp.wlan import TxSettings

LOGGER = logging.getLogger(__name__)
T = TypeVar("T")

ENTER_FTM_MAX_S = 45.0  # user 2026-11-30: same reason as max_burst_s (60 s agent tool timeouts)
DUT_TX_MAX_S = 10.0  # BusyGuard estimate for dut_tx_start / dut_tx_stop (QMSL connect about 0.3 s, a few TLVs)
QUTS_POLL_S = 1.0
PC_WAIT_S = 10.0  # QUTS service start / port 2500 after opening QUTSStatusApp
PC_POLL_S = 0.5
STOP_TO_START_S = 0.2  # QRCT log: about 0.2 s between StopTx and _OP_TX
# StopTx needs a channel; a radio this server did not start uses its band's first channel (bench: 5180 on 5 GHz).
STOP_CHANNEL_MHZ = {"2.4": 2412, "5": 5180, "6": 5955}
# Models where TX off also ends RX and RX stop also ends TX (bench QCN9224, DESIGN §8); others keep the other mode.
CROSS_STOP_MODELS = {"QCN9224"}
RADIO_SECTIONS = {band: f"radio.{name}" for name, band in RADIO_BANDS.items()}
DIAG_IP = re.compile(r"diag_socket_log\b.*?\s-a\s+(\S+)")

# TLV2 _OP_TX values (QRCT log and official enums in QMSL\PHONE.NET\Connectivity\PhoneWLAN.cs, findings).
WIFI_STANDARD = 2  # Legacy11AX; QRCT sends 2, and the bench used 2 for 11a / HT / VHT / HE alike
TX_MODE_ON = 3
TX_MODE_OFF = 0
TPCM_TX_PWR = 0  # with txPower0 = QRCT "TxPowerForce_CLPC"
RATE_BW = {("11a", 20): 1, ("11g", 20): 1, ("11n", 20): 2, ("11n", 40): 3, ("11ac", 20): 4, ("11ac", 40): 5,
           ("11ac", 80): 6, ("11ac", 160): 20, ("11ax", 20): 8, ("11ax", 40): 9, ("11ax", 80): 10, ("11ax", 160): 16}
CB_STATE = {20: 2, 40: 3, 80: 7, 160: 13}  # WLAN_Gen6_ChannelBondingState, sent in wlanMode as QRCT does
LEGACY_RATE_INDEX = {6: 10, 9: 11, 12: 12, 18: 13, 24: 14, 36: 15, 48: 16, 54: 17}
MCS_RATE_INDEX_BASE = 20  # rateBitIndex0 = 20 + MCS (QRCT: HE MCS 13 = 33)
# gI = WLAN_UniversalGuardInterval. 2x_0.8 uses LTF_Mode0_GI_800 (0x02, bench: CMP180 shows 2x LTF, GI 0.8 us);
# 2x_1.6 is QRCT's LTF_Mode2_GI_1600 (0x23); the others follow the enum names (Mode1 / Mode4) and are not benched.
HE_GI_LTF = {"1x_0.8": 0x12, "2x_0.8": 0x02, "2x_1.6": 0x23, "4x_0.8": 0x32, "4x_3.2": 0x34}
DEFAULT_HE_GI_LTF = "2x_0.8"
NON_HE_GI = 0x02  # LTF_Mode0_GI_800: long GI for 11a / HT / VHT (bench)
TX_PATTERN_PN9 = 4
FLAGS = 0x18
FLAG_LDPC = 0x2
PACKET_LENGTH_BYTES = 2048
TX_CHAIN0 = 1  # chain 0 (user 2026-11-27: CMP180 1.RF2.4 is on chain 0)
MAC_RX_STATION = bytes([0xA0, 0xC1, 0xC0, 0xC0, 0x00, 0x00])  # official demo StartTx
MAC_TX_STATION = bytes([0xB0, 0xC1, 0xC0, 0xC0, 0x00, 0x00])
MAC_BSSID = bytes([0xC0, 0xC1, 0xC0, 0xC0, 0x00, 0x00])
STATE_NOTE = ("Ending the conversation or closing the agent does not stop the DUT: it keeps transmitting until "
              "dut_tx_stop. A new server starts with the state unknown.")


class DutError(Exception):
    """A DUT step failed or is not allowed now; the message says what happened and what to do."""


class Clock:
    """Time source for the waits; tests replace the module-level CLOCK with a fake."""

    def monotonic(self) -> float:
        """Return the monotonic time.

        Returns:
            float: Seconds.
        """
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        """Wait.

        Args:
            seconds: How long.
        """
        time.sleep(seconds)


CLOCK = Clock()


@dataclass
class ModeState:
    """State of DUT TX or RX as this server knows it.

    Attributes:
        state: "on", "off" or "unknown".
        confirmed_at: Local time of the command that set it; "" when nothing has been confirmed.
        source: What set it.
        settings: Settings in use while on, else None.
    """

    state: str = "unknown"
    confirmed_at: str = ""
    source: str = "server start (the DUT may still transmit from an earlier session)"
    settings: dict[str, Any] | None = None

    def set(self, state: str, source: str, settings: dict[str, Any] | None = None) -> None:
        """Record a new state now.

        Args:
            state: "on", "off" or "unknown".
            source: What set it.
            settings: Settings in use while on.
        """
        self.state, self.source, self.settings = state, source, settings
        self.confirmed_at = datetime.now().isoformat(timespec="seconds")


@dataclass
class DutState:
    """What this server process knows about one DUT.

    Attributes:
        tx: TX state.
        rx: RX state (no RX tools yet: it changes only through the QCN9224 cross-stop rule).
        ftm_sent_at: CLOCK time when this server last sent the FTM commands without the DUT becoming ready since;
            None when nothing is pending. A later dut_enter_ftm keeps waiting instead of resending.
        ftm_sent_time: Local time of that send.
    """

    tx: ModeState = field(default_factory=ModeState)
    rx: ModeState = field(default_factory=ModeState)
    ftm_sent_at: float | None = None
    ftm_sent_time: str = ""

    def report(self) -> dict[str, Any]:
        """Return the state for a tool result (DESIGN §7.2).

        Returns:
            dict[str, Any]: tx, rx (state, confirmed_at, source, settings) and a note.
        """
        return {"tx": asdict(self.tx), "rx": asdict(self.rx), "note": STATE_NOTE}

    def all_tx_off(self, dll_id: str, source: str) -> None:
        """Record that every radio accepted TX off.

        Args:
            dll_id: DUT model (cross-stop rule).
            source: What sent TX off.
        """
        self.tx.set("off", source)
        if dll_id in CROSS_STOP_MODELS:
            self.rx.set("off", f"{source}; on {dll_id} TX off also ends RX (bench)")


def make_shell(dut_config: DutConfig) -> Shell:
    """Build the shell for the DUT file's [transport] (not connected yet).

    Args:
        dut_config: Checked DUT file.

    Returns:
        Shell: TelnetShell, SshShell or AdbShell; connect it with a with block.
    """
    transport = dut_config.transport
    if isinstance(transport, TelnetTransport):
        return TelnetShell(transport.host, transport.port, transport.prompt)
    if isinstance(transport, SshTransport):
        return SshShell(transport.host, transport.port, transport.username, transport.password,
                        transport.identity_file, transport.prompt)
    return AdbShell(transport.adb_path, transport.serial, transport.connect, transport.prompt)


def check_pc() -> dict[str, Any]:
    """Check this PC before talking to QUTS: QUTS service, QUTS Status app and the diag TCP port 2500.

    A stopped service is started when Windows allows it; a closed QUTS Status app is opened (QUTS opens port 2500
    for it, 2026-11-27 incident).

    Returns:
        dict[str, Any]: quts_service, quts_status_app and diag_port_2500 (listening, connections).

    Raises:
        DutError: QUTS is not installed, does not run, or does not listen on port 2500 (nothing was sent to the DUT).
        pc.PcError: Windows refused a query or the service start (the message says how to start it by hand).
    """
    service = pc.service_state(pc.QUTS_SERVICE)
    if service == "not installed":
        raise DutError(f"The {pc.QUTS_SERVICE} service is not installed on this PC. Install QUTS (part of the "
                       "Qualcomm QDART tools), then call dut_enter_ftm again.")
    if service == "stopped":
        pc.start_service(pc.QUTS_SERVICE)
        service = _wait_for(lambda: pc.service_state(pc.QUTS_SERVICE), lambda state: state == "running")
    elif service != "running":
        service = _wait_for(lambda: pc.service_state(pc.QUTS_SERVICE), lambda state: state == "running")
    if service != "running":
        raise DutError(f"The {pc.QUTS_SERVICE} service is {service}. Restart it in the Windows Services app "
                       f"(services.msc, needs administrator rights), then call dut_enter_ftm again.")
    app_name = pc.QUTS_STATUS_APP.name
    if pc.process_running(app_name):
        app = "running"
    else:
        try:
            pc.open_program(pc.QUTS_STATUS_APP)
            app = "opened"
        except pc.PcError as error:
            app = f"not running and could not be opened ({error}); open QUTS Status from the Windows Start menu"
    port = _wait_for(lambda: pc.tcp_port_state(pc.QUTS_DIAG_PORT), lambda state: state.listening)
    if not port.listening:
        raise DutError(
            f"QUTS is not listening on TCP port {pc.QUTS_DIAG_PORT}, so the DUT cannot connect to it (QUTS Status "
            f"app: {app}). QUTS opens this port while the QUTS Status app runs: open it from the Windows Start menu; "
            f"if it is open, restart the {pc.QUTS_SERVICE} service (services.msc). The FTM commands were not sent "
            "(the DUT may still be in FTM). Call dut_enter_ftm again afterwards.")
    return {"quts_service": service, "quts_status_app": app,
            f"diag_port_{pc.QUTS_DIAG_PORT}": {"listening": True, "connections": port.connections}}


def _wait_for(read: Callable[[], T], done: Callable[[T], bool]) -> T:
    """Read a value until it is done or PC_WAIT_S has passed.

    Args:
        read: Returns the value.
        done: Tells whether the value is the wanted one.

    Returns:
        T: The last value read.
    """
    deadline = CLOCK.monotonic() + PC_WAIT_S
    value = read()
    while not done(value) and CLOCK.monotonic() < deadline:
        CLOCK.sleep(PC_POLL_S)
        value = read()
    return value


def tx_off_all(link: DutLink, dut_config: DutConfig, state: DutState) -> list[dict[str, Any]]:
    """Send the official StopTx (_OP_TX txMode 0) to every radio of the DUT file.

    Args:
        link: Open QMSL link.
        dut_config: Checked DUT file.
        state: DUT state (the transmitting radio is stopped on its own channel).

    Returns:
        list[dict[str, Any]]: Per radio: section, instance, rf_mode, phy_id, channel_mhz, tx_off_accepted.

    Raises:
        QmslError: SetInstance was refused.
    """
    results = []
    tx_settings = state.tx.settings or {}
    for band, radio in sorted(dut_config.radios.items()):
        channel_mhz = (tx_settings["center_frequency_mhz"] if tx_settings.get("band_ghz") == band
                       else STOP_CHANNEL_MHZ[band])
        link.set_instance(radio.instance)
        accepted = link.tlv(OP_TX, stop_params(channel_mhz, radio))
        results.append({**radio_report(band, radio), "channel_mhz": channel_mhz, "tx_off_accepted": accepted})
    return results


def stop_params(channel_mhz: int, radio: Radio) -> list[tuple[str, bytes]]:
    """Return the StopTx parameters of the official demo.

    Args:
        channel_mhz: Channel center frequency.
        radio: Radio settings.

    Returns:
        list[tuple[str, bytes]]: channel, txMode 0, phyId.
    """
    return [("channel", str(channel_mhz).encode()), ("txMode", str(TX_MODE_OFF).encode()),
            ("phyId", str(radio.phy_id).encode())]


def radio_report(band: str, radio: Radio) -> dict[str, Any]:
    """Return the radio settings used, for a tool result.

    Args:
        band: "2.4", "5" or "6".
        radio: Radio settings.

    Returns:
        dict[str, Any]: dut_file_section, instance, rf_mode, phy_id.
    """
    return {"dut_file_section": RADIO_SECTIONS[band], "instance": radio.instance, "rf_mode": radio.rf_mode,
            "phy_id": radio.phy_id}


def enter_ftm(qmsl: Qmsl, dut_config: DutConfig, state: DutState, resend: bool) -> dict[str, Any]:
    """Put the DUT into FTM and wait for QUTS to list it, within about ENTER_FTM_MAX_S (DESIGN §5.2).

    Args:
        qmsl: Loaded QMSL.
        dut_config: Checked DUT file.
        state: DUT state of this server process (updated).
        resend: Send the FTM commands even if they were sent before or QUTS lists the DUT.

    Returns:
        dict[str, Any]: status ("ready", "not_ready", "waiting", "not_listed" or "commands_incomplete"), message,
            device, commands_sent (this call), commands_sent_at, command_output, readiness, pc_checks,
            diagnostics (when the DUT is not listed), elapsed_s and dut_state.

    Raises:
        DutError: A PC check failed (nothing was sent).
        pc.PcError, QmslError, ShellError: Windows, QMSL or the DUT shell failed (the message says how to fix it).
    """
    started = CLOCK.monotonic()
    deadline = started + ENTER_FTM_MAX_S
    result: dict[str, Any] = {"status": "", "message": "", "device": None, "commands_sent": False,
                              "commands_sent_at": state.ftm_sent_time or None, "command_output": [],
                              "readiness": None, "pc_checks": check_pc()}
    device = qmsl.find_device(dut_config.quts_match)
    if device is not None and not resend:
        if "on" in (state.tx.state, state.rx.state):
            state.ftm_sent_at = None
            result["readiness"] = {"checked": False, "note": "The DUT is transmitting or receiving for this server, "
                                   "so it is taken as ready; the TX-off check would stop it."}
            return _finish(result, state, started, device, "ready",
                           "QUTS lists the DUT and it is in use by this server; the FTM commands were not sent.")
        retry_until = deadline if state.ftm_sent_at is not None else None
        return _check_ready(qmsl, dut_config, state, result, started, device, retry_until)
    if resend or state.ftm_sent_at is None:
        lines_sent = _send_commands(dut_config, state, result, deadline)
        output = result["command_output"]
        if lines_sent < len(dut_config.commands) or (output and not output[-1]["prompt_returned"]):
            return _finish(result, state, started, None, "commands_incomplete", _incomplete_message(
                dut_config, result["command_output"], lines_sent))
    assert state.ftm_sent_at is not None
    wait_until = min(deadline, state.ftm_sent_at + dut_config.quts_wait_timeout_s)
    device = qmsl.find_device(dut_config.quts_match)
    while device is None and CLOCK.monotonic() < wait_until:
        CLOCK.sleep(QUTS_POLL_S)
        device = qmsl.find_device(dut_config.quts_match)
    if device is not None:
        return _check_ready(qmsl, dut_config, state, result, started, device, deadline)
    waited_s = CLOCK.monotonic() - state.ftm_sent_at
    result["diagnostics"] = _diagnostics(dut_config)
    if waited_s < dut_config.quts_wait_timeout_s:
        return _finish(result, state, started, None, "waiting",
                       f"The FTM commands were sent {waited_s:.0f} s ago and QUTS does not list the DUT yet. Call "
                       "dut_enter_ftm again (without resend) to keep waiting; the commands are not sent again.")
    return _finish(result, state, started, None, "not_listed",
                   f"The FTM commands were sent {waited_s:.0f} s ago (wait_timeout_s in [quts] of the DUT file: "
                   f"{dut_config.quts_wait_timeout_s:g} s) and QUTS still does not list the DUT. See diagnostics and "
                   "tell the user; resending (resend=true) or rebooting the DUT is the user's decision.")


def _send_commands(dut_config: DutConfig, state: DutState, result: dict[str, Any], deadline: float) -> int:
    """Send the [ftm] commands over the DUT shell and record them as sent.

    Args:
        dut_config: Checked DUT file.
        state: DUT state (ftm_sent_at is set once the shell is open, because lines may already have run; TX and
            RX become unknown).
        result: Tool result (commands_sent, commands_sent_at, command_output).
        deadline: CLOCK time when the call has to end.

    Returns:
        int: Number of lines sent.

    Raises:
        ShellError: The shell cannot be opened (nothing was sent).
    """
    with make_shell(dut_config) as shell:
        state.ftm_sent_at = CLOCK.monotonic()
        state.ftm_sent_time = datetime.now().isoformat(timespec="seconds")
        for mode in (state.tx, state.rx):
            mode.set("unknown", "dut_enter_ftm sent the FTM commands (they reload the WLAN driver)")
        result["commands_sent"], result["commands_sent_at"] = True, state.ftm_sent_time
        lines = run_commands(shell, dut_config.commands, dut_config.command_timeout_s,
                             remaining_s=lambda: deadline - CLOCK.monotonic())
    result["command_output"] = [asdict(line) for line in lines]
    LOGGER.info("FTM commands: %d of %d lines sent to %s", len(lines), len(dut_config.commands), shell.transport)
    return len(lines)


def _incomplete_message(dut_config: DutConfig, output: list[dict[str, Any]], lines_sent: int) -> str:
    """Explain where sending the FTM commands stopped.

    Args:
        dut_config: Checked DUT file.
        output: command_output entries.
        lines_sent: Number of lines sent.

    Returns:
        str: Message with the next step.
    """
    if output and not output[-1]["prompt_returned"]:
        last = output[-1]
        reason = (f"line {lines_sent} ({last['line']!r}) " + (f"lost the connection: {last['error']}" if last["error"]
                  else f"did not return to the prompt within {dut_config.command_timeout_s:g} s or the call time "
                       "limit"))
    else:
        reason = f"the call time limit ({ENTER_FTM_MAX_S:g} s) was reached after line {lines_sent}"
    return (f"Sending the FTM commands stopped: {reason}. {len(dut_config.commands) - lines_sent} later line(s) were "
            "not sent, so the DUT may be half-way. Tell the user; resending all commands (resend=true) or "
            "rebooting the DUT is the user's decision. Check command_output, prompt and command_timeout_s.")


def _check_ready(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # steps of enter_ftm
    qmsl: Qmsl, dut_config: DutConfig, state: DutState, result: dict[str, Any], started: float,
    device: QutsDevice, retry_until: float | None
) -> dict[str, Any]:
    """Run the FTM readiness check (TX off on every radio) and finish the result.

    Args:
        qmsl: Loaded QMSL.
        dut_config: Checked DUT file.
        state: DUT state (TX off / unknown recorded).
        result: Tool result so far.
        started: CLOCK time when the call started.
        device: QUTS device of the DUT.
        retry_until: Keep retrying until this CLOCK time (ftm may still be starting after the commands); None
            checks once.

    Returns:
        dict[str, Any]: The finished result, status "ready" or "not_ready".

    Raises:
        QmslError: QMSL cannot connect or load the DUT library.
    """
    with qmsl.open(device, dut_config.dll_id) as link:
        radios = tx_off_all(link, dut_config, state)
        while not all(radio["tx_off_accepted"] for radio in radios) and retry_until is not None \
                and CLOCK.monotonic() < retry_until:
            CLOCK.sleep(QUTS_POLL_S)
            radios = tx_off_all(link, dut_config, state)
    result["readiness"] = {"checked": True, "radios": radios,
                           "note": "TX off (_OP_TX txMode 0) on every radio of the DUT file; the DUT FTM program "
                                   "answers it only while it runs."}
    if all(radio["tx_off_accepted"] for radio in radios):
        state.all_tx_off(dut_config.dll_id, "dut_enter_ftm readiness check (TX off accepted on every radio)")
        state.ftm_sent_at = None
        return _finish(result, state, started, device, "ready", "QUTS lists the DUT and its FTM program answers. "
                       + ("" if result["commands_sent"] else "The FTM commands were not sent. ")
                       + "Next: dut_tx_start.")
    refused = ", ".join(radio["dut_file_section"] for radio in radios if not radio["tx_off_accepted"])
    state.tx.set("unknown", f"dut_enter_ftm readiness check: TX off refused on {refused}")
    return _finish(result, state, started, device, "not_ready",
                   f"QUTS lists the DUT but it did not accept TX off on {refused}: its FTM program (ftm) does not "
                   "answer, e.g. it is not running or still starting. Tell the user and ask whether to send the FTM "
                   "commands again (dut_enter_ftm with resend=true) or to reboot the DUT; do not resend without "
                   "asking.")


def _finish(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # parts of the result
    result: dict[str, Any], state: DutState, started: float, device: QutsDevice | None, status: str, message: str
) -> dict[str, Any]:
    """Complete the enter-FTM result.

    Args:
        result: Tool result so far.
        state: DUT state.
        started: CLOCK time when the call started.
        device: QUTS device, or None when not listed.
        status: Final status.
        message: What happened and the next step.

    Returns:
        dict[str, Any]: The result.
    """
    result.update(status=status, message=message, elapsed_s=round(CLOCK.monotonic() - started, 1),
                  dut_state=state.report())
    if device is not None:
        result["device"] = {"description": device.description, "handle_id": device.handle_id}
    LOGGER.info("dut_enter_ftm -> %s: %s", status, message)
    return result


def _diagnostics(dut_config: DutConfig) -> dict[str, Any]:
    """Collect why QUTS may not list the DUT: port 2500 connections and the PC IP in diag_socket_log -a.

    Args:
        dut_config: Checked DUT file.

    Returns:
        dict[str, Any]: local_ipv4, diag_socket_log_ip, ip_matches, diag_port_2500 and hints.
    """
    local = pc.local_ipv4_addresses()
    diag_ip = next((match.group(1) for line in dut_config.commands if (match := DIAG_IP.search(line))), None)
    port = pc.tcp_port_state(pc.QUTS_DIAG_PORT)
    hints = []
    if diag_ip is not None and diag_ip not in local:
        hints.append(f"The DUT sends its diag data to {diag_ip} (diag_socket_log -a in the [ftm] commands of the DUT "
                     f"file) but this PC has {', '.join(local) or 'no IPv4 address'}. Fix the IP in the DUT file; "
                     "resending the commands is the user's decision.")
    if not port.listening:
        hints.append(f"QUTS stopped listening on TCP port {pc.QUTS_DIAG_PORT}: open the QUTS Status app or restart "
                     f"the {pc.QUTS_SERVICE} service.")
    elif any(dut_config.quts_match in address for address in port.connections):
        hints.append(f"The DUT is connected to TCP port {pc.QUTS_DIAG_PORT} but QUTS does not list it: QUTS may be "
                     f"stuck after a reconnect. Restart the {pc.QUTS_SERVICE} service (services.msc); the DUT "
                     "reconnects by itself, do not resend the commands.")
    elif not port.connections:
        hints.append(f"Nothing is connected to TCP port {pc.QUTS_DIAG_PORT}: check the network between DUT and PC, "
                     "the Windows firewall, and that diag_socket_log runs on the DUT.")
    return {"local_ipv4": local, "diag_socket_log_ip": diag_ip,
            "ip_matches": None if diag_ip is None else diag_ip in local,
            f"diag_port_{pc.QUTS_DIAG_PORT}": asdict(port), "hints": hints}


def tx_settings_report(settings: TxSettings, tx_power_dbm: int, he_gi_ltf: str | None) -> dict[str, Any]:
    """Return the full TX settings for a tool result and the DUT state.

    Args:
        settings: Checked RF settings.
        tx_power_dbm: Target power.
        he_gi_ltf: 11ax GI / LTF, None for other standards.

    Returns:
        dict[str, Any]: Requested and fixed settings.
    """
    rate = {"mcs": settings.mcs} if settings.mcs is not None else {"rate_mbps": settings.rate_mbps}
    report = {"band_ghz": settings.band, "channel": settings.channel, "bandwidth_mhz": settings.bandwidth_mhz,
              "standard": settings.standard, **rate, "nss": 1, "center_frequency_mhz": settings.center_frequency_mhz,
              "tx_power_dbm": tx_power_dbm, "tx_power_control": "TxPowerForce_CLPC (tpcm 0, txPower0)"}
    if he_gi_ltf is not None:
        report["he_gi_ltf"] = he_gi_ltf
    else:
        report["guard_interval"] = "0.8 us (long)"
    report.update(coding="LDPC" if settings.standard == "11ax" else "BCC", packet_length_bytes=PACKET_LENGTH_BYTES,
                  tx_chain=0, data_pattern="PN9", packets="continuous")
    return report


def tx_params(settings: TxSettings, radio: Radio, tx_power_dbm: int,
              he_gi_ltf: str | None) -> list[tuple[str, bytes]]:
    """Return the _OP_TX parameters in the order of the QRCT log.

    Args:
        settings: Checked RF settings.
        radio: Radio settings.
        tx_power_dbm: Target power (txPower0, whole dB).
        he_gi_ltf: 11ax GI / LTF key of HE_GI_LTF, None for other standards.

    Returns:
        list[tuple[str, bytes]]: Name / value pairs (numbers as ASCII text, MAC addresses as 6 raw bytes).
    """
    if settings.mcs is not None:
        rate_index = MCS_RATE_INDEX_BASE + settings.mcs
    else:
        assert settings.rate_mbps is not None  # resolve_tx_settings gives 11a / 11g a rate
        rate_index = LEGACY_RATE_INDEX[settings.rate_mbps]
    flags = FLAGS | FLAG_LDPC if settings.standard == "11ax" else FLAGS
    numbers = [
        ("wifiStandard", WIFI_STANDARD), ("phyId", radio.phy_id), ("channel", settings.center_frequency_mhz),
        ("txMode", TX_MODE_ON), ("wlanMode", CB_STATE[settings.bandwidth_mhz]), ("bandwidth", 0),
        ("txPower0", tx_power_dbm), ("tpcm", TPCM_TX_PWR)]
    rest = [
        ("rateBitIndex0", rate_index), ("rateBw", RATE_BW[(settings.standard, settings.bandwidth_mhz)]), ("nss", 1),
        ("gI", HE_GI_LTF[he_gi_ltf] if he_gi_ltf is not None else NON_HE_GI), ("enANI", 0), ("scramblerOff", 0),
        ("aifsn", 0), ("agg", 0), ("dutyCycle", 10), ("pktLen0", PACKET_LENGTH_BYTES), ("antenna", 0),
        ("txChain0", TX_CHAIN0), ("broadcast", 1), ("shortGuard", 0), ("numPackets", 0),
        ("txPattern", TX_PATTERN_PN9), ("hcEnable", 0), ("ppduType", 0), ("dcm", 0), ("flags", flags)]
    macs = [("rxStation", MAC_RX_STATION), ("txStation", MAC_TX_STATION), ("bssid", MAC_BSSID)]
    return ([(name, str(value).encode()) for name, value in numbers] + macs
            + [(name, str(value).encode()) for name, value in rest])


def _radio_for(dut_config: DutConfig, band: str) -> Radio:
    """Return the radio of a band.

    Args:
        dut_config: Checked DUT file.
        band: "2.4", "5" or "6".

    Returns:
        Radio: The radio settings.

    Raises:
        DutError: The DUT file has no table for this band.
    """
    radio = dut_config.radios.get(band)
    if radio is None:
        section = RADIO_SECTIONS[band]
        raise DutError(f"The DUT file {dut_config.path} has no [{section}] section, so the {band} GHz band cannot be "
                       f"used. Add [{section}] with instance, rf_mode and phy_id for the radio of this band.")
    return radio


def _listed_device(qmsl: Qmsl, dut_config: DutConfig) -> QutsDevice:
    """Return the DUT's QUTS device.

    Args:
        qmsl: Loaded QMSL.
        dut_config: Checked DUT file.

    Returns:
        QutsDevice: The device.

    Raises:
        DutError: QUTS does not list the DUT.
    """
    device = qmsl.find_device(dut_config.quts_match)
    if device is None:
        raise DutError(f'QUTS does not list the DUT (no device description contains "{dut_config.quts_match}", '
                       "[quts] match of the DUT file). Call dut_enter_ftm first.")
    return device


def tx_start(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # = tool inputs + context
    qmsl: Qmsl, dut_config: DutConfig, state: DutState, settings: TxSettings, tx_power_dbm: int,
    he_gi_ltf: str | None
) -> dict[str, Any]:
    """Start continuous TX: SetInstance -> StopTx -> about 0.2 s -> _OP_TX (QRCT sequence).

    Args:
        qmsl: Loaded QMSL.
        dut_config: Checked DUT file.
        state: DUT state (updated).
        settings: Checked RF settings.
        tx_power_dbm: Target power, whole dB.
        he_gi_ltf: 11ax GI / LTF key (None picks DEFAULT_HE_GI_LTF for 11ax); must be None for other standards.

    Returns:
        dict[str, Any]: settings, radio, tlv_params, device, note and dut_state.

    Raises:
        DutError: Wrong GI / LTF, missing radio, state unknown or already on, DUT not listed, or a refused command
            (the TX state is then unknown).
        QmslError: QMSL cannot connect, load the DUT library or select the instance.
    """
    if settings.standard == "11ax":
        he_gi_ltf = he_gi_ltf or DEFAULT_HE_GI_LTF
    elif he_gi_ltf is not None:
        raise DutError(f"he_gi_ltf applies to 11ax only; leave it empty for {settings.standard} (long GI 0.8 us).")
    radio = _radio_for(dut_config, settings.band)
    if state.tx.state == "unknown":
        raise DutError(f"The DUT TX state is unknown ({state.tx.source}), so TX is not started. Ask the user to "
                       "stop TX first (dut_tx_stop), then call dut_tx_start again.")
    if state.tx.state == "on":
        raise DutError(f"The DUT is already transmitting with {state.tx.settings}. To change settings, call "
                       "dut_tx_stop first, then dut_tx_start.")
    device = _listed_device(qmsl, dut_config)
    params = tx_params(settings, radio, tx_power_dbm, he_gi_ltf)
    with qmsl.open(device, dut_config.dll_id) as link:
        link.set_instance(radio.instance)
        if not link.tlv(OP_TX, stop_params(settings.center_frequency_mhz, radio)):
            state.tx.set("unknown", "dut_tx_start: TX off before TX on was refused")
            raise DutError("The DUT did not accept TX off before TX on: its FTM program does not answer. Call "
                           "dut_enter_ftm to check the DUT (it may have left FTM); the TX state is now unknown.")
        CLOCK.sleep(STOP_TO_START_S)
        if not link.tlv(OP_TX, params):
            state.tx.set("unknown", "dut_tx_start: TX on was refused")
            raise DutError("The DUT refused the TX command (TLV2 _OP_TX). The TX state is now unknown: call "
                           "dut_tx_stop before trying again, and check the settings (e.g. a bandwidth or MCS this "
                           "radio does not support).")
    report = tx_settings_report(settings, tx_power_dbm, he_gi_ltf)
    state.tx.set("on", "dut_tx_start (TLV2 _OP_TX accepted)", report)
    LOGGER.info("dut_tx_start %s on %s", report, RADIO_SECTIONS[settings.band])
    return {"settings": report, "radio": radio_report(settings.band, radio),
            "tlv_params": {name: value.hex(":").upper() if name in ("rxStation", "txStation", "bssid")
                           else value.decode() for name, value in params},
            "device": device.description,
            "note": "The DUT transmits continuously until dut_tx_stop. Measure it with cmp180_measure_tx using the "
                    "same band, channel, bandwidth_mhz, standard and mcs / rate_mbps.",
            "dut_state": state.report()}


def tx_stop(qmsl: Qmsl, dut_config: DutConfig, state: DutState) -> dict[str, Any]:
    """Send TX off to every radio of the DUT file (allowed in any state).

    Args:
        qmsl: Loaded QMSL.
        dut_config: Checked DUT file.
        state: DUT state (off when every radio accepted, else unknown).

    Returns:
        dict[str, Any]: stopped (True), radios, device and dut_state.

    Raises:
        DutError: DUT not listed (state unchanged) or a radio refused TX off (state unknown).
        QmslError: QMSL cannot connect, load the DUT library or select an instance.
    """
    device = _listed_device(qmsl, dut_config)
    with qmsl.open(device, dut_config.dll_id) as link:
        radios = tx_off_all(link, dut_config, state)
    refused = [radio["dut_file_section"] for radio in radios if not radio["tx_off_accepted"]]
    if refused:
        state.tx.set("unknown", f"dut_tx_stop: TX off refused on {', '.join(refused)}")
        raise DutError(f"TX off was not accepted on {', '.join(refused)} (accepted on the other radios), so the DUT "
                       "may still transmit; the TX state is now unknown. The DUT FTM program may have stopped: call "
                       "dut_enter_ftm to check it, or check the DUT itself.")
    state.all_tx_off(dut_config.dll_id, "dut_tx_stop (TX off accepted on every radio)")
    return {"stopped": True, "radios": radios, "device": device.description, "dut_state": state.report()}
