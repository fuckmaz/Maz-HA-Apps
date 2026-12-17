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

Install **ESP32 Coordinator Flasher** from **Maz HA Apps**. Select the coordinator's direct USB port in **Configuration** before starting. A TCP bridge cannot supply a local USB port. If you have two installations of ESP2ZigBee, set `stack_app` to the full ID of the installation that owns the coordinator, even if the other one is stopped.

## Options

| Option | |
|---|---|
| `serial_port` | The coordinator - the same device as in the ESP2ZigBee app. Required. |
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
