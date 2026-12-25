# ESP32 Coordinator Flasher

**ESP2ZigBee · by [maz](https://github.com/fuckmaz)**

Identify, back up and flash the ESP32-C6 coordinator from the HA sidebar.

ESP2ZigBee holds the serial port while it runs, so every operation here
stops the ESP2ZigBee app first and attempts to restart it afterwards, even when
the operation fails. Verify the restart in the log.
If ESP2ZigBee was already stopped, it is left stopped.

One operation at a time: a second one is refused, not queued.

The app's boot mode is manual - start it when you need it, stop it after.

## First installation

Install **ESP32 Coordinator Flasher** from **Maz HA Apps**. Select the coordinator's direct USB port in **Configuration**. A TCP bridge cannot supply a local USB port. If you have two installations of ESP2ZigBee, set `stack_app` to the full ID of the installation that owns the coordinator, even if the other one is stopped.

## Options

| Option | |
|---|---|
| `serial_port` | The coordinator - the same local device as in the ESP2ZigBee app. Leave it empty if the coordinator is not plugged in here; only **Check connection** works then. |
| `stack_app` | Slug of the app to stop. `auto` finds the one ending in `zigbee2mqtt_esp32`. |
| `backup_dir` | Where full-flash backups go. Default `/share/esp-coordinator` (Samba share `share`). |

## Operations

- **Identify chip** - `esptool chip-id` and `flash-id`: chip, base MAC, flash size.
- **Back up flash** - reads the whole flash, NVS and `zb_storage` included,
  into `backup_dir`. The only way back if a write goes wrong. Downloadable
  from the page.
- **Flash**
  - **App only** (`0x20000`) writes `ota_0`. This assumes a matching partition table. Confirm the image and offset with the firmware supplier first.
  - **Full flash** (`0x0`) erases NVS and `zb_storage` - the network itself.
    Needs an explicit confirmation.
  - "Back up the whole flash first" is on by default; a failed backup aborts
    the write.

A filename containing `factory` triggers a warning for app-only writes. A filename cannot verify the image target or partition layout.

## Wi-Fi coordinator

For an ESP32-C6 with experimental Wi-Fi firmware. Changes need the coordinator's
USB cable in the Home Assistant machine. If it is plugged into another computer,
use the firmware's `scripts/wifi_setup.py` there instead. Before that, stop
ESP2ZigBee and any serial bridge.

1. Choose **Check coordinator**. This stops ESP2ZigBee for a moment and may
   restart the coordinator. The page then shows what the firmware can do.
2. Enter the network name and password, tick the confirmation and choose
   **Save and connect**.
3. Wait for **Connected**, then follow the note on the page.

| Status | Meaning |
|---|---|
| Joining… | The coordinator has the details and is trying them. |
| Saved, waiting for the coordinator | It accepted the details. This does not prove the password is right. |
| Connected | It joined and answers Home Assistant. |
| Using another saved network | The new network failed. The reason is shown. |
| Joined, not reachable | It has an address but refuses Home Assistant. Check the subnet and the allowed address. |
| Not confirmed | It was not found on your network. After a join, the details are saved but may be wrong. |
| Could not join | It failed: wrong password, network not found or no address. |

**With the USB + Wi-Fi firmware** you can also:

- **Save up to five networks.** The coordinator tries the newest first and falls
  back to the others.
- **Switch between USB and Wi-Fi.** This restarts the coordinator and keeps your
  Zigbee network. If the first switch to Wi-Fi fails, it returns to USB. Later
  Wi-Fi outages do not change the mode.
- **Limit who may connect** to one address. Enter the Home Assistant machine and
  give it a fixed address in your router. An address that would lock it out is
  undone.

If ESP2ZigBee is set to this USB port and Zigbee moves to Wi-Fi, it stays stopped
until you change its connection.

**Upstream's `wifi-coex` firmware** stores one network. A new one replaces it
without a test, and there is no way back to USB without flashing.

**Check connection** needs no USB and does not stop ESP2ZigBee. The USB + Wi-Fi
firmware has no status page and serves one client, so it can only be checked this
way while ESP2ZigBee is stopped.

**Your password** goes from this page to the coordinator over USB. The app does
not save, show or log it. The coordinator keeps it unencrypted in flash, so a full
flash backup contains it.

**Updating the firmware.** An **App only** flash does not write the partition
table. If the USB + Wi-Fi firmware was installed that way, USB works but networks
cannot be saved (error 255). Follow the firmware's own migration steps. Never use
**Full flash** for this: it erases your Zigbee network.

Details: [interface notes](https://github.com/fuckmaz/Maz-HA-Apps/blob/main/docs/wifi-coordinator-interface.md).

## Permissions

The app uses the Supervisor `manager` role: the smallest role that may stop
and start another app. The web UI is reachable only through HA ingress.

## First use and recovery

1. Connect the coordinator directly to HA. Stop any other serial client. Confirm that the detected ESP2ZigBee app owns this exact device. With more than one installation, set the full app slug manually.
2. Start the flasher and open its Web UI. Choose **Identify chip**, confirm ESP32-C6 and check the flash size. Each operation interrupts Zigbee service.
3. Choose **Back up flash** and download the result to private storage. Save a separate copy of the ESP2ZigBee data directory. Backups can contain credentials and network keys.
4. Only proceed with firmware built for your board, flash size and partition map. Keep power connected. Check the log and verify that ESP2ZigBee reconnects after the operation.
5. If a write fails, stop repeated restart attempts. Check USB, power and image compatibility. Use the original board's verified full backup for recovery only after confirming the flash layout. Never upload a backup to a public issue.

If stack detection fails, check `stack_app`. If backup fails, check free space and write access to `backup_dir`. If the serial port is busy, stop competing clients before retrying.
