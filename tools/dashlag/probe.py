# Dashboard lag probe: run this on the XRP (from XRPWeb), with the dashboard open.
# Sends the normal dashboard data at 20 Hz plus one extra variable, probe_ms,
# holding the robot's own clock (ms, modulo 1,000,000). The browser snippet
# (lagprobe.js) compares it with the time each packet reaches the page.
import time
from XRPLib.dashboard import Dashboard

d = Dashboard.get_default_dashboard()
d.start()
d.set_value('probe_ms', float(time.ticks_ms() % 1000000), 20)
p = d._puppet
while True:
    p.set_variable('probe_ms', float(time.ticks_ms() % 1000000))
    time.sleep_ms(5)
