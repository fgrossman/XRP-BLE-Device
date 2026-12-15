"""Over the BLE bridge: is the XRP's USB serial stuck? Fill the USB buffer
first (3 KB), then time 10 prints on the XRP. Optional: run a candidate fix
between measurements.

  python measure.py XRP-cd040 [fix ...]     fixes: off, restart, sleep, cycle, cyclepause, cycle<N> (N s pause), xrpweb

Note: 'off' (active(0)) leaves the XRP with no working USB until a reboot
or a restart: plugging the cable in then does nothing.
"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink

T = ("import time\nfor i in range(30): print('x'*100)\n"
     "t=time.ticks_ms()\nfor i in range(10): print(i)\nprint('ms', time.ticks_diff(time.ticks_ms(), t))\n")
FIX = {
    'off': "import machine\nu=machine.USBDevice()\nprint('was', u.active())\nu.active(0)\nprint('now', u.active())\n",
    'restart': ("import machine\nu=machine.USBDevice()\nb=u.BUILTIN_CDC\nu.builtin_driver=b\n"
                "u.config(desc_dev=b.desc_dev,desc_cfg=b.desc_cfg,desc_strs=None)\nu.active(1)\nprint('now', u.active())\n"),
    'sleep': "import time\ntime.sleep(1)\n",
    # XRPWeb's retry path: off, then straight back on
    'cycle': ("import machine\nu=machine.USBDevice()\nu.active(0)\nb=u.BUILTIN_CDC\nu.builtin_driver=b\n"
              "u.config(desc_dev=b.desc_dev,desc_cfg=b.desc_cfg,desc_strs=None)\nu.active(1)\nprint('now', u.active())\n"),
    # same with a pause while off: this one works (10.2 s -> 18 ms); without
    # the pause the device never sees the disconnect
    'cyclepause': ("import machine,time\nu=machine.USBDevice()\nu.active(0)\ntime.sleep(1)\nb=u.BUILTIN_CDC\nu.builtin_driver=b\n"
                   "u.config(desc_dev=b.desc_dev,desc_cfg=b.desc_cfg,desc_strs=None)\nu.active(1)\nprint('now', u.active())\n"),
}

# Off, then force the deferred USB task to run: a stdout write that waits on the
# (stuck, full) USB buffer calls mp_usbd_task(), which performs the pending
# disconnect. The burst goes to USB only (BLE detached for it), then on again.
FIX['burst'] = (
    "import machine, time, os, sys\n"
    "u = machine.USBDevice()\n"
    "if not u.active():\n"
    "    b = u.BUILTIN_CDC\n"
    "    u.builtin_driver = b\n"
    "    u.config(desc_dev=b.desc_dev, desc_cfg=b.desc_cfg, desc_strs=None)\n"
    "    u.active(1)\n"
    "    time.sleep_ms(500)\n"
    "u.active(0)\n"
    "d = os.dupterm(None, 0)\n"
    "try:\n"
    "    for i in range(8):\n"
    "        sys.stdout.write('.' * 256)\n"
    "finally:\n"
    "    os.dupterm(d, 0)\n"
    "time.sleep_ms(200)\n"
    "u.active(1)\n"
    "print('now', u.active())\n")

def _xrpweb_reset():
    # the exact resetUsbDevice script in XRPWeb's commandstoxrpmgr.ts
    import re
    ts = open(os.path.expanduser('~/dev/github/XRPWeb/src/managers/commandstoxrpmgr.ts')).read()
    blk = ts[ts.index('async resetUsbDevice'):]
    blk = blk[blk.index('const cmd ='):blk.index('const lines = await')]
    return ''.join(bytes(p, 'utf-8').decode('unicode_escape') for p in re.findall(r'"((?:[^"\\]|\\.)*)"', blk))


FIX['xrpweb'] = _xrpweb_reset()

b = xrplink.Bridge()
name = sys.argv[1]
print('select', b.select(name), 'raw', b.enter_raw(), flush=True)


def measure(label):
    t0 = time.time()
    out = b.raw_exec(T, timeout=600)
    print('%-22s 10 prints after 3 KB: %s ms on XRP (wall %.1f s)' % (label, out.split()[-1], time.time() - t0), flush=True)


print(b.raw_exec("import time,machine\nprint('uptime', time.ticks_ms()//1000, 'runtime active', machine.USBDevice().active())\n", timeout=120).strip())
measure('start')
for f in sys.argv[2:]:
    if f not in FIX and f.startswith('cycle') and f[5:].replace('.', '').isdigit():
        # cycle<N>: like the working fix, with an N s pause while off
        FIX[f] = FIX['cyclepause'].replace('time.sleep(1)', 'time.sleep(%s)' % f[5:])
    if f not in FIX and f.startswith('xrpweb') and f[6:].replace('.', '').isdigit():
        # xrpweb<N>: XRPWeb's script with an N s pause while off
        FIX[f] = FIX['xrpweb'].replace('time.sleep(1)', 'time.sleep(%s)' % f[6:])
    if f == 'offon':
        # exactly the two commands that worked on the RP2040 ('off' then
        # 'restart'), back to back with no measurement in between
        t0 = time.time()
        r1 = b.raw_exec(FIX['off'], timeout=600, check=False).strip().replace('\r\n', ' ')
        r2 = b.raw_exec(FIX['restart'], timeout=600, check=False).strip()
        print('fix offon -> %r %r (%.1f s)' % (r1, r2, time.time() - t0), flush=True)
        measure('after offon')
        continue
    if f == 'twostep':
        # off in one command, back on in a second one (the REPL runs in between)
        t0 = time.time()
        r1 = b.raw_exec("import machine\nmachine.USBDevice().active(0)\n", timeout=600, check=False).strip()
        time.sleep(1)
        r2 = b.raw_exec(FIX['restart'], timeout=600, check=False).strip()
        print('fix twostep -> %r %r (%.1f s)' % (r1, r2, time.time() - t0), flush=True)
        measure('after twostep')
        continue
    t0 = time.time()
    print('fix %-8s -> %s (%.1f s)' % (f, b.raw_exec(FIX[f], timeout=600, check=False).strip().replace('\r\n', ' '), time.time() - t0), flush=True)
    measure('after ' + f)
b.friendly_prompt()
