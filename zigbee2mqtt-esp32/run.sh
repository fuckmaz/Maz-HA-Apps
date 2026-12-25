#!/bin/sh
# Maps the app's options onto ESP2ZigBee's ZIGBEE2MQTT_CONFIG_* overrides,
# then execs ESP2ZigBee so it receives SIGTERM directly from tini. That matters: the
# coordinator NVRAM snapshot is only written on a clean shutdown.
set -eu

OPTS=/data/options.json
log() { echo "[app] $*"; }
opt() { jq -r --arg k "$1" '.[$k] // empty' "$OPTS"; }
supervisor() {
    curl -fsS --max-time 10 -H "Authorization: Bearer ${SUPERVISOR_TOKEN}" "http://supervisor$1"
}

# Blocks until something accepts connections at $2. ESP2ZigBee exits when its
# bridge or broker is missing, and the Supervisor's watchdog gives up after a few
# failed restarts, so an outage of more than a few minutes used to end in a
# stopped app. Waiting here keeps the app up until the other side is back.
wait_for() {
    next=0; waited=""
    while :; do
        rc=0
        node -e '
            let u; try { u = new URL(process.argv[1]); } catch { process.exit(2); }
            const port = +u.port || { "mqtt:": 1883, "mqtts:": 8883 }[u.protocol];
            if (!u.hostname || !port) process.exit(2);
            const s = require("net").connect({ host: u.hostname.replace(/^\[|\]$/g, ""), port });
            s.setTimeout(3000);
            s.on("connect", () => { s.destroy(); process.exit(0); });
            s.on("error", () => process.exit(1));
            s.on("timeout", () => process.exit(1));
        ' "$2" || rc=$?
        case $rc in
            0) break ;;
            2) log "$1: $2 is not a valid address"; exit 1 ;;
        esac
        waited=1
        now=$(date +%s)
        if [ "$now" -ge "$next" ]; then
            log "waiting for the $1 at $2"
            next=$((now + 60))
        fi
        sleep 2
    done
    if [ -n "$waited" ]; then log "$1 is back"; fi
}

DATA_PATH=$(opt data_path)
[ -n "$DATA_PATH" ] || { log "data_path is not set"; exit 1; }
mkdir -p "$DATA_PATH"
export ZIGBEE2MQTT_DATA="$DATA_PATH"
log "data directory: $DATA_PATH"

# Coordinator: exactly one link is used. There is no automatic switch between
# them: one that guessed wrong would put a second client on a live network.
CONNECTION=$(opt connection)
case "${CONNECTION:-serial}" in
    serial)
        SERIAL_PORT=$(opt serial_port)
        [ -n "$SERIAL_PORT" ] || { log "serial_port is not set - set it in the app's Configuration tab"; exit 1; }
        case "$SERIAL_PORT" in
            tcp://*)
                # A network bridge (socat) forks one serial connection per client.
                # Never let a second ESP2ZigBee talk to the same bridge.
                LINK="serial bridge"
                log "coordinator is behind a network serial bridge - no other application may use it" ;;
            *)
                LINK="serial port"
                [ -e "$SERIAL_PORT" ] || { log "serial port $SERIAL_PORT does not exist - is the coordinator plugged in?"; exit 1; } ;;
        esac ;;
    wifi)
        LINK="Wi-Fi coordinator"
        # Allow a bare IP or hostname, with 6638 as the firmware's fixed port.
        SERIAL_PORT=$(node -e '
            const raw = process.argv[1].trim();
            try {
                const url = new URL(raw.includes("://") ? raw : "tcp://" + raw);
                if (url.protocol !== "tcp:" || !/^[a-zA-Z0-9.-]+$/.test(url.hostname) ||
                    url.username || url.password || url.search || url.hash ||
                    (url.pathname && url.pathname !== "/") || url.port === "0") process.exit(1);
                console.log("tcp://" + url.hostname + ":" + (url.port || 6638));
            } catch { process.exit(1); }
        ' "$(opt wifi_address)") || {
            log "Invalid wifi_address. Use the coordinator's IP or hostname, with an optional :port."
            exit 1
        }
        log "coordinator is on Wi-Fi - no other application may use it. serial_port is kept but not used" ;;
    *)
        log "Invalid connection. Use serial or wifi."
        exit 1 ;;
esac
export ZIGBEE2MQTT_CONFIG_SERIAL_PORT="$SERIAL_PORT"
export ZIGBEE2MQTT_CONFIG_SERIAL_ADAPTER=zboss
log "coordinator: $SERIAL_PORT (zboss)"

# MQTT: explicit options win; otherwise the broker HA's Supervisor hands out
# (the Mosquitto app), credentials included.
MQTT_SERVER=$(opt mqtt_server)
if [ -n "$MQTT_SERVER" ]; then
    # Allow a bare LAN host/IP with optional port, or an explicit MQTT URL.
    MQTT_SERVER=$(node -e '
        const raw = process.argv[1].trim();
        try {
            const url = new URL(raw.includes("://") ? raw : "mqtt://" + raw);
            if (!["mqtt:", "mqtts:"].includes(url.protocol) || !url.hostname ||
                url.username || url.password || url.search || url.hash ||
                (url.pathname && url.pathname !== "/") || url.port === "0" ||
                !/^[a-zA-Z0-9._:\[\]-]+$/.test(url.hostname)) process.exit(1);
            console.log(url.protocol + "//" + url.host);
        } catch { process.exit(1); }
    ' "$MQTT_SERVER") || {
        log "Invalid mqtt_server. Use host[:port] or mqtt[s]://host[:port]. Set credentials separately."
        exit 1
    }
    export ZIGBEE2MQTT_CONFIG_MQTT_SERVER="$MQTT_SERVER"
    MQTT_USER=$(opt mqtt_user); MQTT_PASSWORD=$(opt mqtt_password)
    [ -z "$MQTT_USER" ] || export ZIGBEE2MQTT_CONFIG_MQTT_USER="$MQTT_USER"
    [ -z "$MQTT_PASSWORD" ] || export ZIGBEE2MQTT_CONFIG_MQTT_PASSWORD="$MQTT_PASSWORD"
    log "MQTT: $MQTT_SERVER (from options)"
elif [ -n "$(opt mqtt_user)$(opt mqtt_password)" ]; then
    log "Set mqtt_server for external credentials or clear both credentials to use the Mosquitto app"
    exit 1
elif SVC=$(supervisor /services/mqtt 2>/dev/null) && [ -n "$(echo "$SVC" | jq -r '.data.host // empty')" ]; then
    HOST=$(echo "$SVC" | jq -r '.data.host'); PORT=$(echo "$SVC" | jq -r '.data.port')
    echo "$SVC" | jq -e '.data | (.port | tonumber | . > 0 and . <= 65535) and
        ([.host,.username,.password] | all(type == "string" and length > 0))' >/dev/null || {
        log "Incomplete MQTT service. Start the Mosquitto broker app or configure mqtt_server."
        exit 1
    }
    if [ "$(echo "$SVC" | jq -r '.data.ssl')" = "true" ]; then SCHEME=mqtts; else SCHEME=mqtt; fi
    export ZIGBEE2MQTT_CONFIG_MQTT_SERVER="$SCHEME://$HOST:$PORT"
    export ZIGBEE2MQTT_CONFIG_MQTT_USER="$(echo "$SVC" | jq -r '.data.username')"
    export ZIGBEE2MQTT_CONFIG_MQTT_PASSWORD="$(echo "$SVC" | jq -r '.data.password')"
    log "MQTT: $SCHEME://$HOST:$PORT (from the Supervisor)"
else
    log "no MQTT broker: install the Mosquitto broker app, or set mqtt_server"
    exit 1
fi

BASE_TOPIC=$(opt mqtt_base_topic)
[ -z "$BASE_TOPIC" ] || export ZIGBEE2MQTT_CONFIG_MQTT_BASE_TOPIC="$BASE_TOPIC"

TZ_FROM_HA=$(supervisor /info 2>/dev/null | jq -r '.data.timezone // empty' || true)
[ -z "$TZ_FROM_HA" ] || export TZ="$TZ_FROM_HA"

# The frontend lives behind ingress on 8099; onboarding (first start without
# a configuration.yaml) has to listen there too or it is unreachable.
export ZIGBEE2MQTT_CONFIG_FRONTEND_ENABLED=true
export ZIGBEE2MQTT_CONFIG_FRONTEND_PORT=8099
export ZIGBEE2MQTT_CONFIG_HOMEASSISTANT_ENABLED=true
export Z2M_ONBOARD_URL=http://0.0.0.0:8099

# A stop during the wait has nothing to save. Without the trap the shell would
# ignore SIGTERM and sit out the whole stop timeout.
trap 'log "stopped while waiting"; exit 0' TERM INT
case "$ZIGBEE2MQTT_CONFIG_MQTT_SERVER" in
    mqtt://*|mqtts://*) wait_for "MQTT broker" "$ZIGBEE2MQTT_CONFIG_MQTT_SERVER" ;;
esac
case "$SERIAL_PORT" in
    tcp://*)
        wait_for "$LINK" "$SERIAL_PORT"
        # The check itself opened the coordinator's link; let the other side
        # close it again before ESP2ZigBee connects.
        sleep 1 ;;
esac
trap - TERM INT

log "starting ESP2ZigBee $(node -p 'require("/app/package.json").version')"
cd /app
exec node index.js
