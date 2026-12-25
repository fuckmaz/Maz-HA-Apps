#!/bin/sh
# Run with sh, node and jq. Exercise only the USB / Wi-Fi selection, without
# opening a socket or touching the coordinator.
set -eu
cd "$(dirname "$0")/.."
selection=$(sed -n '/^# Coordinator:/,/^export ZIGBEE2MQTT_CONFIG_SERIAL_PORT=/p' zigbee2mqtt-esp32/run.sh)
test -n "$selection" || { echo 'No coordinator section in run.sh' >&2; exit 1; }
check() {
    expected=$1
    actual=$(
        options=$2
        opt() { echo "$options" | jq -r --arg k "$1" '.[$k] // empty'; }
        log() { :; }
        eval "$selection"
        echo "$ZIGBEE2MQTT_CONFIG_SERIAL_PORT|$LINK"
    ) || actual=reject
    if [ "$actual" != "$expected" ]; then
        echo "Expected $expected, got $actual for $2" >&2
        exit 1
    fi
}
# Options saved by earlier versions have no connection key and must not change.
check '/dev/null|serial port' '{"serial_port":"/dev/null"}'
check 'tcp://192.0.2.10:20108|serial bridge' '{"serial_port":"tcp://192.0.2.10:20108"}'
check 'tcp://192.0.2.30:6638|serial bridge' '{"serial_port":"tcp://192.0.2.30:6638"}'
check '/dev/null|serial port' '{"connection":"serial","serial_port":"/dev/null","wifi_address":"192.0.2.30"}'
check reject '{}'
check reject '{"connection":"serial","serial_port":"/dev/does-not-exist"}'
# Wi-Fi uses its own address and never opens the saved USB port as well.
check 'tcp://192.0.2.30:6638|Wi-Fi coordinator' '{"connection":"wifi","wifi_address":"192.0.2.30","serial_port":"/dev/does-not-exist"}'
check 'tcp://192.0.2.30:7000|Wi-Fi coordinator' '{"connection":"wifi","wifi_address":"192.0.2.30:7000"}'
check 'tcp://esp-zboss-coord.local:6638|Wi-Fi coordinator' '{"connection":"wifi","wifi_address":" tcp://esp-zboss-coord.local:6638 "}'
check reject '{"connection":"wifi","serial_port":"/dev/null"}'
check reject '{"connection":"wifi","wifi_address":"http://192.0.2.30"}'
check reject '{"connection":"wifi","wifi_address":"192.0.2.30:0"}'
check reject '{"connection":"wifi","wifi_address":"192.0.2.30:70000"}'
check reject '{"connection":"wifi","wifi_address":"user:pass@192.0.2.30"}'
check reject '{"connection":"wifi","wifi_address":"192.0.2.30/x"}'
check reject '{"connection":"other","serial_port":"/dev/null"}'
echo 'Coordinator connection checks passed'
