// Dashboard lag probe for XRPWeb over Bluetooth. Paste into the browser console
// (any XRPWeb page, hosted or localhost) while connected, then run probe.py on
// the XRP. Prints a report every 5 s; stop with __lagprobe.stop().
//
// It wraps the `value` getter of BluetoothRemoteGATTCharacteristic, so it sees
// each dashboard notification at the moment XRPWeb's handler reads it, parses
// the XPP packets itself, and pulls out probe_ms (the robot's clock).
//   lag  = (page time - robot time), relative to the smallest value seen.
//          Growing lag with notifications arriving on time = robot/radio side.
//   long tasks = time the page's main thread was blocked (> 50 ms tasks).
//   gaps = biggest pause between notifications reaching the page.
(() => {
  if (window.__lagprobe) window.__lagprobe.stop();
  const DATA_TX = '92ae6088-f24d-4360-b1b1-a432a8ed36fe';
  const proto = BluetoothRemoteGATTCharacteristic.prototype;
  const desc = Object.getOwnPropertyDescriptor(proto, 'value');
  const S = { buf: new Uint8Array(0), probeId: null, minOff: Infinity, lags: [], n: 0,
              bytes: 0, last: 0, maxGap: 0, longMs: 0, longN: 0, seen: new WeakSet() };
  const now = () => performance.now();
  function onPacket(p, t) {
    const type = p[2], len = p[3], pl = p.subarray(4, 4 + len);
    if (type === 1) {                       // variable definition
      const nl = pl[0], name = new TextDecoder().decode(pl.subarray(1, 1 + nl));
      if (name === 'probe_ms') { S.probeId = pl[3 + nl]; console.log('[lagprobe] probe_ms id', S.probeId); }
    } else if (type === 2 && S.probeId != null) {   // batched update
      let o = 1;
      for (let i = 0; i < pl[0] && o < pl.length; i++) {
        const id = pl[o++], vt = pl[o++];
        if (vt === 3) { o += 1; continue; }
        if (id === S.probeId && vt === 2) {
          const r = new DataView(pl.buffer, pl.byteOffset + o, 4).getFloat32(0, true);
          const off = t - r;                  // page clock minus robot clock
          S.lagRaw = off; S.lags.push(off);
        }
        o += 4;
      }
    }
  }
  function feed(bytes, t) {
    const b = new Uint8Array(S.buf.length + bytes.length); b.set(S.buf); b.set(bytes, S.buf.length); S.buf = b;
    for (;;) {
      let s = -1;
      for (let i = 0; i + 1 < S.buf.length; i++) if (S.buf[i] === 0xAA && S.buf[i + 1] === 0x55) { s = i; break; }
      if (s < 0) { S.buf = S.buf.subarray(Math.max(0, S.buf.length - 1)); return; }
      S.buf = S.buf.subarray(s);
      if (S.buf.length < 4) return;
      const tot = S.buf[3] + 6;
      if (S.buf.length < tot) return;
      if (S.buf[tot - 2] === 0x55 && S.buf[tot - 1] === 0xAA) { onPacket(S.buf.slice(0, tot), t); S.buf = S.buf.subarray(tot); }
      else S.buf = S.buf.subarray(2);
    }
  }
  Object.defineProperty(proto, 'value', { configurable: true, get() {
    const v = desc.get.call(this);
    if (v && this.uuid === DATA_TX && !S.seen.has(v)) {
      S.seen.add(v);
      const t = now();
      if (S.last) S.maxGap = Math.max(S.maxGap, t - S.last);
      S.last = t; S.n++; S.bytes += v.byteLength;
      feed(new Uint8Array(v.buffer, v.byteOffset, v.byteLength), t);
    }
    return v;
  }});
  let po = null;
  try {
    po = new PerformanceObserver((l) => { for (const e of l.getEntries()) { S.longMs += e.duration; S.longN++; } });
    po.observe({ type: 'longtask', buffered: false });
  } catch (e) { console.log('[lagprobe] no longtask observer', e); }
  let t0 = now();
  const timer = setInterval(() => {
    const dt = (now() - t0) / 1000; t0 = now();
    for (const x of S.lags) S.minOff = Math.min(S.minOff, x);
    const lags = S.lags.map((x) => x - S.minOff).sort((a, b) => a - b);
    const med = lags.length ? lags[lags.length >> 1] : NaN, max = lags.length ? lags[lags.length - 1] : NaN;
    console.log(`[lagprobe] ${(S.n / dt).toFixed(1)} notif/s, ${(S.bytes / dt).toFixed(0)} B/s, ` +
      `probe pkts ${lags.length}, lag median ${med.toFixed(0)} ms max ${max.toFixed(0)} ms, ` +
      `max gap ${S.maxGap.toFixed(0)} ms, long tasks ${S.longN} (${S.longMs.toFixed(0)} ms)`);
    S.n = 0; S.bytes = 0; S.lags = []; S.maxGap = 0; S.longMs = 0; S.longN = 0;
  }, 5000);
  window.__lagprobe = { S, stop() { clearInterval(timer); po && po.disconnect(); Object.defineProperty(proto, 'value', desc); delete window.__lagprobe; console.log('[lagprobe] stopped'); } };
  console.log('[lagprobe] installed; run probe.py on the XRP');
})();
