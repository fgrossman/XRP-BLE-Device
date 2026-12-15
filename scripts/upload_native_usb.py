# PlatformIO extra script: flash through the board's native "USB" connector.
#
# While the bridge firmware runs, the native USB shows two serial ports with
# the XRP's VID:PID 1B4F:0046 (bridge + diagnostic console). Opening the
# console port at 1200 baud makes the firmware reboot into the ESP32-S3 ROM
# bootloader, which then appears as Espressif's "USB JTAG/serial debug unit"
# (303A:1001). This script does that and points the upload at the new port.
#
# PlatformIO's built-in use_1200bps_touch closes the port too quickly for this
# to work reliably on macOS, hence this script.
#
# Leaves the upload alone when you pass --upload-port for some other port
# (e.g. the COM/UART connector).

Import("env")  # noqa: F821  (provided by PlatformIO)

import time

import serial
from serial.tools import list_ports

BRIDGE_IDS = (0x1B4F, 0x0046)
ROM_IDS = (0x303A, 0x1001)


def _ports(ids):
    return sorted(p.device for p in list_ports.comports() if (p.vid, p.pid) == ids)


def _wait_for_rom_port(timeout_s):
    end = time.time() + timeout_s
    while time.time() < end:
        found = _ports(ROM_IDS)
        if found:
            return found[0]
        time.sleep(0.25)
    return None


_requested_port = env.subst("$UPLOAD_PORT")  # set by --upload-port / upload_port


def _before_upload(source, target, env):
    bridge = _ports(BRIDGE_IDS)
    rom = _ports(ROM_IDS)
    if _requested_port and _requested_port not in bridge and _requested_port not in rom:
        return  # user chose another port (e.g. COM) - don't interfere

    if rom:
        print("ESP32-S3 already in download mode on %s" % rom[0])
        env.Replace(UPLOAD_PORT=rom[0])
        return
    if not bridge:
        return  # bridge firmware not running: fall back to PlatformIO's normal port handling

    # The bridge port ignores the 1200-baud request (reboot disabled in the
    # firmware), so touching every bridge-ID port is harmless and avoids
    # guessing which one is the console on Windows/Linux.
    print("Rebooting the bridge into the ROM bootloader (1200-baud touch on %s)" % ", ".join(bridge))
    for dev in bridge:
        try:
            s = serial.Serial(dev, 1200)
            time.sleep(0.3)
            s.close()
        except (serial.SerialException, OSError) as e:
            print("  %s: %s" % (dev, e))
    rom_port = _wait_for_rom_port(10)
    if not rom_port:
        print("  No download-mode port appeared. Hold BOOT, tap RESET, release BOOT, and upload again.")
        return
    print("Uploading through %s" % rom_port)
    env.Replace(UPLOAD_PORT=rom_port)


env.AddPreAction("upload", _before_upload)
