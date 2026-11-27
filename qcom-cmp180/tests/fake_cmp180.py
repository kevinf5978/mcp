"""A minimal fake CMP180 SCPI server on 127.0.0.1 for tests (raw socket, one command per line).

It stores the value of every command, answers queries from fixed replies or stored values, and can inject
errors, ignore commands, stay silent or drop the connection. Catalog contents follow the bench CMP180
(FW 2026.40.0.96): generator groups "1.RF2.1-RF2.8" with members "RF2.1".."RF2.8".
"""

import socket
import threading

BENCH_IDN = "Rohde&Schwarz,CMP,1201.0002k18/101603,2026.40.0.96"
NO_ERROR = '0,"No error"'


def bench_groups() -> dict[str, list[str]]:
    """Return the generator connector groups of the bench CMP180 and their members.

    Returns:
        dict[str, list[str]]: Group name -> member names in USAGe order.
    """
    return {
        f"{instrument}.RF{bench}.1-RF{bench}.8": [f"RF{bench}.{index}" for index in range(1, 9)]
        for instrument in (1, 2)
        for bench in (1, 2)
    }


def quoted(names: list[str]) -> str:
    """Join names as a SCPI list of quoted strings.

    Args:
        names: Names to quote.

    Returns:
        str: e.g. '"a","b"'.
    """
    return ",".join(f'"{name}"' for name in names)


class FakeCmp180:  # pylint: disable=too-many-instance-attributes  # each attribute is a test knob
    """Fake instrument; start it with `with FakeCmp180() as fake:` and connect to 127.0.0.1:fake.port.

    Attributes:
        idn: Reply to *IDN?.
        groups: Generator group name -> members; CATalog:GPRF:GEN1:SPATh:GROup:CONNector? answers for the routed group.
        replies: Fixed replies for queries (header with "?").
        state: Stored values of commands, returned by the matching query.
        errors: Error queue entries, e.g. '-222,"Data out of range"'; emptied by SYSTem:ERRor:ALL?.
        fail_on: Command header -> error entry added instead of storing the value.
        ignore: Command headers whose value is silently not stored.
        silent: Queries that never get a reply.
        close_on: Lines after which the fake closes the connection.
        received: Every line received, in order.
    """

    def __init__(self, idn: str = BENCH_IDN) -> None:
        """Prepare the bench-like catalogs and state; nothing listens until __enter__.

        Args:
            idn: Reply to *IDN?.
        """
        self.idn = idn
        self.groups = bench_groups()
        self.replies = {
            "CATalog:WLAN:MEAS1:SPATh?": quoted([f"1.RF{bench}.{index}" for bench in (1, 2) for index in range(1, 9)]),
            "CATalog:GPRF:GEN1:SPATh?": quoted(list(self.groups)),
        }
        self.state = {
            "ROUTe:GPRF:GEN1:SPATh": '"1.RF1.1-RF1.8"',
            "ROUTe:WLAN:MEAS1:SPATh": '"1.RF1.1"',
            "CONFigure:WLAN:MEAS1:RFSettings:EATTenuation": "0.000000E+00",
            "SOURce:GPRF:GEN1:RFSettings:EATTenuation": "0.000000E+00",
        }
        self.errors: list[str] = []
        self.fail_on: dict[str, str] = {}
        self.ignore: set[str] = set()
        self.silent: set[str] = set()
        self.close_on: set[str] = set()
        self.received: list[str] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._thread = threading.Thread(target=self._serve, daemon=True)

    @property
    def port(self) -> int:
        """Return the TCP port the fake listens on.

        Returns:
            int: Port number.
        """
        return int(self._listener.getsockname()[1])

    def __enter__(self) -> "FakeCmp180":
        """Start serving in a background thread.

        Returns:
            FakeCmp180: This fake.
        """
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Stop listening.

        Args:
            *exc_info: Exception information from the with block (ignored).
        """
        self._listener.close()
        self._thread.join(timeout=2)

    def _serve(self) -> None:
        """Accept connections one after another until the listener is closed."""
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            with connection:
                self._handle(connection)

    def _handle(self, connection: socket.socket) -> None:
        """Answer one connection line by line.

        Args:
            connection: Accepted client socket.
        """
        reader = connection.makefile("rb")
        for raw_line in reader:
            line = raw_line.decode("utf-8").strip()
            self.received.append(line)
            if line in self.close_on:
                return
            header, _, value = line.partition(" ")
            if header.endswith("?"):
                reply = self._answer(header)
                if reply is not None:
                    connection.sendall(reply.encode("utf-8") + b"\n")
            elif header in self.fail_on:
                self.errors.append(self.fail_on[header])
            elif header not in self.ignore:
                self.state[header] = value

    def _answer(self, header: str) -> str | None:
        """Return the reply to a query.

        Args:
            header: Query header including "?".

        Returns:
            str | None: Reply text; None for a silent query.
        """
        if header in self.silent:
            return None
        if header == "*IDN?":
            return self.idn
        if header == "SYSTem:ERRor:ALL?":
            reply = ",".join(self.errors) or NO_ERROR
            self.errors.clear()
            return reply
        if header == "CATalog:GPRF:GEN1:SPATh:GROup:CONNector?":
            return quoted(self.groups[self.state["ROUTe:GPRF:GEN1:SPATh"].strip('"')])
        if header in self.replies:
            return self.replies[header]
        return self.state.get(header[:-1], f"FAKE: unknown query {header}")


# Bench reply (FW 2026.40.0.96, HE20 MCS0) with the reliability set to 0; 28 values, one more than documented.
BENCH_MODULATION = ("0,0.000000E+00,0,BPSK12,396,396,5788,GI08,1,1,NCAP,-4.760823E-01,1.098158E+01,1.630847E+01,"
                    "5.326779E+00,-1.533092E+01,-1.531676E+01,-1.575927E+01,8.253999E+03,1.429430E+00,-4.359428E+01,"
                    "-3.261428E+01,1.664662E-02,-3.578233E-02,1.192294E+01,1.097727E+01,1.148822E+01,NCAP")


def ready_for_tx(fake: FakeCmp180, modulation_reply: str = BENCH_MODULATION) -> None:
    """Give the fake the replies a TX measurement needs.

    Args:
        fake: Fake CMP180.
        modulation_reply: Reply to MODulation:AVERage?.
    """
    fake.replies.update({
        "SOURce:GPRF:GEN1:STATe?": "OFF",
        "SOURce:GPRF:GEN1:SEQuencer:STATe?": "RDY",
        "CONFigure:WLAN:MEAS1:RFSettings:LRSTart;*OPC?": "1",
        "FETCh:WLAN:MEAS1:MEValuation:STATe?": "RDY",
        "FETCh:WLAN:MEAS1:MEValuation:MODulation:AVERage?": modulation_reply,
    })
    fake.state["CONFigure:WLAN:MEAS1:RFSettings:ENPower"] = "1.693000E+01"
