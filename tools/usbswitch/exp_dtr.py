"""With the cable IN: does an open-but-unread port (DTR on) stall the XRP's
prints like a pulled cable does, and does closing the port (DTR off) end it?
Prints are timed on the XRP over the BLE bridge."""
import os, sys, time, serial
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink

DEV = sys.argv[1] if len(sys.argv) > 1 else '/dev/cu.usbmodem101'
NAME = sys.argv[2] if len(sys.argv) > 2 else 'XRP-b5727'
FILL_KB = int(sys.argv[3]) if len(sys.argv) > 3 else 40

T = ("import time\nt0=time.ticks_ms()\nfor i in range(%d): print('x'*100)\nfill=time.ticks_diff(time.ticks_ms(),t0)\n"
     "t=time.ticks_ms()\nfor i in range(10): print(i)\nprint('fill_ms', fill, 'ms', time.ticks_diff(time.ticks_ms(), t))\n") % (FILL_KB * 10)

b = xrplink.Bridge()
print('select', b.select(NAME), 'raw', b.enter_raw(), flush=True)


def measure(label):
    t0 = time.time()
    out = b.raw_exec(T, timeout=900).split()
    print('%-34s fill %s KB: %s ms, then 10 prints: %s ms (wall %.1f s)' % (label, FILL_KB, out[-3], out[-1], time.time() - t0), flush=True)


# USB REPL alive?
s = serial.Serial(DEV, 115200, timeout=0.3); s.dtr = True
time.sleep(0.3); s.read(100000)
s.write(b'\r\x03'); time.sleep(0.8)
print('usb repl:', repr(s.read(100000)[-40:]), flush=True)
s.close()
time.sleep(0.5)

measure('1. port closed')
s = serial.Serial(DEV, 115200, timeout=0.3); s.dtr = True
time.sleep(0.5)
measure('2. port open, DTR on, not read')
s.close(); time.sleep(0.5)
measure('3. port closed again')
s = serial.Serial(DEV, 115200, timeout=0.3); s.dtr = True; time.sleep(0.3); s.dtr = False
time.sleep(0.5)
measure('4. port open, DTR off, not read')
s.close()
b.friendly_prompt()
b.console('disconnect', 1.5)
