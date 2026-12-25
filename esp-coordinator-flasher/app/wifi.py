"""Wi-Fi setup for the ESP32-C6 coordinator, over Improv-Serial on USB.

Two firmwares are supported; _capabilities() tells them apart.

The USB + Wi-Fi firmware stores up to five networks, runs Zigbee over USB or
Wi-Fi, one at a time, and says how a join went (RPCs 0x80 to 0x85, in
docs/wifi-coordinator-interface.md). From USB, a join is a trial: if no saved
network works, the coordinator goes back to USB by itself.

Upstream's wifi-coex firmware stores one network and answers UNKNOWN_RPC to
those. Two of its answers are easy to over-read:

- A blank chip joins the network before it answers PROVISIONED.
- A chip that already has a network saves the new details, answers PROVISIONED
  untested and restarts. A wrong password looks exactly like a right one.

So PROVISIONED only ever means "saved" here. Connected means the coordinator
answered over the network: its page on port 80 or, as some builds leave that
page out, its greeting on the Zigbee port, 6638. That port serves one client,
and that is ESP2ZigBee, so greets() is only for when ESP2ZigBee is stopped.

Credentials must not appear in an exception, a log line or a status field.
"""

from __future__ import annotations

import html
import http.client
import ipaddress
import re
import socket
import termios
import time

DEFAULT_HOST = "esp-zboss-coord.local"
# The first frame the firmware sends to every client on 6638, unasked.
GREETING = bytes.fromhex("dead050006018f")

REPLY_TIMEOUT = 3.0
BOOT_TIMEOUT = 20.0
SCAN_TIMEOUT = 15.0
JOIN_TIMEOUT = 30.0     # the firmware gives up after 12 s
REBOOT_GRACE = 6.0      # it restarts 3 s after PROVISIONED; don't meet the old boot
VERIFY_TIMEOUT = 120.0
RETRY_DELAY = 2.0
FOLLOW_TIMEOUT = 150.0  # up to 20 s for each of five networks, and a restart
REACH_TIMEOUT = 20.0

HEADER = b"IMPROV\x01"
STATE_FRAME, ERROR_FRAME, RPC_FRAME, RESPONSE_FRAME = 1, 2, 3, 4
PROVISIONING, PROVISIONED = 3, 4
JOIN, GET_STATE, GET_DEVICE, SCAN = 1, 2, 3, 4
GET_CAPS, LIST_SAVED, REMOVE_SAVED, GET_JOIN, LINK_MODE, ALLOWED_HOST = 0x80, 0x81, 0x82, 0x83, 0x84, 0x85
UNKNOWN_RPC, UNABLE_TO_CONNECT, NOT_SAVED = 2, 3, 0xFF

REASONS = {
    "auth": "The network refused the password.",
    "not_found": "The network was not found. The coordinator only sees 2.4 GHz networks.",
    "dhcp": "The coordinator joined but got no IP address from the router.",
    "other": "The connection failed. The signal may be weak, or the password or security type may be wrong.",
}


class WifiError(Exception):
    """A failure worth showing the user verbatim. Never contains credentials."""


class Unsupported(WifiError):
    """The coordinator does not offer Wi-Fi setup."""


class RpcError(WifiError):
    def __init__(self, code: int) -> None:
        super().__init__(f"The coordinator refused the request (Improv error {code}).")
        self.code = code


# --------------------------------------------------------------------------
# input


def credentials(ssid, password) -> tuple[bytes, bytes]:
    if not isinstance(ssid, str) or not isinstance(password, str):
        raise WifiError("Enter a network name and password.")
    try:
        name, key = ssid.encode(), password.encode()
    except UnicodeEncodeError:
        raise WifiError("The network name or password contains an unsupported character.") from None
    if b"\0" in name + key:
        raise WifiError("The network name or password contains an unsupported character.")
    if not 1 <= len(name) <= 32:
        raise WifiError("The network name must be 1 to 32 bytes long.")
    if key and not 8 <= len(key) <= 63:
        raise WifiError("The password must be 8 to 63 characters, or empty for an open network.")
    return name, key


def address(value) -> str:
    """An IP or hostname. The tcp://host:6638 form ESP2ZigBee uses is accepted too."""
    if not isinstance(value, str):
        raise WifiError("Enter the coordinator's IP address or hostname.")
    host = re.sub(r"^tcp://", "", value.strip()).removesuffix(":6638")
    if host and not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", host):
        raise WifiError("Enter only the coordinator's IP address or hostname.")
    return host


def private_host(value) -> str:
    """The one machine that may use the Zigbee port, or "" for the whole subnet."""
    text = value.strip() if isinstance(value, str) else None
    if text == "":
        return ""
    try:
        ip = ipaddress.IPv4Address(text)
    except ValueError:
        raise WifiError("Enter an IPv4 address such as 192.168.1.10.") from None
    if not any(ip in ipaddress.ip_network(n) for n in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")):
        raise WifiError("Enter an address from your own network. The coordinator refuses all others.")
    return str(ip)


# --------------------------------------------------------------------------
# USB


class SerialLink:
    def __init__(self, port: str) -> None:
        self.port = port
        self._open(5)

    def _open(self, wait: float) -> None:
        import serial  # comes with esptool
        deadline = time.monotonic() + wait
        while True:
            try:
                # Opening raises DTR and RTS together, which does not reset a C6.
                self.dev = serial.Serial(self.port, 115200, timeout=0.1, write_timeout=3, exclusive=True)
                return
            except (OSError, termios.error):
                if time.monotonic() > deadline:
                    raise WifiError("Could not open the coordinator's USB port. "
                                    "Check the cable and close any other program using it.") from None
                time.sleep(0.3)

    def read(self) -> bytes:
        try:
            return self.dev.read(self.dev.in_waiting or 1)
        except OSError:
            raise WifiError("The USB connection to the coordinator was lost.") from None

    def write(self, data: bytes) -> None:
        try:
            self.dev.write(data)
        except OSError:
            raise WifiError("The USB connection to the coordinator was lost.") from None

    def restart(self) -> None:
        """Reset into the application: RTS is reset, DTR low keeps it out of the bootloader."""
        try:
            self.dev.dtr = False
            self.dev.rts = True
            time.sleep(0.2)
            self.dev.rts = False
        except OSError:
            pass  # the port can vanish with the chip; reopening settles it
        self.close()
        time.sleep(1)
        self._open(10)

    def reopen(self) -> None:
        """The coordinator restarted by itself and took the port with it."""
        self.close()
        self._open(15)

    def close(self) -> None:
        try:
            self.dev.close()
        except (OSError, termios.error):
            pass


def open_link(port: str) -> SerialLink:
    return SerialLink(port)


# --------------------------------------------------------------------------
# Improv-Serial


def _frame(kind: int, payload: bytes) -> bytes:
    body = HEADER + bytes([kind, len(payload)]) + payload
    return b"\n" + body + bytes([sum(body) & 0xFF]) + b"\n"


def _strings(data: bytes) -> list[str]:
    out, i = [], 0
    while i < len(data):
        n = data[i]
        out.append(data[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n
    return out


class Improv:
    def __init__(self, link) -> None:
        self.link = link
        self.buf = b""
        self.max_networks = 1

    def next_frame(self, deadline: float) -> tuple[int, bytes] | None:
        """The next valid frame, or None at the deadline. Everything else on the
        line (boot messages, Zigbee frames, damaged frames) is skipped."""
        while True:
            start = self.buf.find(HEADER)
            if start < 0:
                self.buf = self.buf[-(len(HEADER) - 1):]
            else:
                self.buf = self.buf[start:]
                if len(self.buf) >= 9 and len(self.buf) >= (end := 9 + self.buf[8]) + 1:
                    if sum(self.buf[:end]) & 0xFF == self.buf[end]:
                        kind, payload = self.buf[7], self.buf[9:end]
                        self.buf = self.buf[end + 1:]
                        return kind, payload
                    self.buf = self.buf[1:]
                    continue
            if time.monotonic() >= deadline:
                return None
            self.buf += self.link.read()

    def _send(self, command: int, *fields: bytes) -> None:
        data = b"".join(bytes([len(f)]) + f for f in fields)
        self.link.write(_frame(RPC_FRAME, bytes([command, len(data)]) + data))

    def _response(self, command: int, deadline: float) -> list[str]:
        while frame := self.next_frame(deadline):
            kind, payload = frame
            if kind == ERROR_FRAME and payload[:1] != b"\0":
                raise RpcError(payload[0] if payload else 0xFF)
            if kind == RESPONSE_FRAME and payload[:1] == bytes([command]):
                return _strings(payload[2:])
        raise WifiError("The coordinator did not answer.")

    def _call(self, command: int, *fields: bytes) -> list[str]:
        self._send(command, *fields)
        return self._response(command, time.monotonic() + REPLY_TIMEOUT)

    def _records(self, command: int, timeout: float) -> list[list[str]]:
        """One response per record, then an empty one."""
        self._send(command)
        deadline, out = time.monotonic() + timeout, []
        while record := self._response(command, deadline):
            out.append(record)
        return out

    def hello(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._send(GET_STATE)
            attempt = min(deadline, time.monotonic() + 1)
            while frame := self.next_frame(attempt):
                if frame[0] == STATE_FRAME:
                    return True
        return False

    def connect(self) -> dict:
        # A chip with a saved network only listens for 120 s after it starts.
        if not self.hello(REPLY_TIMEOUT):
            self.link.restart()
            self.buf = b""
            if not self.hello(BOOT_TIMEOUT):
                raise Unsupported(
                    "This coordinator did not offer Wi-Fi setup. It needs the Wi-Fi (coex) firmware; "
                    "the USB firmware cannot use Wi-Fi.")
        name, version, chip, *_ = self._call(GET_DEVICE) + ["", "", ""]
        self.max_networks = self._capabilities()
        return {"name": name, "version": version, "chip": chip}

    def _capabilities(self) -> int:
        try:
            caps = self._call(GET_CAPS)
        except RpcError as e:
            if e.code == UNKNOWN_RPC:
                return 1
            raise
        if caps[:2] == ["wifi-caps", "1"] and len(caps) > 2 and re.fullmatch(r"[1-9]\d?", caps[2]):
            return int(caps[2])
        return 1

    def scan(self) -> list[dict]:
        """Empty on a chip with a saved network: scanning would interrupt Zigbee."""
        return [{"ssid": r[0], "rssi": r[1], "secured": r[2] != "NO"}
                for r in self._records(SCAN, SCAN_TIMEOUT) if len(r) >= 3]

    def join(self, ssid: bytes, password: bytes, on_state) -> str | None:
        """Send the details. Returns the address the coordinator reports, if any.
        A chip that had a network reports the address it is about to give up."""
        if self.max_networks == 1 and len(ssid) > 31:
            raise WifiError("This firmware only keeps 31 bytes of a network name, and this one has 32.")
        self._send(JOIN, ssid, password)
        deadline = time.monotonic() + JOIN_TIMEOUT
        saved = False
        while frame := self.next_frame(deadline):
            kind, payload = frame
            if kind == ERROR_FRAME and payload[:1] != b"\0":
                if payload[:1] == bytes([UNABLE_TO_CONNECT]):
                    raise WifiError("The coordinator could not join this network. Check the name, password "
                                    "and signal. It only supports 2.4 GHz.")
                if payload[:1] == bytes([NOT_SAVED]):
                    raise WifiError("The coordinator could not save the network. Its list may be full, or its "
                                    "firmware was installed without the matching partition table.")
                raise RpcError(payload[0] if payload else 0xFF)
            if kind == STATE_FRAME and payload == bytes([PROVISIONING]):
                on_state("joining")
            if kind == STATE_FRAME and payload == bytes([PROVISIONED]):
                saved = True
                on_state("saved")
                deadline = min(deadline, time.monotonic() + REPLY_TIMEOUT)
            if saved and kind == RESPONSE_FRAME:
                url = (_strings(payload[2:]) or [""])[0]
                found = re.fullmatch(r"http://(\d{1,3}(?:\.\d{1,3}){3})/?", url)
                return found[1] if found else None
        if saved:
            return None
        raise WifiError("The coordinator did not answer. It may not have saved the details; try again.")

    # Only for firmware on which _capabilities() found more than one network.

    def saved_networks(self) -> list[dict]:
        return [{"ssid": r[0], "secured": r[1] != "NO", "active": r[2] == "YES"}
                for r in self._records(LIST_SAVED, REPLY_TIMEOUT) if len(r) >= 3]

    def remove(self, ssid: bytes) -> None:
        self._call(REMOVE_SAVED, ssid)

    def join_status(self) -> dict:
        return dict(zip(("state", "ssid", "ip", "rssi", "reason"), self._call(GET_JOIN) + [""] * 5))

    def _optional(self, command: int, *fields: bytes) -> list[str] | None:
        if self.max_networks == 1:
            return None
        try:
            return self._call(command, *fields)
        except RpcError as e:
            if e.code == UNKNOWN_RPC:
                return None
            raise

    def link_mode(self) -> tuple[str, str] | None:
        """What carries Zigbee now and after the next restart, each "usb" or "wifi"."""
        got = self._optional(LINK_MODE)
        return (got[0], got[1]) if got and len(got) >= 2 else None

    def set_link_mode(self, mode: str) -> tuple[str, str]:
        """Restarts the coordinator in 3 s if the mode changes."""
        try:
            got = self._call(LINK_MODE, mode.encode())
        except RpcError as e:
            if e.code == UNABLE_TO_CONNECT:
                raise WifiError("Save a network first.") from None
            raise
        return got[0], got[1]

    def allowed_host(self) -> str | None:
        got = self._optional(ALLOWED_HOST)
        return got[0] if got else None

    def set_allowed_host(self, host: str) -> str:
        """Ends the current session on the Zigbee port."""
        return self._call(ALLOWED_HOST, host.encode())[0]


# --------------------------------------------------------------------------
# the coordinator on the network


def parse_info(page: str) -> dict | None:
    if "ESP-Coordinator" not in page or "Coordinator status" not in page:
        return None
    rows = {html.unescape(k).replace("\xa0", " "): html.unescape(re.sub(r"<[^>]+>", "", v)).replace("\xa0", " ")
            for k, v in re.findall(r"<tr><td>(.*?)</td><td>(.*?)</td></tr>", page, re.S)}
    return {"firmware": rows.get("Firmware"), "rssi": rows.get("WiFi RSSI"), "joined": rows.get("Joined"),
            "channel": rows.get("Channel"), "network_lost": "NETWORK LOST" in page}


def read_info(host: str) -> dict | None:
    """Read-only, and separate from the Zigbee port, so it is safe on a live network."""
    conn = http.client.HTTPConnection(host, 80, timeout=4)
    try:
        conn.request("GET", "/")
        return parse_info(conn.getresponse().read(64 * 1024).decode("utf-8", "replace"))
    except (OSError, http.client.HTTPException, UnicodeError):
        return None
    finally:
        conn.close()


def greets(host: str, port: int = 6638) -> bool:
    """Does the Zigbee port greet like a coordinator? Sends nothing: a silent
    client cannot take over a session. Only call this with ESP2ZigBee stopped."""
    try:
        with socket.create_connection((host, port), timeout=4) as s:
            got = b""
            while len(got) < len(GREETING) and (chunk := s.recv(64)):
                got += chunk
            return got.startswith(GREETING)
    except (OSError, UnicodeError):
        return False
