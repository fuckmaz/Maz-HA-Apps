# Wi-Fi coordinator interface

How Maz HA Apps talk to an ESP32-C6 with experimental Wi-Fi firmware. Two kinds exist:

| | USB + Wi-Fi build (`1.5.84-usb-wifi-safe`) | Upstream `wifi-coex` (v1.5.84) |
| --- | --- | --- |
| Zigbee over | USB or TCP 6638, one at a time | TCP 6638 only |
| Saved networks | 5, names up to 32 bytes | 1, names up to 31 bytes |
| Join result | Reported over USB, with the reason | Not reported if a network was already saved |
| Failed join | Back to USB, or to another saved network | Stays offline |
| Status page on port 80 | No | Yes |

The apps ask the firmware what it can do and hide the rest. The USB-only firmware has no Wi-Fi setup, and the page says so.

## Who does what

| Part | Job | Touches |
| --- | --- | --- |
| ESP2ZigBee | Runs Zigbee over one link | USB, a TCP bridge or TCP 6638 |
| Coordinator Flasher | Wi-Fi setup and checks | USB, and port 80. Port 6638 only while ESP2ZigBee is stopped |

Port 6638 serves one client. To test it, the flasher reads the greeting that the firmware sends to every client (`DE AD 05 00 06 01 8F`), sends nothing and closes the connection.

## Firmware commands

[Improv-Serial](https://www.improv-wifi.com/serial/) version 1 on USB, plus these commands in normal Improv RPC frames. Firmware without them answers `UNKNOWN_RPC` (2).

| Command | Request | Response strings |
| --- | --- | --- |
| `0x80` capabilities | none | `wifi-caps`, `1`, maximum networks |
| `0x81` list | none | One response per network in the order tried: name, `YES`/`NO` password set, `YES`/`NO` in use. Then an empty response |
| `0x82` remove | name | Empty response |
| `0x83` join status | none | State, name, IP address, signal, reason |
| `0x84` link | none, or `usb` / `wifi` | Running link, link after the next restart |
| `0x85` allowed host | none, or an IPv4 address (empty for the whole subnet) | Allowed host, or empty |

- **State** is `idle`, `connecting`, `connected` or `failed`. **Reason** is empty, `auth`, `not_found`, `dhcp` or `other`. `connected` with a reason and another name means that the new network failed and a saved one is used.
- **Join (command 1)** adds or updates a network and puts it first. In USB mode, `PROVISIONED` has an empty address and means "saved": the coordinator restarts after 3 seconds and tries Wi-Fi. In Wi-Fi mode it does not restart.
- **The first switch to Wi-Fi is a trial.** It becomes permanent when the coordinator gets an address. Otherwise it restarts into USB, 5 seconds after the failure was read or 30 seconds after it happened.
- **`0x84`** restarts the coordinator if the link changes. Error 3 means that no network is saved.
- **`0x85`** accepts private addresses only and closes the current Zigbee connection.
- **Error 255** on a join means that the list is full or that the partition `wifi_nvs` is missing.
- **In USB mode,** setup closes when a Zigbee host first speaks, until the next restart. In Wi-Fi mode it stays open.

Neither firmware returns a password. Upstream's build treats a join differently: with a network saved it stores the new one without trying it and answers with its old address. The flasher then looks for the coordinator on the network before it reports success.

## Limits

- Port 6638 has no login or encryption. Keep the coordinator on a trusted network and never forward the port.
- Nothing on the network identifies the board. With two coordinators, an answer does not prove it is the right one.
- Scans are empty on the USB + Wi-Fi build, and on upstream's build once a network is saved. Type the name.

## Flasher API

Served through Home Assistant ingress only. Each call returns `202`, or `409` with `error` if the input is invalid or another operation is running. Progress is in `GET api/status`.

| `POST` | Body | Uses USB, stops ESP2ZigBee |
| --- | --- | --- |
| `api/wifi/check` | `{}` | Yes |
| `api/wifi/join` | `{"ssid", "password", "confirm": true, "address"?}` | Yes |
| `api/wifi/remove` | `{"ssid"}` | Yes |
| `api/wifi/mode` | `{"mode": "usb" or "wifi", "confirm": true}` | Yes |
| `api/wifi/allow` | `{"host"}` | Yes |
| `api/wifi/status` | `{"address"?}` | No |

`status.wifi`:

| Field | Values |
| --- | --- |
| `setup` | `unknown`, `ready`, `unsupported` |
| `join` | `idle`, `joining`, `saved`, `connected`, `fallback`, `unreachable`, `unconfirmed`, `failed` |
| `max_networks` | `null` until checked |
| `saved` | `[{ssid, secured, active}]`, or `null` if the firmware cannot list them |
| `link` | `{running, next}`, or `null` if it cannot be switched |
| `allowed_host` | An address, `""` for the whole subnet, or `null` if it cannot be limited |
| `found` | Scan results |
| `address`, `info` | Where the coordinator is and what it reported |
| `last_error` | Text, or `null` |
| `stack_left_stopped` | `true` if ESP2ZigBee was not started again, because its USB port no longer carries Zigbee |

`fallback` means that another saved network is in use. `unreachable` means that the coordinator has an address but refuses this machine. `unconfirmed` means that it was not seen on the network. Passwords are never returned, logged or written to disk by the app. Network names are returned but not logged.
