# ESP2ZigBee

**By [maz](https://github.com/fuckmaz)**

ESP2ZigBee uses `ghcr.io/tostmann/zigbee2mqtt-esp32` for the busware /
tostmann `esp-coordinator` firmware on an ESP32-C6. Adapter is fixed to `zboss`.

## First installation

1. Install ESP2ZigBee from **Maz HA Apps**. Make sure no other app owns the coordinator. For an existing network, read [Migrate an existing network](#migrate-an-existing-network) first.
2. Start the Mosquitto broker app or supply an external MQTT broker. Configure the [MQTT integration](https://www.home-assistant.io/integrations/mqtt/) in Home Assistant to use the same broker.
3. In **Configuration**, set the serial port and save. Start ESP2ZigBee, open its web interface and check the coordinator. Read the [firmware caveat](#firmware-caveat) before enabling pairing.
4. Once connected, enable **Start on boot** and **Watchdog**.

## Options

| Option | |
|---|---|
| `data_path` | ESP2ZigBee data directory. Default `/config/zigbee2mqtt-esp32` (HA's config folder, so it is in HA backups). |
| `connection` | `serial` (default) uses `serial_port`. `wifi` uses `wifi_address`. Only one is ever opened. |
| `serial_port` | For `serial`: a local device (`/dev/serial/by-id/usb-Espressif_…`) or a network serial bridge (`tcp://192.0.2.10:20108`). |
| `wifi_address` | For `wifi`: the coordinator's IP address or hostname. Port 6638 is used unless you add another. |
| `mqtt_server` | Leave empty to use the Mosquitto broker app with Supervisor-issued credentials. Set (e.g. `mqtt://192.0.2.20:1883`) for an external broker. |
| `mqtt_user`, `mqtt_password` | Only with `mqtt_server`. |
| `mqtt_base_topic` | Overrides `mqtt.base_topic` from `configuration.yaml`. |

Everything else lives in `configuration.yaml` in the data directory, as usual.

## Frontend

Open it from the sidebar (ingress). To reach it directly, map a host port to
`8099/tcp` under **Network**.

## Stopping takes a while - on purpose

On stop, the zboss adapter reads the coordinator's ~40 KB NVRAM back over
serial and writes `coordinator_backup.json`. The app allows 120 s for that.
That snapshot is what lets you move to a replacement chip without re-pairing;
a stale one is rejected by paired devices on replay protection. Copy it off
the box now and then.

## Firmware caveat

On firmware 1.5.0.77 / stack 3.15.0.0, toggling permit-join can time out or
crash the coordinator into a reboot loop (Green Power commissioning
broadcast). A stuck retry survives ESP2ZigBee restarts; clearing it needs an app
restart, and a crashed coordinator needs a physical power cycle.

## Network serial bridge

When the coordinator can't be plugged into the HA machine - HA in a VirtualBox
VM on macOS can't pass USB through in driverless mode - run a `socat` bridge
on the machine it is plugged into and point `serial_port` at it
(`tcp://<that machine>:<port>`).

socat with `fork` opens the serial port once per TCP client. Two client
instances connected to the same bridge both drive the coordinator and corrupt
each other's traffic, so make sure only this app uses it. The flasher app
cannot work over a bridge: esptool needs the chip directly.

Turn on **Watchdog** on the app's Info tab. ESP2ZigBee exits when the bridge
drops; the watchdog restarts the app, which then waits for the bridge and the
broker however long they take. While it waits, the app shows as running and its
log says what it is waiting for.

## Wi-Fi coordinator (experimental)

An ESP32-C6 with Wi-Fi firmware joins your Wi-Fi and serves Zigbee on TCP port
6638. Wi-Fi and Zigbee share one radio, and Espressif rates this combination as
unstable. Try it on a spare coordinator first.

1. In **ESP32 Coordinator Flasher**, connect the coordinator over USB and use
   **Wi-Fi coordinator** to join your network. Wait for **Connected**.
2. Give the coordinator a fixed address in your router.
3. Here, set `connection` to `wifi` and `wifi_address` to that address, then
   restart ESP2ZigBee. While the coordinator is offline, the app waits and its
   log says so.

Already using `serial_port: tcp://<coordinator>:6638`? That keeps working, and you
do not need to change it.

**Going back to USB.** With the USB + Wi-Fi firmware, choose **Switch to USB** in
the flasher, set `connection` to `serial` and `serial_port` to the USB device,
then restart. Upstream's `wifi-coex` firmware does not run Zigbee over USB, so it
must be replaced first. ESP2ZigBee never switches by itself, because a wrong guess
would put two clients on one coordinator.

**Backups.** Reading the full snapshot over Wi-Fi can fail. The app then saves a
smaller backup that cannot move the network to a replacement chip. With
upstream's build the full snapshot also contains your Wi-Fi name and password,
so keep `coordinator_backup.json` private.

Port 6638 has no password. Keep the coordinator on a trusted network, and let
only this app connect to it. See the
[interface notes](https://github.com/fuckmaz/Maz-HA-Apps/blob/main/docs/wifi-coordinator-interface.md)
for details.

## Update

Use **Update** on the app's page and do not uninstall it: the app ID, options and
Zigbee data then stay. See
[Update without losing your network](https://github.com/fuckmaz/Maz-HA-Apps/blob/main/docs/updating.md).

## Required MQTT connection

Install and start the HA Mosquitto broker app and leave all three broker fields
empty, or set `mqtt_server` to an IP, hostname, or MQTT URL such as
`192.0.2.20:1883` or `mqtts://broker.example.org:8883`. Enter credentials
separately. Startup stops if neither broker is configured. A configured broker
that is temporarily unreachable is retried.

## Migrate an existing network

Home Assistant assigns [different app IDs to different repositories](https://contributors.home-assistant.io/apps/how-apps-work/). Adding Maz HA Apps leaves the original installation in place. Keep your existing source unless you are ready for a manual cutover. Backups for the original app belong to its original ID.

1. Back up Home Assistant. Record the current MQTT topic, serial settings and app version. Disable Watchdog and automatic startup on the **old** instance, stop it cleanly and wait for the coordinator snapshot to finish.
2. Save an off-host copy of the complete ESP2ZigBee data directory, including `configuration.yaml`, `coordinator_backup.json`, `database.db` and `state.json`. These files contain private network material.
3. Keep the same coordinator. Copy the directory to `/config/zigbee2mqtt-esp32` on HA, or point `data_path` at the existing directory if it is already there. Do not overwrite another network. Keep the same base topic and network settings.
4. Set the serial port and broker in the new app. Start only the new instance. Check that the frontend lists your devices and the MQTT integration sees them before retiring the old installation.
5. For rollback, stop the new app, disable its Watchdog and boot setting, and preserve the latest data. Check version compatibility before restarting the old app. Restoring stale coordinator counters may prevent devices from communicating.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| App runs but Web UI is unavailable | The startup script waits for MQTT and TCP before opening the frontend. Check the log for the missing endpoint. |
| No MQTT service | Start Mosquitto and clear all external fields, or set a valid broker address. Use separate credential fields. |
| MQTT authentication error | Verify the username and password on the broker. A reachable port alone does not confirm authentication. |
| "Waiting for the Wi-Fi coordinator" in the log | Check power, signal and the address in your router. If the coordinator allows only one address, it must be this machine. Then stop ESP2ZigBee and use **Check connection** in ESP32 Coordinator Flasher. |
| Serial device missing or busy | Check USB passthrough, stable device path, active ZHA instances and other serial clients. |
| Devices missing in Home Assistant | Verify that MQTT uses the same broker, discovery is enabled and each Zigbee network has its own base topic. |
