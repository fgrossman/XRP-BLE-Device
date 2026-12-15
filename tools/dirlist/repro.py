"""Run a script on an XRP the way XRPWeb does, several times, and report the
raw output, so lost or repeated chunks show up.  repro.py XRP-name script.py [n]"""
import sys, os, time, collections
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink
from e2e import get_to_raw, get_to_normal
name, path, n = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 5
src = open(path).read()
if not src.strip(): sys.exit('empty script')
b = xrplink.Bridge()
if not b.select(name): sys.exit('not connected to ' + name)
time.sleep(1)
outs = []
for k in range(n):
    # never send Ctrl-D outside raw mode: at the normal prompt it is a soft reset
    if not get_to_raw(b): sys.exit('run %d: no raw REPL' % k)
    for i in range(0, len(src), 250): b.repl.write(src[i:i + 250])
    m = b.repl.mark(); t0 = time.time()
    b.repl.write('\x04')
    ok, t = b.repl.wait(lambda t: t.count(b'\x04') >= 2 and t.endswith(b'>'), 12, m)
    t = b.repl.since(m)
    outs.append(t)
    print('run %d: %s %.2fs %d bytes, tree line %d' % (k, 'ok' if ok else 'TIMEOUT', time.time() - t0, len(t), len(t.split(b'\r\n')[0])))
    get_to_normal(b)
def verdict(o):
    # LEN check, as takeVerifiedLines does
    ls = o.decode('utf-8', 'replace').split('\r\n')
    n = [i for i, l in enumerate(ls) if l.startswith('LEN ')]
    if not n: return 'no LEN'
    return 'COMPLETE' if len('\n'.join(ls[:n[-1]])) - 2 == int(ls[n[-1]][4:]) else 'DAMAGED'
for o, c in collections.Counter(outs).most_common():
    print('---- x%d %s\n%s' % (c, verdict(o), o.decode('utf-8', 'replace')))
