"""Put an XRP in the state XRPWeb's Switch to Bluetooth leaves it in, then
hold its USB serial port open until the cable is pulled (--close: close the
port first, as XRPWeb could do before the cable comes out).

  1. reboot (machine.reset over USB) for a clean start, reopen the port
  2. like XRPWeb's USB connect: Ctrl-C, then os.dupterm(None) (resetTerminal)
  3. like Switch to Bluetooth: put the BLE REPL back (restoreBleTerminal)
  4. keep the port open (DTR on) until it disappears = cable pulled

After that, MicroPython on the XRP still thinks its USB serial is open, and
every print waits out the 500 ms USB timeout. Test over the BLE bridge.
"""
import glob, sys, time
import serial

VIDPID = (0x1B4F, 0x46)


def find_port(serial_no=None):
    import serial.tools.list_ports as lp
    for p in lp.comports():
        # match on the serial number (the XRP's unique id): RP2350 XRPs are
        # 1B4F:0046, but RP2040 Beta boards show up as 2E8A:0005
        if 'Bridge' in (p.product or '') or p.vid not in (0x1B4F, 0x2E8A):
            continue
        if serial_no is None or (p.serial_number or '').lower().endswith(serial_no.lower()):
            return p.device
    return None


def open_port(dev, tries=20):
    for _ in range(tries):
        try:
            s = serial.Serial(dev, 115200, timeout=0.2)
            s.dtr = True
            return s
        except Exception:
            time.sleep(0.5)
    raise SystemExit('cannot open ' + dev)


def raw(s, code, wait=1.5):
    s.write(b'\r\x03\x03'); time.sleep(0.2); s.read(10000)
    s.write(b'\r\x01'); time.sleep(0.3); s.read(10000)
    s.write(code.encode() + b'\x04'); time.sleep(wait)
    out = s.read(20000)
    s.write(b'\r\x02'); time.sleep(0.4); s.read(10000)
    return out


RESTORE = ("import os, sys\n"
           "m = sys.modules.get('ble.blerepl')\n"
           "if m:\n"
           "    s = getattr(m, 'stream', None)\n"
           "    if s is None and getattr(m, 'uart', None) is not None:\n"
           "        s = m.BLEUARTStream(m.uart)\n"
           "    if s is not None:\n"
           "        os.dupterm(s, 0)\n"
           "print('restored', s)\n")

if __name__ == '__main__':
    tail = ([a for a in sys.argv[1:] if not a.startswith('--')] or ['cd040'])[0]
    dev = None
    end = time.time() + 600
    while not dev and time.time() < end:   # wait for the cable to go in
        dev = find_port(tail)
        time.sleep(0.5)
    if not dev:
        raise SystemExit('XRP ...%s not on USB' % tail)
    print('found', dev, flush=True)
    time.sleep(1.5)
    s = open_port(dev)
    if '--reboot' in sys.argv:
        print('reboot', dev, flush=True)
        s.write(b'\r\x03\x03'); time.sleep(0.3)
        s.write(b'import machine\rmachine.reset()\r')
        s.close()
        time.sleep(4)
        dev = None
        for _ in range(30):
            dev = find_port(tail)
            if dev:
                break
            time.sleep(0.5)
        s = open_port(dev)
        time.sleep(1.0)
    print('usb repl:', raw(s, "import sys\nprint(sys.implementation._machine)\n")[-80:], flush=True)
    print('resetTerminal:', raw(s, "import os\nos.dupterm(None)\nprint('detached')\n")[-40:], flush=True)
    print('restoreBleTerminal:', raw(s, RESTORE)[-80:], flush=True)
    print('led:', raw(s, "from XRPLib.board import Board\nBoard.get_default_board().led_on()\nprint('led on')\n")[-30:], flush=True)
    if '--close' in sys.argv:
        # like XRPWeb closing its USB connection before the cable comes out:
        # the host drops DTR, and MicroPython marks the CDC disconnected
        s.close()
        print('port closed (DTR dropped)', flush=True)
    print('READY: LED on, pull the cable now (power switch on)', flush=True)
    while find_port(tail):
        time.sleep(0.2)
    print('cable pulled', flush=True)
