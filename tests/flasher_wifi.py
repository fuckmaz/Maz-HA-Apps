"""Exercise Wi-Fi setup against a mock coordinator. No hardware, no network.

MockCoordinator follows the wifi-coex firmware (improv_wifi.cpp and
improv_provisioning.cpp at v1.5.84-coex): a blank chip joins before it answers,
a provisioned chip saves without testing, reports the address it had until then
and only listens after a restart. With max_networks it follows the USB + Wi-Fi
firmware instead (improv_provisioning.h there): several networks, a trial that
returns to USB, 0x84 and 0x85. tests/firmware_sim.py runs the real code.
All names and passwords here are synthetic.
"""
import contextlib
import io
import json
import os
import socket
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

os.environ["FLASHER_ALLOW_ANY"] = "1"
sys.path.insert(0, "/app")
import server
import wifi

SSID, PASSWORD = "Mock Network", "synthetic-pass-1"
PAGE = """<h1>Coordinator connected</h1><title>ESP-Coordinator</title>{extra}
<h2>Coordinator status</h2><table class="st"><tr><td>Joined</td><td>yes</td></tr>
<tr><td>PAN ID</td><td>0x1A62</td></tr><tr><td>Channel</td><td>25</td></tr>
<tr><td>Ext&nbsp;PAN / IEEE</td><td><code>00:11:22:33:44:55:66:77</code></td></tr>
<tr><td>Firmware</td><td>v1.5.84-coex</td></tr><tr><td>Reset&nbsp;reason</td><td>3</td></tr>
<tr><td>WiFi&nbsp;RSSI</td><td>-61&nbsp;dBm</td></tr></table>"""


class MockCoordinator:
    """The link object wifi.py talks to, with a firmware model behind it."""

    def __init__(self, mode="blank", good=PASSWORD, max_networks=0, listening=None, ip="192.0.2.30",
                 running="usb", controls=True):
        self.mode, self.good, self.max_networks, self.ip = mode, good, max_networks, ip
        # A provisioned chip's setup window has normally closed long ago.
        self.listening = mode == "blank" if listening is None else listening
        self.saved = [("Old Network", "old-synthetic")] if mode == "saved" else []
        self.old_ip = ""
        self.out, self.restarts, self.closed, self.received = b"", 0, False, b""
        self.join_state = ["connected", SSID, ip, "-61", ""]
        self.running, self.next, self.controls = running, running, controls
        self.allowed, self.reopened, self.lost = "", 0, False
        self.partition = True

    def read(self):
        if self.lost:
            raise wifi.WifiError("The USB connection to the coordinator was lost.")
        chunk, self.out = self.out[:7], self.out[7:]  # frames arrive in pieces
        if not chunk:
            time.sleep(0.002)
        return chunk

    def write(self, data):
        self.received += data
        if not self.listening or self.mode == "usb":
            return
        body = data[data.index(b"IMPROV"):-1]  # without the closing newline
        assert body[6] == 1 and body[7] == 3 and len(body) == 9 + body[8] + 1
        assert sum(body[:-1]) & 0xFF == body[-1]
        payload = body[9:-1]
        assert payload[1] == len(payload) - 2
        self.command(payload[0], payload[2:])

    def restart(self):
        self.restarts += 1
        self.out = b"ESP-ROM:esp32c6 boot noise IMPRO\n"
        if self.mode == "usb":
            self.out += bytes.fromhex("dead050006018f")
        else:
            self.listening = True

    def reopen(self):
        self.reopened += 1
        self.lost = False

    def close(self):
        self.closed = True
        self.boot()

    def boot(self):
        """The restart that a changed link brings, once the client has let go."""
        if self.max_networks and self.next != self.running:
            self.running = self.next
            if self.running == "wifi" and self.join_state[0] == "failed":
                self.next = "usb"   # the trial failed; it goes back once this was read

    def emit(self, kind, payload):
        frame = b"IMPROV\x01" + bytes([kind, len(payload)]) + payload
        self.out += b"\n" + frame + bytes([sum(frame) & 0xFF]) + b"\n"

    def respond(self, command, *fields):
        data = b"".join(bytes([len(f.encode())]) + f.encode() for f in fields)
        self.emit(4, bytes([command, len(data)]) + data)

    def command(self, command, data):
        if command == 2:
            self.emit(1, b"\x02")
        elif command == 3:
            self.respond(3, "esp-coordinator", "v1.5.84-coex", "ESP32-C6", "busware ESP32 ZBOSS")
        elif command == 4:
            if self.mode == "blank":  # a provisioned chip never scans
                self.respond(4, SSID, "-50", "YES")
                self.respond(4, "Open Mock", "-70", "NO")
            self.respond(4)
        elif command == 1:
            n = data[0]
            self.join(data[1:1 + n].decode(), data[2 + n:].decode())
        elif command == 0x80 and self.max_networks:
            self.respond(0x80, "wifi-caps", "1", str(self.max_networks))
        elif command == 0x81 and self.max_networks:
            for i, (ssid, password) in enumerate(self.saved):
                self.respond(0x81, ssid, "YES" if password else "NO", "NO" if i else "YES")
            self.respond(0x81)
        elif command == 0x82 and self.max_networks:
            self.saved = [s for s in self.saved if s[0] != data[1:].decode()]
            self.respond(0x82)
        elif command == 0x83 and self.max_networks:
            self.respond(0x83, *(self.join_state if self.running == "wifi" else ["idle", "", "", "", ""]))
        elif command == 0x84 and self.max_networks and self.controls:
            if data:
                mode = data[1:].decode()
                if mode == "wifi" and not self.saved:
                    return self.emit(2, b"\x03")
                self.next = mode
            self.respond(0x84, self.running, self.next)
            if not data and self.running == "wifi" and self.join_state[0] == "failed":
                self.boot()
        elif command == 0x85 and self.max_networks and self.controls:
            if data:
                self.allowed = data[1:].decode()
            self.respond(0x85, self.allowed)
        else:
            self.emit(2, b"\x02")

    def join(self, ssid, password):
        self.emit(1, b"\x03")
        if not self.partition:
            self.emit(2, b"\xff")
            self.emit(1, b"\x02")
            return
        if self.mode == "blank" and password != self.good:
            self.emit(2, b"\x03")
            self.emit(1, b"\x02")
            return
        self.saved = [(ssid, password)] + (
            [s for s in self.saved if s[0] != ssid] if self.max_networks else [])
        self.emit(2, b"\x00")
        self.emit(1, b"\x04")
        if self.max_networks:
            self.next = "wifi"
            return self.respond(1, "http://" + (self.ip if self.running == "wifi" else ""))
        self.respond(1, "http://" + (self.ip if self.mode == "blank" else self.old_ip))


FAST = {"REPLY_TIMEOUT": 0.1, "BOOT_TIMEOUT": 0.4, "SCAN_TIMEOUT": 0.3, "JOIN_TIMEOUT": 0.4,
        "REBOOT_GRACE": 0, "VERIFY_TIMEOUT": 0.3, "RETRY_DELAY": 0.01, "FOLLOW_TIMEOUT": 0.5,
        "REACH_TIMEOUT": 0.2}


class Case(unittest.TestCase):
    def setUp(self):
        for name, value in FAST.items():
            p = patch.object(wifi, name, value)
            p.start()
            self.addCleanup(p.stop)


class Protocol(Case):
    def test_blank_chip_answers_without_a_restart(self):
        mock = MockCoordinator()
        client = wifi.Improv(mock)
        device = client.connect()
        self.assertEqual(device["version"], "v1.5.84-coex")
        self.assertEqual(mock.restarts, 0)
        self.assertEqual(client.max_networks, 1)
        self.assertEqual([n["ssid"] for n in client.scan()], [SSID, "Open Mock"])

    def test_saved_chip_is_restarted_once_to_reopen_its_window(self):
        mock = MockCoordinator("saved")
        client = wifi.Improv(mock)
        client.connect()
        self.assertEqual(mock.restarts, 1)
        self.assertEqual(client.scan(), [])

    def test_usb_firmware_is_reported_as_unsupported(self):
        mock = MockCoordinator("usb")
        with self.assertRaisesRegex(wifi.Unsupported, "Wi-Fi setup"):
            wifi.Improv(mock).connect()
        self.assertEqual(mock.restarts, 1)
        self.assertNotIn(b"\xde\xad", mock.received)

    def test_join_reports_progress_and_address(self):
        states = []
        client = wifi.Improv(MockCoordinator())
        client.connect()
        self.assertEqual(client.join(b"Mock Network", PASSWORD.encode(), states.append), "192.0.2.30")
        self.assertEqual(states, ["joining", "saved"])

    def test_saved_chip_gives_no_address(self):
        client = wifi.Improv(MockCoordinator("saved"))
        client.connect()
        self.assertIsNone(client.join(b"Mock Network", b"whatever-pass", lambda s: None))

    def test_wrong_password_on_a_blank_chip_fails(self):
        mock = MockCoordinator()
        client = wifi.Improv(mock)
        client.connect()
        with self.assertRaisesRegex(wifi.WifiError, "could not join"):
            client.join(b"Mock Network", b"wrong-password", lambda s: None)
        self.assertEqual(mock.saved, [])

    def test_silence_after_sending_is_not_success(self):
        mock = MockCoordinator()
        client = wifi.Improv(mock)
        client.connect()
        mock.listening = False
        with self.assertRaisesRegex(wifi.WifiError, "did not answer"):
            client.join(b"Mock Network", PASSWORD.encode(), lambda s: None)

    def test_corrupt_frame_is_skipped(self):
        mock = MockCoordinator()
        mock.emit(1, b"\x04")
        mock.out = mock.out[:-2] + b"\x00\n"
        mock.emit(1, b"\x02")
        client = wifi.Improv(mock)
        self.assertEqual(client.next_frame(time.monotonic() + 0.3), (1, b"\x02"))

    def test_saved_chip_reports_its_old_address(self):
        mock = MockCoordinator("saved")
        mock.old_ip = "192.0.2.77"
        client = wifi.Improv(mock)
        client.connect()
        self.assertEqual(client.join(b"Mock Network", b"whatever-pass", lambda s: None), "192.0.2.77")

    def test_multi_network_contract(self):
        mock = MockCoordinator("saved", max_networks=4)
        client = wifi.Improv(mock)
        client.connect()
        self.assertEqual(client.max_networks, 4)
        client.join(b"Mock Network", PASSWORD.encode(), lambda s: None)
        self.assertEqual(client.saved_networks(), [
            {"ssid": "Mock Network", "secured": True, "active": True},
            {"ssid": "Old Network", "secured": True, "active": False}])
        client.remove(b"Old Network")
        self.assertEqual([s[0] for s in mock.saved], ["Mock Network"])
        mock.boot()
        self.assertEqual(client.join_status()["state"], "connected")

    def test_mode_and_allowed_host(self):
        mock = MockCoordinator("saved", max_networks=5)
        client = wifi.Improv(mock)
        client.connect()
        self.assertEqual(client.link_mode(), ("usb", "usb"))
        self.assertEqual(client.set_link_mode("wifi"), ("usb", "wifi"))
        self.assertEqual(client.allowed_host(), "")
        self.assertEqual(client.set_allowed_host("192.168.77.9"), "192.168.77.9")
        self.assertEqual(client.set_allowed_host(""), "")

    def test_old_firmware_has_neither(self):
        for mock in (MockCoordinator("saved"), MockCoordinator("saved", max_networks=4, controls=False)):
            client = wifi.Improv(mock)
            client.connect()
            self.assertIsNone(client.link_mode())
            self.assertIsNone(client.allowed_host())

    def test_names_of_32_bytes_only_where_the_firmware_keeps_them(self):
        name = b"n" * 32
        old = MockCoordinator()
        client = wifi.Improv(old)
        client.connect()
        with self.assertRaisesRegex(wifi.WifiError, "31"):
            client.join(name, PASSWORD.encode(), lambda s: None)
        self.assertNotIn(name, old.received)
        new = MockCoordinator(max_networks=5)
        client = wifi.Improv(new)
        client.connect()
        client.join(name, PASSWORD.encode(), lambda s: None)
        self.assertEqual(new.saved[0][0], name.decode())

    def test_missing_partition_is_explained(self):
        mock = MockCoordinator(max_networks=5)
        mock.partition = False
        client = wifi.Improv(mock)
        client.connect()
        with self.assertRaisesRegex(wifi.WifiError, "partition table"):
            client.join(b"Mock Network", PASSWORD.encode(), lambda s: None)


class Input(Case):
    def test_credentials(self):
        self.assertEqual(wifi.credentials(SSID, PASSWORD), (SSID.encode(), PASSWORD.encode()))
        self.assertEqual(wifi.credentials(" x ", ""), (b" x ", b""))
        self.assertEqual(len(wifi.credentials("é" * 16, "")[0]), 32)
        for ssid, password in [("", PASSWORD), ("a" * 33, PASSWORD), ("é" * 17, PASSWORD), (SSID, "short"),
                               (SSID, "p" * 64), (None, PASSWORD), (SSID, None), (SSID, 12345678),
                               ("a\0b", PASSWORD), (SSID, "with\0null"), ("\ud800", PASSWORD)]:
            with self.assertRaises(wifi.WifiError):
                wifi.credentials(ssid, password)

    def test_credential_errors_do_not_quote_the_input(self):
        for password in ["sh0rt!", "sekrit-\ud800-pass", "Zq" * 40]:
            with self.assertRaises(wifi.WifiError) as e:
                wifi.credentials(SSID, password)
            self.assertNotIn(password[:3], ascii(str(e.exception)))
            self.assertNotIn("d800", ascii(str(e.exception)))

    def test_address(self):
        for given, expected in [("192.0.2.30", "192.0.2.30"), ("tcp://192.0.2.30:6638", "192.0.2.30"),
                                (" esp-zboss-coord.local ", "esp-zboss-coord.local"), ("", "")]:
            self.assertEqual(wifi.address(given), expected)
        for bad in ["http://192.0.2.30", "192.0.2.30/x", "a b", "u:p@192.0.2.30", "x\r\nHost: y", 5]:
            with self.assertRaises(wifi.WifiError):
                wifi.address(bad)

    def test_allowed_host(self):
        for given, expected in [("192.168.77.9", "192.168.77.9"), (" 10.1.2.3 ", "10.1.2.3"), ("", "")]:
            self.assertEqual(wifi.private_host(given), expected)
        for bad in ["192.168.77", "8.8.8.8", "127.0.0.1", "0.0.0.0", "homeassistant.local", "192.168.77.9/24", None, 5]:
            with self.assertRaises(wifi.WifiError):
                wifi.private_host(bad)

    def test_info_page(self):
        info = wifi.parse_info(PAGE.format(extra=""))
        self.assertEqual(info, {"firmware": "v1.5.84-coex", "rssi": "-61 dBm", "joined": "yes",
                                "channel": "25", "network_lost": False})
        self.assertTrue(wifi.parse_info(PAGE.format(extra="NETWORK LOST"))["network_lost"])
        self.assertIsNone(wifi.parse_info("<h1>Router login</h1>"))


class Greeting(unittest.TestCase):
    """The firmware greets every client on the Zigbee port before it says anything."""

    def serve(self, greeting):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.received = None

        def run():
            conn, _ = listener.accept()
            with conn:
                conn.sendall(greeting)
                conn.settimeout(2)
                with contextlib.suppress(OSError):
                    self.received = conn.recv(100)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return listener.getsockname()[1]

    def test_coordinator_is_recognised_without_sending_anything(self):
        port = self.serve(bytes.fromhex("dead050006018f" "dead0e0006c05d50d4000102" "00ff0000"))
        self.assertTrue(wifi.greets("127.0.0.1", port))
        self.thread.join(3)
        self.assertIn(self.received, (b"", None))  # closed, or reset

    def test_other_services_are_not(self):
        self.assertFalse(wifi.greets("127.0.0.1", self.serve(b"SSH-2.0-mock\r\n")))
        self.assertFalse(wifi.greets("127.0.0.1", self.serve(b"\xde\xad")))
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        self.assertFalse(wifi.greets("127.0.0.1", port))


class App(Case):
    """The whole path: HTTP request, stack bracket, serial, status."""

    def setUp(self):
        super().setUp()
        server.STATE = server.State()
        self.calls = []
        self.stack = "started"
        self.pages = {}
        self.zigbee_ports = set()
        self.this_host = "192.168.77.9"
        self.options = {"connection": "wifi", "wifi_address": "192.0.2.30", "serial_port": "/dev/mock"}
        self.stdout = io.StringIO()

        def supervisor(method, path, timeout=30):
            self.calls.append(path.rsplit("/", 1)[-1])
            if path.endswith("/stop"):
                self.stack = "stopped"
            if path.endswith("/start"):
                self.stack = "started"
            return {"state": self.stack, "options": {
                **self.options, "mqtt_user": "mock-user", "mqtt_password": "mock-broker-secret"}}

        def fetch(host):
            self.calls.append("info")
            return self.pages.get(host)

        def greets(host):
            self.assertEqual(self.stack, "stopped", "Zigbee port opened while ESP2ZigBee runs")
            return host in self.zigbee_ports and self.mock.allowed in ("", self.this_host)

        def open_link(port):
            self.assertEqual(port, "/dev/mock")
            self.assertEqual(self.stack, "stopped", "serial opened while ESP2ZigBee runs")
            self.mock.closed = False
            return self.mock

        for p in [patch.object(server, "supervisor", supervisor),
                  patch.object(server, "serial_port", return_value="/dev/mock"),
                  patch.object(server, "stack_slug", return_value="x_zigbee2mqtt_esp32"),
                  patch.object(server.time, "sleep"),
                  patch.object(wifi, "read_info", fetch),
                  patch.object(wifi, "greets", greets),
                  patch.object(wifi, "open_link", open_link),
                  contextlib.redirect_stdout(self.stdout)]:
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        self.mock = MockCoordinator()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.url = f"http://127.0.0.1:{httpd.server_port}/api/"

    def request(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        try:
            with urllib.request.urlopen(self.url + path, data=data, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def run_op(self, path, body):
        code, reply = self.request(path, body)
        self.assertEqual(code, 202, reply)
        for _ in range(1000):
            status = self.request("status")[1]
            if not status["holder"]:
                return status
            threading.Event().wait(0.005)
        self.fail("operation never finished")

    def join(self, **extra):
        return self.run_op("wifi/join", {"ssid": SSID, "password": PASSWORD, "confirm": True, **extra})

    def actions(self):
        return [c for c in self.calls if c in ("stop", "start")]

    def test_check_reports_a_single_network_firmware(self):
        w = self.run_op("wifi/check", {})["wifi"]
        self.assertEqual((w["setup"], w["max_networks"], w["join"]), ("ready", 1, "idle"))
        self.assertIsNone(w["saved"])
        self.assertEqual(self.actions(), ["stop", "start"])
        self.assertTrue(self.mock.closed)

    def test_check_reports_usb_firmware(self):
        self.mock = MockCoordinator("usb")
        status = self.run_op("wifi/check", {})
        self.assertEqual(status["wifi"]["setup"], "unsupported")
        self.assertFalse(status["result"]["ok"])
        self.assertTrue(status["wifi"]["last_error"])
        self.assertEqual(self.actions(), ["stop", "start"])

    def test_join_is_connected_only_after_the_coordinator_is_seen(self):
        self.pages["192.0.2.30"] = wifi.parse_info(PAGE.format(extra=""))
        status = self.join()
        w = status["wifi"]
        self.assertEqual((w["join"], w["address"], w["last_error"]), ("connected", "192.0.2.30", None))
        self.assertEqual(w["info"]["rssi"], "-61 dBm")
        self.assertTrue(status["result"]["ok"])

    def test_accepted_but_not_seen_is_not_success(self):
        self.mock = MockCoordinator("saved")  # saves a wrong password happily
        status = self.join(password="wrong-synthetic")
        self.assertEqual(status["wifi"]["join"], "unconfirmed")
        self.assertFalse(status["result"]["ok"])
        self.assertIn("not seen", status["wifi"]["last_error"])
        self.assertEqual(self.actions(), ["stop", "start"])

    def test_join_is_confirmed_without_a_status_page(self):
        self.zigbee_ports.add("192.0.2.30")
        w = self.join()["wifi"]
        self.assertEqual((w["join"], w["address"]), ("connected", "192.0.2.30"))
        self.assertIsNone(w["info"]["rssi"])

    def test_other_firmware_at_the_address_is_not_success(self):
        self.pages["192.0.2.30"] = dict(wifi.parse_info(PAGE.format(extra="")), firmware="v9")
        self.zigbee_ports.add("192.0.2.30")
        self.assertEqual(self.join()["wifi"]["join"], "unconfirmed")

    def test_wrong_password_reports_failure(self):
        status = self.join(password="wrong-synthetic")
        self.assertEqual(status["wifi"]["join"], "failed")
        self.assertIn("could not join", status["wifi"]["last_error"])
        self.assertEqual(self.actions(), ["stop", "start"])

    def test_multi_network_firmware_reports_its_own_join_result(self):
        for reason, text in [("auth", "password"), ("not_found", "not found"), ("dhcp", "IP address"),
                             ("other", "signal"), ("", "could not join")]:
            self.mock = MockCoordinator("saved", max_networks=5)
            self.mock.join_state = ["failed", SSID, "", "", reason]
            status = self.join()
            self.assertEqual(status["wifi"]["join"], "failed")
            self.assertIn(text, status["wifi"]["last_error"])
            self.assertFalse(status["result"]["ok"])
        self.mock.join_state = ["connected", SSID, "192.0.2.31", "-61", ""]
        self.zigbee_ports.add("192.0.2.31")
        w = self.join()["wifi"]
        self.assertEqual((w["join"], w["address"], w["last_error"]), ("connected", "192.0.2.31", None))
        self.assertEqual((w["info"]["network"], w["info"]["rssi"]), (SSID, "-61 dBm"))
        self.assertEqual([n["ssid"] for n in w["saved"]], [SSID, "Old Network"])
        self.assertEqual(w["link"], {"running": "wifi", "next": "wifi"})

    def test_failed_trial_is_back_on_usb_before_the_stack_starts(self):
        self.options = {"connection": "serial", "serial_port": "/dev/mock"}
        self.mock = MockCoordinator("saved", max_networks=5)
        self.mock.join_state = ["failed", SSID, "", "", "auth"]
        w = self.join()["wifi"]
        self.assertEqual(w["link"], {"running": "usb", "next": "usb"})
        self.assertEqual(self.actions(), ["stop", "start"])

    def test_a_trial_that_already_ended_is_a_failure(self):
        self.mock = MockCoordinator("saved", max_networks=5)
        self.mock.boot = lambda: None
        self.mock.join_state = ["idle", "", "", "", ""]
        w = self.join()["wifi"]
        self.assertEqual(w["join"], "failed")
        self.assertIn("back on USB", w["last_error"])

    def test_other_saved_network_is_reported_as_fallback(self):
        self.mock = MockCoordinator("saved", max_networks=5, running="wifi")
        self.mock.join_state = ["connected", "Old Network", "192.0.2.30", "-70", "auth"]
        self.zigbee_ports.add("192.0.2.30")
        status = self.join()
        w = status["wifi"]
        self.assertEqual((w["join"], w["info"]["network"]), ("fallback", "Old Network"))
        self.assertIn("password", w["last_error"])
        self.assertFalse(status["result"]["ok"])
        self.assertNotIn("Old Network", self.stdout.getvalue())

    def test_joined_but_not_reachable_from_here(self):
        self.mock = MockCoordinator("saved", max_networks=5)
        w = self.join()["wifi"]
        self.assertEqual((w["join"], w["address"]), ("unreachable", "192.0.2.30"))
        self.assertIn("allowed", w["last_error"])

    def test_usb_that_drops_during_the_restart_is_reopened(self):
        self.mock = MockCoordinator("saved", max_networks=5)
        self.zigbee_ports.add("192.0.2.30")
        close = self.mock.close
        self.mock.close = lambda: (close(), setattr(self.mock, "lost", True))
        self.assertEqual(self.join()["wifi"]["join"], "connected")
        self.assertGreater(self.mock.reopened, 0)

    def test_stack_on_the_same_usb_port_stays_stopped_after_a_switch_to_wifi(self):
        self.options = {"connection": "serial", "serial_port": "/dev/mock"}
        self.mock = MockCoordinator("saved", max_networks=5)
        self.zigbee_ports.add("192.0.2.30")
        w = self.join()["wifi"]
        self.assertEqual(w["join"], "connected")
        self.assertTrue(w["stack_left_stopped"])
        self.assertEqual(self.actions(), ["stop"])

    def test_stack_on_another_coordinator_is_started_again(self):
        for port in ("/dev/other", "tcp://192.0.2.30:6638"):
            self.calls.clear()
            self.stack = "started"
            self.options = {"serial_port": port}
            self.mock = MockCoordinator("saved", max_networks=5)
            self.zigbee_ports.add("192.0.2.30")
            self.assertFalse(self.join()["wifi"]["stack_left_stopped"])
            self.assertEqual(self.actions(), ["stop", "start"])

    def test_check_shows_the_current_connection(self):
        self.mock = MockCoordinator("saved", max_networks=5, running="wifi", listening=True)
        self.mock.allowed = "192.168.77.9"
        w = self.run_op("wifi/check", {})["wifi"]
        self.assertEqual((w["join"], w["address"], w["max_networks"]), ("connected", "192.0.2.30", 5))
        self.assertEqual(w["allowed_host"], "192.168.77.9")
        self.assertEqual(self.mock.restarts, 0)
        self.mock = MockCoordinator("saved", max_networks=5)
        w = self.run_op("wifi/check", {})["wifi"]
        self.assertEqual((w["join"], w["link"]["running"], w["allowed_host"]), ("idle", "usb", ""))

    def test_switch_mode(self):
        self.mock = MockCoordinator("saved", max_networks=5)
        self.zigbee_ports.add("192.0.2.30")
        status = self.run_op("wifi/mode", {"mode": "wifi", "confirm": True})
        self.assertTrue(status["result"]["ok"], status["result"])
        self.assertEqual((status["wifi"]["join"], status["wifi"]["link"]["running"]), ("connected", "wifi"))
        status = self.run_op("wifi/mode", {"mode": "usb", "confirm": True})
        self.assertTrue(status["result"]["ok"], status["result"])
        self.assertEqual(status["wifi"]["link"], {"running": "usb", "next": "usb"})
        self.assertEqual(self.mock.saved[0][0], "Old Network")

    def test_mode_needs_a_saved_network_and_new_firmware(self):
        self.mock = MockCoordinator(max_networks=5)
        w = self.run_op("wifi/mode", {"mode": "wifi", "confirm": True})["wifi"]
        self.assertIn("Save a network first", w["last_error"])
        for mock in (MockCoordinator("saved"), MockCoordinator("saved", max_networks=4, controls=False)):
            self.mock = mock
            w = self.run_op("wifi/mode", {"mode": "wifi", "confirm": True})["wifi"]
            self.assertIn("This firmware", w["last_error"])
            self.assertIsNone(w["link"])
            self.assertIsNone(w["allowed_host"])
            w = self.run_op("wifi/allow", {"host": "192.168.77.9"})["wifi"]
            self.assertIn("This firmware", w["last_error"])

    def test_allowed_host(self):
        self.mock = MockCoordinator("saved", max_networks=5, running="wifi")
        self.zigbee_ports.add("192.0.2.30")
        status = self.run_op("wifi/allow", {"host": self.this_host})
        self.assertTrue(status["result"]["ok"], status["result"])
        self.assertEqual(status["wifi"]["allowed_host"], self.this_host)
        self.assertEqual(self.run_op("wifi/allow", {"host": ""})["wifi"]["allowed_host"], "")

    def test_allowed_host_that_locks_this_machine_out_is_undone(self):
        self.mock = MockCoordinator("saved", max_networks=5, running="wifi")
        self.mock.allowed = self.this_host
        self.zigbee_ports.add("192.0.2.30")
        status = self.run_op("wifi/allow", {"host": "192.168.77.200"})
        self.assertFalse(status["result"]["ok"])
        self.assertIn("restored", status["wifi"]["last_error"])
        self.assertEqual((self.mock.allowed, status["wifi"]["allowed_host"]), (self.this_host, self.this_host))

    def test_last_network_is_kept_while_wifi_carries_zigbee(self):
        self.mock = MockCoordinator("saved", max_networks=5, running="wifi")
        w = self.run_op("wifi/remove", {"ssid": "Old Network"})["wifi"]
        self.assertIn("Switch to USB first", w["last_error"])
        self.assertEqual(len(self.mock.saved), 1)

    def test_full_store_is_not_overwritten(self):
        self.mock = MockCoordinator("saved", max_networks=1 + 1)
        self.mock.saved.append(("Second Mock", "synthetic-two"))
        status = self.join()
        self.assertIn("Remove one first", status["wifi"]["last_error"])
        self.assertEqual(len(self.mock.saved), 2)
        self.assertNotIn(PASSWORD.encode(), self.mock.received)

    def test_remove_needs_multi_network_firmware(self):
        self.mock = MockCoordinator("saved")
        status = self.run_op("wifi/remove", {"ssid": "Old Network"})
        self.assertFalse(status["result"]["ok"])
        self.assertIn("one network", status["wifi"]["last_error"])
        self.mock = MockCoordinator("saved", max_networks=5)
        self.assertEqual(self.run_op("wifi/remove", {"ssid": "Old Network"})["wifi"]["saved"], [])

    def test_bad_requests_touch_nothing(self):
        for body in [{}, {"ssid": SSID, "password": PASSWORD}, {"ssid": SSID, "password": "short", "confirm": True},
                     {"ssid": SSID, "password": PASSWORD, "confirm": True, "address": "http://x"}, [], "x"]:
            code, reply = self.request("wifi/join", body)
            self.assertIn(code, (400, 409))
            self.assertNotIn(PASSWORD, json.dumps(reply))
        for path, body in [("wifi/mode", {"mode": "wifi"}), ("wifi/mode", {"mode": "both", "confirm": True}),
                           ("wifi/mode", {"confirm": True}), ("wifi/allow", {}), ("wifi/allow", {"host": "8.8.8.8"})]:
            self.assertEqual(self.request(path, body)[0], 409, (path, body))
        self.assertEqual(self.calls, [])

    def test_only_one_operation_runs(self):
        server.STATE.acquire("Backup")
        for path, body in [("wifi/check", {}), ("wifi/status", {"address": "192.0.2.30"}),
                           ("wifi/mode", {"mode": "usb", "confirm": True}), ("wifi/allow", {"host": ""}),
                           ("wifi/join", {"ssid": SSID, "password": PASSWORD, "confirm": True})]:
            code, reply = self.request(path, body)
            self.assertEqual(code, 409)
            self.assertIn("already running", reply["error"])
        self.assertEqual(self.mock.received, b"")

    def test_network_check_never_stops_the_stack_or_opens_usb(self):
        self.pages["192.0.2.30"] = wifi.parse_info(PAGE.format(extra=""))
        w = self.run_op("wifi/status", {"address": "192.0.2.30"})["wifi"]
        self.assertEqual(w["join"], "connected")
        w = self.run_op("wifi/status", {"address": "192.0.2.99"})["wifi"]
        self.assertEqual((w["join"], w["info"]), ("unconfirmed", None))
        self.assertEqual(self.actions(), [])
        self.assertEqual(self.mock.received, b"")

    def test_network_check_uses_the_zigbee_port_only_while_the_stack_is_stopped(self):
        self.zigbee_ports.add("192.0.2.30")
        w = self.run_op("wifi/status", {"address": "192.0.2.31"})["wifi"]
        self.assertEqual(w["join"], "unconfirmed")
        self.assertIn("Stop ESP2ZigBee", w["last_error"])
        # The coordinator ESP2ZigBee uses is busy, which is no sign of a fault.
        w = self.run_op("wifi/status", {"address": "192.0.2.30"})["wifi"]
        self.assertEqual(w["join"], "idle")
        self.assertIn("ESP2ZigBee is set to use 192.0.2.30", w["last_error"])
        self.stack = "stopped"
        w = self.run_op("wifi/status", {"address": "192.0.2.30"})["wifi"]
        self.assertEqual(w["join"], "connected")
        self.assertEqual(self.actions(), [])

    def test_stack_status_exposes_only_the_connection(self):
        stack = self.request("status")[1]["stack"]
        self.assertEqual(stack, {"slug": "x_zigbee2mqtt_esp32", "state": "started", "connection": "wifi",
                                 "serial_port": "/dev/mock", "wifi_address": "192.0.2.30", "host": "192.0.2.30"})
        # An install that predates the connection option and uses the TCP port.
        server.STATE = server.State()
        self.options = {"serial_port": "tcp://192.0.2.30:6638"}
        stack = self.request("status")[1]["stack"]
        self.assertEqual((stack["connection"], stack["host"]), ("serial", "192.0.2.30"))

    def test_unexpected_errors_are_shown_without_their_text(self):
        with patch.object(self.mock, "write", side_effect=ValueError(PASSWORD)):
            status = self.join()
        self.assertIn("ValueError", status["wifi"]["last_error"])
        self.assertNotIn(PASSWORD, json.dumps(status) + self.stdout.getvalue())
        self.assertEqual(self.actions(), ["stop", "start"])

    def test_credentials_never_reach_status_or_log(self):
        self.pages["192.0.2.30"] = wifi.parse_info(PAGE.format(extra=""))
        seen = json.dumps(self.join())
        self.assertIn(PASSWORD.encode(), self.mock.received)
        self.mock = MockCoordinator()
        seen += json.dumps(self.join(password="wrong-synthetic"))
        for secret in (PASSWORD, "wrong-synthetic", "mock-broker-secret"):
            self.assertNotIn(secret, seen + self.stdout.getvalue())
        self.assertNotIn(SSID, self.stdout.getvalue())


unittest.main()
