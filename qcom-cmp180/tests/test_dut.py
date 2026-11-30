"""Tests for qcom_cmp180_mcp.dut: PC checks, dut_enter_ftm flow, TX parameters, TX start / stop and the DUT state.

Everything is fake: QMSL (tests/fake_qmsl.py), the DUT shell, this PC's checks and the clock (tests/fake_dut_env.py),
so waits of 45 s take no time and no hardware or service is touched.
"""

from pathlib import Path

import pytest

from qcom_cmp180_mcp import dut
from qcom_cmp180_mcp.adb import AdbShell
from qcom_cmp180_mcp.config import AdbTransport, DutConfig, Radio, SshTransport, TelnetTransport
from qcom_cmp180_mcp.dut import DutError, check_pc, enter_ftm, tx_params, tx_start, tx_stop
from qcom_cmp180_mcp.pc import PcError
from qcom_cmp180_mcp.qmsl import OP_TX, QutsDevice
from qcom_cmp180_mcp.shell import ShellError
from qcom_cmp180_mcp.ssh import SshShell
from qcom_cmp180_mcp.telnet import TelnetShell
from qcom_cmp180_mcp.wlan import TxSettings, resolve_tx_settings
from tests.fake_dut_env import PROMPT, Bench
from tests.fake_qmsl import bench_device

COMMANDS = ("wifi down", "insmod qca_ol testmode=1", "/usr/sbin/diag_socket_log -a 192.168.1.88 &",
            "/usr/sbin/ftm -n -c /lib/firmware/ftm.conf &")


def dut_config(**changes: object) -> DutConfig:
    """Return a DUT file like the bench one (QCN9224, 2.4 / 5 GHz radios).

    Args:
        **changes: DutConfig fields to replace.

    Returns:
        DutConfig: The checked DUT file.
    """
    values: dict[str, object] = {
        "path": Path("dut.toml"), "transport": TelnetTransport("192.168.1.250", 23, PROMPT), "commands": COMMANDS,
        "command_timeout_s": 30.0, "quts_match": "192.168.1.250", "quts_wait_timeout_s": 120.0,
        "dll_id": "QCN9224", "radios": {"2.4": Radio(0, 0, 0), "5": Radio(1, 0, 0)}}
    values.update(changes)
    return DutConfig(**values)  # type: ignore[arg-type]


@pytest.fixture(name="bench")
def fixture_bench(monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Install the fakes for one test.

    Args:
        monkeypatch: pytest monkeypatch.

    Returns:
        Bench: The fakes.
    """
    return Bench(monkeypatch)


# --- PC checks -------------------------------------------------------------------------------------------------------

def test_check_pc_all_fine(bench: Bench) -> None:
    """Service running, app running, port listening: nothing is started."""
    bench.pc.connections = ["::ffff:192.168.1.250"]
    assert check_pc() == {"quts_service": "running", "quts_status_app": "running",
                          "diag_port_2500": {"listening": True, "connections": ["::ffff:192.168.1.250"]}}
    assert not bench.pc.started and not bench.pc.opened


def test_check_pc_starts_service_and_opens_app(bench: Bench) -> None:
    """A stopped service is started and waited for; a closed QUTS Status app is opened and port 2500 waited for."""
    bench.pc.service = ["stopped", "start pending", "running"]
    bench.pc.app_running = False
    bench.pc.listening = [False, False, True]
    checks = check_pc()
    assert checks["quts_service"] == "running" and checks["quts_status_app"] == "opened"
    assert bench.pc.started == ["QUTS"] and bench.pc.opened == [dut.pc.QUTS_STATUS_APP]
    assert bench.clock.now - 1000.0 == pytest.approx(3 * dut.PC_POLL_S)  # service once, port twice


def test_check_pc_service_not_installed(bench: Bench) -> None:
    """No QUTS service: install QUTS."""
    bench.pc.service = ["not installed"]
    with pytest.raises(DutError, match=r"QUTS service is not installed on this PC\. Install QUTS"):
        check_pc()


def test_check_pc_service_start_refused(bench: Bench) -> None:
    """Starting is not allowed for this user: the PcError (how to start it by hand) reaches the caller."""
    bench.pc.service = ["stopped"]
    bench.pc.start_error = PcError("The QUTS service is stopped and could not be started. Start it by hand: ...")
    with pytest.raises(PcError, match="Start it by hand"):
        check_pc()


def test_check_pc_service_never_runs(bench: Bench) -> None:
    """A service stuck in another state is reported after PC_WAIT_S."""
    bench.pc.service = ["stop pending"]
    with pytest.raises(DutError, match=r"QUTS service is stop pending\. Restart it in the Windows Services app"):
        check_pc()
    assert bench.clock.now - 1000.0 >= dut.PC_WAIT_S


def test_check_pc_app_cannot_open_but_port_listens(bench: Bench) -> None:
    """The app failing to open is only reported when port 2500 listens anyway."""
    bench.pc.app_running = False
    bench.pc.open_error = PcError("C:\\x\\QUTSStatusApp.exe was not found.")
    assert "could not be opened" in check_pc()["quts_status_app"]


def test_check_pc_port_not_listening(bench: Bench) -> None:
    """Port 2500 closed (2026-11-27 incident): refuse, say how to fix, and say that nothing was sent."""
    bench.pc.listening = [False]
    with pytest.raises(DutError, match=r"not listening on TCP port 2500.*QUTS Status app.*FTM commands were not sent "
                                       r"\(the DUT may still be in FTM\)"):
        check_pc()


# --- dut_enter_ftm ---------------------------------------------------------------------------------------------------

def test_listed_dut_ready_without_resend(bench: Bench) -> None:
    """DUT already listed: no commands, TX off on every radio of the DUT file, TX / RX off (QCN9224 cross rule)."""
    bench.library.devices = [bench_device()]
    result = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert result["status"] == "ready" and not result["commands_sent"] and bench.shell.opened == 0
    assert "were not sent" in result["message"]
    assert result["device"] == {"description": bench_device().description, "handle_id": 7}
    assert bench.tx_off_radios() == [(0, b"2412"), (1, b"5180")]
    assert [radio["dut_file_section"] for radio in result["readiness"]["radios"]] == ["radio.2g", "radio.5g"]
    assert result["dut_state"]["tx"]["state"] == "off" and result["dut_state"]["rx"]["state"] == "off"
    assert result["dut_state"]["tx"]["confirmed_at"]


def test_listed_dut_not_ready(bench: Bench) -> None:
    """DUT listed but ftm does not answer: not_ready, the user decides about resending; nothing is sent."""
    bench.library.devices = [bench_device()]
    bench.library.ftm_running = False
    result = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert result["status"] == "not_ready" and bench.shell.opened == 0
    assert "resend=true" in result["message"] and "do not resend without asking" in result["message"]
    assert len(bench.tx_off_radios()) == 2  # checked once, no retry
    assert bench.state.tx.state == "unknown" and "refused on radio.2g, radio.5g" in bench.state.tx.source


def test_listed_dut_transmitting_is_not_checked(bench: Bench) -> None:
    """While this server has the DUT transmitting, the TX-off check is skipped so the TX keeps running."""
    bench.library.devices = [bench_device()]
    bench.state.tx.set("on", "dut_tx_start", {"band_ghz": "5"})
    result = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert result["status"] == "ready" and result["readiness"]["checked"] is False
    assert not bench.library.tlvs and bench.state.tx.state == "on"


def test_send_commands_then_dut_appears(bench: Bench) -> None:
    """Not listed: the commands are sent line by line, then QUTS is polled until the DUT appears and answers."""
    bench.library.devices = [bench_device()]
    bench.library.devices_after_lists = 4
    result = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert result["status"] == "ready" and result["commands_sent"] and result["commands_sent_at"]
    assert bench.shell.sent == list(COMMANDS)
    assert [line["line"] for line in result["command_output"]] == list(COMMANDS)
    assert all(line["prompt_returned"] and "ran " in line["output"] for line in result["command_output"])
    assert bench.library.list_calls == 4 and bench.clock.sleeps == [dut.QUTS_POLL_S] * 2
    assert bench.state.ftm_sent_at is None and bench.state.tx.state == "off"


def test_waiting_then_not_listed_without_resending(bench: Bench) -> None:
    """The DUT never appears: each call stops at about 45 s ("waiting"), later calls never resend, and after
    wait_timeout_s the status becomes "not_listed"."""
    bench.pc.local_ipv4 = ["192.168.1.50"]
    first = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert first["status"] == "waiting" and first["commands_sent"]
    assert first["elapsed_s"] <= dut.ENTER_FTM_MAX_S + dut.QUTS_POLL_S
    assert "without resend" in first["message"]
    diagnostics = first["diagnostics"]
    assert diagnostics["diag_socket_log_ip"] == "192.168.1.88" and diagnostics["ip_matches"] is False
    assert diagnostics["local_ipv4"] == ["192.168.1.50"]
    assert any("192.168.1.88" in hint and "192.168.1.50" in hint for hint in diagnostics["hints"])
    assert any("Nothing is connected to TCP port 2500" in hint for hint in diagnostics["hints"])
    second = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert second["status"] == "waiting" and not second["commands_sent"] and not second["command_output"]
    assert second["commands_sent_at"] == first["commands_sent_at"]
    third = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert third["status"] == "not_listed" and "resend=true" in third["message"]
    sent_at = bench.state.ftm_sent_at
    assert sent_at is not None and bench.clock.now - sent_at <= 120.0 + dut.QUTS_POLL_S  # counted from the send
    fourth = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert fourth["status"] == "not_listed" and fourth["elapsed_s"] == 0
    assert bench.shell.opened == 1 and bench.shell.sent == list(COMMANDS)


def test_later_call_finds_dut_and_retries_readiness(bench: Bench) -> None:
    """After the commands, a later call finds the DUT; ftm still starting is retried until it answers."""
    config = dut_config(quts_wait_timeout_s=10.0)
    enter_ftm(bench.qmsl, config, bench.state, resend=False)
    bench.library.devices = [bench_device()]
    bench.library.accept = lambda instance, opcode, params: len(bench.library.tlvs) >= 4
    result = enter_ftm(bench.qmsl, config, bench.state, resend=False)
    assert result["status"] == "ready" and not result["commands_sent"]
    assert [radio["tx_off_accepted"] for radio in result["readiness"]["radios"]] == [True, True]
    assert len(bench.tx_off_radios()) == 6 and bench.shell.opened == 1


def test_short_wait_timeout_limits_the_wait(bench: Bench) -> None:
    """wait_timeout_s below 45 s limits each call's wait."""
    result = enter_ftm(bench.qmsl, dut_config(quts_wait_timeout_s=5.0), bench.state, resend=False)
    assert result["status"] == "not_listed" and result["elapsed_s"] <= 5.0 + dut.QUTS_POLL_S


def test_resend_when_listed(bench: Bench) -> None:
    """resend=true sends the commands although QUTS lists the DUT, then checks readiness."""
    bench.library.devices = [bench_device()]
    bench.state.tx.set("on", "dut_tx_start", {"band_ghz": "5", "center_frequency_mhz": 5785})
    result = enter_ftm(bench.qmsl, dut_config(), bench.state, resend=True)
    assert result["status"] == "ready" and result["commands_sent"] and bench.shell.sent == list(COMMANDS)
    assert bench.tx_off_radios() == [(0, b"2412"), (1, b"5180")]  # TX state was reset by the driver reload


def test_line_without_prompt_stops_the_commands(bench: Bench) -> None:
    """A line that does not return to the prompt stops the run; later lines are not sent and not resent later."""
    config = dut_config(commands=("wifi down", "hang", "never sent"), command_timeout_s=0.2)
    result = enter_ftm(bench.qmsl, config, bench.state, resend=False)
    assert result["status"] == "commands_incomplete"
    assert bench.shell.sent == ["wifi down", "hang"]
    assert "line 2 ('hang') did not return to the prompt" in result["message"]
    assert "1 later line(s) were not sent" in result["message"]
    assert bench.state.ftm_sent_at is not None and bench.state.tx.state == "unknown"
    again = enter_ftm(bench.qmsl, config, bench.state, resend=False)
    assert again["status"] == "waiting" and bench.shell.opened == 1


def test_connection_lost_during_commands(bench: Bench) -> None:
    """The DUT closing the connection during a line is reported with the line."""
    result = enter_ftm(bench.qmsl, dut_config(commands=("wifi down", "drop", "x")), bench.state, resend=False)
    assert result["status"] == "commands_incomplete"
    assert "line 2 ('drop') lost the connection: The DUT closed the fake connection." in result["message"]


def test_call_time_limit_stops_sending(bench: Bench) -> None:
    """A slow DUT (10 s per line) hits the 45 s call limit: the remaining lines are not sent in this call."""
    bench.shell.clock, bench.shell.seconds_per_line = bench.clock, 10.0
    config = dut_config(commands=tuple(f"line {index}" for index in range(8)))
    result = enter_ftm(bench.qmsl, config, bench.state, resend=False)
    assert result["status"] == "commands_incomplete"
    assert len(bench.shell.sent) == 5 and "call time limit (45 s) was reached after line 5" in result["message"]


def test_shell_cannot_connect(bench: Bench) -> None:
    """No DUT shell: the error reaches the caller and nothing counts as sent (the next call tries again)."""
    bench.shell.connect_error = ShellError("Cannot open telnet to the DUT at 192.168.1.250:23")
    with pytest.raises(ShellError, match="Cannot open telnet"):
        enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert bench.state.ftm_sent_at is None


def test_pc_check_failure_sends_nothing(bench: Bench) -> None:
    """With port 2500 closed nothing is listed or sent."""
    bench.pc.listening = [False]
    with pytest.raises(DutError, match="not listening on TCP port 2500"):
        enter_ftm(bench.qmsl, dut_config(), bench.state, resend=False)
    assert bench.library.list_calls == 0 and bench.shell.opened == 0


def test_diagnostics_quts_stuck(bench: Bench) -> None:
    """The DUT connected to port 2500 but not listed points at a stuck QUTS, not at resending."""
    bench.pc.connections = ["::ffff:192.168.1.250"]
    result = enter_ftm(bench.qmsl, dut_config(quts_wait_timeout_s=2.0), bench.state, resend=False)
    hints = result["diagnostics"]["hints"]
    assert result["diagnostics"]["ip_matches"] is True
    assert hints == [hints[0]] and "QUTS may be stuck" in hints[0] and "do not resend" in hints[0]


def test_make_shell_per_transport(tmp_path: Path) -> None:
    """Each [transport] type gets its shell class."""
    assert isinstance(dut.make_shell(dut_config()), TelnetShell)
    ssh = SshTransport("192.168.1.250", 22, "root", "", None, PROMPT)
    assert isinstance(dut.make_shell(dut_config(transport=ssh)), SshShell)
    adb = AdbTransport(tmp_path / "adb.exe", "abc", None, PROMPT)
    assert isinstance(dut.make_shell(dut_config(transport=adb)), AdbShell)


# --- TX parameters ---------------------------------------------------------------------------------------------------

def test_tx_params_follow_the_qrct_log() -> None:
    """HE40 MCS13 15 dBm 2x LTF + 1.6 us GI: the QRCT log values and order (MACs from the official demo)."""
    settings = resolve_tx_settings("2.4", 3, 40, "11ax", 13, None)
    params = tx_params(settings, Radio(0, 0, 0), 15, "2x_1.6")
    assert params == [
        ("wifiStandard", b"2"), ("phyId", b"0"), ("channel", b"2422"), ("txMode", b"3"), ("wlanMode", b"3"),
        ("bandwidth", b"0"), ("txPower0", b"15"), ("tpcm", b"0"),
        ("rxStation", bytes.fromhex("A0C1C0C00000")), ("txStation", bytes.fromhex("B0C1C0C00000")),
        ("bssid", bytes.fromhex("C0C1C0C00000")),
        ("rateBitIndex0", b"33"), ("rateBw", b"9"), ("nss", b"1"), ("gI", b"35"), ("enANI", b"0"),
        ("scramblerOff", b"0"), ("aifsn", b"0"), ("agg", b"0"), ("dutyCycle", b"10"), ("pktLen0", b"2048"),
        ("antenna", b"0"), ("txChain0", b"1"), ("broadcast", b"1"), ("shortGuard", b"0"), ("numPackets", b"0"),
        ("txPattern", b"4"), ("hcEnable", b"0"), ("ppduType", b"0"), ("dcm", b"0"), ("flags", b"26")]


@pytest.mark.parametrize(("band", "channel", "width", "standard", "mcs", "rate", "expected"), [
    # (wlanMode, rateBw, rateBitIndex0, gI, flags); the 5 GHz rows are the bench-verified combinations (2026-11-27)
    ("5", 157, 20, "11ax", 0, None, (b"2", b"8", b"20", b"2", b"26")),
    ("5", 151, 40, "11ax", 0, None, (b"3", b"9", b"20", b"2", b"26")),
    ("5", 155, 80, "11ax", 0, None, (b"7", b"10", b"20", b"2", b"26")),
    ("5", 157, 20, "11ac", 8, None, (b"2", b"4", b"28", b"2", b"24")),
    ("5", 157, 20, "11n", 5, None, (b"2", b"2", b"25", b"2", b"24")),
    ("5", 157, 20, "11a", None, 54, (b"2", b"1", b"17", b"2", b"24")),
    ("5", 157, 20, "11a", None, 9, (b"2", b"1", b"11", b"2", b"24")),
    ("5", 50, 160, "11ac", 0, None, (b"13", b"20", b"20", b"2", b"24")),
    ("6", 15, 160, "11ax", 12, None, (b"13", b"16", b"32", b"2", b"26")),
    ("2.4", 6, 20, "11g", None, 6, (b"2", b"1", b"10", b"2", b"24")),
])
def test_tx_params_per_standard(band: str, channel: int, width: int, standard: str, mcs: int | None,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                                rate: float | None, expected: tuple[bytes, ...]) -> None:
    """cbState, rateBw, rate index, gI and coding per standard and bandwidth.

    Args:
        band: Band.
        channel: Channel number.
        width: Bandwidth.
        standard: Standard.
        mcs: MCS.
        rate: Legacy rate.
        expected: wlanMode, rateBw, rateBitIndex0, gI, flags.
    """
    settings = resolve_tx_settings(band, channel, width, standard, mcs, rate)
    gi_ltf = "2x_0.8" if standard == "11ax" else None
    values = dict(tx_params(settings, Radio(1, 0, 0), 10, gi_ltf))
    assert (values["wlanMode"], values["rateBw"], values["rateBitIndex0"], values["gI"], values["flags"]) == expected
    assert values["channel"] == str(settings.center_frequency_mhz).encode()


@pytest.mark.parametrize(("gi_ltf", "code"), [("1x_0.8", b"18"), ("2x_0.8", b"2"), ("2x_1.6", b"35"),
                                              ("4x_0.8", b"50"), ("4x_3.2", b"52")])
def test_he_gi_ltf_codes(gi_ltf: str, code: bytes) -> None:
    """HE GI / LTF choices map to WLAN_UniversalGuardInterval values.

    Args:
        gi_ltf: Tool value.
        code: gI value sent.
    """
    settings = resolve_tx_settings("5", 157, 20, "11ax", 7, None)
    assert dict(tx_params(settings, Radio(1, 0, 0), 10, gi_ltf))["gI"] == code


# --- TX start / stop -------------------------------------------------------------------------------------------------

def he20(mcs: int = 0) -> TxSettings:
    """Return checked HE20 settings at 5785 MHz.

    Args:
        mcs: MCS.

    Returns:
        TxSettings: The settings.
    """
    return resolve_tx_settings("5", 157, 20, "11ax", mcs, None)


def test_tx_start(bench: Bench) -> None:
    """SetInstance -> StopTx -> 0.2 s -> _OP_TX on the 5 GHz radio; state on with the full settings."""
    bench.library.devices = [bench_device()]
    bench.state.tx.set("off", "test")
    result = tx_start(bench.qmsl, dut_config(), bench.state, he20(7), 15, None)
    stop, start = bench.library.tlvs
    assert (stop.instance, stop.opcode, stop.params) == (1, OP_TX, [("channel", b"5785"), ("txMode", b"0"),
                                                                     ("phyId", b"0")])
    assert start.instance == 1 and start.value("txMode") == b"3" and start.value("rateBitIndex0") == b"27"
    assert start.value("txPower0") == b"15" and start.value("gI") == b"2"
    assert bench.clock.sleeps == [dut.STOP_TO_START_S]
    assert result["radio"] == {"dut_file_section": "radio.5g", "instance": 1, "rf_mode": 0, "phy_id": 0}
    assert result["settings"]["he_gi_ltf"] == "2x_0.8" and result["settings"]["coding"] == "LDPC"
    assert result["settings"]["center_frequency_mhz"] == 5785 and result["settings"]["tx_power_dbm"] == 15
    assert result["tlv_params"]["rxStation"] == "A0:C1:C0:C0:00:00" and result["tlv_params"]["flags"] == "26"
    assert result["dut_state"]["tx"]["state"] == "on"
    assert result["dut_state"]["tx"]["settings"] == result["settings"]
    assert bench.library.called("QLIB_FTM_WLAN_Atheros_UNLoadDUT")  # disconnected; the DUT keeps transmitting


def test_tx_start_refused_when_unknown_or_on(bench: Bench) -> None:
    """Unknown state: ask the user to stop first; already on: stop first to change settings. Nothing is sent."""
    bench.library.devices = [bench_device()]
    with pytest.raises(DutError, match=r"TX state is unknown \(server start.*Ask the user to stop TX first"):
        tx_start(bench.qmsl, dut_config(), bench.state, he20(), 10, None)
    bench.state.tx.set("on", "dut_tx_start", {"channel": 157})
    with pytest.raises(DutError, match=r"already transmitting with \{'channel': 157\}.*dut_tx_stop first"):
        tx_start(bench.qmsl, dut_config(), bench.state, he20(), 10, None)
    assert not bench.library.tlvs


def test_tx_start_band_without_radio(bench: Bench) -> None:
    """A band missing from the DUT file names the section to add."""
    bench.state.tx.set("off", "test")
    settings = resolve_tx_settings("6", 5, 20, "11ax", 0, None)
    with pytest.raises(DutError, match=r"has no \[radio\.6g\] section, so the 6 GHz band cannot be used\. Add "
                                       r"\[radio\.6g\] with instance, rf_mode and phy_id"):
        tx_start(bench.qmsl, dut_config(), bench.state, settings, 10, None)


def test_tx_start_gi_ltf_only_for_11ax(bench: Bench) -> None:
    """he_gi_ltf with another standard is refused."""
    bench.state.tx.set("off", "test")
    settings = resolve_tx_settings("5", 157, 20, "11ac", 0, None)
    with pytest.raises(DutError, match="he_gi_ltf applies to 11ax only"):
        tx_start(bench.qmsl, dut_config(), bench.state, settings, 10, "2x_1.6")


def test_tx_start_dut_not_listed(bench: Bench) -> None:
    """Without the DUT in QUTS the tool points at dut_enter_ftm."""
    bench.state.tx.set("off", "test")
    with pytest.raises(DutError, match=r'no device description contains "192\.168\.1\.250".*dut_enter_ftm first'):
        tx_start(bench.qmsl, dut_config(), bench.state, he20(), 10, None)
    assert bench.state.tx.state == "off"


@pytest.mark.parametrize(("refuse_index", "message"), [(0, "did not accept TX off before TX on"),
                                                       (1, "refused the TX command")])
def test_tx_start_refused_by_dut(bench: Bench, refuse_index: int, message: str) -> None:
    """A refused StopTx or _OP_TX leaves the TX state unknown.

    Args:
        bench: Fakes.
        refuse_index: Which TLV the DUT refuses (0 = StopTx, 1 = TX on).
        message: Expected message part.
    """
    bench.library.devices = [bench_device()]
    bench.library.accept = lambda instance, opcode, params: len(bench.library.tlvs) != refuse_index
    bench.state.tx.set("off", "test")
    with pytest.raises(DutError, match=message):
        tx_start(bench.qmsl, dut_config(), bench.state, he20(), 10, None)
    assert bench.state.tx.state == "unknown"


def test_tx_stop_every_radio(bench: Bench) -> None:
    """TX off goes to every radio, the transmitting one on its own channel; TX and (QCN9224) RX become off."""
    bench.library.devices = [bench_device()]
    bench.state.tx.set("on", "dut_tx_start", {"band_ghz": "5", "center_frequency_mhz": 5785})
    result = tx_stop(bench.qmsl, dut_config(), bench.state)
    assert result["stopped"] is True and bench.tx_off_radios() == [(0, b"2412"), (1, b"5785")]
    assert [radio["channel_mhz"] for radio in result["radios"]] == [2412, 5785]
    assert result["dut_state"]["tx"]["state"] == "off" and result["dut_state"]["rx"]["state"] == "off"
    assert bench.state.tx.settings is None


def test_tx_stop_other_model_keeps_rx(bench: Bench) -> None:
    """Without bench data on the cross-stop behaviour, another model keeps RX unknown."""
    bench.library.devices = [bench_device()]
    tx_stop(bench.qmsl, dut_config(dll_id="WCN7850"), bench.state)
    assert bench.state.tx.state == "off" and bench.state.rx.state == "unknown"


def test_tx_stop_refused(bench: Bench) -> None:
    """A radio refusing TX off is an error and the state becomes unknown, never "off" from memory."""
    bench.library.devices = [bench_device()]
    bench.library.accept = lambda instance, opcode, params: instance != 1
    bench.state.tx.set("off", "test")
    with pytest.raises(DutError, match=r"TX off was not accepted on radio\.5g .*TX state is now unknown"):
        tx_stop(bench.qmsl, dut_config(), bench.state)
    assert bench.state.tx.state == "unknown"


def test_tx_stop_not_listed(bench: Bench) -> None:
    """DUT not in QUTS: error, state unchanged."""
    with pytest.raises(DutError, match="dut_enter_ftm first"):
        tx_stop(bench.qmsl, dut_config(), bench.state)
    assert bench.state.tx.state == "unknown" and "server start" in bench.state.tx.source


def test_other_device_in_quts_is_not_the_dut(bench: Bench) -> None:
    """Only a description containing [quts] match counts."""
    bench.library.devices = [QutsDevice(1, 1, "COM7 phone")]
    with pytest.raises(DutError, match="dut_enter_ftm first"):
        tx_stop(bench.qmsl, dut_config(), bench.state)
