#!/usr/bin/env python3
"""Measure data loss in the XRP's REPL-over-BLE output.

The XRP is asked (in the raw REPL) to print numbered lines of known content.
Every line that arrives is checked: missing line numbers and damaged lines are
counted. This is the same path XRPWeb uses for directory listings and file
reads over Bluetooth.

  python repl_loss_test.py --bridge /dev/cu.usbmodemXXXX1 [--rounds 10] [--lines 60]
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_brownout_test as r  # noqa: E402

PAYLOAD = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_ABCDEFGHIJKLMNOPQRSTUVWXYZ'  # 90 chars


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--bridge', required=True)
    ap.add_argument('--rounds', type=int, default=10)
    ap.add_argument('--lines', type=int, default=60)
    ap.add_argument('--out')
    ap.add_argument('--block', type=int, default=0,
                    help='print this many lines per print() call as one big string (0 = one print per line)')
    args = ap.parse_args()

    b = r.Recorder(args.bridge, os.devnull, None)
    if not r.enter_raw(b):
        sys.exit('no raw REPL')
    total_lines = total_missing = total_damaged = 0
    rounds = []
    for n in range(args.rounds):
        if args.block:
            # one print() of a large string - like print(f.read(1500)) in a file download
            code = ("for j in range(0, %d, %d):\n"
                    " print(''.join('L%%05d,%s\\n' %% i for i in range(j, min(j + %d, %d))), end='')"
                    % (args.lines, args.block, PAYLOAD, args.block, args.lines))
        else:
            code = "for i in range(%d):\n print('L%%05d,%s' %% i)" % (args.lines, PAYLOAD)
        out = r.raw_exec(b, code, 60)
        got = {}
        damaged = 0
        for line in out.splitlines():
            m = re.match(r'L(\d{5}),(.*)$', line.strip())
            if m and m.group(2) == PAYLOAD:
                got[int(m.group(1))] = True
            elif line.strip():
                damaged += 1
        missing = [i for i in range(args.lines) if i not in got]
        nbytes = args.lines * (len(PAYLOAD) + 8)
        rounds.append((nbytes, len(missing), damaged))
        total_lines += args.lines
        total_missing += len(missing)
        total_damaged += damaged
        print('round %2d: %5d bytes, %2d lines missing, %2d damaged %s' % (
            n + 1, nbytes, len(missing), damaged, ('first missing %s' % missing[:6]) if missing else ''), flush=True)
    r.leave_raw(b)
    kb = sum(x[0] for x in rounds) / 1024
    summary = ('%d rounds, %.1f KB sent: %d of %d lines missing, %d damaged lines; %.2f bad lines per 10 KB; '
               '%d of %d rounds had errors' % (len(rounds), kb, total_missing, total_lines, total_damaged,
                                               (total_missing + total_damaged) / kb * 10,
                                               sum(1 for x in rounds if x[1] or x[2]), len(rounds)))
    print(summary)
    if args.out:
        with open(args.out, 'w') as f:
            f.write(summary + '\n')


if __name__ == '__main__':
    main()
