## 2.14.4-6

- Add a Connection setting for coordinators that run the experimental Wi-Fi firmware. Existing installs stay on their USB or TCP port, including `tcp://<coordinator>:6638`, and need no change. That port stays saved when you switch to Wi-Fi.

## 2.14.4-5

- Use ESP2ZigBee in Home Assistant, the sidebar, onboarding and the web interface. Existing settings and data paths stay the same.

## 2.14.4-4

- Update the icon and logo to the plum pixel bee with a lavender roof by maz. No configuration changes.

## 2.14.4-3

- First public release by maz. Pin the upstream multi-architecture 2.14.4 image. Add app artwork, configuration labels and a migration guide.

## 2.14.4-2

- Require either a Supervisor MQTT service or a configured MQTT address. Accept bare hosts and IPs and reject invalid URLs before waiting.

## 2.14.4-1

- Waits for the network serial bridge and the MQTT broker before starting ESP2ZigBee, instead of exiting until the Supervisor stops retrying. With the app's Watchdog on, Zigbee recovers by itself from an outage of any length.
- Version number now follows the upstream release in the image (2.14.4).

## 2.14.2-2

- `serial_port` also accepts a network serial bridge (`tcp://host:port`), for HA installs that can't get the coordinator over USB (e.g. a VirtualBox VM in driverless mode on macOS).

## 2.14.2-1

- First version: tostmann/zigbee2mqtt-esp32 (upstream 2.14.2) with zboss adapter, ingress frontend, Mosquitto app via Supervisor, 120 s stop timeout for the NVRAM snapshot.
