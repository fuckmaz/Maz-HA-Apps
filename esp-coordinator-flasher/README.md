# ESP32 Coordinator Flasher

**ESP2ZigBee · by [maz](https://github.com/fuckmaz)**

Identify an ESP32-C6, save a full flash backup and write compatible esp-coordinator firmware from Home Assistant. The flasher pauses the selected ESP2ZigBee app for serial access and attempts to restore its previous state afterward.

Requires **direct USB access**, a supported flash layout and the Supervisor manager role. Leave automatic startup off. Download a backup before writing. A full flash can destroy your Zigbee network.

[Read the USB and recovery guide](https://github.com/fuckmaz/Maz-HA-Apps/blob/main/esp-coordinator-flasher/DOCS.md)
