"""R&S CMP180 control over raw-socket SCPI (no VISA): connection, error queue and the DUT signal paths.

Signal path rules (DESIGN §6 / §6.1, bench CMP180 FW 2026.40.0.96):
- Connector names are whatever the instrument catalog returns (bench: "1.RF2.4"), never hard-coded.
- The generator routes a connector group ("1.RF2.1-RF2.8"); USAGe then switches on only the DUT connector.
  Group members are listed without the instrument prefix ("RF2.4").
- Cable loss is compensated with EATTenuation, so levels and results are at the DUT.
"""

import logging
import math
import re
import socket
from dataclasses import dataclass
from types import TracebackType

from qcom_cmp180_mcp.wlan import MIN_PPDUS, TxSettings

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 10.0
CONNECT_TIMEOUT_S = 5.0
LOSS_TOLERANCE_DB = 0.01
LOG_REPLY_CHARS = 300
ERROR_ENTRY = re.compile(r'(-?\d+),"((?:[^"]|"")*)"')
QUOTED_TEXT = re.compile(r'"((?:[^"]|"")*)"')


class ScpiError(Exception):
    """CMP180 connection or instrument error; the message says what failed and how to fix it."""


@dataclass(frozen=True)
class SignalPath:
    """Connector and external attenuation read back from the CMP180 after setting them.

    Attributes:
        connector: Connector the measurement or generator uses (catalog name, e.g. "1.RF2.4").
        cable_loss_db: EATTenuation read back, dB.
    """

    connector: str
    cable_loss_db: float


def parse_quoted_list(reply: str) -> list[str]:
    """Split a reply of quoted strings, e.g. `"1.RF2.1","1.RF2.2"`.

    Args:
        reply: Raw query reply.

    Returns:
        list[str]: The strings without quotes ("" inside a string becomes ").
    """
    return [text.replace('""', '"') for text in QUOTED_TEXT.findall(reply)]


class ScpiClient:
    """One raw-socket SCPI connection to a CMP180; use it as a context manager.

    Opening checks `*IDN?` (Rohde&Schwarz, model CMP...) and empties the error queue (logging what was left),
    so later error checks only show errors caused by this connection's commands.
    A query that times out closes the connection: a late answer must not be read as the answer to the next query.
    """

    def __init__(self, host: str, port: int, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        """Store the address; nothing is sent until the connection is opened.

        Args:
            host: CMP180 IP address or host name.
            port: SCPI port (5025 by default; each smart channel has its own port).
            timeout_s: Default query timeout, seconds.
        """
        self.host = host
        self.port = port
        self.timeout_s = timeout_s
        self.idn = ""
        self._sock: socket.socket | None = None
        self._buffer = b""

    def __enter__(self) -> "ScpiClient":
        """Open the connection.

        Returns:
            ScpiClient: This client, connected and identified.
        """
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the connection.

        Args:
            exc_type: Exception type raised in the block, if any.
            exc_value: Exception raised in the block, if any.
            traceback: Its traceback, if any.
        """
        self.close()

    def open(self) -> None:
        """Connect, check the identity and empty the error queue.

        Raises:
            ScpiError: Connection refused, host not found, no answer, or the instrument is not a CMP.

        Depends on: socket (standard library).
        """
        address = f"{self.host}:{self.port}"
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_S)
        except ConnectionRefusedError as error:
            raise ScpiError(
                f"CMP180 {self.host} refused a connection on port {self.port}. Check [cmp180] port in the settings "
                "file: 5025 by default; with smart channels each channel has its own port (e.g. 5026)."
            ) from error
        except socket.gaierror as error:
            raise ScpiError(f"Cannot find host {self.host}. Check [cmp180] host in the settings file.") from error
        except TimeoutError as error:
            raise ScpiError(
                f"No answer from CMP180 at {address} within {CONNECT_TIMEOUT_S:g} s. Check [cmp180] host in the "
                "settings file, that the CMP180 is on, and that this PC is on the same network (LAN cable, IP)."
            ) from error
        except OSError as error:
            raise ScpiError(f"Cannot connect to CMP180 at {address}: {error}. Check [cmp180] host and the network.") \
                from error
        self._buffer = b""
        self.idn = self.query("*IDN?")
        fields = self.idn.split(",")
        if len(fields) < 4 or fields[0] != "Rohde&Schwarz" or not fields[1].startswith("CMP"):
            self.close()
            raise ScpiError(
                f'The instrument at {address} answers *IDN? with "{self.idn}", not an R&S CMP180. '
                "Check [cmp180] host and port in the settings file."
            )
        left_over = self.read_errors()
        if left_over:
            logger.warning("CMP180 error queue had entries from before this connection: %s", left_over)

    def close(self) -> None:
        """Close the socket (safe to call more than once)."""
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def write(self, command: str) -> None:
        """Send a command that has no reply.

        Args:
            command: SCPI command without line end.

        Raises:
            ScpiError: The connection is closed or lost.
        """
        self._send(command)
        logger.info("SCPI %s", command)

    def query(self, command: str, timeout_s: float | None = None) -> str:
        """Send a query and return its reply line.

        Args:
            command: SCPI query without line end.
            timeout_s: Seconds to wait for the reply; None uses the client default.

        Returns:
            str: Reply without the line end.

        Raises:
            ScpiError: No reply in time (the connection is then closed), or the connection is lost.
        """
        self._send(command)
        sock = self._connected_socket()
        timeout = self.timeout_s if timeout_s is None else timeout_s
        sock.settimeout(timeout)
        try:
            while b"\n" not in self._buffer:
                chunk = sock.recv(65536)
                if not chunk:
                    self.close()
                    raise ScpiError(f"The CMP180 closed the connection while answering {command}.")
                self._buffer += chunk
        except TimeoutError as error:
            self.close()
            raise ScpiError(
                f"The CMP180 did not answer {command} within {timeout:g} s. The connection was closed; "
                "the next call opens a new one."
            ) from error
        except OSError as error:
            self.close()
            raise ScpiError(f"Connection to the CMP180 lost during {command}: {error}.") from error
        line, _, self._buffer = self._buffer.partition(b"\n")
        reply = line.decode("utf-8", errors="replace").strip()
        shown = reply if len(reply) <= LOG_REPLY_CHARS else reply[:LOG_REPLY_CHARS] + f"... ({len(reply)} chars)"
        logger.info("SCPI %s -> %s", command, shown)
        return reply

    def read_errors(self) -> list[str]:
        """Read and empty the error queue.

        Returns:
            list[str]: Entries such as '-221 Settings conflict;...'; empty when the reply is `0,"No error"`.

        Raises:
            ScpiError: The query fails.
        """
        reply = self.query("SYSTem:ERRor:ALL?")
        return [f"{code} {text.replace('""', '"')}" for code, text in ERROR_ENTRY.findall(reply) if code != "0"]

    def check_errors(self, action: str) -> None:
        """Raise when the commands sent since the last check left errors in the queue.

        Args:
            action: What the commands did, for the message (e.g. "setting the WLAN measurement input").

        Raises:
            ScpiError: The queue has errors (all are listed).
        """
        errors = self.read_errors()
        if errors:
            raise ScpiError(f"The CMP180 reported errors while {action}: {'; '.join(errors)}")

    def _send(self, command: str) -> None:
        """Send one command line.

        Args:
            command: SCPI text without line end.

        Raises:
            ScpiError: The connection is closed or lost.
        """
        sock = self._connected_socket()
        try:
            sock.sendall(command.encode("utf-8") + b"\n")
        except OSError as error:
            self.close()
            raise ScpiError(f"Connection to the CMP180 lost while sending {command}: {error}.") from error

    def _connected_socket(self) -> socket.socket:
        """Return the open socket.

        Returns:
            socket.socket: The connection.

        Raises:
            ScpiError: The connection was never opened or was closed after an error.
        """
        if self._sock is None:
            raise ScpiError("The connection to the CMP180 is closed; the next call opens a new one.")
        return self._sock


def set_meas_path(client: ScpiClient, connector: str, cable_loss_db: float) -> SignalPath:
    """Route the WLAN measurement to the DUT connector and compensate the cable loss.

    Args:
        client: Open connection.
        connector: Measurement input from the settings, e.g. "1.RF2.4".
        cable_loss_db: Loss from the DUT to this connector, dB.

    Returns:
        SignalPath: Connector and attenuation read back.

    Raises:
        ScpiError: The connector is not a WLAN measurement input (available names are listed), the CMP180
            reports an error, or the read-back differs from the request.
    """
    available = parse_quoted_list(client.query("CATalog:WLAN:MEAS1:SPATh?"))
    if connector not in available:
        raise ScpiError(
            f'meas_connector "{connector}" is not a WLAN measurement input of this CMP180. '
            f"Set [cmp180] meas_connector in the settings file to one of: {', '.join(available)}."
        )
    client.write("CONFigure:WLAN:MEAS1:SPATh STANdalone")
    client.write(f'ROUTe:WLAN:MEAS1:SPATh "{connector}"')
    client.write(f"CONFigure:WLAN:MEAS1:RFSettings:EATTenuation {cable_loss_db:g}")
    client.check_errors("setting the WLAN measurement input")
    routed = parse_quoted_list(client.query("ROUTe:WLAN:MEAS1:SPATh?"))
    if routed != [connector]:
        raise ScpiError(f'The CMP180 measurement input reads back {routed} instead of "{connector}".')
    loss = _read_loss(client, "CONFigure:WLAN:MEAS1:RFSettings:EATTenuation?", cable_loss_db)
    return SignalPath(connector=connector, cable_loss_db=loss)


def split_instrument_prefix(connector: str) -> tuple[str, str]:
    """Split a catalog connector name into its instrument prefix and the name used inside generator groups.

    Args:
        connector: e.g. "1.RF2.4" (bench) or "RF2.4" (catalog without instrument number).

    Returns:
        tuple[str, str]: ("1.", "RF2.4") or ("", "RF2.4").
    """
    prefix, separator, rest = connector.partition(".")
    if separator and prefix.isdigit():
        return prefix + ".", rest
    return "", connector


def set_gen_path(client: ScpiClient, connector: str, cable_loss_db: float) -> SignalPath:
    """Route the GPRF generator to the DUT connector only and compensate the cable loss.

    Call it only while the generator is off: it may switch the routed group while searching for the connector.

    Args:
        client: Open connection.
        connector: Generator output from the settings, e.g. "1.RF2.4".
        cable_loss_db: Loss from this connector to the DUT, dB.

    Returns:
        SignalPath: Connector and attenuation read back.

    Raises:
        ScpiError: The connector is in no generator group (available names are listed; the original route is
            restored), the CMP180 reports an error, or the read-back differs from the request.
    """
    group_prefix, member = split_instrument_prefix(connector)
    original_route = parse_quoted_list(client.query("ROUTe:GPRF:GEN1:SPATh?"))
    groups = [group for group in parse_quoted_list(client.query("CATalog:GPRF:GEN1:SPATh?"))
              if group.startswith(group_prefix)]
    seen: list[str] = []
    for group in groups:
        client.write(f'ROUTe:GPRF:GEN1:SPATh "{group}"')
        members = parse_quoted_list(client.query("CATalog:GPRF:GEN1:SPATh:GROup:CONNector?"))
        seen.extend(group_prefix + name for name in members)
        if member in members:
            return _use_group_member(client, group, members, connector, cable_loss_db)
    if original_route:
        client.write(f'ROUTe:GPRF:GEN1:SPATh "{original_route[0]}"')
    client.check_errors("searching the generator connector groups")
    raise ScpiError(
        f'gen_connector "{connector}" is not a generator output of this CMP180. '
        f"Set [cmp180] gen_connector in the settings file to one of: {', '.join(seen)}."
    )


def _use_group_member(
    client: ScpiClient, group: str, members: list[str], connector: str, cable_loss_db: float
) -> SignalPath:
    """Switch on one connector of the routed group, set the attenuation and verify by read-back.

    Args:
        client: Open connection with `group` routed.
        group: Routed connector group, e.g. "1.RF2.1-RF2.8".
        members: Group members in USAGe order, e.g. ["RF2.1", ..., "RF2.8"].
        connector: Connector to switch on, e.g. "1.RF2.4" (member "RF2.4").
        cable_loss_db: Loss from the connector to the DUT, dB.

    Returns:
        SignalPath: Connector and attenuation read back.

    Raises:
        ScpiError: The CMP180 reports an error or the read-back differs from the request.
    """
    member = split_instrument_prefix(connector)[1]
    usage = ",".join("ON" if name == member else "OFF" for name in members)
    client.write(f"CONFigure:GPRF:GEN1:SPATh:USAGe {usage}")
    client.write("SOURce:GPRF:GEN1:SEQuencer:RFSettings:SPATh:CSET GLOBal")
    client.write(f"SOURce:GPRF:GEN1:RFSettings:EATTenuation {cable_loss_db:g}")
    client.check_errors("setting the generator output")
    routed = parse_quoted_list(client.query("ROUTe:GPRF:GEN1:SPATh?"))
    usage_read = client.query("CONFigure:GPRF:GEN1:SPATh:USAGe?").replace(" ", "")
    if routed != [group] or usage_read != usage:
        raise ScpiError(
            f'The CMP180 generator route reads back {routed} / {usage_read} instead of "{group}" / {usage}.'
        )
    loss = _read_loss(client, "SOURce:GPRF:GEN1:RFSettings:EATTenuation?", cable_loss_db)
    return SignalPath(connector=connector, cable_loss_db=loss)


def _read_loss(client: ScpiClient, query: str, expected_db: float) -> float:
    """Read back an EATTenuation value and compare it with the request.

    Args:
        client: Open connection.
        query: EATTenuation query.
        expected_db: Value that was set, dB.

    Returns:
        float: Value read back, dB.

    Raises:
        ScpiError: The reply is not a number or differs by more than LOSS_TOLERANCE_DB.
    """
    reply = client.query(query)
    try:
        loss = float(reply)
    except ValueError as error:
        raise ScpiError(f"Unexpected reply to {query}: {reply!r}.") from error
    if not math.isclose(loss, expected_db, abs_tol=LOSS_TOLERANCE_DB):
        raise ScpiError(f"The CMP180 set the external attenuation to {loss:g} dB instead of {expected_db:g} dB.")
    return loss


MEAS = "CONFigure:WLAN:MEAS1"
MEV = "WLAN:MEAS1:MEValuation"
BANDWIDTHS = {20: "BW20mhz", 40: "BW40mhz", 80: "BW80mhz", 160: "BW16mhz"}
FREQUENCY_BANDS = {"2.4": "B24Ghz", "5": "B5GHz", "6": "B6GHz"}
TRIGGER_TIMEOUT_S = 2
MEASUREMENT_TIMEOUT_S = 10
MEASURE_TX_MAX_S = MEASUREMENT_TIMEOUT_S + 10
USER_MARGIN_DB = 2
LEVEL_RANGING_INTERVAL_S = 0.05
TRIGGER_MIN_GAP_S = 5e-6
# MODulation:AVERage? field order: RsCMPX_WlanMeas 5.0.80 docs (27 fields); FW 2026.40 appends more, ignored here.
MODULATION_FIELDS = 27
RELIABILITY_MEANINGS = {
    0: "no error",
    1: "measurement timeout: fewer PPDUs than the statistic count arrived in time (DUT sends too few or too short)",
    3: "overdriven: the signal is stronger than expected (check cable loss)",
    4: "underdriven: the signal is weaker than expected (check cable loss and connector)",
    6: "trigger timeout: no burst seen (DUT not transmitting, wrong connector, frequency or cable loss)",
    7: "acquisition error",
    8: "sync error: the signal could not be demodulated (DUT not transmitting, or standard, bandwidth or frequency "
       "differ from the DUT)",
    70: "wrong standard: the DUT sends another standard than requested",
    71: "wrong bandwidth: the DUT sends another bandwidth than requested",
    73: "MIMO signal detected",
    76: "SIG CRC failed",
    79: "wrong modulation",
    86: "no symbols for measurement",
}


@dataclass(frozen=True)
class ModulationResult:  # pylint: disable=too-many-instance-attributes  # one attribute per reported result
    """Averaged OFDM modulation results; None where the CMP180 returned NCAP / NAV / INV.

    Attributes:
        reliability: Reliability indicator (0 = no error).
        mcs_index: Detected MCS index.
        modulation: Detected modulation code, e.g. "BPSK12".
        payload_symbols: OFDM symbols in the payload.
        guard_interval: Detected guard interval, e.g. "GI08".
        burst_power_dbm: RMS burst power at the DUT (cable loss compensated).
        peak_power_dbm: Peak power at the DUT.
        evm_all_db: EVM over all carriers.
        evm_data_db: EVM over data carriers.
        evm_pilot_db: EVM over pilot carriers.
        freq_error_hz: Center frequency error.
        clock_error_ppm: Symbol clock error.
    """

    reliability: int
    mcs_index: int | None
    modulation: str | None
    payload_symbols: int | None
    guard_interval: str | None
    burst_power_dbm: float | None
    peak_power_dbm: float | None
    evm_all_db: float | None
    evm_data_db: float | None
    evm_pilot_db: float | None
    freq_error_hz: float | None
    clock_error_ppm: float | None


@dataclass(frozen=True)
class TxMeasurement:
    """One TX measurement with the settings read back.

    Attributes:
        path: Measurement connector and attenuation read back.
        expected_power_dbm: Expected nominal power set by level ranging (peak power basis).
        result: Averaged modulation results.
    """

    path: SignalPath
    expected_power_dbm: float
    result: ModulationResult


def parse_modulation(reply: str) -> ModulationResult:
    """Parse a `MODulation:AVERage?` reply.

    Args:
        reply: Comma-separated values; at least MODULATION_FIELDS.

    Returns:
        ModulationResult: Parsed values.

    Raises:
        ScpiError: Too few values or no reliability number.
    """
    values = [value.strip() for value in reply.split(",")]
    if len(values) < MODULATION_FIELDS or not values[0].lstrip("-").isdigit():
        raise ScpiError(f"Unexpected WLAN modulation result ({len(values)} values): {reply[:200]!r}.")

    def number(index: int) -> float | None:
        """Return a field as float, None for NCAP / NAV / INV.

        Args:
            index: Field position.

        Returns:
            float | None: The value.
        """
        try:
            return float(values[index])
        except ValueError:
            return None

    def whole(index: int) -> int | None:
        """Return a field as int, None for NCAP / NAV / INV.

        Args:
            index: Field position.

        Returns:
            int | None: The value.
        """
        value = number(index)
        return None if value is None else int(value)

    def code(index: int) -> str | None:
        """Return an enum field, None for NCAP / NAV / INV.

        Args:
            index: Field position.

        Returns:
            str | None: The code, e.g. "BPSK12".
        """
        return None if values[index] in ("NCAP", "NAV", "INV") else values[index]

    return ModulationResult(
        reliability=int(values[0]), mcs_index=whole(2), modulation=code(3), payload_symbols=whole(4),
        guard_interval=code(7), burst_power_dbm=number(12), peak_power_dbm=number(13), evm_all_db=number(15),
        evm_data_db=number(16), evm_pilot_db=number(17), freq_error_hz=number(18), clock_error_ppm=number(19),
    )


def generator_state(client: ScpiClient) -> tuple[str, str]:
    """Read the GPRF generator state.

    Args:
        client: Open connection.

    Returns:
        tuple[str, str]: (`SOURce:GPRF:GEN1:STATe?`, `SOURce:GPRF:GEN1:SEQuencer:STATe?`), e.g. ("OFF", "RDY").
    """
    return client.query("SOURce:GPRF:GEN1:STATe?"), client.query("SOURce:GPRF:GEN1:SEQuencer:STATe?")


def measure_wlan_tx(client: ScpiClient, settings: TxSettings, connector: str, cable_loss_db: float) -> TxMeasurement:
    """Configure the WLAN measurement completely, set the level by level ranging, measure and read the results.

    The DUT must already transmit. Everything is set again on every call because the GUI can change settings
    (DESIGN §6). Trigger IF Power with the minimum gap 5 µs; statistic count 20 PPDUs (IEEE minimum).

    Args:
        client: Open connection.
        settings: Checked TX settings.
        connector: Measurement input from the settings file.
        cable_loss_db: Loss from the DUT to the connector, dB.

    Returns:
        TxMeasurement: Path read back, expected power after level ranging and the results.

    Raises:
        ScpiError: The generator is on, a setting fails, or the measurement does not finish.

    Depends on: qcom_cmp180_mcp.wlan.TxSettings.
    """
    gen_state, sequencer_state = generator_state(client)
    if gen_state != "OFF" or sequencer_state not in ("OFF", "RDY"):
        raise ScpiError(
            f"The CMP180 generator is on (state {gen_state}, sequencer {sequencer_state}); its signal would disturb "
            "the TX measurement. Turn the generator off first."
        )
    client.write(f"ABORt:{MEV}")
    path = set_meas_path(client, connector, cable_loss_db)
    for command in (
        f"{MEAS}:ISIGnal:STANdard {settings.spec.cmp180_standard}",
        f"{MEAS}:ISIGnal:RMODe SISO",
        f"{MEAS}:ISIGnal:BWIDth {BANDWIDTHS[settings.bandwidth_mhz]}",
        f"{MEAS}:RFSettings:FREQuency:BAND {FREQUENCY_BANDS[settings.band]}",
        f"{MEAS}:RFSettings:FREQuency {settings.center_frequency_mhz}E6",
        f"TRIGger:{MEV}:SOURce 'IF Power'",
        f"TRIGger:{MEV}:MGAP {TRIGGER_MIN_GAP_S:g}",
        f"TRIGger:{MEV}:TOUT {TRIGGER_TIMEOUT_S}",
        f"{MEAS}:MEValuation:RESult:ALL ON,OFF,OFF,OFF,OFF,OFF,OFF,OFF,OFF",
        f"{MEAS}:MEValuation:RESult:MODulation ON,ON,OFF,OFF",
        f"{MEAS}:MEValuation:REPetition SINGleshot",
        f"{MEAS}:MEValuation:SCOunt:MODulation {MIN_PPDUS}",
        f"{MEAS}:MEValuation:TOUT {MEASUREMENT_TIMEOUT_S}",
        f"{MEAS}:RFSettings:UMARgin {USER_MARGIN_DB}",
        f"{MEAS}:RFSettings:LRINterval {LEVEL_RANGING_INTERVAL_S:g}",
    ):
        client.write(command)
    client.check_errors("configuring the WLAN TX measurement")
    client.query(f"{MEAS}:RFSettings:LRSTart;*OPC?", timeout_s=5)
    enpower_reply = client.query(f"{MEAS}:RFSettings:ENPower?")
    try:
        expected_power = float(enpower_reply)
    except ValueError as error:
        raise ScpiError(f"Unexpected reply to ENPower? after level ranging: {enpower_reply!r}.") from error
    client.write(f"INITiate:{MEV}")
    wait_ms = (MEASUREMENT_TIMEOUT_S + 2) * 1000
    state = client.query(f"FETCh:{MEV}:STATe? {wait_ms},RDY", timeout_s=MEASUREMENT_TIMEOUT_S + 5)
    if state != "RDY":
        client.write(f"ABORt:{MEV}")
        raise ScpiError(f"The WLAN TX measurement did not finish within {MEASUREMENT_TIMEOUT_S + 2} s (state {state}).")
    result = parse_modulation(client.query(f"FETCh:{MEV}:MODulation:AVERage?"))
    client.check_errors("running the WLAN TX measurement")
    return TxMeasurement(path=path, expected_power_dbm=expected_power, result=result)
