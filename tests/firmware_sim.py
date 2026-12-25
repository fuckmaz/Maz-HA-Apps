"""Run the flasher against the real coordinator firmware code, without a device.

    python tests/firmware_sim.py FIRMWARE_CHECKOUT

FIRMWARE_CHECKOUT is the USB + Wi-Fi firmware with test/host/sim.cpp. Its setup,
storage, transport and Wi-Fi code is compiled into a temporary directory and
runs as a process, with a simulated flash, Wi-Fi driver and Zigbee stack.
Nothing is written to the checkout. Only 127.0.0.1 is used. Not part of CI,
which has no firmware checkout. All names and passwords here are synthetic.
"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.dont_write_bytecode = True
if len(sys.argv) < 2:
    sys.exit(__doc__)
FIRMWARE = pathlib.Path(sys.argv.pop(1)).resolve()
os.environ["FLASHER_ALLOW_ANY"] = "1"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "esp-coordinator-flasher/app"))
import server
import wifi

BUILD = tempfile.TemporaryDirectory()
SCALE = 5       # the firmware's clock runs this much faster
HOME, OTHER, LONG = "Mock Home", "Mock Café", "n" * 32
SECRET, SECRET2, WRONG = "synthetic-pass-1", "synthetic-pass-2", "synthetic-wrong"
OWN_IP, THIS_HOST = "192.168.77.50", "192.168.77.60"
NCP_FRAME = bytes.fromhex("dead050006018f")


def build() -> str:
    out, improv = f"{BUILD.name}/sim", "components/improv_wifi_busware"
    main = [f"main/{n}.cpp" for n in ("netcfg", "wifi_coex", "transport", "host_link", "improv_provisioning")]
    subprocess.run(["c++", "-std=gnu++20", "-g", "-fsanitize=address,undefined", "-w", "-DSIM", f"-DTIME_SCALE={SCALE}",
                    "-Itest/host/stubs", "-Itest/host", "-Imain", f"-I{improv}/include", "test/host/sim.cpp",
                    *main, f"{improv}/src/improv_wifi.cpp", "-o", out], cwd=FIRMWARE, check=True)
    return out


def load_sim():
    spec = importlib.util.spec_from_file_location("test_link", FIRMWARE / "test/host/test_link.py")
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "argv", ["test_link.py", build()]):
        spec.loader.exec_module(module)
    return module.Sim


Sim = load_sim()


class Link:
    """What wifi.open_link() returns: closing it leaves the coordinator running."""

    def __init__(self, sim):
        self.read, self.write, self.restart, self.reopen = sim.read, sim.write, sim.restart, sim.reopen

    def close(self):
        pass


class FirmwareTest(unittest.TestCase):
    def setUp(self):
        server.STATE = server.State()
        self.sim = Sim()
        self.stack, self.actions = "started", []
        self.options = {"connection": "wifi", "wifi_address": OWN_IP}
        self.probes = 0
        self.log = io.StringIO()
        greets = wifi.greets

        def supervisor(method, path, timeout=30):
            if method == "POST":
                self.actions.append(path.rsplit("/", 1)[-1])
                self.stack = {"stop": "stopped", "start": "started"}[self.actions[-1]]
                if self.stack == "started" and self.options.get("serial_port") == "/dev/mock":
                    self.sim.write(NCP_FRAME)   # Zigbee2MQTT opens USB
            return {"state": self.stack, "options": {**self.options, "mqtt_password": "mock-broker-secret"}}

        def sim_greets(host):
            self.assertEqual((host, self.stack), (OWN_IP, "stopped"))
            self.probes += 1
            return greets("127.0.0.1", self.sim.port)

        def open_link(port):
            self.assertEqual(self.stack, "stopped")
            return Link(self.sim)

        for p in [patch.object(server, "supervisor", supervisor),
                  patch.object(server, "serial_port", return_value="/dev/mock"),
                  patch.object(server, "stack_slug", return_value="x_zigbee2mqtt_esp32"),
                  patch.object(wifi, "read_info", return_value=None),     # this firmware has no page
                  patch.object(wifi, "greets", sim_greets),
                  patch.object(wifi, "open_link", open_link),
                  patch.object(wifi, "REBOOT_GRACE", wifi.REBOOT_GRACE / SCALE + 0.5),
                  patch.object(wifi, "RETRY_DELAY", wifi.RETRY_DELAY / SCALE),
                  patch.object(wifi, "FOLLOW_TIMEOUT", wifi.FOLLOW_TIMEOUT / SCALE),
                  patch.object(wifi, "REACH_TIMEOUT", 3),
                  contextlib.redirect_stdout(self.log)]:
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.finish)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.url = f"http://127.0.0.1:{httpd.server_port}/api/"
        self.seen = ""

    def finish(self):
        firmware_log = self.sim.logtext()
        for secret in (SECRET, SECRET2, WRONG, "mock-broker-secret"):
            self.assertNotIn(secret, self.seen + self.log.getvalue() + firmware_log)
            self.assertNotIn(secret.encode(), self.sim.output)
        self.assertNotIn(HOME, self.log.getvalue())
        self.sim.close()
        self.assertIn(self.sim.exit, (0, 42, None), firmware_log[-2000:])

    def run_op(self, path, **body):
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode())
        with urllib.request.urlopen(request, timeout=5) as r:
            self.assertEqual(r.status, 202)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            with urllib.request.urlopen(self.url + "status", timeout=5) as r:
                text = r.read().decode()
            self.seen += text
            status = json.loads(text)
            if not status["holder"]:
                return status["wifi"]
            time.sleep(0.05)
        self.fail(self.sim.logtext()[-2000:])

    def join(self, ssid, password):
        return self.run_op("wifi/join", ssid=ssid, password=password, confirm=True)

    def names(self, w):
        return [n["ssid"] for n in w["saved"]]

    def connect(self):
        self.sim.networks((HOME, SECRET, "ok"))
        w = self.join(HOME, SECRET)
        self.assertEqual((w["join"], w["last_error"]), ("connected", None))
        return w

    def test_new_coordinator(self):
        w = self.run_op("wifi/check")
        self.assertEqual((w["setup"], w["max_networks"], w["saved"], w["allowed_host"]), ("ready", 5, [], ""))
        self.assertEqual((w["link"], w["join"]), ({"running": "usb", "next": "usb"}, "idle"))
        self.assertEqual(self.sim.boots, 1)

    def test_join(self):
        w = self.connect()
        self.assertEqual((w["address"], w["info"]["network"], w["info"]["rssi"]), (OWN_IP, HOME, "-61 dBm"))
        self.assertEqual(w["link"], {"running": "wifi", "next": "wifi"})
        self.assertEqual(w["saved"], [{"ssid": HOME, "secured": True, "active": True}])
        self.assertEqual((self.sim.boots, self.actions), (2, ["stop", "start"]))
        w = self.run_op("wifi/check")                   # and it stays that way
        self.assertEqual((w["join"], w["address"], self.sim.boots), ("connected", OWN_IP, 2))
        self.assertNotIn("SIM ncp got", self.sim.logtext())     # nothing ever reached Zigbee

    def test_failed_joins_go_back_to_usb(self):
        self.options = {"serial_port": "/dev/mock"}
        for aps, password, text in [([(HOME, SECRET, "ok")], WRONG, "password"), ([], SECRET, "not found"),
                                    ([(HOME, SECRET, "nodhcp")], SECRET, "IP address")]:
            with self.subTest(text):
                self.actions.clear()
                self.sim.networks(*aps)
                w = self.join(HOME, password)
                self.assertEqual(w["join"], "failed")
                self.assertIn(text, w["last_error"])
                self.assertEqual(w["link"], {"running": "usb", "next": "usb"})
                self.assertEqual(self.actions, ["stop", "start"])
                deadline = time.monotonic() + 5         # ESP2ZigBee talks to it over USB again
                before = self.sim.output.count(b"<NCP>")
                self.sim.write(NCP_FRAME)
                while self.sim.output.count(b"<NCP>") == before:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)

    def test_five_networks_and_fallback(self):
        self.connect()
        self.assertEqual(self.join(LONG, "")["join"], "fallback")
        for name in ("Mock 3", "Mock 4"):
            self.join(name, "")
        w = self.join("Mock 5", SECRET2)
        self.assertEqual((w["join"], w["info"]["network"]), ("fallback", HOME))
        self.assertIn("not found", w["last_error"])
        self.assertEqual(self.names(w), ["Mock 5", "Mock 4", "Mock 3", LONG, HOME])
        w = self.join(OTHER, SECRET2)
        self.assertIn("Remove one first", w["last_error"])
        self.assertEqual(len(w["saved"]), 5)
        self.assertEqual(self.names(self.run_op("wifi/remove", ssid=LONG)), ["Mock 5", "Mock 4", "Mock 3", HOME])
        self.sim.networks((HOME, SECRET, "ok"), (OTHER, SECRET2, "ok"))
        w = self.join(OTHER, SECRET2)
        self.assertEqual((w["join"], w["info"]["network"]), ("connected", OTHER))
        self.assertEqual(self.sim.boots, 2)             # none of this restarted it

    def test_32_byte_name(self):
        self.sim.networks((LONG, SECRET, "ok"))
        self.assertEqual(self.join(LONG, SECRET)["info"]["network"], LONG)

    def test_mode(self):
        w = self.run_op("wifi/mode", mode="wifi", confirm=True)
        self.assertIn("Save a network first", w["last_error"])
        self.connect()
        w = self.run_op("wifi/mode", mode="usb", confirm=True)
        self.assertEqual((w["link"], w["last_error"]), ({"running": "usb", "next": "usb"}, None))
        self.assertEqual(self.names(w), [HOME])
        w = self.run_op("wifi/mode", mode="wifi", confirm=True)
        self.assertEqual((w["join"], w["link"]["running"]), ("connected", "wifi"))
        self.assertIn("Switch to USB first", self.run_op("wifi/remove", ssid=HOME)["last_error"])

    def test_usb_stack_is_left_stopped_after_the_switch(self):
        self.options = {"serial_port": "/dev/mock"}
        self.sim.write(NCP_FRAME)                       # it has used USB, so setup is closed
        time.sleep(0.5)
        w = self.connect()
        self.assertTrue(w["stack_left_stopped"])
        self.assertEqual(self.actions, ["stop"])

    def test_allowed_host(self):
        self.connect()
        w = self.run_op("wifi/allow", host=THIS_HOST)   # how the simulator sees this machine
        self.assertEqual((w["allowed_host"], w["last_error"]), (THIS_HOST, None))
        w = self.run_op("wifi/allow", host="192.168.77.9")
        self.assertIn("restored", w["last_error"])
        self.assertEqual(self.run_op("wifi/check")["allowed_host"], THIS_HOST)
        self.assertEqual(self.run_op("wifi/allow", host="")["allowed_host"], "")

    def test_firmware_without_its_partition(self):
        self.sim.close()
        self.sim = Sim(env={"SIM_NO_PARTITION": "1"})
        w = self.join(HOME, SECRET)
        self.assertEqual(w["join"], "failed")
        self.assertIn("partition table", w["last_error"])


if __name__ == "__main__":
    unittest.main()
