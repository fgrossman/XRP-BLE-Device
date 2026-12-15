"""Is the slow first connect-info command about time since boot or about
being the first command? Reboot, wait N s, then time cold/warm runs.
Splits host time into: send (until the XRP's 'OK') and run+output."""
import sys, time
sys.path.insert(0, __file__.rsplit('/', 2)[0] + '/ctrlc')
from xrplink import Bridge
from part_timing import CMD

b = Bridge()
b.select('XRP-cd040')

def timed():
    b.enter_raw()
    r = b.repl
    m = r.mark()
    t = time.time()
    for i in range(0, len(CMD), 250):
        r.write(CMD[i:i + 250])
    r.write(b'\x04')
    r.wait(lambda s: b'OK' in s, 20, m)
    t_ok = time.time()
    r.wait(lambda s: s.count(b'\x04') >= 2 and s.endswith(b'>'), 30, m)
    t_end = time.time()
    up = [l for l in r.since(m).decode().splitlines() if 'uptime' in l][0].split('uptime')[1].strip()
    return t_ok - t, t_end - t_ok, up

for wait in (0, 10, 20):
    b.reboot_xrp()
    time.sleep(wait)
    for run in ('1st', '2nd'):
        s, e, up = timed()
        print('wait %2d s %s: send->OK %.2f s, run+output %.2f s (uptime %s ms)' % (wait, run, s, e, up))
b.friendly_prompt()
