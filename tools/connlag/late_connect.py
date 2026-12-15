"""First connect a while after a reboot vs the next connect.
mode 'reset': machine.reset() (main.py runs the last program)
mode 'stop' : ##XRPSTOP## reboot (main.py skips the program)
The bridge drops the link right after the reboot and stays off for WAIT s."""
import sys, time
sys.path.insert(0, __file__.rsplit('/', 2)[0] + '/ctrlc')
from xrplink import Bridge
from connect_timing import ConsoleClock, xrpweb_sequence

WAIT = 60

def connect(b, clock):
    t0 = time.time()
    b.con.write('connect\r')
    link_t, _ = clock.wait_for('CONNECTED to', t0, 40)
    m = b.repl.mark()
    with b.repl.lock:
        r0 = len(b.repl.buf)
    steps = xrpweb_sequence(b)
    with b.repl.lock:
        raw = len(b.repl.buf) - r0
    print('  link %.2f s; ' % (link_t - t0) + ', '.join('%s %.2f' % s for s in steps) +
          ' | total %.2f s | REPL rx %d B (%d text)' % (link_t - t0 + sum(s for _, s in steps), raw, len(b.repl.since(m))))
    print('  first text: %r' % b.repl.since(m)[:160])

b = Bridge(); clock = ConsoleClock(b.con)
b.select('XRP-cd040'); b.friendly_prompt()
for mode in sys.argv[1:] or ['reset', 'stop']:
    if mode == 'reset':
        b.enter_raw(); b.repl.write('import machine\nmachine.reset()\x04')
    else:
        b.con.write('stop\r')
    time.sleep(0.3)
    b.console('disconnect', 0.5)   # stay off while the XRP boots and sits
    print('\n=== %s, wait %d s, first connect ===' % (mode, WAIT))
    time.sleep(WAIT)
    connect(b, clock)
    b.console('disconnect', 1.0); time.sleep(3)
    print('=== %s, second connect ===' % mode)
    connect(b, clock)
b.friendly_prompt()
