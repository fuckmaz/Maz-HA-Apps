# ESP2ZigBee

**By [maz](https://github.com/fuckmaz)**

Connect an ESP32-C6 running busware / tostmann esp-coordinator firmware to Home Assistant over USB, a TCP serial bridge or Wi-Fi. This build includes ZBOSS coordinator snapshot support and a frontend accessible through Home Assistant.

Before starting, choose the coordinator path and a broker. Use the HA Mosquitto app for automatic credentials, or enter an external MQTT address. Enable Watchdog for recovery after a bridge outage.

**One coordinator, one owner.** Stop ZHA or any other application using this device. Firmware 1.5.0.77 has a known pairing issue. Read the [setup guide](https://github.com/fuckmaz/Maz-HA-Apps/blob/main/zigbee2mqtt-esp32/DOCS.md) before pairing or migrating.
