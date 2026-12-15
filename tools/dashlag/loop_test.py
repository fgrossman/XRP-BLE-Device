"""Over the BLE bridge: run a tight dashboard set_value loop for 3 s on the XRP
and count the XPP packets that reach the bridge, and how long after the loop
ends they keep arriving (the queue backlog).

  python loop_test.py [new|old]   old = re-subscribe on every call (XRPLib before the fix)
"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink

mode = sys.argv[1] if len(sys.argv) > 1 else 'new'
call = ("d.set_value('rand_num', n)" if mode == 'new' else
        "p.define_variable('rand_num', VAR_TYPE_FLOAT, PERM_READ_ONLY)\n"
        "    p.subscribe_variable('rand_num', 0)\n    p.set_variable('rand_num', n)")
CODE = ("import time\nfrom XRPLib.dashboard import Dashboard\n"
        "from XRPLib.puppet import VAR_TYPE_FLOAT, PERM_READ_ONLY\n"
        "d=Dashboard.get_default_dashboard()\np=d._puppet\nd.start()\n"
        "print('T', p._transport_type)\nn=0\nt=time.ticks_ms()\n"
        "while time.ticks_diff(time.ticks_ms(),t)<3000:\n    %s\n    n+=1\n"
        "d.stop()\nprint('N', n)\n" % call)

def packets(buf):
    out, i = [], 0
    while i + 3 < len(buf):
        if buf[i] == 0xAA and buf[i + 1] == 0x55:
            end = i + 6 + buf[i + 3]
            if end <= len(buf) and buf[end - 2] == 0x55 and buf[end - 1] == 0xAA:
                out.append(buf[i + 2]); i = end; continue
        i += 1
    return out

b = xrplink.Bridge()
assert b.select('XRP-cd040')
assert b.enter_raw()
# arrival time of each chunk: sample the buffer length every 10 ms in the background
samples = []
m = b.repl.mark()
t0 = time.time()
b.repl.write(CODE.encode() + b'\x04')
done = None
while time.time() - t0 < 40:
    with b.repl.lock:
        n = len(b.repl.buf)
        txt = bytes(b.repl.buf[m:])
    samples.append((time.time() - t0, n))
    if done is None and b'N ' in xrplink.strip_xpp(txt):
        done = time.time() - t0
    if done is not None and time.time() - t0 > done + 3 and samples[-1][1] == samples[-300][1] if len(samples) > 300 else False:
        break
    time.sleep(0.01)
raw = bytes(b.repl.buf[m:])
last_change = max(t for (t, n), (_, p) in zip(samples[1:], samples) if n != p)
pk = packets(raw)
print(mode, xrplink.strip_xpp(raw).decode('utf-8', 'replace').replace('\x04', '|').strip()[-120:])
print('packets', len(pk), {t: pk.count(t) for t in set(pk)}, 'bytes', len(raw))
print('program printed N at %.2f s, last byte at %.2f s' % (done or -1, last_change))
b.friendly_prompt()
