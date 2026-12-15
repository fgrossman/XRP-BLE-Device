#!/usr/bin/env python3
"""BLE REPL output throughput vs indication chunk size, MTU and connection
interval (see docs/ctrl-c-over-ble.md, "Choosing the numbers").

The XRP prints numbered lines as fast as print() allows (back-pressure keeps
the link busy all the time); the Mac times first to last byte and checks every
line arrived intact.

  python throughput_test.py --xrp XRP-cd040 --mtu 247 --chunks 100,150,200,244
  python throughput_test.py --xrp XRP-cd040 --mtu 517 --chunks 244,400,509 --interval 15,15
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import xrplink  # noqa: E402

PAYLOAD = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_ABCDEFGHIJKLMNOPQRSTUVWX'  # 88


def reconnect(b, xrp):
    b.console('disconnect', 1.0)
    b.console('connect', 0.5)
    end = time.time() + 40
    while time.time() < end:
        if b.connected_to() == xrp:
            time.sleep(1.5)
            return True
        time.sleep(1.0)
    return False


def link_params(b):
    for line in b.console('status', 0.8).splitlines():
        if line.startswith('Link params'):
            return line.split(':', 1)[1].strip()
    return '?'


def one_run(b, chunk, lines):
    b.raw_exec('import ble.blerepl as _m\n_m.stream.chunk = %d' % chunk)
    code = ("import time\nt0 = time.ticks_ms()\n"
            "for i in range(%d):\n    print('L%%05d,%s' %% i)\n"
            "print('XRP_MS', time.ticks_diff(time.ticks_ms(), t0))" % (lines, PAYLOAD))
    m = b.repl.mark()
    b.repl.write(code.encode() + b'\x04')
    first = None
    end = time.time() + 120
    while time.time() < end:
        t = b.repl.since(m)
        if first is None and b'L00000' in t:
            first = time.time()
        if t.count(b'\x04') >= 2 and t.endswith(b'>'):
            break
        time.sleep(0.002)
    last = time.time()
    text = b.repl.since(m).decode('latin1')
    got, damaged = set(), 0
    for line in text.splitlines():
        mm = re.match(r'(?:OK)?L(\d{5}),(.*)$', line.strip())
        if mm and mm.group(2) == PAYLOAD:
            got.add(int(mm.group(1)))
        elif line.strip().startswith(('L', 'OKL')):
            damaged += 1
    nbytes = lines * (len(PAYLOAD) + 8)
    secs = last - (first or last)
    stats = b.raw_exec("import ble.blerepl as _m\ns=_m.stream; u=_m.uart\n"
                       "print(u.mtu, s.max_backlog, s.bp_waits, s.bp_timeouts, s.dropped, s.indicate_errors)").split()
    return {'chunk': chunk, 'eff_chunk': min(chunk, int(stats[0]) - 3), 'mtu': int(stats[0]),
            'bytes': nbytes, 'secs': round(secs, 2), 'kB_s': round(nbytes / secs / 1000, 2) if secs else None,
            'missing': lines - len(got), 'damaged': damaged,
            'max_backlog': int(stats[1]), 'bp_waits': int(stats[2]), 'bp_timeouts': int(stats[3]),
            'dropped': int(stats[4]), 'indicate_errors': int(stats[5])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--xrp', required=True)
    ap.add_argument('--mtu', type=int, default=247)
    ap.add_argument('--interval', default='', help='min,max ms to request (bridge "interval"), e.g. 15,15')
    ap.add_argument('--chunks', default='100,150,200,244')
    ap.add_argument('--lines', type=int, default=250)
    ap.add_argument('--repeat', type=int, default=2)
    args = ap.parse_args()

    b = xrplink.Bridge()
    b.console('stopmode off')
    b.select(args.xrp)
    b.console('mtu %d' % args.mtu)
    if args.interval:
        b.console('interval %s' % args.interval.replace(',', ' '))
    if not reconnect(b, args.xrp):
        sys.exit('reconnect failed')
    assert b.enter_raw(), 'no raw REPL'
    params = link_params(b)
    print('link:', params, flush=True)
    log = open(os.path.join(HERE, 'results', 'throughput.jsonl'), 'a')
    for chunk in [int(c) for c in args.chunks.split(',')]:
        for _ in range(args.repeat):
            r = one_run(b, chunk, args.lines)
            r.update({'xrp': args.xrp, 'link': params, 'req_mtu': args.mtu, 'req_interval': args.interval,
                      'time': time.strftime('%Y-%m-%d %H:%M:%S')})
            log.write(json.dumps(r) + '\n')
            log.flush()
            print('chunk %3d (eff %3d)  %5.2f kB/s  %5.1f s  missing %d damaged %d  max backlog %5d  waits %d/%d timeouts' % (
                r['chunk'], r['eff_chunk'], r['kB_s'] or 0, r['secs'], r['missing'], r['damaged'],
                r['max_backlog'], r['bp_waits'], r['bp_timeouts']), flush=True)
    b.raw_exec('import ble.blerepl as _m\n_m.stream.chunk = 244')
    b.friendly_prompt()


if __name__ == '__main__':
    main()
