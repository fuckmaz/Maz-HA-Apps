#!/usr/bin/env python3
"""Ingress web UI for the ESP32-C6 Zigbee coordinator, running as an HA app.

A port of the macOS app's Flasher and FlashWindow. The feature is the same
one: every serial operation is bracketed by stopping the ESP2ZigBee app and
starting it again, because ESP2ZigBee holds the port open while it runs. One
operation at a time, under a non-blocking lock - a second one is refused and
reported, never queued behind a four-minute flash.

stdlib only, apart from esptool itself.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import wifi

HERE = Path(__file__).resolve().parent
OPTIONS = Path(os.environ.get("FLASHER_OPTIONS", "/data/options.json"))
UPLOAD_DIR = Path(os.environ.get("FLASHER_UPLOAD_DIR", "/data/upload"))
LISTEN_PORT = int(os.environ.get("FLASHER_PORT", "8099"))
# Ingress is the only way in: HA proxies from this address and authenticates
# the user before it does. FLASHER_ALLOW_ANY exists for running off-box.
INGRESS_PEER = "172.30.32.2"
ALLOW_ANY = os.environ.get("FLASHER_ALLOW_ANY") == "1"

CHIP = "esp32c6"
BAUD = "460800"
MAX_IMAGE = 16 * 1024 * 1024
ESP_IMAGE_MAGIC = 0xE9

TARGETS = {
    "app": {
        "offset": "0x20000",
        "title": "App only",
        "blurb": "Writes ota_0 at 0x20000. NVS and zb_storage are untouched, so the "
                 "Zigbee network, its key and the paired devices all survive. This is "
                 "how you update firmware on a live network.",
    },
    "full": {
        "offset": "0x0",
        "title": "Full flash",
        "blurb": "Writes from 0x0, erasing NVS and zb_storage - the Zigbee network "
                 "itself. Paired devices are orphaned unless ESP2ZigBee restores a "
                 "recent NVRAM snapshot, and a stale one is rejected on replay protection.",
    },
}


class OpError(Exception):
    """A failure worth showing the user verbatim."""


# --------------------------------------------------------------------------
# options


def options() -> dict:
    try:
        return json.loads(OPTIONS.read_text())
    except (OSError, ValueError):
        return {}


def serial_port() -> str:
    port = options().get("serial_port") or ""
    if not port:
        raise OpError("serial_port is not set - pick the coordinator in the app's Configuration tab")
    if not os.path.exists(port):
        raise OpError(f"{port} does not exist - is the coordinator plugged in?")
    return port


def backup_dir() -> Path:
    return Path(options().get("backup_dir") or "/share/esp-coordinator")


# --------------------------------------------------------------------------
# Supervisor API


def supervisor(method: str, path: str, timeout: float = 30) -> dict:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise OpError("no SUPERVISOR_TOKEN - not running under the Home Assistant Supervisor")
    req = urllib.request.Request(
        "http://supervisor" + path,
        method=method,
        data=b"" if method == "POST" else None,
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("message") or e.reason
        except ValueError:
            msg = e.reason
        raise OpError(f"Supervisor {method} {path}: HTTP {e.code} {msg}") from None
    except urllib.error.URLError as e:
        raise OpError(f"Supervisor {method} {path}: {e.reason}") from None
    return body.get("data") or {}


def stack_slug() -> str:
    want = (options().get("stack_app") or "auto").strip()
    if want != "auto":
        return want
    data = supervisor("GET", "/addons")
    apps = data.get("addons") or data.get("apps") or []
    hits = sorted(a["slug"] for a in apps if a.get("slug", "").endswith("zigbee2mqtt_esp32"))
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise OpError("no ESP2ZigBee app installed - set stack_app to its slug")
    raise OpError(f"several ESP2ZigBee apps installed ({', '.join(hits)}) - set stack_app")


def stack_info(slug: str) -> dict:
    """The reply also carries the app's MQTT password. Pick fields, never pass it on."""
    data = supervisor("GET", f"/addons/{slug}/info")
    opts = data.get("options") or {}
    connection = opts.get("connection") or "serial"
    serial, address = opts.get("serial_port") or "", opts.get("wifi_address") or ""
    # Where ESP2ZigBee connects to over the network, whichever option says so.
    url = address if connection == "wifi" else serial if serial.startswith("tcp://") else ""
    return {"state": data.get("state", "unknown"), "connection": connection, "serial_port": serial,
            "wifi_address": address, "host": re.sub(r"^tcp://|:\d+/?$", "", url.strip())}


def stack_state(slug: str) -> str:
    return stack_info(slug)["state"]


# --------------------------------------------------------------------------
# esptool output parsing (same rules as Flasher.swift)

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def percentage(line: str) -> float | None:
    """v5 draws `[====>  ]  37.5% 24576/65536 bytes`, v4 `(12 %)`: take the last N%."""
    hits = PERCENT.findall(line)
    if not hits:
        return None
    v = float(hits[-1])
    return v / 100 if 0 <= v <= 100 else None


def parse_chip(line: str, info: dict) -> None:
    """Prefix matching: a `contains` check for "MAC:" also fires on "BASE MAC:"."""
    t = line.strip()

    def value(label: str) -> str | None:
        if not t.startswith(label):
            return None
        return t[len(label):].strip() or None

    if v := value("Chip type:"):            # esptool v5
        info["chip"] = v
    if v := value("Chip is"):               # esptool v4
        info["chip"] = v
    if v := value("Features:"):
        info["features"] = v
    # BASE MAC is the EUI-64 the coordinator's IEEE address derives from.
    if v := value("BASE MAC:"):
        info["mac"] = v
    if (v := value("MAC:")) and "mac" not in info:
        info["mac"] = v
    if v := value("Detected flash size:"):
        info["flash_size"] = v
    if v := value("Flash size:"):
        info["flash_size"] = v


# --------------------------------------------------------------------------
# state


class State:
    def __init__(self) -> None:
        self.mu = threading.Lock()
        self.holder: str | None = None       # the stack lock
        self.phase = ""
        self.result: dict | None = None      # {"ok": bool, "message": str}
        self.progress: float | None = None
        self.log: deque[str] = deque(maxlen=500)
        self.chip: dict = {}
        self.upload: dict | None = None
        self.last_backup: str | None = None
        self.wifi: dict = {
            "setup": "unknown",      # unknown | ready | unsupported
            "device": None,
            "max_networks": None,
            "found": [],
            "saved": None,           # None: the firmware cannot list them
            "link": None,            # {"running", "next"}: usb | wifi. None: cannot be switched
            "allowed_host": None,    # "": the whole subnet. None: cannot be limited
            "join": "idle",          # idle | joining | saved | connected | fallback | unreachable
                                     # | unconfirmed | failed
            "address": None,
            "info": None,
            "last_error": None,
            "stack_left_stopped": False,
        }
        self._stack_cache: tuple[float, dict] = (0.0, {})

    # The lock: non-blocking, held for the whole stop -> work -> start bracket.
    def acquire(self, name: str) -> None:
        with self.mu:
            if self.holder:
                raise OpError(f"{self.holder} is already running")
            self.holder = name
            self.phase = name
            self.result = None
            self.progress = None
            self.log.clear()

    def release(self, ok: bool, message: str) -> None:
        with self.mu:
            self.holder = None
            self.phase = ""
            self.result = {"ok": ok, "message": message}
            if ok and self.progress is not None:
                self.progress = 1.0
        self._stack_cache = (0.0, {})

    def line(self, s: str) -> None:
        s = ANSI.sub("", s).rstrip()
        if s:
            with self.mu:
                self.log.append(s)
            print(f"[flasher] {s}", flush=True)

    def set_phase(self, s: str, progress: float | None = None) -> None:
        with self.mu:
            self.phase = s
            self.progress = progress
        self.line(f"-- {s}")

    def set_progress(self, p: float) -> None:
        with self.mu:
            self.progress = p

    def set_wifi(self, **fields) -> None:
        with self.mu:
            self.wifi.update(fields)

    def stack(self) -> dict:
        at, cached = self._stack_cache
        if time.monotonic() - at < 3:
            return cached
        try:
            slug = stack_slug()
            info = {"slug": slug, **stack_info(slug)}
        except OpError as e:
            info = {"error": str(e)}
        self._stack_cache = (time.monotonic(), info)
        return info

    def snapshot(self) -> dict:
        try:
            port, port_error = serial_port(), None
        except OpError as e:
            port, port_error = options().get("serial_port"), str(e)
        with self.mu:
            snap = {
                "holder": self.holder,
                "phase": self.phase,
                "result": self.result,
                "progress": self.progress,
                "log": list(self.log),
                "chip": self.chip,
                "upload": self.upload,
                "last_backup": self.last_backup,
                "wifi": dict(self.wifi),
            }
        snap["serial_port"] = port
        snap["serial_error"] = port_error
        snap["stack"] = self.stack()
        snap["targets"] = TARGETS
        return snap


STATE = State()


# --------------------------------------------------------------------------
# operations


def run_esptool(args: list[str], timeout: float, on_line=None) -> int:
    cmd = [sys.executable, "-m", "esptool", "--chip", CHIP, *args]
    STATE.line("$ esptool " + " ".join(["--chip", CHIP, *args]))
    env = dict(os.environ, PYTHONUNBUFFERED="1", NO_COLOR="1", TERM="dumb")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, env=env)
    killer = threading.Timer(timeout, proc.kill)
    killer.start()
    buf = b""
    try:
        while chunk := proc.stdout.read(512):
            buf += chunk
            # Progress is redrawn with \r, so both separators end a line.
            *lines, buf = re.split(rb"[\r\n]", buf)
            for raw in lines:
                line = raw.decode("utf-8", "replace")
                if (p := percentage(line)) is not None:
                    STATE.set_progress(p)
                    continue  # don't flood the log with bar redraws
                STATE.line(line)
                if on_line:
                    on_line(line)
        if buf:
            STATE.line(buf.decode("utf-8", "replace"))
        return proc.wait()
    finally:
        killer.cancel()


def with_stack_stopped(body, may_start=lambda port: True):
    """Stop ESP2ZigBee, run body(port), then start ESP2ZigBee again - even if body raised,
    so a failed flash never leaves the coordinator offline. ESP2ZigBee is only
    restarted if it was running when we began, and if may_start(port) agrees."""
    port = serial_port()
    slug = stack_slug()
    was = stack_state(slug)
    STATE.line(f"ESP2ZigBee app {slug} is {was}")

    if was not in ("started", "stopped"):
        raise OpError(f"Cannot confirm serial access while ESP2ZigBee is {was}")
    if was == "started":
        # Stopping blocks while ESP2ZigBee writes coordinator_backup.json from NVRAM.
        STATE.set_phase("Stopping ESP2ZigBee…")
        supervisor("POST", f"/addons/{slug}/stop", timeout=330)
        now = stack_state(slug)
        if now != "stopped":
            raise OpError("ESP2ZigBee did not stop")
        STATE.line(f"ESP2ZigBee is {now}")
        time.sleep(1.5)  # the port can linger for a moment

    try:
        return body(port)
    finally:
        if not may_start(port):
            STATE.line("ESP2ZigBee is left stopped: the coordinator no longer runs Zigbee over this USB port")
        elif was == "started":
            STATE.set_phase("Starting ESP2ZigBee…")
            try:
                supervisor("POST", f"/addons/{slug}/start", timeout=330)
                STATE.line("ESP2ZigBee started")
            except OpError as e:
                STATE.line(f"WARNING: ESP2ZigBee did not restart: {e}")
        else:
            STATE.line("ESP2ZigBee was not running, so it was left stopped")


def identify(port: str) -> str:
    info: dict = {}
    STATE.set_phase("Reading chip ID…")
    code = run_esptool(["--port", port, "chip-id"], 90, lambda l: parse_chip(l, info))
    if code != 0:
        raise OpError(f"chip-id failed (exit {code})")
    # chip-id does not report flash size; flash-id does.
    STATE.set_phase("Reading flash ID…")
    run_esptool(["--port", port, "flash-id"], 90, lambda l: parse_chip(l, info))
    with STATE.mu:
        STATE.chip = info
    return " · ".join(filter(None, [info.get("chip"),
                                    info.get("mac") and f"MAC {info['mac']}",
                                    info.get("flash_size") and f"flash {info['flash_size']}"]))


def backup(port: str) -> str:
    """The whole flash, NVS and zb_storage included - what makes a write reversible."""
    folder = backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"coordinator-{datetime.now():%Y%m%d-%H%M%S}.bin"
    STATE.set_phase("Backing up flash…", 0.0)
    code = run_esptool(["--port", port, "--baud", BAUD, "read-flash", "0x0", "ALL", str(path)], 900)
    if code != 0:
        path.unlink(missing_ok=True)
        raise OpError(f"read-flash failed (exit {code})")
    with STATE.mu:
        STATE.last_backup = path.name
    STATE.line(f"backup saved to {path}")
    return f"Saved {path.name} · {path.stat().st_size // 1_048_576} MB"


def write(port: str, image: Path, offset: str) -> None:
    STATE.set_phase("Writing firmware…", 0.0)
    code = run_esptool(["--port", port, "--baud", BAUD, "write-flash", offset, str(image)], 900)
    if code != 0:
        raise OpError(f"write-flash failed (exit {code})")


def start_op(name: str, work) -> None:
    """Take the lock now (so the HTTP caller hears "busy" synchronously), then
    run the work on a thread."""
    STATE.acquire(name)

    def run():
        try:
            message = work()
            STATE.release(True, message or "Done")
        except (OpError, wifi.WifiError) as e:
            STATE.line(f"ERROR: {e}")
            STATE.release(False, str(e))
        except Exception as e:  # noqa: BLE001 - surface anything, never wedge the lock
            STATE.line(f"ERROR: {type(e).__name__}: {e}")
            STATE.release(False, f"{type(e).__name__}: {e}")

    threading.Thread(target=run, name=name, daemon=True).start()


def op_identify() -> None:
    start_op("Identify", lambda: with_stack_stopped(identify))


def op_backup() -> None:
    start_op("Backup", lambda: with_stack_stopped(backup))


def op_flash(target: str, backup_first: bool, confirm_full: bool) -> None:
    if target not in TARGETS:
        raise OpError(f"unknown target {target!r}")
    with STATE.mu:
        upload = STATE.upload
    if not upload:
        raise OpError("upload a firmware image first")
    image = UPLOAD_DIR / upload["name"]
    if not image.exists():
        raise OpError("the uploaded image is gone - upload it again")
    if target == "full" and not confirm_full:
        raise OpError("a full flash erases the Zigbee network - confirm it first")
    offset = TARGETS[target]["offset"]

    def work():
        def body(port):
            if backup_first:
                backup(port)
            write(port, image, offset)
        with_stack_stopped(body)
        return f"Flashed {image.name} at {offset}"

    start_op("Flashing", work)


# --------------------------------------------------------------------------
# Wi-Fi (wifi.py says what the firmware's answers do and do not mean)


def start_wifi_op(name: str, work) -> None:
    def run():
        STATE.set_wifi(join="idle", info=None, last_error=None, stack_left_stopped=False)
        try:
            try:
                return work()
            except (OpError, wifi.WifiError):
                raise
            except Exception as e:  # noqa: BLE001 - its text may quote the input
                raise OpError(f"Unexpected error ({type(e).__name__})") from None
        except (OpError, wifi.WifiError) as e:
            with STATE.mu:
                STATE.wifi["last_error"] = str(e)
                STATE.wifi["join"] = {"joining": "failed", "saved": "unconfirmed"}.get(
                    STATE.wifi["join"], STATE.wifi["join"])
                if isinstance(e, wifi.Unsupported):
                    STATE.wifi["setup"] = "unsupported"
            raise

    start_op(name, run)


def with_wifi_setup(work):
    """work(client, device) with ESP2ZigBee stopped and Wi-Fi setup open on USB.
    If it returns a function, that runs next with USB closed."""
    stack = stack_info(stack_slug())

    def body(port):
        STATE.set_wifi(setup="unknown", device=None, max_networks=None, saved=None, link=None, allowed_host=None)
        STATE.set_phase("Looking for Wi-Fi setup…")
        link = wifi.open_link(port)
        try:
            client = wifi.Improv(link)
            device = client.connect()
            STATE.set_wifi(setup="ready", device=device, max_networks=client.max_networks)
            show_settings(client)
            result = work(client, device)
        finally:
            link.close()
        return result(port) if callable(result) else result

    def may_start(port):
        """Not if ESP2ZigBee would open this USB port and Zigbee is no longer on it."""
        link = STATE.wifi["link"]
        lost = bool(link and link["running"] == "wifi" and stack["connection"] == "serial" and not stack["host"]
                    and os.path.realpath(stack["serial_port"]) == os.path.realpath(port))
        STATE.set_wifi(stack_left_stopped=lost and stack["state"] == "started")
        return not lost

    return with_stack_stopped(body, may_start)


def show_settings(client) -> None:
    if client.max_networks > 1:
        mode = client.link_mode()
        STATE.set_wifi(saved=client.saved_networks(), allowed_host=client.allowed_host(),
                       link=mode and {"running": mode[0], "next": mode[1]})


def show_joined(status: dict) -> str:
    """Take over what the coordinator said about its Wi-Fi. Returns its address."""
    host = wifi.address(status["ip"])
    STATE.set_wifi(address=host, info={
        "firmware": None, "rssi": status["rssi"] and f"{status['rssi']} dBm", "joined": None,
        "channel": None, "network_lost": False, "network": status["ssid"]})
    return host


def op_wifi_check() -> None:
    def work(client, device):
        STATE.set_phase("Looking for networks…")
        STATE.set_wifi(found=client.scan())
        link = STATE.wifi["link"]
        if link and link["running"] == "wifi":
            status = client.join_status()
            if status["state"] == "connected":
                show_joined(status)
                STATE.set_wifi(join="connected")
            elif status["state"] == "failed":
                STATE.set_wifi(join="failed")
                raise OpError(join_error(status) + " It keeps trying.")
        return "Wi-Fi setup is ready"

    start_wifi_op("Wi-Fi check", lambda: with_wifi_setup(work))


def op_wifi_join(ssid, password, address, confirm: bool) -> None:
    name, key = wifi.credentials(ssid, password)
    host = wifi.address(address)
    if not confirm:
        raise OpError("confirm the change on the coordinator first")

    def on_state(state):
        STATE.set_wifi(join=state)
        STATE.set_phase({"joining": "Joining the network…", "saved": "Saved. The coordinator is connecting…"}[state])

    def work(client, device):
        if client.max_networks > 1:
            saved = [n["ssid"] for n in client.saved_networks()]
            if ssid not in saved and len(saved) >= client.max_networks:
                raise OpError(f"The coordinator already stores {len(saved)} networks. Remove one first.")
        STATE.set_wifi(join="joining", address=None)
        STATE.set_phase("Sending Wi-Fi details…")
        reported = client.join(name, key, on_state)
        if client.max_networks > 1:
            return lambda port: follow_join(port, ssid)
        return lambda port: confirm_join(device, [reported, host])

    start_wifi_op("Wi-Fi setup", lambda: with_wifi_setup(work))


def find_coordinator(host: str, stack_stopped: bool) -> dict | None:
    """What the coordinator's page says, or all None if only its Zigbee port answers."""
    info = wifi.read_info(host)
    if not info and stack_stopped and wifi.greets(host):
        info = {"firmware": None, "rssi": None, "joined": None, "channel": None, "network_lost": False}
    return info


def confirm_join(device: dict, hosts: list) -> str:
    """For firmware that does not say how the join went: look for it on the network."""
    time.sleep(wifi.REBOOT_GRACE)
    STATE.set_phase("Waiting for the coordinator on the network…", 0.0)
    begin = time.monotonic()
    hosts = list(dict.fromkeys(h for h in [*hosts, wifi.DEFAULT_HOST] if h))
    while (spent := time.monotonic() - begin) < wifi.VERIFY_TIMEOUT:
        STATE.set_progress(spent / wifi.VERIFY_TIMEOUT)
        for host in hosts:
            info = find_coordinator(host, stack_stopped=True)
            if info and info["firmware"] in (device["version"], None):
                STATE.set_wifi(join="connected", address=host, info=info)
                return f"Connected. The coordinator answers at {host}"
        time.sleep(wifi.RETRY_DELAY)
    raise OpError("The details were saved, but the coordinator was not seen on the network. The password may be "
                  "wrong, or its address may be different. Check your router, then use Check connection or "
                  "enter the details again.")


def join_error(status: dict) -> str:
    return wifi.REASONS.get(status["reason"], "The coordinator could not join the network.")


def poll_setup(client, timeout: float, ask):
    """ask(client) until it returns something. The coordinator may restart meanwhile."""
    begin = time.monotonic()
    while (spent := time.monotonic() - begin) < timeout:
        STATE.set_progress(spent / timeout)
        try:
            if got := ask(client):
                return got
            time.sleep(wifi.RETRY_DELAY)
        except wifi.WifiError:
            client.link.reopen()
            client.buf = b""
    return None


def follow_join(port: str, wanted: str | None) -> str:
    """For firmware that says over USB how the join went."""
    time.sleep(wifi.REBOOT_GRACE)
    STATE.set_phase("Waiting for the coordinator to connect…", 0.0)
    link = wifi.open_link(port)
    try:
        client = wifi.Improv(link)
        client.max_networks = 2     # known: this is only called for such firmware

        def result(client):
            status = client.join_status()
            if status["state"] in ("connected", "failed"):
                return status
            if status["state"] == "idle" and (client.link_mode() or ("",))[0] == "usb":
                return {"state": "ended"}
            return None

        status = poll_setup(client, wifi.FOLLOW_TIMEOUT, result)
        if not status:
            raise OpError("The coordinator is still trying to connect. Check it again in a minute.")
        if status["state"] != "connected":
            STATE.set_wifi(join="failed")
            # A failed trial ends with a restart. ESP2ZigBee must not open USB before that.
            try:
                if (client.link_mode() or ("", ""))[1] == "usb":
                    STATE.set_phase("Not connected. The coordinator is going back to USB…")
                    poll_setup(client, wifi.FOLLOW_TIMEOUT, lambda c: (c.link_mode() or ("",))[0] == "usb")
                show_settings(client)
            except wifi.WifiError as e:
                STATE.line(f"WARNING: {e}")     # why the join failed matters more
            raise OpError("The coordinator could not connect and is back on USB. Check it, then try again."
                          if status["state"] == "ended" else join_error(status))
        show_settings(client)
    finally:
        link.close()

    host = show_joined(status)
    begin = time.monotonic()
    while not (seen := find_coordinator(host, stack_stopped=True)):
        if time.monotonic() - begin > wifi.REACH_TIMEOUT:
            STATE.set_wifi(join="unreachable")
            raise OpError(f"The coordinator joined the network at {host}, but does not accept connections from Home "
                          "Assistant. Both must be in the same subnet, and an allowed host must be this machine.")
        time.sleep(wifi.RETRY_DELAY)
    STATE.set_wifi(info={**seen, **{k: v for k, v in STATE.wifi["info"].items() if v}})
    if wanted is not None and status["ssid"] != wanted:
        STATE.set_wifi(join="fallback")
        raise OpError(f"The new network did not work, so the coordinator uses another saved one. {join_error(status)}")
    STATE.set_wifi(join="connected")
    return f"Connected. The coordinator answers at {host}"


def op_wifi_mode(mode, confirm: bool) -> None:
    if mode not in ("usb", "wifi"):
        raise OpError("choose usb or wifi")
    if not confirm:
        raise OpError("confirm the change on the coordinator first")

    def work(client, device):
        link = STATE.wifi["link"]
        if not link:
            raise OpError("This firmware cannot switch between USB and Wi-Fi.")
        if link["running"] == link["next"] == mode:
            return "No change was needed"
        client.set_link_mode(mode)
        if mode == "wifi":
            STATE.set_wifi(join="saved")
            return lambda port: follow_join(port, None)
        return confirm_usb

    start_wifi_op("Switch connection", lambda: with_wifi_setup(work))


def confirm_usb(port: str) -> str:
    time.sleep(wifi.REBOOT_GRACE)
    STATE.set_phase("Waiting for the coordinator on USB…", 0.0)
    link = wifi.open_link(port)
    try:
        client = wifi.Improv(link)
        client.max_networks = 2
        if not poll_setup(client, wifi.BOOT_TIMEOUT, lambda c: (c.link_mode() or ("",))[0] == "usb"):
            raise OpError("The coordinator did not come back on USB. Check it again.")
        show_settings(client)
    finally:
        link.close()
    return "The coordinator runs Zigbee over USB"


def op_wifi_allow(host) -> None:
    host = wifi.private_host(host)

    def work(client, device):
        before = STATE.wifi["allowed_host"]
        if before is None:
            raise OpError("This firmware cannot limit who may connect.")
        status = client.join_status()
        ip = wifi.address(status["ip"]) if status["state"] == "connected" else ""
        reachable = bool(ip) and wifi.greets(ip)
        STATE.set_wifi(allowed_host=client.set_allowed_host(host))
        if ip:
            show_joined(status)
            STATE.set_wifi(join="connected")
        begin = time.monotonic()
        while reachable and not wifi.greets(ip):
            if time.monotonic() - begin > wifi.REACH_TIMEOUT:
                STATE.set_wifi(allowed_host=client.set_allowed_host(before))
                raise OpError("With this address the coordinator refuses Home Assistant, so the previous setting "
                              "was restored.")
            time.sleep(wifi.RETRY_DELAY)
        return "Saved" if reachable else "Saved. It could not be tested, because Wi-Fi is not in use"

    start_wifi_op("Allowed host", lambda: with_wifi_setup(work))


def op_wifi_remove(ssid) -> None:
    name, _ = wifi.credentials(ssid, "")

    def work(client, device):
        if client.max_networks < 2:
            raise OpError("This firmware stores one network. Save different details to replace it.")
        link = STATE.wifi["link"]
        if link and link["running"] == "wifi" and [n["ssid"] for n in STATE.wifi["saved"]] == [ssid]:
            raise OpError("This is the last saved network, and Zigbee uses it. Switch to USB first.")
        client.remove(name)
        show_settings(client)
        return "Network removed"

    start_wifi_op("Remove network", lambda: with_wifi_setup(work))


def op_wifi_status(address) -> None:
    """Look for the coordinator. No USB, and ESP2ZigBee is left as it is."""
    host = wifi.address(address) or wifi.DEFAULT_HOST

    def work():
        STATE.set_wifi(address=host)
        try:
            stack = stack_info(stack_slug())
        except OpError:
            stack = {"state": "unknown", "host": ""}
        stopped = stack["state"] == "stopped"
        info = find_coordinator(host, stopped)
        if not info and stack["state"] == "started" and stack["host"] == host:
            raise OpError(f"ESP2ZigBee is set to use {host}, and the coordinator accepts one client at a time. It has no "
                          "status page, so look at the ESP2ZigBee log. To test it from here, stop ESP2ZigBee first.")
        if not info:
            STATE.set_wifi(join="unconfirmed")
            raise OpError(f"No coordinator answered at {host}." + ("" if stopped else
                          " Some firmware has no status page. Stop ESP2ZigBee and check again to test its Zigbee port."))
        STATE.set_wifi(join="connected", info=info)
        return f"The coordinator answers at {host}"

    start_wifi_op("Connection check", work)


def store_upload(name: str, data: bytes) -> dict:
    name = Path(name).name
    if not re.fullmatch(r"[\w.\-]{1,120}", name) or not name.endswith(".bin"):
        raise OpError("expected a .bin file with a plain name")
    if not data or data[0] != ESP_IMAGE_MAGIC:
        raise OpError("not an ESP firmware image (first byte is not 0xE9)")
    with STATE.mu:
        if STATE.holder:
            raise OpError(f"{STATE.holder} is already running")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    for old in UPLOAD_DIR.glob("*.bin"):
        old.unlink()
    (UPLOAD_DIR / name).write_bytes(data)
    info = {"name": name, "size": len(data), "looks_factory": "factory" in name.lower()}
    with STATE.mu:
        STATE.upload = info
    return info


def list_backups() -> list[dict]:
    folder = backup_dir()
    if not folder.is_dir():
        return []
    files = sorted(folder.glob("*.bin"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "size": p.stat().st_size,
             "time": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
            for p in files]


def restore_upload_state() -> None:
    """The upload survives an app restart in /data; so should the UI's view of it."""
    files = sorted(UPLOAD_DIR.glob("*.bin")) if UPLOAD_DIR.is_dir() else []
    if files:
        p = files[0]
        STATE.upload = {"name": p.name, "size": p.stat().st_size,
                        "looks_factory": "factory" in p.name.lower()}


# --------------------------------------------------------------------------
# HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = "esp-coordinator-flasher"

    def log_message(self, fmt, *args):  # keep the app log for operations
        pass

    def _allowed(self) -> bool:
        if ALLOW_ANY or self.client_address[0] == INGRESS_PEER:
            return True
        self.send_error(403)
        return False

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self, limit: int) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise OpError(f"request too large ({n} bytes, limit {limit})")
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        path = url.path
        if path in ("/", "/index.html"):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/status":
            self._json(200, STATE.snapshot())
        elif path == "/api/backups":
            self._json(200, list_backups())
        elif m := re.fullmatch(r"/backups/([\w.\-]+\.bin)", path):
            f = backup_dir() / m.group(1)
            if not f.is_file():
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{f.name}"')
            self.send_header("Content-Length", str(f.stat().st_size))
            self.end_headers()
            with f.open("rb") as fh:
                while chunk := fh.read(65536):
                    self.wfile.write(chunk)
        else:
            self.send_error(404)

    def do_POST(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        try:
            if url.path == "/api/upload":
                name = (parse_qs(url.query).get("name") or [""])[0]
                self._json(200, store_upload(name, self._body(MAX_IMAGE)))
                return
            req = json.loads(self._body(64 * 1024) or b"{}")
            if not isinstance(req, dict):
                raise ValueError("expected an object")
            if url.path == "/api/identify":
                op_identify()
            elif url.path == "/api/backup":
                op_backup()
            elif url.path == "/api/flash":
                op_flash(str(req.get("target")), bool(req.get("backup_first", True)),
                         bool(req.get("confirm_full")))
            elif url.path == "/api/wifi/check":
                op_wifi_check()
            elif url.path == "/api/wifi/join":
                op_wifi_join(req.get("ssid"), req.get("password"), req.get("address", ""),
                             req.get("confirm") is True)
            elif url.path == "/api/wifi/mode":
                op_wifi_mode(req.get("mode"), req.get("confirm") is True)
            elif url.path == "/api/wifi/allow":
                op_wifi_allow(req.get("host"))
            elif url.path == "/api/wifi/remove":
                op_wifi_remove(req.get("ssid"))
            elif url.path == "/api/wifi/status":
                op_wifi_status(req.get("address", ""))
            else:
                self.send_error(404)
                return
            self._json(202, {"ok": True})
        except (OpError, wifi.WifiError) as e:
            self._json(409, {"ok": False, "error": str(e)})
        except ValueError as e:
            self._json(400, {"ok": False, "error": f"bad request: {e}"})


def adopt_ha_timezone() -> None:
    """Backup file names carry a timestamp; make it HA's local time, not UTC."""
    try:
        tz = supervisor("GET", "/info", timeout=5).get("timezone")
    except OpError:
        return
    if tz:
        os.environ["TZ"] = tz
        time.tzset()


def main() -> None:
    adopt_ha_timezone()
    restore_upload_state()
    server = ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler)
    print(f"[flasher] listening on :{LISTEN_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
