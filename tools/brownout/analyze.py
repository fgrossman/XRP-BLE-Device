#!/usr/bin/env python3
"""Analyse one brownout-test results folder.

  python analyze.py results/trial3 [--json out.json]

Inputs (written by run_brownout_test.py):
  bo_log.csv          XRP flash log (authoritative: survives BLE loss / resets)
  xrp_stream.log      XRP output as received over BLE, Mac timestamps
  bridge_console.log  bridge diagnostics (RSSI samples, link events), Mac timestamps
"""
import csv
import json
import os
import re
import statistics as st
import sys
from datetime import datetime


def mac_t(stamp):
    return datetime.strptime(stamp, '%H:%M:%S.%f').timestamp() % 86400


def pct(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    return s[min(len(s) - 1, int(p / 100 * len(s)))]


def summarize(vals):
    if not vals:
        return None
    return {'n': len(vals), 'mean': round(st.mean(vals), 1), 'median': pct(vals, 50),
            'p5': pct(vals, 5), 'min': min(vals), 'below_-90': round(sum(v < -90 for v in vals) / len(vals), 3)}


def load_flash(path):
    rows, events, bad = [], [], 0
    if not os.path.exists(path):
        return rows, events, bad
    for r in csv.reader(open(path, errors='replace')):
        if len(r) < 4 or r[0] != 'BO':
            continue
        try:
            if r[3] == 'S' and len(r) == 12:
                rows.append({'boot': r[1], 't': int(r[2]) / 1000, 'v': float(r[4]), 'vmin': float(r[5]),
                             'effort': float(r[7]), 'conns': int(r[8]), 'txq': int(r[10]), 'state': r[11]})
            elif r[3] == 'E':
                events.append({'boot': r[1], 't': int(r[2]) / 1000, 'v': r[4], 'vmin': r[5], 'note': r[-1]})
            elif r[3] == 'S':
                bad += 1
        except ValueError:
            bad += 1
    return rows, events, bad


def load_stream(path):
    """S lines as received over BLE: (mac_time, xrp_t, v, vmin, effort)."""
    out = []
    if not os.path.exists(path):
        return out
    for line in open(path, errors='replace'):
        if 'BO_DONE' in line:
            break  # what follows is the flash log being downloaded
        m = re.match(r'(\d\d:\d\d:\d\d\.\d+) (.*)', line)
        if not m:
            continue
        r = m.group(2).split(',')
        if len(r) == 12 and r[0].endswith('BO') and r[3] == 'S':
            try:
                out.append((mac_t(m.group(1)), int(r[2]) / 1000, float(r[4]), float(r[5]), float(r[7])))
            except ValueError:
                pass
    return out


def load_console(path):
    rssi, events = [], []
    if not os.path.exists(path):
        return rssi, events
    for line in open(path, errors='replace'):
        m = re.match(r'(\d\d:\d\d:\d\d\.\d+) (.*)', line)
        if not m:
            continue
        t, text = mac_t(m.group(1)), m.group(2)
        mr = re.search(r'INFO RSSI (-?\d+)$', text)
        if mr:
            v = int(mr.group(1))
            if v != 0:
                rssi.append((t, v))
            continue
        if re.search(r'DISCONNECT|link dropped|not seen|CONNECTED to|connect attempt failed|weak signal|ERR |STOP', text):
            events.append((m.group(1), text.strip()))
    return rssi, events


def main():
    d = sys.argv[1]
    flash, fevents, bad = load_flash(os.path.join(d, 'bo_log.csv'))
    stream = load_stream(os.path.join(d, 'xrp_stream.log'))
    rssi, cevents = load_console(os.path.join(d, 'bridge_console.log'))
    res = {'folder': d}
    if os.path.exists(os.path.join(d, 'config.txt')):
        res['config'] = open(os.path.join(d, 'config.txt')).read().strip()

    if flash:
        rest = [r['v'] for r in flash if r['effort'] == 0]
        res['xrp'] = {
            'summary_rows': len(flash), 'bad_rows': bad,
            'boots': sorted(set(r['boot'] for r in flash)),
            'duration_s': round(flash[-1]['t'] - flash[0]['t'], 1),
            'max_gap_between_rows_s': round(max(b['t'] - a['t'] for a, b in zip(flash, flash[1:])), 2),
            'rest_v_first_min': round(st.median(rest[:60]), 3) if rest else None,
            'rest_v_last_min': round(st.median(rest[-60:]), 3) if rest else None,
            'lowest_v': min(r['vmin'] for r in flash),
            'max_txq': max(r['txq'] for r in flash),
            'conns_seen': sorted(set(r['conns'] for r in flash)),
        }
    res['xrp_events'] = [e for e in fevents if not e['note'].startswith(('CONFIG',))]

    # BLE delivery gaps (what the Mac saw)
    gaps = []
    for a, b in zip(stream, stream[1:]):
        if b[0] - a[0] > 2.5:
            gaps.append({'mac_gap_s': round(b[0] - a[0], 1), 'xrp_t_before': a[1], 'xrp_t_after': b[1],
                         'xrp_kept_running': b[1] - a[1] > 0.5 * (b[0] - a[0]), 'v_before': a[2], 'vmin_before': a[3]})
    res['ble_gaps'] = gaps
    res['bridge_events'] = cevents[:80]

    # RSSI joined to the XRP state at that moment
    if rssi and stream:
        on, off, by_v = [], [], {}
        j = 0
        for t, v in rssi:
            while j + 1 < len(stream) and stream[j + 1][0] <= t:
                j += 1
            s = stream[j]
            if abs(t - s[0]) > 1.5:
                continue
            (on if s[4] > 0 else off).append(v)
            if s[4] == 0:
                by_v.setdefault(round(s[2], 1), []).append(v)
        res['rssi'] = {
            'all': summarize([v for _, v in rssi]),
            'motors_on': summarize(on),
            'motors_off': summarize(off),
            'motors_off_by_rest_voltage': {k: summarize(v) for k, v in sorted(by_v.items(), reverse=True)},
        }
    elif rssi:
        res['rssi'] = {'all': summarize([v for _, v in rssi])}

    print(json.dumps(res, indent=1, default=str))
    if '--json' in sys.argv:
        json.dump(res, open(sys.argv[sys.argv.index('--json') + 1], 'w'), indent=1, default=str)


if __name__ == '__main__':
    main()
