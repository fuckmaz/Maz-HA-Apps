#!/bin/sh
# Run with sh, node and jq. Start the whole run.sh in a temporary
# directory, with a stand-in for ESP2ZigBee, a mock broker and a mock
# coordinator on 127.0.0.1. No device and no Home Assistant.
set -eu
cd "$(dirname "$0")/.."
T=$(mktemp -d); trap 'kill $mock 2>/dev/null || :; wait 2>/dev/null || :; rm -rf "$T"' EXIT
mock=
mkdir -p "$T/app" "$T/bin" "$T/config/existing"
# No Supervisor here, and no lookup of one on the machine running the test.
printf '#!/bin/sh\nexit 1\n' > "$T/bin/curl"; chmod +x "$T/bin/curl"
sed -e "s|/data/options.json|$T/options.json|" -e "s|/app/|$T/app/|" -e "s|cd /app|cd $T/app|" \
    zigbee2mqtt-esp32/run.sh > "$T/run.sh"
echo '{"version":"mock"}' > "$T/app/package.json"
# Stands in for ESP2ZigBee: reports its settings and opens the coordinator once.
cat > "$T/app/index.js" <<'JS'
const e = process.env, u = new URL(e.ZIGBEE2MQTT_CONFIG_SERIAL_PORT);
console.log(["RESULT", e.ZIGBEE2MQTT_DATA, u.href, e.ZIGBEE2MQTT_CONFIG_SERIAL_ADAPTER].join("|"));
const s = require("net").connect(+u.port, u.hostname, () => s.write(Buffer.from([0xde, 0xad])));
s.on("data", () => {}); setTimeout(() => s.end(), 200);
JS
# The coordinator counts clients: never two at once, and only one that
# speaks. Like the real one, it takes a moment to let go of a client.
cat > "$T/mock.js" <<'JS'
const net = require("net"), fs = require("fs"), [dir] = process.argv.slice(2);
let open = 0, most = 0, spoke = 0;
const save = () => fs.writeFileSync(dir + "/clients", `${most} ${spoke}\n`);
const ncp = net.createServer({ allowHalfOpen: true }, (s) => {
    most = Math.max(most, ++open); save();
    s.write(Buffer.from("dead050006018f", "hex"));
    s.once("data", () => { spoke++; save(); });
    let held = true;
    const release = () => { if (held) setTimeout(() => { open--; s.destroy(); }, 600); held = false; };
    s.on("error", () => {}); s.on("end", release); s.on("close", release);
}).listen(0, "127.0.0.1", () => {
    const broker = net.createServer((s) => s.on("error", () => {})).listen(0, "127.0.0.1", () =>
        fs.writeFileSync(dir + "/ports", `${ncp.address().port} ${broker.address().port}\n`));
});
JS
node "$T/mock.js" "$T" & mock=$!
while [ ! -s "$T/ports" ]; do sleep 0.1; done
read -r ncp broker < "$T/ports"

# An existing network, whose files must come through an update untouched.
for f in configuration.yaml database.db coordinator_backup.json state.json; do echo "mock $f" > "$T/config/existing/$f"; done
before=$(cat "$T"/config/existing/* | cksum)
start() {
    echo "$1" | jq --arg d "$T/config/existing" --arg b "127.0.0.1:$broker" '. + {data_path:$d, mqtt_server:$b}' > "$T/options.json"
    out=$(PATH="$T/bin:$PATH" SUPERVISOR_TOKEN=mock sh "$T/run.sh" 2>&1) || { echo "$out" >&2; exit 1; }
    expected="RESULT|$T/config/existing|tcp://127.0.0.1:$ncp|zboss"
    echo "$out" | grep -qxF "$expected" || { echo "Expected $expected, got: $out" >&2; exit 1; }
}
# Options as 2.14.4-5 and earlier saved them, with the Wi-Fi coordinator's port.
start "{\"serial_port\":\"tcp://127.0.0.1:$ncp\"}"
sleep 1
start "{\"connection\":\"serial\",\"serial_port\":\"tcp://127.0.0.1:$ncp\",\"wifi_address\":\"\"}"
sleep 1
start "{\"connection\":\"wifi\",\"wifi_address\":\"127.0.0.1:$ncp\",\"serial_port\":\"/dev/does-not-exist\"}"
[ "$(cat "$T/clients")" = "1 3" ] || { echo "Clients at once, clients that spoke: $(cat "$T/clients")" >&2; exit 1; }
[ "$(cat "$T"/config/existing/* | cksum)" = "$before" ] || { echo 'The data directory changed' >&2; exit 1; }

# What ties an installed app to its settings and network. A change here would
# need a migration, not an update.
identity() { grep -qxF "$2" "$1/config.yaml" || { echo "$1/config.yaml must keep: $2" >&2; exit 1; }; }
identity zigbee2mqtt-esp32 'slug: zigbee2mqtt_esp32'
identity zigbee2mqtt-esp32 '  data_path: /config/zigbee2mqtt-esp32'
identity zigbee2mqtt-esp32 '    path: /config'
identity zigbee2mqtt-esp32 'timeout: 120'
identity esp-coordinator-flasher 'slug: esp_coordinator_flasher'
identity esp-coordinator-flasher '  backup_dir: /share/esp-coordinator'
# Every option has a label in Home Assistant, and no label is left over.
for app in zigbee2mqtt-esp32 esp-coordinator-flasher; do
    keys() { sed -n "/^$1:/,/^[a-z]/p" "$2" | sed -n 's/^  \([a-z_]*\):.*/\1/p' | sort; }
    options=$(keys schema $app/config.yaml)
    [ -n "$options" ] && [ "$options" = "$(keys configuration $app/translations/en.yaml)" ] || {
        echo "$app: options and labels differ" >&2; exit 1; }
done
echo 'Startup and update checks passed'
