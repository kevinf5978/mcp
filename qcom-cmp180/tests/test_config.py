"""Tests for qcom_cmp180_mcp.config: valid files and the error message for each mistake a user can make."""

from pathlib import Path

import pytest

from qcom_cmp180_mcp.config import (DEFAULT_QMSL_DLL, AdbTransport, ConfigError, Radio, SshTransport,
                                    TelnetTransport, load_dut_config, load_settings)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VALID_LINES = {
    "host": 'host = "10.0.0.5"',
    "port": "port = 5026",
    "meas_connector": 'meas_connector = "1.RF2.4"',
    "gen_connector": 'gen_connector = "1.RF2.5"',
    "meas_cable_loss_db": "meas_cable_loss_db = 22.5",
    "gen_cable_loss_db": "gen_cable_loss_db = 21",
}


def settings_text(**changes: str | None) -> str:
    """Return a valid settings file with some lines replaced or removed.

    Args:
        **changes: Key -> replacement line, or None to leave the key out.

    Returns:
        str: TOML text with a [cmp180] section.
    """
    lines = {**VALID_LINES, **changes}
    return "[cmp180]\n" + "".join(f"{line}\n" for line in lines.values() if line is not None)


def write_settings(tmp_path: Path, text: str, encoding: str = "utf-8") -> Path:
    """Write a settings file in a temporary folder.

    Args:
        tmp_path: pytest temporary folder.
        text: File content.
        encoding: Text encoding used to write the file.

    Returns:
        Path: The written file.
    """
    config_path = tmp_path / "settings.toml"
    config_path.write_text(text, encoding=encoding)
    return config_path


def test_example_settings_file_is_valid() -> None:
    """The shipped example file loads without errors."""
    settings = load_settings(PROJECT_ROOT / "examples" / "qcom-cmp180-mcp.toml")
    assert settings.cmp180_host == "192.168.1.206"
    assert settings.meas_connector == "1.RF2.4"
    assert settings.qmsl_dll_path == DEFAULT_QMSL_DLL


def test_example_dut_file_is_valid() -> None:
    """The example DUT file named by the example settings file loads without errors."""
    dut = load_dut_config(load_settings(PROJECT_ROOT / "examples" / "qcom-cmp180-mcp.toml"))
    assert dut.path == PROJECT_ROOT / "examples" / "dut-qcn9224-telnet.toml"
    assert dut.transport == TelnetTransport("192.168.1.250", 23, "root@RBE780:")
    assert len(dut.commands) == 12 and dut.commands[-1].startswith("/usr/sbin/ftm")
    assert dut.radios == {"2.4": Radio(0, 0, 0), "5": Radio(1, 0, 0)}


def test_all_values(tmp_path: Path) -> None:
    """Every value is read with its type; an integer loss becomes a float."""
    settings = load_settings(write_settings(tmp_path, settings_text()))
    assert settings.cmp180_host == "10.0.0.5"
    assert settings.cmp180_port == 5026
    assert settings.meas_connector == "1.RF2.4"
    assert settings.gen_connector == "1.RF2.5"
    assert settings.meas_cable_loss_db == 22.5
    assert settings.gen_cable_loss_db == 21.0
    assert isinstance(settings.gen_cable_loss_db, float)


def test_port_defaults_to_5025(tmp_path: Path) -> None:
    """port may be left out."""
    assert load_settings(write_settings(tmp_path, settings_text(port=None))).cmp180_port == 5025


def test_host_is_stripped(tmp_path: Path) -> None:
    """Spaces around the host are removed."""
    settings = load_settings(write_settings(tmp_path, settings_text(host='host = " 10.0.0.5 "')))
    assert settings.cmp180_host == "10.0.0.5"


def test_utf8_with_bom_is_accepted(tmp_path: Path) -> None:
    """A file saved as UTF-8 with BOM (some Windows editors) still loads."""
    settings = load_settings(write_settings(tmp_path, settings_text(), encoding="utf-8-sig"))
    assert settings.cmp180_host == "10.0.0.5"


def test_no_config_argument() -> None:
    """Without --config the message says how to add it to the agent's MCP settings."""
    with pytest.raises(ConfigError, match="--config"):
        load_settings(None)


def test_file_not_found(tmp_path: Path) -> None:
    """A wrong path is reported with the path."""
    missing = tmp_path / "missing.toml"
    with pytest.raises(ConfigError, match="not found") as error:
        load_settings(missing)
    assert str(missing) in str(error.value)


@pytest.mark.parametrize("value", ["192.168.1.206", "cmp180-lab", "192.168.1.206   # lab"])
def test_unquoted_text_points_to_line_and_quotes(tmp_path: Path, value: str) -> None:
    """An unquoted text value (IP, name, with comment) reports the line, the key and the quote hint.

    Args:
        tmp_path: pytest temporary folder.
        value: Unquoted value as a user would type it.
    """
    config_path = write_settings(tmp_path, "# comment\n" + settings_text(host=f"host = {value}"))
    with pytest.raises(ConfigError) as error:
        load_settings(config_path)
    message = str(error.value)
    assert "line 3" in message
    assert "value of host looks like text without quotes" in message


def test_other_syntax_error_has_no_quote_hint(tmp_path: Path) -> None:
    """A syntax error that is not an unquoted value does not get the misleading quote hint."""
    with pytest.raises(ConfigError) as error:
        load_settings(write_settings(tmp_path, '[cmp180\nhost = "10.0.0.5"\n'))
    assert "line 1" in str(error.value)
    assert "without quotes" not in str(error.value)


def test_not_utf8(tmp_path: Path) -> None:
    """A file saved in a legacy code page is rejected with the fix."""
    config_path = tmp_path / "settings.toml"
    config_path.write_bytes(("# 設定\n" + settings_text()).encode("big5"))
    with pytest.raises(ConfigError, match="UTF-8"):
        load_settings(config_path)


def test_missing_section(tmp_path: Path) -> None:
    """A missing [cmp180] table is named."""
    with pytest.raises(ConfigError, match=r"missing section \[cmp180\]"):
        load_settings(write_settings(tmp_path, 'host = "10.0.0.5"\n'))


@pytest.mark.parametrize("key", ["host", "meas_connector", "gen_connector", "meas_cable_loss_db", "gen_cable_loss_db"])
def test_missing_required_key(tmp_path: Path, key: str) -> None:
    """Each required key is named when it is missing.

    Args:
        tmp_path: pytest temporary folder.
        key: Key left out.
    """
    with pytest.raises(ConfigError, match=rf"missing {key} in \[cmp180\]"):
        load_settings(write_settings(tmp_path, settings_text(**{key: None})))


def test_host_not_text(tmp_path: Path) -> None:
    """A number instead of text is reported with the quote hint."""
    with pytest.raises(ConfigError, match="must be text"):
        load_settings(write_settings(tmp_path, settings_text(host="host = 5025")))


def test_empty_connector(tmp_path: Path) -> None:
    """An empty text value is rejected."""
    with pytest.raises(ConfigError, match="meas_connector in \\[cmp180\\] is empty"):
        load_settings(write_settings(tmp_path, settings_text(meas_connector='meas_connector = "  "')))


@pytest.mark.parametrize("host", ["http://10.0.0.5", "10.0.0.5:5025", "10.0.0.5/deviceui"])
def test_host_with_scheme_port_or_path(tmp_path: Path, host: str) -> None:
    """A URL, port or path in host is rejected; only the address is allowed.

    Args:
        tmp_path: pytest temporary folder.
        host: Wrong host value.
    """
    with pytest.raises(ConfigError, match="IP address or host name only"):
        load_settings(write_settings(tmp_path, settings_text(host=f'host = "{host}"')))


@pytest.mark.parametrize("line", ['port = "5025"', "port = 0", "port = 65536", "port = true", "port = 5025.0"])
def test_wrong_port(tmp_path: Path, line: str) -> None:
    """port must be a whole number 1-65535 without quotes.

    Args:
        tmp_path: pytest temporary folder.
        line: Wrong port line.
    """
    with pytest.raises(ConfigError, match="whole number from 1 to 65535"):
        load_settings(write_settings(tmp_path, settings_text(port=line)))


def test_negative_cable_loss(tmp_path: Path) -> None:
    """A loss written as a negative number (a common habit) is rejected with the positive form."""
    with pytest.raises(ConfigError, match="positive number") as error:
        load_settings(write_settings(tmp_path, settings_text(meas_cable_loss_db="meas_cable_loss_db = -22")))
    assert "meas_cable_loss_db = 22.0" in str(error.value)


@pytest.mark.parametrize("value", ['"22"', "true", "nan", "inf"])
def test_cable_loss_not_a_number(tmp_path: Path, value: str) -> None:
    """A loss in quotes, a boolean or a non-finite number is rejected.

    Args:
        tmp_path: pytest temporary folder.
        value: Wrong TOML value.
    """
    with pytest.raises(ConfigError, match="must be a number of dB"):
        load_settings(write_settings(tmp_path, settings_text(gen_cable_loss_db=f"gen_cable_loss_db = {value}")))


def test_unknown_key(tmp_path: Path) -> None:
    """A misspelled key is reported instead of being ignored."""
    text = settings_text(gen_cable_loss_db=None) + "gen_cable_los_db = 22.0\n"
    with pytest.raises(ConfigError, match="unknown key"):
        load_settings(write_settings(tmp_path, text))

DUT_TEXT = """[transport]
type = "telnet"
host = "192.168.1.250"
prompt = "root@RBE780:"

[ftm]
command_timeout_s = 30
commands = '''
wifi down
# insmod disabled for a test

/usr/sbin/ftm -n -c /lib/firmware/ftm.conf &
'''

[quts]
match = "192.168.1.250"
wait_timeout_s = 120

[qmsl]
dll_id = "QCN9224"

[radio.5g]
instance = 1
rf_mode = 0
phy_id = 0
"""


def write_dut_files(tmp_path: Path, dut_text: str) -> Path:
    """Write a settings file whose [dut] config points to a DUT file next to it.

    Args:
        tmp_path: pytest temporary folder.
        dut_text: DUT file content.

    Returns:
        Path: The settings file.
    """
    (tmp_path / "dut.toml").write_text(dut_text, encoding="utf-8")
    return write_settings(tmp_path, settings_text() + '[dut]\nconfig = "dut.toml"\n')


def test_dut_and_qmsl_sections_are_optional(tmp_path: Path) -> None:
    """Without [dut] the CMP180 tools still work; the QMSL DLL defaults to the QDART path."""
    settings = load_settings(write_settings(tmp_path, settings_text()))
    assert settings.dut_config_path is None
    assert settings.qmsl_dll_path == DEFAULT_QMSL_DLL
    with pytest.raises(ConfigError, match=r"(?s)No DUT file is set.*\[dut\]"):
        load_dut_config(settings)


def test_relative_paths_start_at_the_settings_folder(tmp_path: Path) -> None:
    """A relative DUT file or DLL path is taken from the folder of the settings file."""
    text = settings_text() + '[dut]\nconfig = "dut.toml"\n[qmsl]\ndll_path = "qmsl/QMSL_MSVC10R.dll"\n'
    settings = load_settings(write_settings(tmp_path, text))
    assert settings.dut_config_path == tmp_path / "dut.toml"
    assert settings.qmsl_dll_path == tmp_path / "qmsl" / "QMSL_MSVC10R.dll"


def test_dut_file_values(tmp_path: Path) -> None:
    """Every DUT file value is read; blank and # lines are left out of the commands; telnet port defaults to 23."""
    dut = load_dut_config(load_settings(write_dut_files(tmp_path, DUT_TEXT)))
    assert dut.transport == TelnetTransport(host="192.168.1.250", port=23, prompt="root@RBE780:")
    assert dut.commands == ("wifi down", "/usr/sbin/ftm -n -c /lib/firmware/ftm.conf &")
    assert (dut.command_timeout_s, dut.quts_match, dut.quts_wait_timeout_s) == (30.0, "192.168.1.250", 120.0)
    assert dut.dll_id == "QCN9224"
    assert dut.radios == {"5": Radio(instance=1, rf_mode=0, phy_id=0)}


def test_dut_file_missing(tmp_path: Path) -> None:
    """A wrong DUT file path names the file and the setting to fix."""
    settings = load_settings(write_settings(tmp_path, settings_text() + '[dut]\nconfig = "missing.toml"\n'))
    with pytest.raises(ConfigError, match=r"DUT file not found: .*missing\.toml\. Check config in the \[dut\]"):
        load_dut_config(settings)


@pytest.mark.parametrize(("old", "new", "message"), [
    ('type = "telnet"', 'type = "serial"',
     r'type = "serial" in \[transport\] is not supported in this version; supported: telnet, ssh, adb'),
    ('prompt = "root@RBE780:"', 'prompt = "root@RBE780:"\nusername = "root"', r"unknown key\(s\) username"),
    ("[qmsl]", "[qmls]", r"unknown section\(s\) qmls"),
    ("instance = 1", "instance = -1", r"instance in \[radio\.5g\] must be a whole number >= 0"),
    ("[radio.5g]", "[radio.5ghz]", r"unknown table \[radio\.5ghz\]"),
    ("wait_timeout_s = 120", 'wait_timeout_s = "120"', "must be a number of seconds > 0"),
    ('host = "192.168.1.250"', "host = 192.168.1.250", "looks like text without quotes"),
    ("[quts]", "[quts]\nmatsh = 1", r"unknown key\(s\) matsh in \[quts\]"),
])
def test_dut_file_mistakes(tmp_path: Path, old: str, new: str, message: str) -> None:
    """Each common DUT file mistake is reported with where and how to fix it.

    Args:
        tmp_path: pytest temporary folder.
        old: Valid text to replace.
        new: Wrong text.
        message: Expected part of the error message.
    """
    settings = load_settings(write_dut_files(tmp_path, DUT_TEXT.replace(old, new, 1)))
    with pytest.raises(ConfigError, match=message):
        load_dut_config(settings)


def test_dut_file_without_radio(tmp_path: Path) -> None:
    """A DUT file without any [radio.*] table says which tables to add."""
    settings = load_settings(write_dut_files(tmp_path, DUT_TEXT.split("[radio.5g]", maxsplit=1)[0]))
    with pytest.raises(ConfigError, match=r"missing \[radio\.2g\], \[radio\.5g\] or \[radio\.6g\]"):
        load_dut_config(settings)


TELNET_TRANSPORT = """[transport]
type = "telnet"
host = "192.168.1.250"
prompt = "root@RBE780:"
"""


def write_transport(tmp_path: Path, transport: str) -> Path:
    """Write settings and a DUT file whose [transport] table is replaced.

    Args:
        tmp_path: pytest temporary folder.
        transport: New [transport] table text.

    Returns:
        Path: The settings file.
    """
    return write_dut_files(tmp_path, DUT_TEXT.replace(TELNET_TRANSPORT, transport, 1))


def test_ssh_transport(tmp_path: Path) -> None:
    """ssh reads host, username and the key file (relative to the DUT file); the port defaults to 22."""
    path = write_transport(tmp_path, '[transport]\ntype = "ssh"\nhost = "192.168.1.250"\nusername = "root"\n'
                                     'identity_file = "keys/id_ed25519"\nprompt = "root@RBE780:"\n')
    dut = load_dut_config(load_settings(path))
    assert dut.transport == SshTransport(host="192.168.1.250", port=22, username="root", password=None,
                                         identity_file=tmp_path / "keys" / "id_ed25519", prompt="root@RBE780:")


@pytest.mark.parametrize("password", [" S3cret pw! ", ""])
def test_ssh_password(tmp_path: Path, password: str) -> None:
    """password is kept exactly as written ("" = no password) and never shows in the repr of the settings.

    Args:
        tmp_path: pytest temporary folder.
        password: Password in the DUT file.
    """
    path = write_transport(tmp_path, '[transport]\ntype = "ssh"\nhost = "h"\nport = 2222\nusername = "root"\n'
                                     f'password = "{password}"\nprompt = "#"\n')
    dut = load_dut_config(load_settings(path))
    assert dut.transport == SshTransport(host="h", port=2222, username="root", password=password,
                                         identity_file=None, prompt="#")
    if password:
        assert password not in repr(dut) and password not in repr(dut.transport)


def test_adb_transport(tmp_path: Path) -> None:
    """adb needs only the prompt; adb_path, serial and connect may be left out."""
    dut = load_dut_config(load_settings(write_transport(tmp_path, '[transport]\ntype = "adb"\nprompt = "#"\n')))
    assert dut.transport == AdbTransport(adb_path=None, serial=None, connect=None, prompt="#")
    path = write_transport(tmp_path, '[transport]\ntype = "adb"\nadb_path = "C:/platform-tools/adb.exe"\n'
                                     'connect = "192.168.1.250:5555"\nprompt = "#"\n')
    dut = load_dut_config(load_settings(path))
    assert dut.transport == AdbTransport(adb_path=Path("C:/platform-tools/adb.exe"), serial=None,
                                         connect="192.168.1.250:5555", prompt="#")


@pytest.mark.parametrize(("transport", "message"), [
    ('type = "ssh"\nhost = "h"\nusername = "root"\npassword = 1234\nprompt = "#"\n',
     r'password in \[transport\] must be text in double quotes.*password = "" for a DUT user with no password'),
    ('type = "ssh"\nhost = "h"\nprompt = "#"\n', r"missing username in \[transport\]"),
    ('type = "ssh"\nhost = "h"\nusername = "root"\nprompt = "#"\nssh_path = "C:/ssh.exe"\n',
     r"unknown key\(s\) ssh_path in \[transport\]\. Allowed keys: host, identity_file, password, port, prompt, type"),
    ('type = "telnet"\nhost = "h"\npassword = "x"\nprompt = "#"\n', r"unknown key\(s\) password in \[transport\]"),
    ('type = "adb"\nhost = "h"\nprompt = "#"\n', r"unknown key\(s\) host in \[transport\]"),
    ('type = "adb"\nserial = "abc"\nconnect = "10.0.0.2:5555"\nprompt = "#"\n', "not both"),
    ('type = "adb"\nserial = ""\nprompt = "#"\n', r"serial in \[transport\] is empty"),
    ('type = "adb"\n', r"missing prompt in \[transport\]"),
])
def test_transport_mistakes(tmp_path: Path, transport: str, message: str) -> None:
    """Each transport type accepts only its own keys and reports what to fix.

    Args:
        tmp_path: pytest temporary folder.
        transport: [transport] body after the table header.
        message: Expected part of the error message.
    """
    settings = load_settings(write_transport(tmp_path, "[transport]\n" + transport))
    with pytest.raises(ConfigError, match=message):
        load_dut_config(settings)
