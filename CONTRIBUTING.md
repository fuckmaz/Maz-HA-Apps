# Contributing to Maz HA Apps

Maintained by [maz](https://github.com/fuckmaz). Report reproducible problems using the issue form. Keep tokens, coordinator backups and real device configuration out of issues and commits.

## Local checks

From the repository root with Docker running, build both apps and run the offline tests.

```sh
docker build -t esp2zigbee-test zigbee2mqtt-esp32
docker build -t flasher-test esp-coordinator-flasher
docker run --rm --network none -v "$PWD:/src:ro" --entrypoint sh esp2zigbee-test /src/tests/mqtt.sh
docker run --rm --network none -v "$PWD:/src:ro" flasher-test python /src/tests/flasher.py
```

These tests do not need USB access or a running MQTT service. Use a separate test coordinator for hardware checks. Never start a second instance on a live coordinator.

Update the affected app's changelog, documentation, translations and version when its installable contents change. Contributions to this repository are under the MIT license.

## Credits

The apps build on [Zigbee2MQTT](https://www.zigbee2mqtt.io/), [tostmann’s ESP32 build](https://github.com/tostmann), [Espressif esptool](https://github.com/espressif/esptool) and [Home Assistant](https://www.home-assistant.io/). The original app code and documentation are by maz under the [MIT license](LICENSE). Upstream software retains its own licenses.
