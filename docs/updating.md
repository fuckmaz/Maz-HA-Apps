# Update without losing your network

Update the installed apps in place. Do not uninstall anything.

Home Assistant identifies an app by its repository and slug. An update from the same repository keeps the app ID, options, sidebar entry and automatic start. Your Zigbee data stays in `data_path` (default `/config/zigbee2mqtt-esp32`), and the network itself is on the coordinator.

**Avoid these.** Each creates a second app with empty options:

- uninstalling and installing again
- adding this repository under another URL, such as a fork or a `#branch`
- copying the app to `/addons`

Two running copies could connect to one coordinator.

## Before you start

1. Open ESP2ZigBee in Home Assistant and note its ID in the address bar. It ends in `_zigbee2mqtt_esp32`.
2. Check that the installed app comes from the repository that has the update. If only an app with another ID is offered, stop here and see [Migrate an existing network](../zigbee2mqtt-esp32/DOCS.md#migrate-an-existing-network).
3. Make a Home Assistant backup with the settings folder and both apps. Save a copy of the data directory elsewhere. Both contain network keys.

## Update

1. In the app store, open the menu and choose **Check for updates**.
2. Open **ESP2ZigBee** and choose **Update**. Home Assistant builds the app on your device, then restarts it. Zigbee is offline during the restart.
3. Check that the ID is unchanged, the log shows the same data directory and coordinator as before, and your devices are listed.
4. Update **ESP32 Coordinator Flasher** the same way. Leave it stopped until you need it.

**No option needs to change.** Installs without the new **Connection** setting stay on `serial`. A Wi-Fi coordinator entered as `tcp://192.0.2.30:6638` in `serial_port` keeps working. Setting `connection` to `wifi` and `wifi_address` to `192.0.2.30` does the same with clearer log messages.

The update does not change the coordinator's firmware, Wi-Fi networks or Zigbee network.

## Go back

Stop ESP2ZigBee and restore only that app from the backup you made. Leave the settings folder out: an old copy of the Zigbee data can hold outdated counters, and devices may ignore the coordinator. The older version ignores `connection` and `wifi_address`, so `serial_port` must hold the coordinator's address.
