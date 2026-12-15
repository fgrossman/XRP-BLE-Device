# Dashboard lag probe

Measures where dashboard data is delayed over Bluetooth: before it reaches the
page (robot / radio / OS Bluetooth) or inside the page (busy main thread).

1. Connect XRPWeb to the XRP over Bluetooth and open the dashboard.
2. Open DevTools (F12) > Console, paste `lagprobe.js` (Chrome may ask you to
   type `allow pasting` first).
3. Paste this one line into the XRPWeb Shell and press Enter (same as probe.py):

```
exec("import time\nfrom XRPLib.dashboard import Dashboard\nd=Dashboard.get_default_dashboard()\nd.start()\nd.set_value('probe_ms',float(time.ticks_ms()%1000000),20)\np=d._puppet\nwhile True:\n p.set_variable('probe_ms',float(time.ticks_ms()%1000000))\n time.sleep_ms(5)")
```

4. Wait 30 s, then in the console: `copy(__lagprobe.S.log.join('\n'))` and paste
   the result. Stop with Ctrl-C in the Shell and `__lagprobe.stop()`.

Each line (every 5 s): notifications/s and bytes/s reaching the page, number of
probe samples, lag (page time minus robot time, relative to the smallest seen)
median and max, the longest gap between notifications, and main-thread long
tasks (> 50 ms) with their total time.

Mac baseline (XRP-cd040, RP2350, BLE v7, 2026-11-30): ~17 notif/s, ~1480 B/s,
~14 probe samples/s, lag median 16 ms, max 53-156 ms, no long tasks.
