"""Tests for qcom_cmp180_mcp.cmp180 against a fake CMP180 on 127.0.0.1 (real sockets, no instrument)."""

import logging
import socket
from collections.abc import Iterator

import pytest

from qcom_cmp180_mcp import cmp180
from qcom_cmp180_mcp.cmp180 import ScpiClient, ScpiError, parse_quoted_list, set_gen_path, set_meas_path
from qcom_cmp180_mcp.wlan import resolve_tx_settings
from tests.fake_cmp180 import BENCH_MODULATION, FakeCmp180, quoted, ready_for_tx

BENCH_ERRORS = [
    "-221,\"Settings conflict;Signal value invalid,SOURce:GPRF:GEN1:SEQuencer:LIST:SIGNal 0,'@WAVEFORM/a.wv'\"",
    '-222,"Data out of range"',
]


@pytest.fixture(name="fake")
def fixture_fake() -> Iterator[FakeCmp180]:
    """Run a fake CMP180 for one test.

    Yields:
        FakeCmp180: The running fake.
    """
    with FakeCmp180() as fake:
        yield fake


def connect(fake: FakeCmp180, timeout_s: float = 2.0) -> ScpiClient:
    """Open a client to the fake.

    Args:
        fake: Running fake.
        timeout_s: Query timeout.

    Returns:
        ScpiClient: Open client (close it in the test).
    """
    client = ScpiClient("127.0.0.1", fake.port, timeout_s=timeout_s)
    client.open()
    return client


def test_parse_quoted_list() -> None:
    """Quoted lists split on the quotes, not on commas inside a name; doubled quotes are unescaped."""
    assert parse_quoted_list('"1.RF2.1-RF2.8","a,b","say ""hi"""') == ["1.RF2.1-RF2.8", "a,b", 'say "hi"']
    assert not parse_quoted_list("")


def test_open_checks_identity_and_empties_error_queue(fake: FakeCmp180, caplog: pytest.LogCaptureFixture) -> None:
    """Opening reads *IDN?, logs errors left from before and empties the queue."""
    fake.errors.append('-113,"Undefined header"')
    with caplog.at_level(logging.WARNING), ScpiClient("127.0.0.1", fake.port) as client:
        assert client.idn.startswith("Rohde&Schwarz,CMP,")
        client.check_errors("doing nothing")
    assert "-113 Undefined header" in caplog.text
    assert fake.received[:2] == ["*IDN?", "SYSTem:ERRor:ALL?"]


def test_read_errors_keeps_commas_inside_messages(fake: FakeCmp180) -> None:
    """A bench-style error reply with commas inside the quoted text gives one entry per error."""
    with ScpiClient("127.0.0.1", fake.port) as client:
        fake.errors.extend(BENCH_ERRORS)
        errors = client.read_errors()
    assert len(errors) == 2
    assert errors[0].startswith("-221 Settings conflict;Signal value invalid,SOURce:GPRF")
    assert errors[1] == "-222 Data out of range"


def test_wrong_instrument() -> None:
    """Another instrument at the address is rejected and named."""
    with FakeCmp180(idn="Keysight Technologies,N9020A,MY1,A.1") as other:
        with pytest.raises(ScpiError, match="not an R&S CMP180") as error:
            ScpiClient("127.0.0.1", other.port).open()
    assert "N9020A" in str(error.value)


def test_connection_refused() -> None:
    """A closed port gives the port / smart channel hint."""
    with socket.create_server(("127.0.0.1", 0)) as probe:
        free_port = probe.getsockname()[1]
    with pytest.raises(ScpiError, match="refused a connection on port"):
        ScpiClient("127.0.0.1", free_port).open()


@pytest.mark.parametrize(
    ("raised", "expected"),
    [(TimeoutError("timed out"), "No answer from CMP180"), (socket.gaierror(11001, "getaddrinfo failed"),
                                                            "Cannot find host")],
)
def test_connect_failures(monkeypatch: pytest.MonkeyPatch, raised: OSError, expected: str) -> None:
    """An unreachable or unknown host gives a message that points at [cmp180] host.

    Args:
        monkeypatch: Replaces socket.create_connection.
        raised: Error the connection attempt raises.
        expected: Text the message must contain.
    """
    def fail(*args: object, **kwargs: object) -> socket.socket:
        """Raise like a failed connection attempt.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Returns:
            socket.socket: Never returns.
        """
        raise raised

    monkeypatch.setattr(cmp180.socket, "create_connection", fail)
    with pytest.raises(ScpiError, match=expected) as error:
        ScpiClient("cmp180-lab", 5025).open()
    assert "[cmp180] host" in str(error.value)


def test_query_timeout_closes_connection(fake: FakeCmp180) -> None:
    """A query without reply times out, closes the connection, and later calls say it is closed.

    Only the silent query gets the short timeout: with a 0.3 s client default, *IDN? and the error queue read while
    opening could also time out when the fake's thread starts late (a one-off failure seen once).
    """
    fake.silent.add("SYSTem:BASE:DEVice:SUBinst?")
    client = connect(fake)
    with pytest.raises(ScpiError, match="did not answer SYSTem:BASE:DEVice:SUBinst"):
        client.query("SYSTem:BASE:DEVice:SUBinst?", timeout_s=0.3)
    with pytest.raises(ScpiError, match="connection to the CMP180 is closed"):
        client.query("*IDN?")


def test_peer_closes_connection(fake: FakeCmp180) -> None:
    """The instrument closing the socket is reported, not hidden as an empty reply."""
    fake.close_on.add("*OPC?")
    client = connect(fake)
    with pytest.raises(ScpiError, match="closed the connection while answering"):
        client.query("*OPC?")
    client.close()


def test_set_meas_path(fake: FakeCmp180) -> None:
    """The measurement input is checked, routed and compensated, then read back."""
    with ScpiClient("127.0.0.1", fake.port) as client:
        path = set_meas_path(client, "1.RF2.4", 22.0)
    assert path == cmp180.SignalPath(connector="1.RF2.4", cable_loss_db=22.0)
    assert "CONFigure:WLAN:MEAS1:SPATh STANdalone" in fake.received
    assert 'ROUTe:WLAN:MEAS1:SPATh "1.RF2.4"' in fake.received
    assert "CONFigure:WLAN:MEAS1:RFSettings:EATTenuation 22" in fake.received


def test_set_meas_path_unknown_connector(fake: FakeCmp180) -> None:
    """A connector not in the catalog is rejected with the valid names, before anything is changed."""
    with ScpiClient("127.0.0.1", fake.port) as client:
        with pytest.raises(ScpiError, match='meas_connector "RF2.4" is not') as error:
            set_meas_path(client, "RF2.4", 22.0)
    assert "1.RF2.4" in str(error.value)
    assert not any(line.startswith("ROUTe:WLAN") for line in fake.received)


def test_set_meas_path_instrument_error(fake: FakeCmp180) -> None:
    """An error the CMP180 raises for the settings is reported with its text."""
    fake.fail_on["CONFigure:WLAN:MEAS1:RFSettings:EATTenuation"] = '-222,"Data out of range"'
    with ScpiClient("127.0.0.1", fake.port) as client:
        with pytest.raises(ScpiError, match="-222 Data out of range"):
            set_meas_path(client, "1.RF2.4", 200.0)


def test_set_meas_path_readback_mismatch(fake: FakeCmp180) -> None:
    """An attenuation the instrument did not take is caught by the read-back."""
    fake.ignore.add("CONFigure:WLAN:MEAS1:RFSettings:EATTenuation")
    with ScpiClient("127.0.0.1", fake.port) as client:
        with pytest.raises(ScpiError, match="external attenuation to 0 dB instead of 22 dB"):
            set_meas_path(client, "1.RF2.4", 22.0)


def test_set_gen_path(fake: FakeCmp180) -> None:
    """The group holding the connector is routed, only that connector is on, and the loss is set."""
    with ScpiClient("127.0.0.1", fake.port) as client:
        path = set_gen_path(client, "1.RF2.4", 21.5)
    assert path == cmp180.SignalPath(connector="1.RF2.4", cable_loss_db=21.5)
    assert fake.state["ROUTe:GPRF:GEN1:SPATh"] == '"1.RF2.1-RF2.8"'
    assert fake.state["CONFigure:GPRF:GEN1:SPATh:USAGe"] == "OFF,OFF,OFF,ON,OFF,OFF,OFF,OFF"
    assert fake.state["SOURce:GPRF:GEN1:SEQuencer:RFSettings:SPATh:CSET"] == "GLOBal"
    assert not any('"2.' in line for line in fake.received if line.startswith("ROUTe:GPRF:GEN1:SPATh "))


def test_set_gen_path_without_instrument_prefix(fake: FakeCmp180) -> None:
    """Catalog names without the "1." prefix (e.g. another split) still work."""
    fake.groups = {"RF2.1-RF2.8": [f"RF2.{index}" for index in range(1, 9)]}
    fake.replies["CATalog:GPRF:GEN1:SPATh?"] = quoted(list(fake.groups))
    fake.state["ROUTe:GPRF:GEN1:SPATh"] = '"RF2.1-RF2.8"'
    with ScpiClient("127.0.0.1", fake.port) as client:
        path = set_gen_path(client, "RF2.2", 22.0)
    assert path.connector == "RF2.2"
    assert fake.state["CONFigure:GPRF:GEN1:SPATh:USAGe"] == "OFF,ON,OFF,OFF,OFF,OFF,OFF,OFF"


def test_set_gen_path_unknown_connector_restores_route(fake: FakeCmp180) -> None:
    """An unknown connector lists the valid outputs and leaves the original route in place."""
    with ScpiClient("127.0.0.1", fake.port) as client:
        with pytest.raises(ScpiError, match='gen_connector "1.RF3.1" is not') as error:
            set_gen_path(client, "1.RF3.1", 22.0)
    assert "1.RF1.1" in str(error.value) and "1.RF2.8" in str(error.value)
    assert "2.RF" not in str(error.value)
    assert fake.state["ROUTe:GPRF:GEN1:SPATh"] == '"1.RF1.1-RF1.8"'


def test_set_gen_path_usage_not_taken(fake: FakeCmp180) -> None:
    """A connector switch the instrument did not take is caught by the read-back."""
    fake.ignore.add("CONFigure:GPRF:GEN1:SPATh:USAGe")
    fake.state["CONFigure:GPRF:GEN1:SPATh:USAGe"] = "ON,ON,ON,ON,ON,ON,ON,ON"
    with ScpiClient("127.0.0.1", fake.port) as client:
        with pytest.raises(ScpiError, match="generator route reads back"):
            set_gen_path(client, "1.RF2.4", 22.0)


def test_parse_modulation_bench_reply() -> None:
    """The documented 27 fields are read by position; the extra FW 2026.40 field and NCAP are tolerated."""
    result = cmp180.parse_modulation(BENCH_MODULATION)
    assert result.reliability == 0
    assert result.mcs_index == 0
    assert result.modulation == "BPSK12"
    assert result.payload_symbols == 396
    assert result.guard_interval == "GI08"
    assert result.burst_power_dbm == pytest.approx(10.98158)
    assert result.evm_all_db == pytest.approx(-15.33092)
    assert result.freq_error_hz == pytest.approx(8253.999)
    assert result.clock_error_ppm == pytest.approx(1.42943)


def test_parse_modulation_not_captured() -> None:
    """NCAP values become None instead of crashing."""
    reply = ",".join(["6"] + ["NCAP"] * 26)
    result = cmp180.parse_modulation(reply)
    assert result.reliability == 6
    assert result.evm_all_db is None and result.mcs_index is None


def test_parse_modulation_codes_not_available() -> None:
    """NAV / NCAP in the modulation and guard interval codes become None (bench: DUT off, 11a)."""
    values = BENCH_MODULATION.split(",")
    values[3], values[7] = "NAV", "NCAP"
    result = cmp180.parse_modulation(",".join(values))
    assert result.modulation is None and result.guard_interval is None


def test_parse_modulation_too_short() -> None:
    """A reply with fewer than 27 values is reported."""
    with pytest.raises(ScpiError, match="Unexpected WLAN modulation result"):
        cmp180.parse_modulation("0,1,2")


def test_measure_wlan_tx(fake: FakeCmp180) -> None:
    """The full configuration is sent, level ranging runs, and the averaged results are returned."""
    ready_for_tx(fake)
    settings = resolve_tx_settings("5", 157, 20, "11ax", 0, None)
    with ScpiClient("127.0.0.1", fake.port) as client:
        measurement = cmp180.measure_wlan_tx(client, settings, "1.RF2.4", 22.0)
    assert measurement.expected_power_dbm == pytest.approx(16.93)
    assert measurement.path.connector == "1.RF2.4"
    assert measurement.result.evm_all_db == pytest.approx(-15.33092)
    for command in ("CONFigure:WLAN:MEAS1:ISIGnal:STANdard HEOFdm", "CONFigure:WLAN:MEAS1:ISIGnal:BWIDth BW20mhz",
                    "CONFigure:WLAN:MEAS1:RFSettings:FREQuency:BAND B5GHz",
                    "CONFigure:WLAN:MEAS1:RFSettings:FREQuency 5785E6",
                    "CONFigure:WLAN:MEAS1:MEValuation:SCOunt:MODulation 20",
                    "CONFigure:WLAN:MEAS1:RFSettings:UMARgin 2", "INITiate:WLAN:MEAS1:MEValuation"):
        assert command in fake.received
    level_ranging = fake.received.index("CONFigure:WLAN:MEAS1:RFSettings:LRSTart;*OPC?")
    assert level_ranging < fake.received.index("INITiate:WLAN:MEAS1:MEValuation")


def test_measure_wlan_tx_160_mhz_string(fake: FakeCmp180) -> None:
    """160 MHz is sent as BW16mhz (RsCMPX_WlanMeas docs)."""
    ready_for_tx(fake)
    settings = resolve_tx_settings("5", 50, 160, "11ac", 0, None)
    with ScpiClient("127.0.0.1", fake.port) as client:
        cmp180.measure_wlan_tx(client, settings, "1.RF2.4", 22.0)
    assert "CONFigure:WLAN:MEAS1:ISIGnal:BWIDth BW16mhz" in fake.received


def test_measure_wlan_tx_refuses_while_generator_on(fake: FakeCmp180) -> None:
    """A running generator would disturb the TX measurement, so nothing is measured."""
    ready_for_tx(fake)
    fake.replies["SOURce:GPRF:GEN1:SEQuencer:STATe?"] = "RUN"
    settings = resolve_tx_settings("5", 157, 20, "11ax", 0, None)
    with ScpiClient("127.0.0.1", fake.port) as client:
        with pytest.raises(ScpiError, match="generator is on"):
            cmp180.measure_wlan_tx(client, settings, "1.RF2.4", 22.0)
    assert "INITiate:WLAN:MEAS1:MEValuation" not in fake.received


def test_measure_wlan_tx_not_finished(fake: FakeCmp180) -> None:
    """A measurement that is still running after the wait is aborted and reported."""
    ready_for_tx(fake)
    fake.replies["FETCh:WLAN:MEAS1:MEValuation:STATe?"] = "RUN"
    settings = resolve_tx_settings("5", 157, 20, "11ax", 0, None)
    with ScpiClient("127.0.0.1", fake.port) as client:
        with pytest.raises(ScpiError, match="did not finish"):
            cmp180.measure_wlan_tx(client, settings, "1.RF2.4", 22.0)
    assert fake.received[-1] == "ABORt:WLAN:MEAS1:MEValuation"
