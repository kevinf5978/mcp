"""Read and check the server settings file (TOML) given with `--config` and the DUT file it points to.

Both files are read again on every tool call, so a customer can fix them without restarting the agent.
Error messages name the file, the place and how to fix it, because the agent shows them to the user.
"""

import math
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

UNQUOTED_TEXT_HINT = 'Text values must be in double quotes, e.g. host = "192.168.1.206".'
DEFAULT_SCPI_PORT = 5025
DEFAULT_QMSL_DLL = Path(r"C:\Program Files (x86)\Qualcomm\QDART\QMSL\QMSL_MSVC10R.dll")
CMP180_KEYS = {"host", "port", "meas_connector", "gen_connector", "meas_cable_loss_db", "gen_cable_loss_db"}
DEFAULT_TELNET_PORT = 23
DEFAULT_SSH_PORT = 22
# [transport] keys per type; serial (needs pyserial) is not supported in this version.
TRANSPORT_KEYS = {
    "telnet": {"type", "host", "port", "prompt"},
    "ssh": {"type", "host", "port", "username", "password", "identity_file", "prompt"},
    "adb": {"type", "adb_path", "serial", "connect", "prompt"},
}
DUT_SECTIONS = {"transport", "ftm", "quts", "qmsl", "radio"}
RADIO_BANDS = {"2g": "2.4", "5g": "5", "6g": "6"}


class ConfigError(Exception):
    """The settings file is missing or wrong; the message says where and how to fix it."""


@dataclass(frozen=True)
class Settings:  # pylint: disable=too-many-instance-attributes  # one attribute per setting
    """Checked contents of the settings file.

    Attributes:
        cmp180_host: CMP180 IP address or host name, without scheme or port.
        cmp180_port: SCPI port (5025 when not given; each smart channel has its own port).
        meas_connector: CMP180 connector that receives the DUT TX signal (catalog name, e.g. "1.RF2.4").
        gen_connector: CMP180 connector that sends the RX signal to the DUT.
        meas_cable_loss_db: Loss from the DUT to meas_connector, dB (>= 0).
        gen_cable_loss_db: Loss from gen_connector to the DUT, dB (>= 0).
        dut_config_path: DUT file from [dut] config; None when the section is left out (DUT tools then refuse).
        qmsl_dll_path: QMSL DLL from [qmsl] dll_path, or the QDART default path.
    """

    cmp180_host: str
    cmp180_port: int
    meas_connector: str
    gen_connector: str
    meas_cable_loss_db: float
    gen_cable_loss_db: float
    dut_config_path: Path | None
    qmsl_dll_path: Path


@dataclass(frozen=True)
class Radio:
    """One [radio.*] table of the DUT file.

    Attributes:
        instance: QLIB_FTM_WLAN_SetInstance value.
        rf_mode: phyRFMode (0 = PHYA_ONLY, 5 = DBS_OR_SBS).
        phy_id: phyId (0 = PhyA0, 1 = PhyA1).
    """

    instance: int
    rf_mode: int
    phy_id: int


@dataclass(frozen=True)
class TelnetTransport:
    """[transport] type = "telnet".

    Attributes:
        host: DUT address.
        port: telnet port (23 when not given).
        prompt: Shell prompt text, matched as a substring.
    """

    host: str
    port: int
    prompt: str


@dataclass(frozen=True)
class SshTransport:  # pylint: disable=too-many-instance-attributes  # one attribute per [transport] key
    """[transport] type = "ssh" (paramiko; password and / or key login).

    Attributes:
        host: DUT address.
        port: SSH port (22 when not given).
        username: Login user.
        password: Login password; "" logs in with no password; None when left out. Kept out of repr so it never
            reaches a log or an error message.
        identity_file: Private key file; None when left out (with no password either, the ssh-agent and
            ~/.ssh/id_* keys are tried).
        prompt: Shell prompt text, matched as a substring.
    """

    host: str
    port: int
    username: str
    password: str | None = field(repr=False)
    identity_file: Path | None
    prompt: str


@dataclass(frozen=True)
class AdbTransport:
    """[transport] type = "adb".

    Attributes:
        adb_path: adb.exe; None searches PATH.
        serial: Device serial; None when only one device is attached.
        connect: "<IP>:<port>" for network adb (adb connect first, then used as the serial); None for USB.
        prompt: Shell prompt text, matched as a substring.
    """

    adb_path: Path | None
    serial: str | None
    connect: str | None
    prompt: str


@dataclass(frozen=True)
class DutConfig:  # pylint: disable=too-many-instance-attributes  # one attribute per DUT file value
    """Checked contents of the DUT file (DESIGN §5.2).

    Attributes:
        path: The DUT file.
        transport: How to reach the DUT shell.
        commands: Lines that put the DUT into FTM, without blank and `#` lines.
        command_timeout_s: Longest wait for the prompt after one line.
        quts_match: Text the QUTS device description must contain.
        quts_wait_timeout_s: Longest wait for the DUT to appear in QUTS.
        dll_id: QLIB_FTM_WLAN_Atheros_LoadDUT dllID, e.g. "QCN9224".
        radios: Band ("2.4", "5", "6") -> radio settings; bands left out cannot be used.
    """

    path: Path
    transport: TelnetTransport | SshTransport | AdbTransport
    commands: tuple[str, ...]
    command_timeout_s: float
    quts_match: str
    quts_wait_timeout_s: float
    dll_id: str
    radios: dict[str, Radio]


def load_settings(config_path: Path | None) -> Settings:
    """Read the settings file and check every value.

    Args:
        config_path: Path given with `--config`; None when the agent's MCP settings do not pass it.

    Returns:
        Settings: The checked values.

    Raises:
        ConfigError: The path is missing, the file cannot be read or parsed, or a value is missing or wrong.

    Depends on: tomllib (standard library).
    """
    if config_path is None:
        raise ConfigError(
            "No settings file was given. In your agent's MCP server settings, add the arguments "
            '"--config" and the full path of the settings file (TOML).'
        )
    data = _read_toml(config_path)
    cmp180 = _section(data, "cmp180", config_path)
    _reject_unknown_keys(cmp180, "cmp180", CMP180_KEYS, config_path)
    host = _text(cmp180, "cmp180", "host", config_path)
    if "/" in host or ":" in host:
        raise ConfigError(
            f"{config_path}: [cmp180] host must be the CMP180 IP address or host name only, "
            f'e.g. host = "192.168.1.206"; got "{host}". Put the port in port.'
        )
    port = _port(cmp180, "cmp180", DEFAULT_SCPI_PORT, config_path)
    dut_config_path = None
    if "dut" in data:
        dut = _section(data, "dut", config_path)
        _reject_unknown_keys(dut, "dut", {"config"}, config_path)
        dut_config_path = _file_path(dut, "dut", "config", config_path)
    qmsl_dll_path = DEFAULT_QMSL_DLL
    if "qmsl" in data:
        qmsl = _section(data, "qmsl", config_path)
        _reject_unknown_keys(qmsl, "qmsl", {"dll_path"}, config_path)
        qmsl_dll_path = _file_path(qmsl, "qmsl", "dll_path", config_path)
    return Settings(
        cmp180_host=host,
        cmp180_port=port,
        meas_connector=_text(cmp180, "cmp180", "meas_connector", config_path),
        gen_connector=_text(cmp180, "cmp180", "gen_connector", config_path),
        meas_cable_loss_db=_loss(cmp180, "cmp180", "meas_cable_loss_db", config_path),
        gen_cable_loss_db=_loss(cmp180, "cmp180", "gen_cable_loss_db", config_path),
        dut_config_path=dut_config_path,
        qmsl_dll_path=qmsl_dll_path,
    )


def load_dut_config(settings: Settings) -> DutConfig:
    """Read the DUT file named in the settings and check every value (DESIGN §5.2).

    Args:
        settings: Checked server settings.

    Returns:
        DutConfig: The checked values.

    Raises:
        ConfigError: No [dut] section, the file cannot be read or parsed, or a value is missing or wrong.

    Depends on: tomllib (standard library).
    """
    path = settings.dut_config_path
    if path is None:
        raise ConfigError(
            "No DUT file is set. Add to the settings file:\n[dut]\nconfig = \"<full path of the DUT file (TOML)>\"\n"
            "The DUT file holds the connection, the FTM commands, the QUTS match text and the radio settings."
        )
    data = _read_toml(path, "DUT file", "Check config in the [dut] section of the settings file.")
    unknown = sorted(set(data) - DUT_SECTIONS)
    if unknown:
        raise ConfigError(f"{path}: unknown section(s) {', '.join(unknown)}. "
                          f"Allowed sections: {', '.join(sorted(DUT_SECTIONS))}. Check the spelling.")
    ftm = _section(data, "ftm", path)
    _reject_unknown_keys(ftm, "ftm", {"commands", "command_timeout_s"}, path)
    commands = tuple(line.strip() for line in _text(ftm, "ftm", "commands", path).splitlines()
                     if line.strip() and not line.strip().startswith("#"))
    quts = _section(data, "quts", path)
    _reject_unknown_keys(quts, "quts", {"match", "wait_timeout_s"}, path)
    qmsl = _section(data, "qmsl", path)
    _reject_unknown_keys(qmsl, "qmsl", {"dll_id"}, path)
    return DutConfig(
        path=path,
        transport=_transport(_section(data, "transport", path), path),
        commands=commands,
        command_timeout_s=_seconds(ftm, "ftm", "command_timeout_s", path),
        quts_match=_text(quts, "quts", "match", path),
        quts_wait_timeout_s=_seconds(quts, "quts", "wait_timeout_s", path),
        dll_id=_text(qmsl, "qmsl", "dll_id", path),
        radios=_radios(data, path),
    )


def _transport(table: dict[str, Any], path: Path) -> TelnetTransport | SshTransport | AdbTransport:
    """Read the [transport] table; the allowed keys depend on type.

    Args:
        table: The [transport] table.
        path: DUT file, for relative paths and the error message.

    Returns:
        TelnetTransport | SshTransport | AdbTransport: The checked transport.

    Raises:
        ConfigError: Unsupported type, a key that type does not use, or a missing or wrong value (the message never
            contains the password).
    """
    kind = _text(table, "transport", "type", path)
    if kind not in TRANSPORT_KEYS:
        raise ConfigError(f'{path}: type = "{kind}" in [transport] is not supported in this version; '
                          f"supported: {', '.join(TRANSPORT_KEYS)}.")
    _reject_unknown_keys(table, "transport", TRANSPORT_KEYS[kind], path)
    prompt = _text(table, "transport", "prompt", path)
    if kind == "telnet":
        return TelnetTransport(host=_text(table, "transport", "host", path),
                               port=_port(table, "transport", DEFAULT_TELNET_PORT, path), prompt=prompt)
    if kind == "ssh":
        return SshTransport(host=_text(table, "transport", "host", path),
                            port=_port(table, "transport", DEFAULT_SSH_PORT, path),
                            username=_text(table, "transport", "username", path), password=_password(table, path),
                            identity_file=_optional_path(table, "transport", "identity_file", path), prompt=prompt)
    serial = _text(table, "transport", "serial", path) if "serial" in table else None
    connect = _text(table, "transport", "connect", path) if "connect" in table else None
    if serial and connect:
        raise ConfigError(f"{path}: set serial or connect in [transport], not both: with connect (network adb) the "
                          "address is used as the serial.")
    return AdbTransport(adb_path=_optional_path(table, "transport", "adb_path", path), serial=serial,
                        connect=connect, prompt=prompt)


def _password(table: dict[str, Any], path: Path) -> str | None:
    """Return the optional SSH password exactly as written (spaces kept; "" means no password).

    Args:
        table: The [transport] table.
        path: DUT file, for the error message.

    Returns:
        str | None: The password, or None when the key is left out.

    Raises:
        ConfigError: The value is not text; the message does not repeat the value.
    """
    if "password" not in table:
        return None
    password = table["password"]
    if not isinstance(password, str):
        raise ConfigError(f'{path}: password in [transport] must be text in double quotes, e.g. password = "...". '
                          'Use password = "" for a DUT user with no password.')
    return password


def _radios(data: dict[str, Any], path: Path) -> dict[str, Radio]:
    """Read the [radio.2g] / [radio.5g] / [radio.6g] tables.

    Args:
        data: Parsed DUT file.
        path: File name for the error message.

    Returns:
        dict[str, Radio]: Band ("2.4", "5", "6") -> radio settings.

    Raises:
        ConfigError: No radio table, an unknown band, or a value that is not a whole number >= 0.
    """
    radio = data.get("radio")
    if not isinstance(radio, dict) or not radio:
        raise ConfigError(f"{path}: missing [radio.2g], [radio.5g] or [radio.6g]. Add one table per band the DUT "
                          "uses, with instance, rf_mode and phy_id.")
    radios = {}
    for name, table in radio.items():
        section = f"radio.{name}"
        if name not in RADIO_BANDS or not isinstance(table, dict):
            raise ConfigError(f"{path}: unknown table [{section}]. Use [radio.2g], [radio.5g] or [radio.6g].")
        _reject_unknown_keys(table, section, {"instance", "rf_mode", "phy_id"}, path)
        values = {}
        for key in ("instance", "rf_mode", "phy_id"):
            value = table.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ConfigError(f"{path}: {key} in [{section}] must be a whole number >= 0 without quotes, "
                                  f"e.g. {key} = 0; got {value!r}.")
            values[key] = value
        radios[RADIO_BANDS[name]] = Radio(**values)
    return radios


def _read_toml(config_path: Path, label: str = "Settings file",
               not_found_hint: str = "Check the --config path in your agent's MCP server settings.") -> dict[str, Any]:
    """Read and parse the TOML file, turning every failure into a ConfigError.

    Args:
        config_path: File to read.
        label: What the file is, for the messages ("Settings file" or "DUT file").
        not_found_hint: How to fix a wrong path.

    Returns:
        dict[str, Any]: Parsed TOML tables.

    Raises:
        ConfigError: File not found or unreadable, not UTF-8, or TOML syntax error (with line and column).
    """
    try:
        raw = config_path.read_bytes()
    except FileNotFoundError as error:
        raise ConfigError(f"{label} not found: {config_path}. {not_found_hint}") from error
    except OSError as error:
        raise ConfigError(f"Cannot read {label.lower()} {config_path}: {error.strerror}.") from error
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ConfigError(f"{label} {config_path} is not UTF-8 text. Save it again with UTF-8 encoding.") from error
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        message = f"{label} {config_path} has a TOML syntax error: {error}."
        raise ConfigError(message + _unquoted_text_hint(text, error)) from error


def _unquoted_text_hint(text: str, error: tomllib.TOMLDecodeError) -> str:
    """Point out a text value without quotes on the error line (the most common mistake).

    tomllib reports it in different words: `host = abc` is "Invalid value", while `host = 192.168.1.206`
    is read as the number 192.168 followed by "Expected newline". Only the key is named, not the value.

    Args:
        text: File content.
        error: Syntax error whose message carries "at line N".

    Returns:
        str: Hint starting with a space, or "" when the line is not `key = <unquoted value>`.
    """
    match = re.search(r"at line (\d+)", str(error))
    lines = text.splitlines()
    if not match or int(match.group(1)) > len(lines):
        return ""
    key, separator, value = lines[int(match.group(1)) - 1].partition("=")
    value = value.split("#", 1)[0].strip()
    if not separator or not value or value[0] in "\"'[{":
        return ""
    try:
        tomllib.loads(f"value = {value}")
    except tomllib.TOMLDecodeError:
        return f" The value of {key.strip()} looks like text without quotes. {UNQUOTED_TEXT_HINT}"
    return ""


def _section(data: dict[str, Any], name: str, config_path: Path) -> dict[str, Any]:
    """Return a top-level table.

    Args:
        data: Parsed TOML.
        name: Table name, e.g. "cmp180".
        config_path: File name for the error message.

    Returns:
        dict[str, Any]: The table.

    Raises:
        ConfigError: The table is missing or is not a table.
    """
    table = data.get(name)
    if not isinstance(table, dict):
        raise ConfigError(f"{config_path}: missing section [{name}]. Add a line [{name}] followed by its settings.")
    return table


def _reject_unknown_keys(table: dict[str, Any], section: str, allowed: set[str], config_path: Path) -> None:
    """Reject keys the server does not use, so a misspelled key is not silently ignored.

    Args:
        table: Table to check.
        section: Table name for the error message.
        allowed: Keys the server reads from this table.
        config_path: File name for the error message.

    Raises:
        ConfigError: The table has a key outside `allowed`.
    """
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(
            f"{config_path}: unknown key(s) {', '.join(unknown)} in [{section}]. "
            f"Allowed keys: {', '.join(sorted(allowed))}. Check the spelling."
        )


def _text(table: dict[str, Any], section: str, key: str, config_path: Path) -> str:
    """Return a required, non-empty text value with surrounding spaces removed.

    Args:
        table: Table that holds the key.
        section: Table name for the error message.
        key: Key to read.
        config_path: File name for the error message.

    Returns:
        str: The value.

    Raises:
        ConfigError: The key is missing, not text, or empty.
    """
    if key not in table:
        raise ConfigError(f'{config_path}: missing {key} in [{section}]. Add a line like {key} = "...".')
    value = table[key]
    if not isinstance(value, str):
        raise ConfigError(f"{config_path}: {key} in [{section}] must be text. {UNQUOTED_TEXT_HINT}")
    value = value.strip()
    if not value:
        raise ConfigError(f"{config_path}: {key} in [{section}] is empty.")
    return value


def _loss(table: dict[str, Any], section: str, key: str, config_path: Path) -> float:
    """Return a required cable loss in dB: a number >= 0 (a loss of 22 dB is written 22, not -22).

    Args:
        table: Table that holds the key.
        section: Table name for the error message.
        key: Key to read.
        config_path: File name for the error message.

    Returns:
        float: The loss, dB.

    Raises:
        ConfigError: The key is missing, not a number, or negative.
    """
    if key not in table:
        raise ConfigError(f"{config_path}: missing {key} in [{section}]. Add a line like {key} = 22.0 (dB).")
    value = table[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigError(f"{config_path}: {key} in [{section}] must be a number of dB without quotes; got {value!r}.")
    if value < 0:
        raise ConfigError(
            f"{config_path}: {key} in [{section}] is {value:g}. Write the cable loss as a positive number "
            f"(a 22 dB loss is {key} = 22.0)."
        )
    return float(value)


def _port(table: dict[str, Any], section: str, default: int, config_path: Path) -> int:
    """Return an optional TCP port.

    Args:
        table: Table that holds the key.
        section: Table name for the error message.
        default: Port when the key is left out.
        config_path: File name for the error message.

    Returns:
        int: The port.

    Raises:
        ConfigError: The value is not a whole number from 1 to 65535.
    """
    port = table.get("port", default)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError(
            f"{config_path}: port in [{section}] must be a whole number from 1 to 65535 without quotes, "
            f"e.g. port = {default}; got {port!r}."
        )
    return port


def _seconds(table: dict[str, Any], section: str, key: str, config_path: Path) -> float:
    """Return a required time in seconds: a number > 0.

    Args:
        table: Table that holds the key.
        section: Table name for the error message.
        key: Key to read.
        config_path: File name for the error message.

    Returns:
        float: The time, s.

    Raises:
        ConfigError: The key is missing, not a number, or not > 0.
    """
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{config_path}: {key} in [{section}] must be a number of seconds > 0 without quotes, "
                          f"e.g. {key} = 30; got {value!r}.")
    return float(value)


def _optional_path(table: dict[str, Any], section: str, key: str, config_path: Path) -> Path | None:
    """Return an optional file path (see _file_path), or None when the key is left out.

    Args:
        table: Table that holds the key.
        section: Table name for the error message.
        key: Key to read.
        config_path: File that holds the table, for relative paths and the error message.

    Returns:
        Path | None: The file path, or None.

    Raises:
        ConfigError: The value is not text or is empty.
    """
    return _file_path(table, section, key, config_path) if key in table else None


def _file_path(table: dict[str, Any], section: str, key: str, config_path: Path) -> Path:
    """Return a file path; a relative path is taken from the folder of the file that holds it.

    Args:
        table: Table that holds the key.
        section: Table name for the error message.
        key: Key to read.
        config_path: Settings file or DUT file, for relative paths and the error message.

    Returns:
        Path: The file path (not checked for existence here; the user of the file reports a missing file).

    Raises:
        ConfigError: The key is missing, not text, or empty.
    """
    path = Path(_text(table, section, key, config_path))
    return path if path.is_absolute() else config_path.parent / path
