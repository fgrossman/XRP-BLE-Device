"""End-to-end directory read, the way XRPWeb's getOnBoardFSTree does it:
getToRaw -> send script in 250-byte writes -> Ctrl-D -> wait for '>' -> getToNormal.
Reports phase times and whether the listing arrived intact."""
import argparse, sys, os, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink
from variants import VARIANTS

BLOCK = 250


def count_entries(name, line):
    if name in ('slash', 'native', 'nogc', 'xrpweb_new'):
        toks = line.split('/')
        ents = [t for t in toks if t]
        if any(t[0] not in 'FD' for t in ents):
            return -1, -1
        return len(ents), sum(t[0] == 'D' for t in ents)
    if name == 'compact':
        parts = [p for p in line.split(';') if p and p != ':']
        return len(parts), sum(p.endswith('/') for p in parts)
    parts = [p for p in line.split(';') if p]
    ok = [p for p in parts if len(p.split(',')) == 4 and p.split(',')[2] in 'FD']
    if len(ok) != len(parts):
        return -1, -1
    return len(ok), sum(p.split(',')[2] == 'D' for p in ok)


def get_to_raw(b):
    m = b.repl.mark()
    b.repl.write('\r\x03\x03')
    b.repl.write('\r\x01')
    ok, _ = b.repl.wait(lambda t: b'raw REPL; CTRL-B to exit' in t, 10, m)
    return ok


FAST_NORMAL = False


def get_to_normal(b):
    if not FAST_NORMAL:
        get_to_raw(b)
    m = b.repl.mark()
    b.repl.write('\r\x02')
    ok, _ = b.repl.wait(lambda t: b'MicroPython' in t and t.rstrip().endswith(b'>>>'), 10, m)
    return ok


def run(b, name, src):
    t0 = time.time()
    get_to_raw(b)
    t1 = time.time()
    for i in range(0, len(src), BLOCK):
        b.repl.write(src[i:i + BLOCK])
    m = b.repl.mark()
    b.repl.write('\x04')
    ok, _ = b.repl.wait(lambda t: t.startswith(b'OK') or b'OK' in t[:4], 30, m)
    t2 = time.time()  # script received + compiled, starts running
    ok, t = b.repl.wait(lambda t: t.count(b'\x04') >= 2 and t.endswith(b'>'), 60, m)
    t3 = time.time()
    get_to_normal(b)
    t4 = time.time()
    body = t[t.find(b'OK') + 2:].split(b'\x04')[0].decode('utf-8', 'replace')
    lines = body.strip().splitlines()
    n, nd = count_entries(name, lines[0] if lines else '')
    return dict(raw=t1 - t0, send=t2 - t1, run=t3 - t2, normal=t4 - t3, total=t4 - t0,
                bytes=len(body), n=n, nd=nd, script=len(src))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--variants', default=','.join(VARIANTS))
    ap.add_argument('--trials', type=int, default=3)
    ap.add_argument('--fast-normal', action='store_true', help='skip the extra getToRaw before Ctrl-B')
    a = ap.parse_args()
    FAST_NORMAL = a.fast_normal
    b = xrplink.Bridge()
    b.friendly_prompt()
    for name in a.variants.split(','):
        for _ in range(a.trials):
            r = run(b, name, VARIANTS[name])
            print('%-8s total %.2fs | raw %.2f send %.2f run+output %.2f normal %.2f | script %dB out %dB | entries %d dirs %d'
                  % (name, r['total'], r['raw'], r['send'], r['run'], r['normal'], r['script'], r['bytes'], r['n'], r['nd']))
