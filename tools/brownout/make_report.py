#!/usr/bin/env python3
"""Build report.html from results/report_data.json (see the test runs in results/)."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
D = json.load(open(os.path.join(HERE, 'results', 'report_data.json')))


def trace_svg():
    hb = D['traces']['trial4_17762']
    S = D['traces']['trial4_17762_S']
    W, H = 720, 300
    L, R, T, B = 52, 24, 24, 44
    x0, x1, y0, y1 = 0.0, 10.0, 3.0, 5.0
    X = lambda s: L + (s - x0) / (x1 - x0) * (W - L - R)
    Y = lambda v: T + (y1 - v) / (y1 - y0) * (H - T - B)
    burst0, last_flash, last_ble = 7.197, 9.512, 9.446
    parts = ['<svg viewBox="0 0 %d %d" role="img" aria-label="Battery voltage during the burst that reset the XRP" class="chart">' % (W, H)]
    # grid + y labels
    for v in [3.0, 3.5, 4.0, 4.5, 5.0]:
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" class="grid"/>' % (L, W - R, Y(v), Y(v)))
        parts.append('<text x="%d" y="%.1f" class="axis" text-anchor="end">%.1f V</text>' % (L - 8, Y(v) + 4, v))
    for s in range(0, 11, 2):
        parts.append('<text x="%.1f" y="%d" class="axis" text-anchor="middle">%d s</text>' % (X(s), H - B + 18, s))
    parts.append('<text x="%.1f" y="%d" class="axis" text-anchor="middle">time since the test program started</text>' % ((L + W - R) / 2, H - 6))
    # burst shading
    parts.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" class="burst"/>' % (X(burst0), T, X(last_flash) - X(burst0), H - T - B))
    parts.append('<text x="%.1f" y="%d" class="label" text-anchor="end">motors on: 60%% effort, reversing every 150 ms →</text>' % (X(burst0) - 6, T + 14))
    # 1 s summary: v_now line
    pts = [(s[0] / 1000, s[1]) for s in S if s[3] == 0] + [(burst0, hb[0][1])]
    parts.append('<polyline class="rest" points="%s"/>' % ' '.join('%.1f,%.1f' % (X(a), Y(b)) for a, b in pts))
    # heartbeat trace
    parts.append('<polyline class="hb" points="%s"/>' % ' '.join('%.1f,%.1f' % (X(t / 1000), Y(v)) for t, v in hb))
    for t, v in hb:
        parts.append('<circle cx="%.1f" cy="%.1f" r="2.6" class="hbdot"/>' % (X(t / 1000), Y(v)))
    # reset marker
    parts.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" class="reset"/>' % (X(last_flash), X(last_flash), T, H - B))
    parts.append('<text x="%.1f" y="%d" class="label crit">reset</text>' % (X(last_flash) + 5, T + 30))
    parts.append('<text x="%.1f" y="%.1f" class="label">lowest reading 3.44 V</text>' % (X(8.247) + 8, Y(3.436) + 4))
    parts.append('<text x="%.1f" y="%.1f" class="label">at rest 4.51 V</text>' % (X(1.2), Y(4.513) - 10))
    parts.append('</svg>')
    return '\n'.join(parts)


def rssi_svg():
    rows = []
    names = {'trial3': 'Trial 3, reversing', 'trial4': 'Trial 4, reversing', 'trial5': 'Trial 5, steady spin'}
    for t in ['trial3', 'trial4', 'trial5']:
        r = D['rssi'][t]
        rows.append(('%s · motors off' % names[t], r['motors_off'], t))
        rows.append(('%s · motors on' % names[t], r['motors_on'], t))
    W, H = 720, 34 * len(rows) + 56
    L, R, T = 210, 40, 16
    x0, x1 = -100, -40
    X = lambda v: L + (v - x0) / (x1 - x0) * (W - L - R)
    p = ['<svg viewBox="0 0 %d %d" role="img" aria-label="Signal strength with motors on and off" class="chart">' % (W, H)]
    for v in range(-100, -39, 10):
        p.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" class="grid"/>' % (X(v), X(v), T, H - 34))
        p.append('<text x="%.1f" y="%d" class="axis" text-anchor="middle">%d</text>' % (X(v), H - 16, v))
    p.append('<text x="%.1f" y="%d" class="axis" text-anchor="middle">RSSI at the bridge, dBm (higher is stronger)</text>' % ((L + W - R) / 2, H - 2))
    p.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" class="danger"/>' % (X(-100), T, X(-90) - X(-100), H - 34 - T))
    p.append('<text x="%.1f" y="%d" class="label">drop risk</text>' % (X(-99), T + 12))
    for i, (name, s, t) in enumerate(rows):
        y = T + 14 + i * 34
        p.append('<text x="%d" y="%d" class="rowlabel" text-anchor="end">%s</text>' % (L - 10, y + 4, name))
        p.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" class="range"/>' % (X(s['min']), X(max(s['p5'], s['min'])), y, y))
        p.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" class="range"/>' % (X(s['p5']), X(s['median']), y, y))
        p.append('<circle cx="%.1f" cy="%d" r="5" class="%s"/>' % (X(s['median']), y, 'med-on' if 'on' in name else 'med-off'))
        p.append('<text x="%.1f" y="%d" class="val">%d</text>' % (X(s['median']) + 10, y + 4, s['median']))
    p.append('</svg>')
    return '\n'.join(p)


def events_rows():
    out = []
    when = {
        ('trial2', '49595'): 'after 4.5 min of bursts, ~4 s into a 100% burst',
        ('trial3', '9642'): '2.0 s into the first burst', ('trial3', '16701'): '2.0 s into the first burst',
        ('trial3', '16426'): 'just after the second burst started', ('trial3', '15408'): 'just after the second burst started',
        ('trial4', '17762'): '2.3 s into the first burst', ('trial4', '16147'): '0.09 s into the first burst',
        ('trial4', '16381'): '0.19 s into the first burst', ('trial4', '15653'): '0.20 s into the first burst',
        ('trial4', '16399'): '0.20 s into the first burst', ('trial5', '15250'): 'during the 8th burst (61 s)',
        ('trial5', '16131'): 'during the 2nd burst (17 s)', ('trial5', '16108'): '3.5 s into the first burst',
    }
    for n, e in enumerate(D['events'], 1):
        reason = 'power-on / brownout' if e['chip_reset'] == '0x100' else 'not captured*'
        out.append('<tr><td class="num">%d</td><td>%s</td><td>%s</td><td class="num">%.2f V</td><td>%s</td>'
                   '<td class="num">%.2f V</td><td><span class="pill %s">%s</span></td></tr>' % (
                       n, e['trial'].replace('trial', 'Trial '), 'Reversing' if 'reversal' in e['load'] else 'Steady spin',
                       e['rest_v'], when[(e['trial'], e['boot'])], e['lowest_20ms_v'],
                       'crit' if e['chip_reset'] == '0x100' else 'muted', reason))
    return '\n'.join(out)


html = open(os.path.join(HERE, 'report_template.html')).read()
html = html.replace('{{TRACE}}', trace_svg()).replace('{{RSSI}}', rssi_svg()).replace('{{EVENTS}}', events_rows())
open(os.path.join(HERE, 'report.html'), 'w').write(html)
print('wrote report.html')
