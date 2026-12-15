# XRP-BLE-Device

An ESP32-S3 firmware that acts as a **USB-serial to Bluetooth LE bridge for the
[XRP robot](https://experientialrobotics.org/)**. It lets
[XRPWeb](https://github.com/Open-STEM/XRPWeb) talk to an XRP over Bluetooth
while believing the robot is plugged in with a USB cable. Along the way it
reports in detail on everything that happens to the BLE link.

It was built to diagnose BLE problems: why a connection dropped, why a
reconnect failed, and how long the STOP → reboot → reconnect cycle takes.

```
 ┌───────────────┐   bridge port (looks like an XRP)  ┌────────────┐    Bluetooth LE     ┌───────┐
 │ XRPWeb in     │ ◀────────────────────────────────▶ │            │ ◀─────────────────▶ │  XRP  │
 │ Chrome / Edge │                                    │  ESP32-S3  │   Nordic UART +     │ robot │
 └───────────────┘     one cable: native "USB"        │  bridge    │   XPP data channel  └───────┘
 ┌───────────────┐   diagnostic console port          │            │
 │ serial monitor│ ◀────────────────────────────────▶ │            │
 └───────────────┘   (also on the COM connector)      └────────────┘
```

## What it does

XRPWeb has two transports. The bridge takes over the Bluetooth one and
presents it to XRPWeb as the USB one.

| | XRPWeb over Bluetooth (normal) | XRPWeb → bridge (this project) |
|---|---|---|
| Transport to computer | Web Bluetooth | Web Serial (USB CDC, VID:PID `1B4F:0046`, same as an XRP) |
| REPL bytes | Nordic UART: write `6e400002…`, notify `6e400003…` | Same stream on the serial port; the bridge writes/subscribes to those characteristics |
| Joystick / table data (XPP packets `AA 55 … 55 AA`) | Separate characteristics `92ae6088…ff` (write) / `…fe` (notify) | Interleaved in the serial stream, exactly as on a USB cable. The bridge demultiplexes them onto the data characteristics. |
| STOP button | XRPWeb writes `##XRPSTOP##`. The XRP sets "don't auto-run" and reboots, and XRPWeb reconnects. | XRPWeb sends Ctrl-C (USB behaviour). The bridge turns it into `##XRPSTOP##` when needed, then handles the reboot and reconnect itself. The serial port stays open the whole time. |

### STOP translation

Over USB, XRPWeb stops a program with Ctrl-C. Over BLE it sends
`##XRPSTOP##` instead, because the standard XRP BLE REPL ignores Ctrl-C while a
program runs. (The BLE REPL files in `xrp/ble/` fix that; see
[docs/ctrl-c-over-ble.md](docs/ctrl-c-over-ble.md).) In the default `auto` mode,
the bridge passes every Ctrl-C from XRPWeb to the XRP and watches for an answer:
`>>>`, `raw REPL`, `KeyboardInterrupt`, a `Traceback` or the raw-REPL `>`
prompt (after a newline or after `\x04`). If none comes within `stoptimeout` (5 s), the bridge sends
`##XRPSTOP##`. A Ctrl-C sent while the XRP is idle at a prompt doesn't start the
timer: there is nothing to stop, and the raw REPL doesn't answer it.

The timeout is 5 s because a stop that works can take up to about 4 s. The
Ctrl-C lands at once, but the traceback only appears after XRPWeb's
`finally:` cleanup has run, and a busy user timer can slow that down.

The XRP then reboots and the bridge reconnects. XRPWeb's own Ctrl-C retries
wait in the bridge's buffer and are delivered once the link is back, so XRPWeb
sees the `>>>` prompt it is looking for.

- `stopmode auto`: as described above (default).
- `stopmode always`: every new burst of Ctrl-C sends STOP immediately.
- `stopmode off`: pure pass-through. Useful to check whether Ctrl-C alone works over BLE.

## Hardware

- **An ESP32-S3 development board.** The reference board is the Espressif
  **ESP32-S3-DevKitC-1 N8R2** (8 MB flash, 2 MB PSRAM), but any DevKitC-1
  variant or clone works. The bridge doesn't use the PSRAM, and the stock
  PlatformIO `esp32-s3-devkitc-1` board definition already matches the 8 MB
  flash.
- **One USB cable, in the connector labelled USB** (the S3's native USB). It
  carries everything: two serial ports for normal use, and flashing.

  | Port (macOS name) | What it is |
  |---|---|
  | `/dev/cu.usbmodem…1` | **Bridge port.** XRPWeb connects here; it looks like an XRP (`1B4F:0046`, "XRP BLE Bridge"). |
  | `/dev/cu.usbmodem…3` | **Diagnostic console**, 115200 baud |

  On Windows these are two COM ports, and on Linux two `/dev/ttyACM*` ports;
  the first one is the bridge.
- **The COM/UART connector is optional.** It carries a copy of the console
  (with the boot messages), which is handy but not needed. On macOS,
  flashing through it fails with a checksum error (see
  [Troubleshooting](#troubleshooting)), so flash through USB.
- An XRP running the standard XRP MicroPython firmware with its BLE REPL
  (`ble/blerepl.py` and `ble/ble_uart_peripheral.py`). It advertises as
  `XRP-xxxxx`.

Use a USB **data** cable. If the board doesn't light up or doesn't appear at
all, try a different cable. A Mac's USB-C ports only power some clone boards
through particular cables, so a cable that works on one connector may do
nothing on the other.

The onboard RGB LED is on GPIO 48 on DevKitC-1 **v1.0** boards and GPIO 38 on
**v1.1** boards. The revision is printed on the back of the board, but not in
the N8R2 part number. The default is 48. If the LED stays dark once the bridge
is running, type `led 38` and then `save` in the console. Use `led off` for a
board with no RGB LED. No rebuild is needed.

## Building and flashing

The project uses [PlatformIO](https://platformio.org/) with the Arduino
framework and [NimBLE-Arduino](https://github.com/h2zero/NimBLE-Arduino) 2.x.
PlatformIO downloads all dependencies automatically.

Plug the board's **USB** connector into your computer. Flashing works over
that single cable:
- `scripts/upload_native_usb.py` asks the running bridge to reboot into the
  ESP32-S3's built-in bootloader, by opening the console port at 1200 baud.
- It then uploads through the bootloader's port (`303A:1001`, "USB
  JTAG/serial debug unit"), and the bridge restarts afterwards.
- You don't need to press any buttons or pick a port.

### Option A: VS Code

1. Install [VS Code](https://code.visualstudio.com/) and the **PlatformIO IDE** extension.
2. Use *File → Open Folder…* to open this repository. PlatformIO detects `platformio.ini`.
3. Click the PlatformIO **→ Upload** button (bottom status bar), or run *PlatformIO: Upload*.
4. Click the **plug** icon (*Serial Monitor*) and pick the console port (`…3`).

### Option B: command line

```bash
pip install platformio
```

Then, **from the repository folder**:

```bash
pio run -t upload
```

```bash
pio device monitor
```

When it asks, pick the console port (`/dev/cu.usbmodem…3` on macOS), or pass
it directly:

```bash
pio device monitor -p /dev/cu.usbmodemXXXXXXXXXXXX3
```

Run these from the repository folder. That's where PlatformIO finds
`platformio.ini` and its 115200 baud setting; anywhere else the monitor uses
9600 baud and shows garbage. On macOS, `ls /dev/cu.*` lists the ports.

**First flash, or if the bridge firmware isn't running:** the upload can't
ask the firmware to reboot, so put the chip into download mode by hand. Hold
**BOOT**, tap **RESET** (RST/EN), then release **BOOT**. A
`/dev/cu.usbmodem…` "USB JTAG/serial debug unit" port appears. Run
`pio run -t upload` again and it finds that port by itself.

On Linux you may need to add yourself to the `dialout` group (or `uucp` on
Arch) to access the serial ports.

## Using it with XRPWeb

1. Power on the XRP. Close any browser tab that is connected to it over
   Bluetooth: the XRP accepts only one BLE connection and stops advertising
   while connected.
2. Plug the bridge's **USB** connector into the computer.
3. Open the console port in a serial monitor (optional, but this is the point
   of the project). The LED turns green, and `status` shows
   `BLE link : CONNECTED`. Events from before you opened the console are in
   `history`.
4. In XRPWeb (Chrome or Edge), choose **Connect → USB**. In the port picker,
   select **XRP BLE Bridge**. If two entries are listed, pick the first one
   (`…1`); the other is the console. From then on XRPWeb treats it as a
   cable-connected XRP.
5. Use XRPWeb as usual: run, stop, upload files, use the shell, joystick and
   tables.

By default the bridge connects to the first `XRP-*` robot it hears, then locks
onto that robot so a reboot can't make it switch to a different one. If
several XRPs are around, pick one:

```
scan            # lists every XRP in range with RSSI
target XRP-1a2b3c
save
```

### Limitations

- **Don't run firmware updates or a UF2/bootloader flash** through XRPWeb
  while it is connected via the bridge. Those need a real USB connection to
  the XRP.
- XRPWeb sees a "USB" connection, so it uses its USB code paths (Ctrl-C for
  stop, and so on). The bridge reproduces the BLE STOP behaviour as described
  above.
- On a USB connection, XRPWeb sends `os.dupterm(None)` to stop the XRP
  mirroring its REPL to Bluetooth. Through the bridge, Bluetooth is the only
  path, so the bridge rewrites the command to `os.dupterm`, which does
  nothing. The console logs `blocked XRPWeb's os.dupterm(None)` each time it
  does this.
- After connecting, XRPWeb may offer a firmware update because it thinks the
  XRP is on a cable. Decline it while using the bridge.
- The bridge presents the XRP's USB VID/PID (`1B4F:0046`) so that XRPWeb's
  port filter accepts it. It's meant for development and diagnostics on your
  own machine. To present different IDs, override `BRIDGE_USB_VID` and
  `BRIDGE_USB_PID` in `platformio.ini`.

## Diagnostic mode

The diagnostic console (the USB connector's second serial port, mirrored on
the COM connector) always shows the important events:
connects, disconnects with decoded reasons, STOP and reboot cycles, and
warnings. **Diagnostic mode** adds detail:

- Every XRP advertisement heard, with RSSI.
- Every link state change.
- Discovery timing and each characteristic's properties.
- The negotiated MTU, PHY and connection parameters.
- The XRP's connection-parameter requests.
- Write latencies.
- A once-every-5-s line with RSSI, traffic counters and drop counts.

Turn it on with `diag on`, or press the **BOOT** button. The LED flashes
white every 2 s while it's on. Use `save` to keep the setting after a power
cycle.

The bridge keeps the **last 128 events in memory even while diagnostic mode is
off**. When something goes wrong, type `history` to see what led up to it.

For byte-level debugging, `trace on` prints a hex/ASCII dump of every chunk in
both directions, tagged `USB->XRP repl`, `USB->XRP data(XPP)`,
`XRP->USB repl` and `XRP->USB data(XPP)`.

### Console commands

| Command | What it does |
|---|---|
| `help` | List the commands |
| `status` | Link state, connected XRP, RSSI, connection interval / latency / supervision timeout, MTU, USB port state, settings |
| `stats` / `stats reset` | Traffic, write latency, losses, connect and disconnect counts, STOP/reboot cycle timing (min / avg / max) |
| `history [n]` | The last *n* events (default 40) |
| `diag on\|off` | Detailed logging |
| `trace on\|off` | Hex dump of all traffic |
| `scan [s]` | List the XRPs in range for *s* seconds (default 5) |
| `target <name>\|any` | Connect only to that XRP, or to the first one found |
| `connect` / `disconnect` | Manual control. `disconnect` stays disconnected until `connect`. |
| `stop` | Send `##XRPSTOP##` now |
| `cycle <n> [settle_ms]` | **Stress test.** Repeat STOP → reboot → reconnect *n* times, waiting `settle_ms` (default 3000) after each reconnect. `stats` then shows the results. `cycle off` cancels. |
| `stopmode off\|auto\|always`, `stoptimeout <ms>` | STOP translation (see above) |
| `hold on\|off` | Keep XRPWeb's bytes while BLE is down and deliver them on reconnect (default on) |
| `mtu <n>` | Requested ATT MTU (default 247) |
| `interval <min> <max>` | Requested connection interval in ms (default 15–15; 15 ms doubles REPL output compared with 30) |
| `supervision <ms>` | Link supervision timeout (default 2000 ms). Shorter values detect a rebooted XRP sooner. |
| `connecttimeout <ms>` | GAP connect timeout (default 5000 ms) |
| `led <gpio>\|off` | Onboard RGB LED pin (48 for DevKitC-1 v1.0, 38 for v1.1) |
| `save` / `defaults` | Store the settings in flash, or restore the defaults |
| `reboot` | Restart the bridge |

**BOOT button:** a short press toggles diagnostic mode. Holding it for 2 s
sends STOP, which lets you test a reboot cycle without XRPWeb.

### LED

| LED | Meaning |
|---|---|
| Blue, blinking | Scanning for the XRP |
| Yellow | Connecting / discovering services |
| Green | Connected and bridging |
| Magenta, blinking | XRP rebooting after STOP, waiting to reconnect |
| Red, blinking | Waiting to retry after a failed attempt |
| Dim white | Idle (manually disconnected) |
| White flash every 2 s | Diagnostic mode is on |

### Reading the output

**A STOP/reboot cycle** prints a timeline that shows where the time goes.
This one was recorded with a real XRP:

```
[00:01:04.301] INFO STOP sent (Ctrl-C got no REPL response in 1500 ms) - XRP should reboot and the bridge will reconnect
[00:01:06.312] INFO link dropped 2010 ms after STOP (expected - XRP rebooting): HCI 0x08 Connection (supervision) timeout
[00:01:06.423] INFO connecting to XRP-b5727 [28:cd:c1:0c:f6:d0] rssi -50 dBm ...
[00:01:08.112] INFO CONNECTED to XRP-b5727 - bridging (connect+discovery 1689 ms)
[00:01:08.123] INFO STOP/reboot cycle complete in 3822 ms:
[00:01:08.123] INFO   STOP -> link dropped      2010 ms  (HCI 0x08 Connection (supervision) timeout)
[00:01:08.135] INFO   drop -> first advert       109 ms  (XRP boot + BLE start)
[00:01:08.146] INFO   advert -> connected        761 ms
[00:01:08.146] INFO   connected -> ready         942 ms  (discovery + subscribe)
[00:01:08.157] INFO   failed attempts              0
```

Here more than half of the cycle is "STOP → link dropped", which equals the
2000 ms supervision timeout. The XRP reboots almost instantly, but the
bridge only notices once the timeout expires. A shorter `supervision`
(e.g. 1000) makes the reconnect faster, at the cost of dropping sooner on a
weak signal.

**An unexpected drop** prints the decoded reason, a hint, the RSSI history
leading up to it, and how long it had been since the XRP last sent data:

```
WARN UNEXPECTED DISCONNECT from XRP-1a2b3c after 81234 ms connected: HCI 0x08 Connection (supervision) timeout
WARN   hint: The XRP stopped answering. ... Check RSSI history.
WARN   RSSI before drop (oldest->newest, dBm): -71 -74 -80 -86 -91 -93
WARN   last data from XRP 1890 ms before the drop
```

**A failed reconnect** shows the stage where it failed (GAP connect, service
discovery, characteristic discovery, subscribe), the decoded error and a hint.
While the XRP can't be found, the console says so every 5 s. It also lists any
*other* XRPs it can hear, which catches target-name mismatches.

Common disconnect and connect-failure reasons:

| Reason | Usual meaning |
|---|---|
| `HCI 0x08` supervision timeout | The XRP stopped responding. Expected after STOP (reboot). Otherwise it's a crash or reset, brown-out or low battery, range, or interference. |
| `HCI 0x13` remote user terminated | The XRP closed the link itself (BLE closed or deactivated, soft reset) |
| `HCI 0x16` terminated by local host | The bridge closed it (`disconnect`, or after a failed discovery) |
| `HCI 0x22` LL response timeout | The XRP's radio stopped answering link-layer procedures (CPU or IRQ starvation, reset mid-procedure) |
| `HCI 0x3E` failed to be established | The XRP advertised but didn't complete the connection (still booting, interference, or another central took it) |
| `BLE_HS_ETIMEOUT` | Connect or discovery timed out |
| "not seen for N s of scanning" | The XRP isn't advertising: off, still booting, crashed before BLE started, out of range, or already connected to something else |
| "ATT MTU … too small" | The XRP sends 200-byte REPL indications. An MTU below 203 truncates its output. |
| "STOP was acknowledged but the XRP did not reboot" | The XRP's `ble_uart_peripheral.py` isn't handling `##XRPSTOP##` (wrong firmware version?) |

### A suggested way to chase a BLE problem

1. Run `diag on`, then `stats reset`.
2. Reproduce the problem in XRPWeb.
3. Run `history 100` and `stats`. Copy the console output into your bug report.
4. To test reconnect reliability on its own, run `cycle 50`, wait, and then
   run `stats`. That gives the success and failure counts and the
   min/avg/max reconnect time.
5. Change one link parameter at a time and repeat:
   - `supervision 4000`
   - `interval 30 50`
   - `mtu 517`

## Troubleshooting

| Symptom | Fix |
|---|---|
| Serial monitor shows garbage | It's at the wrong baud rate. Run `pio device monitor` from the repository folder, or add `-b 115200`. |
| `help` or `history` output stops partway | Fixed in this version; reflash. |
| Upload fails: `Failed to write to target RAM (result was 0107: Checksum error)` | You're flashing through the COM connector. Its CH343 chip and macOS's built-in driver corrupt esptool's transfers. Flash through the USB connector instead (`pio run -t upload` with no port). |
| `No download-mode port appeared` | The bridge firmware isn't running (first flash, or a failed upload). Hold BOOT, tap RESET, release BOOT, and upload again. |
| A connector shows no lights or no port | Try another cable. Some cables don't power or connect some clone boards from a Mac's USB-C ports. |
| XRPWeb doesn't list the bridge | Plug in the **USB** connector, not COM. `ls /dev/cu.*` should show two `usbmodem` ports. In the XRPWeb port picker, choose the first. |
| XRPWeb shows the file tree, but the connecting dialog never closes | Your bridge firmware predates the `os.dupterm(None)` fix; reflash it. |
| Connected, but XRPWeb gets no prompt | The XRP is running a program. XRPWeb's STOP sends a Ctrl-C, and the bridge turns it into `##XRPSTOP##` after 5 s without an answer (`stopmode auto`). Watch the console for `STOP sent`. |

## Project layout

```
platformio.ini      build configuration (board, TinyUSB mode, NimBLE)
scripts/upload_native_usb.py  single-cable flashing (1200-baud reboot into the ROM bootloader)
src/config.h        UUIDs, USB identity, pins, buffer sizes
src/main.cpp        setup/loop, status LED, BOOT button
src/ble_link.*      BLE central: scan, connect, discovery, reconnect, STOP/reboot tracking, TX task
src/host_link.*     USB CDC device, XPP demultiplexing, STOP translation
src/console.*       diagnostic console commands
src/diag.*          logging, event history, settings (NVS), statistics, reason decoding
```

Protocol references: `XRPWeb/src/connections/bluetoothconnection.ts`,
`XRPWeb/src/connections/usbconnection.ts` and
`XRP_MicroPython/ble/ble_uart_peripheral.py`.

## License

See [LICENSE](LICENSE).
