// Drive the flasher page in headless Chrome against a mock API.
// No Home Assistant, no coordinator. Usage: node tests/flasher_ui.mjs
// Set CHROME if Chrome is not in a usual place. All data is synthetic.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";

const chrome = [process.env.CHROME, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome", "/usr/bin/chromium"].find((p) => p && existsSync(p));
if (!chrome) { console.error("Chrome not found: set CHROME"); process.exit(1); }

const page = readFileSync(new URL("../esp-coordinator-flasher/app/index.html", import.meta.url));
const NAME32 = "Mock network of thirty-two bytes", SECRET = "synthetic-pass-1";
const HOSTILE = "<img src=x onerror=boom()>";
const IP = "192.0.2.30", TCP = { connection: "serial", serial_port: `tcp://${IP}:6638`, wifi_address: "", host: IP };
const USB = { connection: "serial", serial_port: "/dev/mock", wifi_address: "", host: "" };
const net = (ssid, active = false) => ({ ssid, secured: true, active });
const info = { firmware: null, rssi: "-61 dBm", joined: null, channel: null, network_lost: false, network: "Mock A" };
const status = (wifi = {}, stack = TCP, top = {}) => ({
  holder: null, phase: "", result: null, progress: null, log: [], chip: {}, upload: null, last_backup: null,
  serial_port: "/dev/mock", serial_error: null, targets: {},
  stack: { slug: "x_zigbee2mqtt_esp32", state: "started", ...stack },
  wifi: { setup: "unknown", device: null, max_networks: null, found: [], saved: null, link: null, allowed_host: null,
          join: "idle", address: null, info: null, last_error: null, stack_left_stopped: false, ...wifi }, ...top });
const ready = { setup: "ready", device: { version: "mock-1" } };
const combined = (running, more = {}) => ({ ...ready, max_networks: 5, link: { running, next: running }, allowed_host: "",
  saved: [net(NAME32, true), net("Mock B"), net(HOSTILE), net("Mock D"), net("Mock E")], ...more });

let current = status(), posts = [];
const web = createServer((req, res) => {
  let body = "";
  req.on("data", (d) => { body += d; }).on("end", () => {
    if (req.method === "POST") posts.push([req.url, body]);
    const html = req.url === "/";
    res.writeHead(html ? 200 : req.method === "POST" ? 202 : 200, { "Content-Type": html ? "text/html" : "application/json" });
    res.end(html ? page : req.url === "/api/status" ? JSON.stringify(current) : req.url === "/api/backups" ? "[]" : "{}");
  });
});
await new Promise((r) => web.listen(0, "127.0.0.1", r));

// A throwaway profile, and DevTools over a pipe, so no port is opened.
const profile = mkdtempSync(join(tmpdir(), "flasher-ui-"));
const browser = spawn(chrome, ["--headless=new", "--remote-debugging-pipe", `--user-data-dir=${profile}`, "--no-first-run",
  "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-extensions",
  "--use-mock-keychain", ...(process.env.CI ? ["--no-sandbox"] : []), "about:blank"],
  { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });
let id = 0, buffer = "", session;
const waiting = new Map(), problems = [];
browser.stdio[4].on("data", (d) => {
  buffer += d;
  for (let end; (end = buffer.indexOf("\0")) >= 0; buffer = buffer.slice(end + 1)) {
    const m = JSON.parse(buffer.slice(0, end));
    if (m.id) { const w = waiting.get(m.id); waiting.delete(m.id); m.error ? w.reject(new Error(m.error.message)) : w.resolve(m.result); }
    else if (m.method === "Runtime.exceptionThrown") problems.push(m.params.exceptionDetails.exception?.description);
  }
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  waiting.set(++id, { resolve, reject });
  browser.stdio[3].write(JSON.stringify({ id, method, params, sessionId: session }) + "\0");
});
const run = async (expression) => {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};
const text = (i) => run(`$("${i}").textContent`);
const shown = (i) => run(`$("${i}").checkVisibility()`);
const enabled = (i) => run(`!$("${i}").matches(":disabled")`);
const show = async (s) => { current = s; posts = []; await run(`(async () => { status = await api("api/status"); render(); })()`); };
const click = async (i, answer = true) => {
  await run(`window.confirm = (t) => { window.asked = t; return ${answer}; }; window.asked = ""; $("${i}").click()`);
  await run("new Promise((r) => setTimeout(r, 100))");
  return run("window.asked");
};

const tests = {
  async "nothing is offered before the coordinator was checked"() {
    await show(status());
    assert.deepEqual([await shown("wifiMode"), await shown("allowForm"), await enabled("wifiFields")], [false, false, false]);
    assert.equal(await text("uses"), `TCP · tcp://${IP}:6638`);
    assert.equal(await run(`$("wifiAddress").value`), IP);
  },
  async "firmware with one network gets no list, mode or host control"() {
    await show(status({ ...ready, max_networks: 1 }));
    assert.deepEqual([await shown("wifiMode"), await shown("allowForm"), await enabled("wifiFields")], [false, false, true]);
    assert.match(await text("wifiStore"), /stores one network/);
    assert.match(await text("wifiConfirmText"), /^Replace the saved network.*not tested first/);
    assert.match(await text("wifiNext"), /needs the USB firmware/);
  },
  async "firmware without Wi-Fi says so"() {
    await show(status({ setup: "unsupported", last_error: "No Wi-Fi setup here." }, USB));
    assert.deepEqual([await text("wifiSetup"), await enabled("wifiFields"), await shown("wifiMode")], ["Not available", false, false]);
  },
  async "five networks, with names shown as text"() {
    await show(status(combined("wifi", { join: "connected", address: IP, info })));
    assert.equal(await run(`$("wifiSaved").rows.length`), 5);
    assert.equal(await run(`$("wifiSaved").rows[0].cells[0].textContent`), NAME32);
    assert.equal(await run(`$("wifiSaved").rows[2].cells[0].textContent`), HOSTILE);
    assert.equal(await run(`document.querySelectorAll("img").length`), 0);
    assert.match(await text("wifiStore"), /^5 of 5 used/);
    assert.match(await text("wifiInfo"), /^Mock A · 192\.0\.2\.30 · signal -61 dBm · Zigbee port answers$/);
  },
  async "an install with a tcp:// port already uses the coordinator"() {
    assert.equal(await shown("wifiNext"), false);
    await show(status(combined("wifi", { join: "connected", address: IP, info }), USB));
    assert.match(await text("wifiNext"), /Set Connection to wifi.*192\.0\.2\.30.*restart/);
  },
  async "switching mode asks first"() {
    await show(status(combined("usb"), USB));
    assert.deepEqual([await text("wifiLink"), await text("wifiModeButton")], ["USB", "Switch to Wi-Fi"]);
    assert.match(await text("wifiConfirmText"), /goes back to USB by itself/);
    assert.match(await click("wifiModeButton", false), /Move Zigbee to Wi-Fi/);
    assert.deepEqual(posts, []);
    await click("wifiModeButton");
    assert.deepEqual(posts, [["/api/wifi/mode", '{"mode":"wifi","confirm":true}']]);
    await show(status(combined("wifi")));
    assert.equal(await text("wifiModeButton"), "Switch to USB");
    assert.match(await text("wifiConfirmText"), /goes back to a saved one/);
    await click("wifiModeButton");
    assert.deepEqual(posts, [["/api/wifi/mode", '{"mode":"usb","confirm":true}']]);
  },
  async "Wi-Fi needs a saved network"() {
    await show(status(combined("usb", { saved: [] })));
    assert.equal(await enabled("wifiModeButton"), false);
    await show(status(combined("wifi", { link: { running: "wifi", next: "usb" } })));
    assert.equal(await text("wifiLink"), "Wi-Fi, USB after a restart");
  },
  async "join results are told apart"() {
    for (const [join, label] of [["saved", "Saved, waiting for the coordinator"], ["fallback", "Using another saved network"],
      ["unreachable", "Joined, not reachable"], ["unconfirmed", "Not confirmed"], ["failed", "Could not join"]]) {
      await show(status(combined("wifi", { join, address: IP, info, last_error: `why ${join}` })));
      assert.deepEqual([await text("wifiJoin"), await text("wifiError"), await run(`$("wifiJoin").classList.contains("connected")`)],
        [label, `why ${join}`, false]);
    }
  },
  async "ESP2ZigBee left stopped is explained"() {
    await show(status(combined("wifi", { join: "connected", address: IP, info, stack_left_stopped: true }), { ...USB, state: "stopped" }));
    assert.match(await text("wifiNext"), /^ESP2ZigBee was left stopped.*Then start ESP2ZigBee\.$/);
  },
  async "allowed host"() {
    await show(status(combined("wifi")));
    assert.match(await text("allowNow"), /^Every machine in the same subnet/);
    await run(`$("allowHost").value = "192.168.77.9"`);
    await click("allowButton");
    assert.deepEqual(posts, [["/api/wifi/allow", '{"host":"192.168.77.9"}']]);
    await show(status(combined("wifi", { allowed_host: "192.168.77.9" })));
    assert.equal(await text("allowNow"), "Only 192.168.77.9 may use the Zigbee port.");
  },
  async "the password is masked, sent once and dropped"() {
    await show(status(combined("wifi")));
    assert.equal(await run(`$("psk").type`), "password");
    await run(`$("ssid").value = ${JSON.stringify(NAME32)}; $("psk").value = "${SECRET}"`);
    assert.equal(await enabled("wifiJoinButton"), false);
    await click("wifiConfirm");
    await click("wifiJoinButton");
    assert.equal(posts.length, 1);
    assert.deepEqual([posts[0][0], JSON.parse(posts[0][1]).ssid, JSON.parse(posts[0][1]).password], ["/api/wifi/join", NAME32, SECRET]);
    assert.deepEqual([await run(`$("psk").value`), await run(`$("wifiConfirm").checked`)], ["", false]);
    assert.equal(await run(`(document.documentElement.outerHTML + JSON.stringify(status) + location.href +
      JSON.stringify({ ...localStorage, ...sessionStorage })).includes("${SECRET}")`), false);
  },
  async "removing a network asks first"() {
    await show(status(combined("wifi")));
    await run(`window.confirm = (t) => { window.asked = t; return true; }; $("wifiSaved").rows[0].querySelector("button").click()`);
    await run("new Promise((r) => setTimeout(r, 100))");
    assert.match(await run("window.asked"), /in use, so Zigbee may be interrupted/);
    assert.deepEqual(posts, [["/api/wifi/remove", JSON.stringify({ ssid: NAME32 })]]);
  },
  async "a running operation or a missing USB port blocks changes"() {
    const all = ["wifiCheck", "wifiFields", "wifiModeButton", "allowButton", "identify", "backup"];
    for (const top of [{ holder: "Wi-Fi setup", phase: "Joining" }, { serial_port: null, serial_error: "no port" }]) {
      await show(status(combined("wifi"), TCP, top));
      for (const i of all) assert.equal(await enabled(i), false, i);
      assert.equal(await run(`[...$("wifiSaved").querySelectorAll("button")].every((b) => b.disabled)`), true);
      assert.equal(await enabled("wifiStatus"), !top.holder);
    }
  },
  async "fits a phone"() {
    await send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
    await show(status(combined("wifi", { join: "connected", address: IP, info, last_error: "Mock error" })));
    const width = await run("document.documentElement.scrollWidth");
    if (process.env.SCREENSHOT) writeFileSync(process.env.SCREENSHOT, Buffer.from((await send("Page.captureScreenshot",
      { captureBeyondViewport: true, clip: { x: 0, y: 0, width: 360, height: await run("document.documentElement.scrollHeight"), scale: 1 } })).data, "base64"));
    assert.ok(width <= 360, `page is ${width} px wide`);
  },
};

let failed = 0;
try {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  session = (await send("Target.attachToTarget", { targetId, flatten: true })).sessionId;
  await send("Runtime.enable"); await send("Page.enable");
  await send("Page.navigate", { url: `http://127.0.0.1:${web.address().port}/` });
  for (let i = 0; ; i++) {
    if (await run(`document.readyState === "complete" && typeof status === "object" && !!status`).catch(() => false)) break;
    if (i > 100) throw new Error("The page did not load");
    await new Promise((r) => setTimeout(r, 100));
  }
  for (const [name, test] of Object.entries(tests)) {
    try { await test(); console.log(`ok   ${name}`); }
    catch (e) { failed++; console.log(`FAIL ${name}\n${e.message}`); }
  }
  if (problems.length) { failed++; console.log(`FAIL page errors\n${problems.join("\n")}`); }
} finally {
  const gone = new Promise((r) => browser.once("exit", r));
  browser.kill(); await gone; web.closeAllConnections(); web.close();
  rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}
console.log(failed ? `${failed} failed` : `${Object.keys(tests).length} page checks passed`);
process.exit(failed ? 1 : 0);
