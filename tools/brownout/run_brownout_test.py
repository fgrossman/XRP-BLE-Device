#!/usr/bin/env python3
"""Run the XRP brownout test through the ESP32 BLE bridge.

Uploads bo_test.py to the XRP (over BLE, via the bridge's serial port), starts
it, and records, with Mac timestamps:
  - every line the XRP prints            -> xrp_stream.log
  - every line from the bridge console   -> bridge_console.log
When the XRP program finishes, it downloads the XRP's flash log -> bo_log.csv.

Usage:
  python run_brownout_test.py --bridge /dev/cu.usbmodemXXXX1 --console /dev/cu.usbmodemXXXX3
  python run_brownout_test.py ... --fetch-only     # just download /bo_log.csv
"""
import argparse
import json
import os
import sys
import threading
import time

import serial

HERE = os.path.dirname(os.path.abspath(__file__))


def strip_xpp(buf):
    """Remove XPP data packets ([AA 55] type len payload [55 AA]) that the
    bridge interleaves into the REPL stream, as a USB cable would."""
    out = bytearray()
    i = 0
    n = len(buf)
    while i < n:
        if buf[i] == 0xAA and i + 3 < n and buf[i + 1] == 0x55:
            end = i + 6 + buf[i + 3]
            if end <= n and buf[end - 2] == 0x55 and buf[end - 1] == 0xAA:
                i = end
                continue
        out.append(buf[i])
        i += 1
    return bytes(out)


def ts():
    t = time.time()
    return time.strftime('%H:%M:%S', time.localtime(t)) + '.%03d' % int((t % 1) * 1000)


class Recorder:
    def __init__(self, port, path, tag):
        self.ser = serial.Serial(port, 115200, timeout=0.1)
        self.ser.dtr = True
        self.ser.rts = True
        self.f = open(path, 'a', buffering=1)
        self.tag = tag
        self.lines = []
        self.lock = threading.Lock()
        self.partial = b''
        self.capture = None  # bytearray when capturing raw output
        self.stop = False
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        while not self.stop:
            try:
                d = self.ser.read(4096)
            except serial.SerialException as e:
                self._line('<<serial error %s>>' % e)
                time.sleep(1)
                continue
            if not d:
                continue
            if self.capture is not None:
                self.capture.extend(d)
            self.partial = strip_xpp(self.partial + d)
            while b'\n' in self.partial:
                line, self.partial = self.partial.split(b'\n', 1)
                self._line(line.decode('utf-8', 'replace').rstrip('\r'))

    def _line(self, text):
        stamp = ts()
        self.f.write('%s %s\n' % (stamp, text))
        with self.lock:
            self.lines.append((time.time(), text))
        if self.tag:
            print('%s %s %s' % (stamp, self.tag, text), flush=True)

    def write(self, data):
        self.ser.write(data)

    def mark(self):
        with self.lock:
            return len(self.lines)

    def wait_for(self, pred, timeout, since=None):
        """Wait for a line matching pred that arrives after `since` (a mark()),
        or after this call if since is None."""
        end = time.time() + timeout
        seen = self.mark() if since is None else since
        while time.time() < end:
            with self.lock:
                new = self.lines[seen:]
                seen = len(self.lines)
            for _, text in new:
                if pred(text):
                    return text
            time.sleep(0.05)
        return None


def console_cmd(con, cmd, wait=1.0):
    con.write(cmd.encode() + b'\r')
    time.sleep(wait)


def raw_exec(bridge, code, timeout=15):
    """Run code in the raw REPL; return its stdout as text."""
    bridge.capture = bytearray()
    bridge.write(code.encode() + b'\x04')
    end = time.time() + timeout
    while time.time() < end:
        buf = strip_xpp(bytes(bridge.capture))
        # raw REPL reply: OK<stdout>\x04<stderr>\x04>
        if buf.count(b'\x04') >= 2 and buf.rstrip().endswith(b'>'):
            break
        time.sleep(0.05)
    buf = strip_xpp(bytes(bridge.capture))
    bridge.capture = None
    i = buf.find(b'OK')
    body = buf[i + 2:] if i >= 0 else buf
    parts = body.split(b'\x04')
    out = parts[0].decode('utf-8', 'replace')
    err = parts[1].decode('utf-8', 'replace') if len(parts) > 1 else ''
    if err.strip():
        raise RuntimeError('XRP error: ' + err.strip())
    return out


def enter_raw(bridge):
    bridge.capture = bytearray()
    bridge.write(b'\r\x03\x03')
    time.sleep(0.6)
    bridge.write(b'\r\x01')
    end = time.time() + 8
    while time.time() < end and b'raw REPL' not in bytes(bridge.capture):
        time.sleep(0.05)
    ok = b'raw REPL' in bytes(bridge.capture)
    bridge.capture = None
    time.sleep(0.3)
    return ok


def leave_raw(bridge):
    bridge.write(b'\r\x02')
    time.sleep(1.0)


def upload(bridge, local, remote):
    src = open(local, 'rb').read()
    raw_exec(bridge, "f=open(%r,'wb')" % remote)
    for i in range(0, len(src), 400):
        raw_exec(bridge, 'f.write(%r)' % src[i:i + 400])
    raw_exec(bridge, 'f.close()')
    size = raw_exec(bridge, "import os;print(os.stat(%r)[6])" % remote).strip()
    if int(size) != len(src):
        raise RuntimeError('upload size mismatch %s != %d' % (size, len(src)))


def fetch_log(bridge, outdir):
    """Download /bo_log.csv in CRC-checked chunks, retrying any chunk that
    arrives damaged. (The XRP's BLE REPL can silently drop 200-byte pieces of
    large outputs - see the report - so a plain read is not trustworthy.)"""
    import binascii
    size = int(raw_exec(bridge, "import os\ntry:\n print(os.stat('/bo_log.csv')[6])\nexcept OSError:\n print(0)").strip())
    print('flash log is %d bytes' % size, flush=True)
    data, retries, CH = [], 0, 600
    for off in range(0, size, CH):
        for attempt in range(6):
            out = raw_exec(bridge, "import binascii\nf=open('/bo_log.csv','rb');f.seek(%d);d=f.read(%d);f.close()\n"
                                   "print(binascii.hexlify(d).decode());print(len(d),binascii.crc32(d))" % (off, CH), 30)
            lines = out.strip().splitlines()
            try:
                raw = binascii.unhexlify(lines[0].strip())
                n, crc = (int(x) for x in lines[1].split())
                if len(raw) == n and (binascii.crc32(raw) & 0xFFFFFFFF) == (crc & 0xFFFFFFFF):
                    data.append(raw)
                    break
            except (ValueError, IndexError, binascii.Error):
                pass
            retries += 1
        else:
            raise RuntimeError('chunk at %d failed 6 times' % off)
    print('downloaded with %d chunk retries' % retries, flush=True)
    path = os.path.join(outdir, 'bo_log.csv')
    with open(path, 'wb') as f:
        f.write(b''.join(data))
    with open(os.path.join(outdir, 'download.txt'), 'w') as f:
        f.write('bytes %d, chunks %d, chunk retries (BLE REPL data loss) %d\n' % (size, (size + CH - 1) // CH, retries))
    print('saved', path, flush=True)


RESET_PROBE = r"""import machine, time, os, sys
a = (0x4010002c, 0x400d8008) if 'RP2350' in sys.implementation._machine else (0x40064008, 0x40058008)
print('PROBE uptime_ms=%d reset_cause=%d chip_reset=0x%x wd_reason=0x%x' % (time.ticks_ms(), machine.reset_cause(), machine.mem32[a[0]], machine.mem32[a[1]]))
"""


def last_bo_time(bridge):
    with bridge.lock:
        for t, text in reversed(bridge.lines):
            if text.startswith(('BO,', 'BH,')) or 'BO_START' in text:
                return t
    return 0


def start_program(bridge):
    bridge.write(b"import gc;gc.collect();import bo_test\r")


def run_auto(bridge, con, args, outdir):
    """Run until args.events drops are classified or time runs out.
    Each drop is classified from what happens next:
      radio_only - BLE dropped, the program's output resumed (it kept running)
      xrp_reset  - output never resumed; the REPL is up with a fresh uptime
    """
    events = []
    evlog = open(os.path.join(outdir, 'events.log'), 'a', buffering=1)
    deadline = time.time() + args.max_minutes * 60
    m = bridge.mark()
    start_program(bridge)
    if not bridge.wait_for(lambda s: 'BO_START' in s, 20, m):
        print('program did not start', flush=True)
        return events
    con_mark = con.mark()
    while time.time() < deadline and len(events) < args.events:
        time.sleep(0.5)
        with bridge.lock:
            done = any('BO_DONE' in t for _, t in bridge.lines[-5:])
        if done:
            print('program finished by itself', flush=True)
            break
        quiet = time.time() - last_bo_time(bridge)
        if quiet < 1.5:
            con_mark = con.mark()   # XRP output still flowing: later console lines belong to a drop
        if quiet < 5:
            continue
        # The XRP went quiet. Wait for the bridge to reconnect, then decide.
        t_quiet = last_bo_time(bridge)
        print('=== XRP quiet for %.0fs - waiting for reconnect ===' % quiet, flush=True)
        ok = con.wait_for(lambda x: 'CONNECTED to' in x, 120, con_mark)
        time.sleep(6)
        resumed = last_bo_time(bridge) > t_quiet
        ev = {'n': len(events) + 1, 'quiet_at': time.strftime('%H:%M:%S', time.localtime(t_quiet)),
              'reconnected': bool(ok)}
        if resumed:
            ev['kind'] = 'radio_only'
            ev['note'] = 'program output resumed - XRP kept running through the BLE drop'
        elif not ok:
            ev['kind'] = 'no_reconnect'
            ev['note'] = 'bridge could not reconnect within 120 s'
        elif enter_raw(bridge):
            try:
                probe = raw_exec(bridge, RESET_PROBE).strip()
            except RuntimeError as e:
                probe = 'probe failed: %s' % e
            leave_raw(bridge)
            ev['kind'] = 'xrp_reset'
            ev['note'] = probe
        else:
            ev['kind'] = 'unknown'
            ev['note'] = 'no program output and no REPL (another program running?)'
        events.append(ev)
        evlog.write(json.dumps(ev) + '\n')
        print('=== EVENT %s ===' % json.dumps(ev), flush=True)
        if ev['kind'] in ('xrp_reset', 'unknown') and len(events) < args.events and time.time() < deadline:
            if ev['kind'] == 'unknown':
                console_cmd(con, 'stop', 1)
                con.wait_for(lambda x: 'CONNECTED to' in x, 60)
                time.sleep(4)
            print('=== restarting the test program ===', flush=True)
            m = bridge.mark()
            start_program(bridge)
            bridge.wait_for(lambda s: 'BO_START' in s, 20, m)
    return events


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--bridge', required=True)
    ap.add_argument('--console', required=True)
    ap.add_argument('--max-minutes', type=float, default=25)
    ap.add_argument('--fetch-only', action='store_true')
    ap.add_argument('--events', type=int, default=4, help='stop after this many classified BLE drops')
    ap.add_argument('--outdir')
    ap.add_argument('--cfg', default='', help="overrides for bo_test.py, e.g. \"LOAD_MODE='spin';ON_MS=20000\"")
    ap.add_argument('--note', default='', help='free text saved with the results (e.g. "on blocks")')
    ap.add_argument('--rssi-ms', type=int, default=250, help='bridge RSSI logging interval (0 = off)')
    args = ap.parse_args()

    outdir = args.outdir or os.path.join(HERE, 'results', time.strftime('%Y%m%d-%H%M%S'))
    os.makedirs(outdir, exist_ok=True)
    con = Recorder(args.console, os.path.join(outdir, 'bridge_console.log'), 'BRIDGE')
    bridge = Recorder(args.bridge, os.path.join(outdir, 'xrp_stream.log'), 'XRP   ')

    console_cmd(con, 'stopmode off')   # never turn our Ctrl-C into ##XRPSTOP##
    console_cmd(con, 'diag on')
    console_cmd(con, 'rssi %s' % (args.rssi_ms or 'off'))
    console_cmd(con, 'status', 1.5)

    if not enter_raw(bridge):
        print('could not reach the XRP raw REPL - is the bridge connected?')
        sys.exit(1)

    if args.fetch_only:
        fetch_log(bridge, outdir)
        leave_raw(bridge)
        return

    print(raw_exec(bridge, "import sys;print(sys.implementation._machine)").strip(), flush=True)
    upload(bridge, os.path.join(HERE, 'bo_test.py'), '/bo_test.py')
    raw_exec(bridge, "f=open('/bo_cfg.py','w');f.write(%r);f.close()" % args.cfg.replace(';', '\n'))
    with open(os.path.join(outdir, 'config.txt'), 'w') as f:
        f.write('cfg: %s\nrssi_ms: %d\nnote: %s\n' % (args.cfg, args.rssi_ms, args.note))
    raw_exec(bridge, "import os,sys\nsys.modules.pop('bo_test',None)\ntry:\n os.remove('/bo_log.csv')\nexcept OSError:\n pass")
    leave_raw(bridge)

    print('=== starting bo_test.py on the XRP ===', flush=True)
    events = run_auto(bridge, con, args, outdir)
    print('=== %d events: %s ===' % (len(events), [e['kind'] for e in events]), flush=True)
    # stop whatever is running so the REPL is free for the download
    with bridge.lock:
        finished = any('BO_DONE' in t for _, t in bridge.lines[-20:])
    if not finished:
        bridge.write(b'\r\x03\x03')
        if not bridge.wait_for(lambda x: '>>>' in x or 'KeyboardInterrupt' in x, 5):
            console_cmd(con, 'stop', 1)
            con.wait_for(lambda x: 'CONNECTED to' in x, 60)
            time.sleep(4)
    time.sleep(2)
    console_cmd(con, 'stats', 1.5)
    if enter_raw(bridge):
        fetch_log(bridge, outdir)
        leave_raw(bridge)
    console_cmd(con, 'rssi off')
    console_cmd(con, 'stopmode auto')
    print('results in', outdir, flush=True)


if __name__ == '__main__':
    main()
