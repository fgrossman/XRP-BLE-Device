"""Time XRPWeb's Bluetooth connect, normal vs right after an XRP reset.

Runs over the ESP32-S3 bridge (tools/ctrlc/xrplink.py). For each trial:
  normal: bridge `disconnect`, wait, `connect`
  reset : machine.reset() over the REPL (main.py runs, like a real reset),
          the bridge reconnects on its own
then replays XRPWeb's connectCallback over the REPL with its own timings:
  getToREPL      '\\r', wait for '>>>' (idle timeout 10 x 85 ms, 1.5 s cap); if none,
                 Ctrl-C every 300 ms until a prompt (stopWithCtrlC)
  readConnectInfo getToRaw ('\\r^C^C', '\\r^A', wait banner), the command in
                 250-byte writes, ^D, wait for the DONE marker
  getToNormalFromRaw '\\r^B', wait for 'MicroPython'

usage: python3 connect_timing.py XRP-cd040 [trials]
"""
import sys
import threading
import time

sys.path.insert(0, __file__.rsplit('/', 2)[0] + '/ctrlc')
from xrplink import Bridge  # noqa: E402

FS_TREE_CMD = (
    "import os,gc\n"
    "gc.collect()\n"
    "o=[]\n"
    "def w(p):\n"
    " for e in os.ilistdir(p):\n"
    "  n=e[0]\n"
    "  if e[1]==16384:\n"
    "   o.append('D'+n);w(p+'/'+n);o.append('')\n"
    "  else:o.append('F'+n)\n"
    "w('')\n"
    "print('/'.join(o))\n"
    "del o,w\n"
    "a=os.statvfs('/')\n"
    "print(a[0],a[2],a[3])\n")
VERSION_INFO_CMD = (
    "import os\nimport sys\nimport machine\n"
    "print(sys.implementation[1])\nprint(sys.implementation[2])\n"
    "try:\n"
    "    f = open('/lib/XRPLib/version.py', 'r')\n"
    "    while True:\n"
    "        line = f.readline()\n"
    "        if len(line) == 0:\n"
    "            print('ERROR EOF')\n"
    "            break\n"
    "        if '__version__ = ' in line:\n"
    "            print(line.split(\"'\")[1])\n"
    "            break\n"
    "except:\n"
    "    print('ERROR EX')\n"
    "print(''.join(['{:02x}'.format(b) for b in machine.unique_id()]))\n"
    "print('CTRLC', getattr(sys.modules.get('ble.blerepl'), 'CTRL_C_STOP', 0))\n")
DONE = '###CONNECT INFO DONE###'
BODY = (FS_TREE_CMD +
        "try:\n    with open('/lib/ble/isrunning', 'r+b') as file:\n"
        "        file.write(b'\\x00')\nexcept Exception:\n    pass\n"
        "print('VERSION')\n" + VERSION_INFO_CMD +
        "try:\n    import json\n    with open('/lib/plugins/plugins.json') as f:\n"
        "        print('PLUGINS', json.dumps(f.read()))\n"
        "except OSError:\n    print('PLUGINS null')\n"
        "except Exception:\n    print('PLUGINS ERR')\n")
CONNECT_INFO_CMD = ("import sys\ntry:\n" +
                    '\n'.join(('    ' + l) if l else l for l in BODY.split('\n')) +
                    "finally:\n    sys.stdout.write('" + DONE + "')\n")


class ConsoleClock:
    """Timestamp every bridge console line as it arrives."""

    def __init__(self, port):
        self.port, self.lines, self.pos, self.part = port, [], port.mark(), b''
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            with self.port.lock:
                d = bytes(self.port.buf[self.pos:])
                self.pos += len(d)
            if d:
                now = time.time()
                self.part += d
                *done, self.part = self.part.split(b'\n')
                for l in done:
                    s = l.decode('utf-8', 'replace').strip()
                    if s:
                        self.lines.append((now, s))
            time.sleep(0.005)

    def wait_for(self, text, since, timeout):
        end = time.time() + timeout
        while time.time() < end:
            for t, l in self.lines:
                if t >= since and text in l:
                    return t, l
            time.sleep(0.01)
        return None, None

    def between(self, t0, t1):
        return [(t - t0, l) for t, l in self.lines if t0 <= t <= t1]


def xrpweb_sequence(b):
    """XRPWeb connectCallback over BLE. Returns a list of (step, seconds)."""
    r, steps = b.repl, []

    # getToREPL -> checkPrompt: '\r', haltUntilRead(1, 10) = 10 idle 85 ms ticks
    t = time.time()
    m = r.mark()
    r.write('\r')
    got, last_len, idle = False, 0, 0
    while idle < 10 and time.time() - t < 1.5:  # XRPWeb: haltUntilRead(1, 10, 1500)
        time.sleep(0.085)
        s = r.since(m)
        if b'>>>' in s:
            got = True
            break
        idle = idle + 1 if len(s) == last_len else 0
        last_len = len(s)
    steps.append(('checkPrompt' + ('' if got else ' (no prompt)'), time.time() - t))
    if not got:
        t = time.time()
        m = r.mark()
        ok = False
        while time.time() - t < 5:
            r.write('\x03')
            sent = time.time()
            while time.time() - sent < 0.3:
                s = r.since(m)
                if b'>>> ' in s or b'raw REPL; CTRL-B to exit' in s or b'\x04>' in s:
                    ok = True
                    break
                time.sleep(0.02)
            if ok:
                break
        steps.append(('stopWithCtrlC' + ('' if ok else ' FAILED'), time.time() - t))

    # readConnectInfo
    t = time.time()
    m = r.mark()
    r.write('\r\x03\x03')
    r.write('\r\x01')
    ok, _ = r.wait(lambda s: b'raw REPL; CTRL-B to exit' in s, 10, m)
    steps.append(('getToRaw', time.time() - t))
    t = time.time()
    m = r.mark()
    for i in range(0, len(CONNECT_INFO_CMD), 250):
        r.write(CONNECT_INFO_CMD[i:i + 250])
    r.write('\x04')
    ok, out = r.wait(lambda s: DONE.encode() in s, 20, m)
    steps.append(('connect-info command' + ('' if ok else ' TIMEOUT'), time.time() - t))
    t = time.time()
    m = r.mark()
    r.write('\r\x02')
    ok, _ = r.wait(lambda s: b'MicroPython' in s and s.rstrip().endswith(b'>>>'), 10, m)
    steps.append(('getToNormalFromRaw', time.time() - t))
    return steps


def show(kind, t0, link_t, clock, steps):
    print('\n=== %s ===' % kind)
    for dt, l in clock.between(t0, link_t or time.time()):
        print('  %7.3f s  %s' % (dt, l[:110]))
    total = sum(s for _, s in steps)
    print('  link ready after %.2f s; XRPWeb steps:' % ((link_t or time.time()) - t0))
    for name, s in steps:
        print('    %-28s %6.2f s' % (name, s))
    print('  total to "connected" in XRPWeb: %.2f s' % ((link_t or time.time()) - t0 + total))


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else 'XRP-cd040'
    trials = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    b = Bridge()
    clock = ConsoleClock(b.con)
    b.console('diag on')
    if not b.select(name):
        raise SystemExit('could not connect to ' + name)
    b.friendly_prompt()
    print(b.console('status'))
    for i in range(trials):
        # normal reconnect
        b.console('disconnect', 1.0)
        time.sleep(3)
        t0 = time.time()
        b.con.write('connect\r')
        link_t, _ = clock.wait_for('CONNECTED to', t0, 40)
        show('normal reconnect #%d' % (i + 1), t0, link_t, clock, xrpweb_sequence(b) if link_t else [])

        # ##XRPSTOP## reboot (bridge `stop`); the bridge reconnects on its own
        t0 = time.time()
        b.con.write('stop\r')
        link_t, _ = clock.wait_for('CONNECTED to', t0 + 0.2, 60)
        time.sleep(0.3)  # let the cycle report print
        show('after ##XRPSTOP## reboot #%d' % (i + 1), t0, link_t and link_t + 0.3, clock,
             xrpweb_sequence(b) if link_t else [])
        time.sleep(1)


if __name__ == '__main__':
    main()
