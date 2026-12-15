# Stopping an XRP program with Ctrl-C over Bluetooth

Working notes, started 2026-11-24. The goal is to make Ctrl-C stop a running
program over BLE as reliably as it does over USB, so that STOP no longer has
to reboot the XRP with `##XRPSTOP##`. This file records what worked and what
didn't, so that nobody has to rediscover it.

**Status (2026-11-27): working on both robots, with tuned values** (see
[Choosing the numbers](#choosing-the-numbers)). Output is now about 2× faster
(7.6 kB/s). The bridge no longer reboots XRPs that are stopping correctly.

**Earlier status (2026-11-25): working on both robots.** Tight loops, IMU and timer
programs, output floods, `input()` and driving all stop with **one** Ctrl-C,
usually in 0.2–0.5 s.

- Soak: XRP-cd040 (RP2350) 120/120, XRP-8ae2d (RP2040) 100/100, driving
  included on the RP2040.
- With XRPWeb's stop sequence through the bridge in `auto` mode, the
  bridge never had to fall back to a reboot.

See [Open items](#open-items) for what's left.

| Name | Board | MicroPython |
|---|---|---|
| XRP-8ae2d | SparkFun XRP Controller (Beta), RP2040 + Pico W radio (CYW43439) | 1.28.0 (2026-04-06), BTstack; XRPLib 2026.08.2 |
| XRP-cd040 | SparkFun XRP Controller, RP2350 + RM2 radio (CYW43439) | 1.28.0 (2026-04-06), BTstack |

## Files

| Path | What it is |
|---|---|
| `xrp/ble/ble_uart_peripheral.py`, `xrp/ble/blerepl.py` | The new XRP-side BLE REPL (goes to `/lib/ble/` on the XRP) |
| `xrp/orig/<2350\|2040>_*.py` | The original files, downloaded from each robot, for `restore` |
| `tools/ctrlc/ctrlc_test.py` | Install/restore, plus the stop-a-program test runner |
| `tools/ctrlc/edge_tests.py` | Uploads containing 0x03, Ctrl-C at the prompt, `input()`, floods, XRPWeb's stop sequence |
| `tools/ctrlc/throughput_test.py` | REPL output speed and integrity vs chunk size, MTU and connection interval |
| `tools/ctrlc/xrplink.py` | Talks to the XRP through the bridge (raw REPL, CRC-checked upload/download, reboot, target) |
| `tools/ctrlc/results/trials.jsonl` | Every trial, labelled with the version (`v1` … `v6-soak`) |
| `src/host_link.cpp` | Bridge fix: no STOP for a Ctrl-C sent to an idle prompt (see v6) |

```bash
python3 tools/ctrlc/ctrlc_test.py --xrp XRP-cd040 install    # upload xrp/ble/*.py, reboot via ##XRPSTOP##
```

```bash
python3 tools/ctrlc/ctrlc_test.py --xrp XRP-cd040 run --progs tight,imu,timer --trials 5 --policy single
```

```bash
python3 tools/ctrlc/ctrlc_test.py --xrp XRP-cd040 restore    # back to the original files
```

`install` and `restore` reboot the XRP with the existing `##XRPSTOP##`. That
mechanism is untouched and still works as the way out if anything gets
stuck.

## Why Ctrl-C does nothing over BLE today

- Over USB, the rp2 port checks every received byte in the USB interrupt. A
  0x03 calls `mp_sched_keyboard_interrupt()`, and the running program gets
  `KeyboardInterrupt`.
- Over BLE, the REPL is a Python stream attached with `os.dupterm()`
  (`blerepl.py`). MicroPython checks for the interrupt character only in
  `mp_os_dupterm_rx_chr()`, which reads one byte from that stream. That
  function runs only when something reads stdin: the REPL waiting for
  input, or `input()`. While a program runs, nothing reads the stream, so
  the 0x03 waits in `BLEUART._rx_buffer` until the program ends.
- Baseline, original code, 2026-11-24: 30 Ctrl-Cs in 3 s did nothing to a
  `while True: pass` or to an IMU loop. Only `##XRPSTOP##` got the XRP back.

## How the fix works

1. MicroPython 1.28 on both boards has `os.dupterm_notify()`. It calls
   `mp_os_dupterm_rx_chr()` repeatedly until the stream has no more data:
   - When it reads a 0x03 and the interrupt character is enabled, it
     raises KeyboardInterrupt in the program, exactly as USB does.
   - When the interrupt character is disabled, it puts the byte in the stdin
     buffer. That happens when the REPL is idle, or during an XRPWeb upload
     with `kbd_intr(-1)`.
2. The BLE IRQ sees a write that contains a Ctrl-C. It doesn't act right
   away: it starts a 1 ms soft `Timer`. That timer's callback calls
   `dupterm_notify()`. The stream then hands out only the bytes up to and
   including that Ctrl-C, one at a time, so the order of the bytes is kept.
   A Ctrl-C more than 64 bytes into the buffer is treated as data, not
   handled.
3. Side effect: we can tell which case happened.
   - If dupterm asks for another byte after the Ctrl-C, the interrupt
     character was disabled, so nothing was running.
   - Otherwise a program was interrupted. The code records this in
     `uart.kick_active`.
4. When a program was interrupted, output still queued for BLE is dropped
   (`drop_tx`), so the traceback and the prompt come back right away.
   XRPWeb hides that output after STOP anyway.

### The rules (each one was learned by breaking it)

1. **No exception may escape the BLE IRQ handler** (MicroPython then
   disables it for good) **or the dupterm stream's
   read/readinto/write/ioctl** (MicroPython then detaches dupterm). Either
   one leaves the BLE REPL dead until reset. `##XRPSTOP##` still works if
   only dupterm is detached.
2. **A pending KeyboardInterrupt is raised at the next branch** in *any*
   Python code: `if`, loops, `and`/`or`, the end of a `try`, an `except`
   test. `return` does not branch.
   - Inside a scheduled callback the scheduler is locked. So in callbacks,
     an interrupt is pending only on entry.
   - The stream methods run in the **main program's context**. There,
     our own scheduled kick can run at *any* branch and make the interrupt
     pending in the middle of a method.
   - So in those methods every branch sits inside the `try`, every exit is
     a `return`, and the `except` handlers have no branches. `uart.lost()`
     and `_kick()` are written without branches for this reason.
3. **A KeyboardInterrupt that lands in our code was meant for the
   program**:
   - `lost()` re-arms it and starts the kick timer again.
   - The kick callback also redoes the work that was cut short. It reads
     pending writes with `gatts_read()`, which returns the accumulated
     data in append mode, and pokes the output.
   - A re-armed Ctrl-C is cancelled as soon as anything reads the stream
     normally. That means the program has ended, and the Ctrl-C must not
     hit the REPL's next command.
4. **Kick from the end of a soft Timer callback, not from the BLE IRQ.**
   - Each scheduler pass runs the C callbacks first, including the BLE
     stack, which calls our IRQ. Then it runs **one** queued Python
     callback.
   - A kick made in the IRQ was caught by whichever IMU, motor or user timer
     callback was queued next. It printed a traceback there and was lost.
   - A soft timer callback *is* that one Python callback, so the program is
     the next code to check for the pending interrupt.
   - The timer is PERIODIC and stops itself on the first run. Soft timer
     ticks are dropped when the 4-entry scheduler queue is full, and the
     next period then tries again. `blerepl.py` had already found this out
     about ONE_SHOT timers.
5. **One BLE indication in flight at a time.** When one is in flight,
   MicroPython's BTstack layer queues the next one. But every new call first
   tries to send immediately, so a later chunk can overtake a queued one,
   and output arrives out of order.

## Experiments

All on XRP-cd040 through the ESP32-S3 bridge with `stopmode off`, unless the
row says otherwise. "single" means exactly one Ctrl-C per trial. Each trial
runs the program for 1–3 s inside XRPWeb's `try/finally: import
XRPLib.resetbot` wrapper. A trial passes only if the raw REPL comes back
*and* answers the next commands correctly.

Test programs (`ctrlc_test.py` `PROGS`):

| Name | What it does |
|---|---|
| `tight` | `while True: pass` |
| `count` | `x += 1` in a loop |
| `sleep` | `time.sleep(1)` in a loop |
| `print` | prints every 20 ms |
| `flood` | `print('x'*60)` with no delay |
| `input` | waits in `input()` |
| `imu` | `from XRPLib.defaults import *`, reads yaw every 50 ms |
| `imubusy` | the same, without the sleep |
| `turn` | `drivetrain.turn(±90)` in a loop (IMU, encoder and motor timers) |
| `straight` | `drivetrain.straight(±15)` in a loop |
| `timer` | main loop sleeps; a soft `Timer` at 100 Hz busy-waits 8 ms per tick (80% of the CPU) |
| `timerbusy` | the same, with the main loop spinning |

| Version | Idea | Result |
|---|---|---|
| baseline | original files | tight 0/1, imu 0/1, with 30 Ctrl-Cs each |
| v1 | kick (`dupterm_notify`) directly inside the BLE IRQ; guard our callbacks | tight/count/sleep/print 12/12. Timer-heavy programs fail: imu 2/4, timer 1/4. The KeyboardInterrupt is swallowed by `encoded_motor.py:96` or the busy timer, as over USB. |
| v1 + host retries | Ctrl-C every 100 ms, like XRPWeb/XRPCode over USB | imu 5/5, timerbusy 5/5, but **timer 0/5 with 39 Ctrl-Cs each**. That isn't luck: it comes from the scheduler order (rule 4). |
| v2 | kick from a `micropython.schedule()` callback | timer 4/4, imu 4/4. timerbusy got worse, 1/4: with that many timers the scheduler queue was full, and the fallback kick in the IRQ was swallowed. |
| v3 | kick from our own soft Timer when the queue is full | **20/20 on imu/imubusy/timer/timerbusy, 30/30 on turn/straight/tight/count/sleep/print**, one Ctrl-C each. Motors stopped every time (encoders measured after the stop). |
| v3 edge tests | uploads, idle prompt, `input()`, flood, XRPWeb stop sequence | All passed except **flood**. The program stopped at once, but 72 KB of queued output took 22 s to drain over BLE (about 3.3 KB/s). |
| v4 | drop the queued output when a program is interrupted | Flood worked once, then got **worse**: after a reboot, flood never came back. A debug timer that logged state to flash showed `os.dupterm` had been **detached**. |
| v5 | back-pressure in `write()` (wait while more than 4 KB is queued, drop above 16 KB); no unguarded `+=` | Still detached. Cause: rule 2. In the main program's context our kick ran at a branch inside `write()`'s `except` handler, and the next branch raised out of `write()`. |
| v6a | rewrite every stream method and callback to rules 1–3; one kick path through a soft Timer | Flood 8/9. A re-arm sometimes outlived the program and interrupted the REPL's next command. |
| v6b | cancel re-arms when the stream is read normally | Floods stop, but old output was **mixed into later replies**. `_flush()` now sent before moving the index, and the recovery poke could put two chunks in flight (rule 5). |
| v6 | move the index before sending; one indication in flight (`can_send()`) | **flood 30/30 with clean replies afterwards.** Full set, one Ctrl-C each: tight, count, sleep, print, flood, input, imubusy, turn, timer, timerbusy all 5/5; imu 4/5. straight 0/5: the XRP **browned out** (battery 3.90 V, reset cause PWRON); see below. |
| v6 edge tests | | uploads with 0x03 everywhere, 1000–5000 B: OK. Ctrl-C at the idle `>>>`: OK. input 3/3, flood 3/3, XRPWeb stop sequence 3/3. |
| v6 REPL integrity | `tools/brownout/repl_loss_test.py` | 1,280 numbered lines, 0 missing, 0 damaged |
| v6 + bridge `stopmode auto` | XRPWeb's stop sequence (`\r\x03`, then `\r\x03\x03` every 250 ms) | 40/48 with 5 needless reboots, caused by the bridge (see the next row) |
| bridge fix | firmware: a Ctrl-C sent to an XRP idle at a prompt doesn't arm STOP | **0 needless reboots.** tight, imu, flood, timerbusy, print, timer, imubusy 6/6 each. turn: brownouts (battery 3.58 V). |
| v6 soak (2026-11-24) | 15 × 8 non-driving programs | not run: XRP-cd040's batteries went flat (after 3.58 V) |
| **2026-11-25, fresh batteries** | | |
| v6, cd040 driving | straight, turn × 8, one Ctrl-C each (5.75 V) | **16/16** |
| v6 soak, cd040 | imu, imubusy, timer, timerbusy, flood, print, tight, sleep × 15 | **120/120** (timer programs 0.9 s median, others 0.3–0.4 s) |
| v6, 8ae2d (RP2040) | install (originals saved to `xrp/orig/2040_*`; identical to the RP2350's), then all 12 programs × 5 | **60/60**, after a test-harness fix (see "Problems": XRPLib.buzzer) |
| v6 edge tests, 8ae2d | | all pass (uploads, idle prompt, input 3/3, flood 3/3, XRPWeb stop sequence 3/3) |
| v6 + bridge `auto`, 8ae2d | XRPWeb's stop sequence, 8 programs × 5 | 39/40, **0 bridge reboots**. The one failure: a program *after* a successful stop got no `OK` from the raw REPL. Not reproduced in 24 further trials; cause unknown. |
| v6 soak, 8ae2d | 10 programs, driving included, × 10 | **100/100** |
| **2026-11-27, tuning** (see [Choosing the numbers](#choosing-the-numbers)) | | |
| v6 with counters, retry cap removed | per-trial counters | Retries only in `flood`: 23–77 in a row (a cap of 50 gave up 3 Ctrl-Cs). RP2040 flood once still running after 8 s; `input` after a flood failed 2/3. |
| fast path | `write()` while stopping: one branch, branch-free append | Retry runs **1–6** (from 23–77); flood stops 0.11–0.21 s (from up to 3 s). `input` after a flood on the RP2040 now failed 8/8. |
| v7 | KeyboardInterrupt caught in `readinto()` is returned as a 0x03 byte; re-arms are cleared by the REPL prompt, not by reads | flood → `input` 16/16 on the RP2040. A trace showed the cause: `input()`'s own read cancelled the re-arm (v6b's rule). |
| v7 full run | both robots, 12 programs × 8, XRPWeb sequence in `auto` × 6, edge tests | **276/276**, 0 bridge reboots. Longest retry run 9 (RP2350) / 4 (RP2040); Ctrl-C never more than 1 byte in; backlog ≤ 4,156 B; 0 back-pressure timeouts. |
| final values | chunk 244, soft 1 KB, hard 8 KB, cap 200, 15 ms interval: 12 programs × 6, XRPWeb sequence × 5, edge, throughput, integrity | 213/214. Retry runs ≤ 3, 0 cap hits, backlog ≤ 1,084 B, 7.6–7.8 kB/s, 960 lines intact. The one failure: the bridge rebooted an XRP that was still finishing its stop (next two rows). |
| bridge `stoptimeout` 1.5 → 5 s | 951 successful stops measured | 41 (4.3%) took over 1.5 s, all timer stress programs; max 4.0 s. The Ctrl-C lands in about 0.15 s, but the traceback (the bridge's "answer") only appears after XRPWeb's `finally: import XRPLib.resetbot`, which a busy timer slows down. |
| bridge: `\x04>` counts as an answer | | A retry Ctrl-C sent while the end of a traceback (`\r\n\x04>`) was in transit got no answer token and the XRP was rebooted 5 s later. With the fix, XRPWeb's stop sequence in `auto` mode: **112/112, 0 reboots**. |

### What didn't work, and why

- **Cancelling re-arms on a normal read (v6b–v6).** `input()` reads too.
  When the KeyboardInterrupt landed in `input()`'s own `readinto()`, the next
  read cancelled the re-arm and the Ctrl-C was lost. The REPL prompt is the
  reliable "program is over" signal.
- **More than one link-layer packet per indication (chunks of about 450+ bytes,
  MTU 515).** Twice the throughput at 30 ms, but at 15 ms and 8.75 ms
  intervals the link stalled for good: no data either way, Ctrl-C included,
  until a reboot.
- **Kicking inside the BLE IRQ (v1).** A queued timer callback, from the
  IMU, motors or user code, runs right after the IRQ in the same scheduler
  pass and swallows the KeyboardInterrupt. Host retries don't help when a
  timer is busy all the time, because the order is the same every pass.
- **`micropython.schedule()` alone (v2).** The queue holds only 4 entries.
  It is full whenever IMU, motor and output timers are busy, and then
  `schedule()` raises.
- **"Pending only on entry" (v1–v5).** That holds in scheduled callbacks,
  but not in `write()`/`readinto()`, which run in the program's context.
  Breaking it detached dupterm. That is the worst failure: no BLE REPL
  until `##XRPSTOP##`.
- **Sending a chunk before moving the index (v5/v6a).** A nested or cut-off
  flush can then send a chunk twice. Together with BTstack's queueing,
  output also got reordered.

### Problems found on the way (some were already there before this work)

- **Print floods can kill the original BLE REPL.** `blerepl.py` queues
  output without limit. BLE carries about 3.3 KB/s, and a `print()` loop
  produces much more. A `MemoryError` in `write()` then detaches dupterm.
  The new code waits (back-pressure) while more than 1 KB is queued and
  drops output past 8 KB (4 KB / 16 KB until the 2026-11-27 tuning).
- **The original flush can have two indications in flight** (timer flush
  plus INDICATE_DONE). BTstack can then reorder chunks. This may explain
  the "lost 200-byte pieces" seen in the brownout study.
- `blerepl.py`'s `waitingForTimer = …` assignments are local variables (no
  `global`), so the flag is always False. That bug is harmless and was left
  as it was.
- **Bridge `stopmode auto`:** in the raw REPL, a Ctrl-C at an idle `>`
  prompt is answered with silence, because it only clears the line. The
  bridge read that as "stuck" and rebooted the XRP 1.5 s later. Fixed in
  `src/host_link.cpp`. The reboot fallback stays for Ctrl-Cs that really
  go unanswered.
- **XRP-8ae2d's XRPLib is partly updated:** `defaults.py` (XRPLib
  2026.08.2) does `from .buzzer import Buzzer`, but `/lib/XRPLib/buzzer.py`
  is missing, so `from XRPLib.defaults import *` fails with ImportError on
  that robot. The test wrapper adds an in-memory stand-in (`BUZZER_STUB` in
  `ctrlc_test.py`); nothing on the robot was changed. Reinstalling XRPLib on
  8ae2d should fix it for real programs.
- **Brownouts:** XRP-cd040's battery read 3.90 V and later 3.58 V.
  `straight`, and later `turn`, reset the XRP (bridge: "UNEXPECTED
  DISCONNECT … supervision timeout", `reset_cause()` = PWRON). That's not a
  Ctrl-C failure; `ctrlc_test.py` now flags such trials as `xrp_reset` and
  doesn't count them.

## Choosing the numbers

Measured on 2026-11-27 on both robots. The tools are
`tools/ctrlc/throughput_test.py` (output speed and integrity) and the
per-trial counters that `ctrlc_test.py` stores in `tune` (longest retry run,
cap hits, furthest Ctrl-C, largest backlog, back-pressure waits and
timeouts). Raw data: `tools/ctrlc/results/throughput.jsonl` and
`trials.jsonl`.

### MTU and chunk size

- **The XRP can tell the MTU.** MicroPython raises `_IRQ_MTU_EXCHANGED` (21)
  with the agreed value, and the code now stores it in `uart.mtu`.
  `ble.config('mtu')` on the XRP reads 1017: that is only its own limit. With
  the bridge the agreed MTU is 247, because the bridge asks for 247.
- BTstack **silently cuts** an indication to MTU − 3 bytes. The old fixed
  200-byte chunks would have lost data with any host that agrees on a smaller
  MTU (the BLE minimum is 23). Chunks are now `min(chunk, mtu - 3)`.
- **Throughput is chunk × indications per second.** Each indication waits for
  its confirmation, which takes about 2 connection intervals:

  | MTU / interval | 20 B | 100 B | 150 B | 200 B | 244 B | 350 B | 450 B | 490 B | ≥ 495 B |
  |---|---|---|---|---|---|---|---|---|---|
  | 247 / 30 ms (RP2350) | 0.32 kB/s | 1.60 | 2.39 | 3.1 | 3.75 | | | | |
  | 515 / 30 ms (RP2350) | | | | | 3.8–4.0 | 5.3–5.4 | 6.8–7.0 | 3.8 or 7.4 | 3.8–4.1 |

- **244 bytes = exactly one 251-byte link-layer packet** (244 + 3 ATT + 4
  L2CAP). Up to about 490 bytes fits in two packets. From about 495, a third
  packet pushes the confirmation into a later connection event, so
  throughput halves.
- **Larger chunks are not safe.** With two-packet chunks (450–480 B) the link
  **stalled for good** every time at 15 ms and 8.75 ms, and once at 30 ms.
  The link stayed up, but nothing moved either way: a bridge write waited
  17.6 s and then 30 s, Ctrl-C included, and only a reboot cleared it. The
  bridge's RSSI reading fell to −87…−90 dBm during every stall. Over 12
  runs, 244-byte chunks never stalled.
- **Chosen: chunk 244, bridge MTU 247.** (+19% over the old 200, no new
  risk.)

### Connection interval

| Interval | RP2350, 244 B | RP2040, 244 B | RP2040, 200 B |
|---|---|---|---|
| 30 ms | 3.75 kB/s | 4.0 kB/s | 3.3 kB/s |
| 15 ms | 7.5 kB/s | 7.7–8.0 kB/s | 6.5 kB/s |
| 8.75 ms (asked for 7.5) | 8.9–9.0 kB/s | 9.1–9.2 kB/s | 7.5 kB/s |

- Below 15 ms the gain flattens: 3 intervals per indication instead of 2.
- The interval made no difference to stop times. For `timer` × 5:
  0.98 s at 30 ms, 0.94 s at 15 ms.
- 276 v7 trials ran at 15 ms without a failure.
- **Chosen: 15 ms** (bridge default changed from 15–30 ms, which always ended
  up at 30, to 15–15). This is about 2× the output speed, 0.6 kB/s more
  than the old setup can reach even with larger chunks, with no stall risk.
- The bridge's *saved* settings still say 15–30 until someone runs
  `interval 15 15` and `save` on its console.
- XRPWeb's own Bluetooth connection uses whatever interval Chrome picks.

### Seeing the MTU and interval on the XRP (`link_info`)

Added 2026-11-28 so the Web Bluetooth link can be compared with the bridge.
At the XRP's REPL, over any connection:

```python
import ble.blerepl as m; print(m.link_info())
```

```
MTU 247
interval reported: not reported (the central has not changed it since connecting)
interval measured: about 15.0 ms (indication round trip median 30.0 ms, min 29.0, max 44.9, n=20)
updates: []
```

- **Reported** comes from `_IRQ_CONNECTION_UPDATE` (27), now recorded in
  `BLEUART` (`conn_interval_ms`, `conn_latency`, `conn_timeout_ms`, and the
  last 4 updates in `conn_updates`). MicroPython reports only *changes*
  after connecting, never the interval the connection started with. The
  bridge sets its interval in the connect request and doesn't update it
  (its `interval` command applies on the next connect), so through the
  bridge this always says "not reported". A browser that renegotiates
  will show up here.
- **Measured** sends 20 empty indications one after another and times each
  one until it is confirmed. One sits at a connection event and is
  confirmed at the next, so a round trip is about 2 intervals, and the
  median / 2 is shown. The empty indications reach the host as empty
  writes; they add nothing to a terminal. It waits up to 2 s for pending
  output first, and stops measuring if one isn't confirmed within 1 s.
- Checked against the bridge's `status`, 2026-11-28:

  | Bridge says | 8ae2d (RP2040) measured | cd040 (RP2350) measured |
  |---|---|---|
  | 30.00 ms | 30.1 ms | 30.4 ms |
  | 15.00 ms | 15.3 ms | 15.0 ms |

- A host that confirms late (slower than the next connection event) would
  read high. The min and max are shown so a noisy result is obvious.
- **Web Bluetooth (XRPWeb in Chrome), measured by Frank 2026-11-28 on both
  robots:**

  | Host | MTU | Interval measured |
  |---|---|---|
  | Mac | 527 | 30.1 ms |
  | Windows | 527 | 60.1 ms, 60.6 ms |

  - The chunk size is still 244. It is `min(244, MTU − 3)`, so the larger
    MTU changes nothing. Bigger chunks have not been tried with a browser.
    They only stalled through the bridge (ESP32).
  - The Mac's 30 ms is the same as the bridge's saved 15–30 ms setting,
    which always ends up at 30.
  - Windows at 60 ms means about half the output speed: roughly 2 kB/s with
    244-byte chunks. It's possible Windows uses 30 ms and just confirms
    indications one event later; the round-trip min/max would show which.
    The Windows Bluetooth stack chooses this interval, not XRPWeb.
  - **The goal is direct Web Bluetooth (XRPCode → XRP), not the bridge.**
    The bridge is a test rig. To test like the real path, set it to
    `interval 30 30` (Mac) or `60 60` (Windows), `mtu 517` (its maximum;
    browsers get 527), and `stopmode off`, so that only the XRP's own Ctrl-C
    handling is tested.
- Ctrl-C regression after the change: 32/32 on both robots (`tight`,
  `imu`, `flood`, `timerbusy` × 4, auto mode, 5 s stoptimeout).

### Back-pressure (`_TX_SOFT_LIMIT`, `wait_steps`) and the hard limit

| Soft limit | RP2350 at 15 ms | RP2040 at 15 ms |
|---|---|---|
| 1 KB | 7.9 kB/s | 7.7 kB/s |
| 2 KB | 7.8 | 7.5 |
| 4 KB | 7.9 | 7.5 |

- Throughput is the same at every soft limit, because one indication in
  flight needs only a few chunks queued. A smaller limit means output
  arrives closer to when it was printed: about 0.15 s behind at 1 KB
  against 0.55 s at 4 KB. It also uses less memory and leaves less to
  discard on a stop. **Chosen: 1 KB.**
- `wait_steps` 50 × 5 ms = 250 ms per `print()`. No timeouts in 276 trials,
  nor in any throughput run with chunks ≥ 100 B. Timeouts did happen with
  20-byte chunks (0.32 kB/s), where draining one write takes longer.
  **Kept.**
- The hard limit is reached only when back-pressure can't work, i.e.
  `print()` inside a timer callback. The largest backlog ever seen was
  4,156 B, under the old 4 KB soft limit. The RP2040 has 184 KB free, 129 KB
  with XRPLib loaded. It once failed an 11 KB allocation on a fragmented
  heap; that failure is now caught and the output dropped. **Chosen: 8 KB**
  (down from 16), about 1 s of output.

### The retry cap and the Ctrl-C window

- **Retry runs.** With the cap removed, the only retries were in `flood`:
  23–77 in a row. The cap of 50 gave up Ctrl-Cs (3 cap hits), and on the
  RP2040 a flood once ran on for more than 8 s.
- The real fix was to make the interrupt land in the program, not a bigger
  cap: `write()`'s one-branch fast path while stopping (rule 2).
- After that, in 276 trials: longest run 9 (RP2350) and 4 (RP2040), with
  0 in 82% of trials. **Chosen: cap 200**, 20× the worst seen. It only
  exists to end a loop of non-interrupt errors.
- **`_KICK_MAX_PREFIX` 64.** XRPWeb's Ctrl-C was never more than 1 byte into
  the buffer (`\r\x03`). The bytes before the Ctrl-C go to MicroPython's
  512-byte stdin buffer, which sets the upper limit. **Kept at 64.**
### Bridge STOP fallback timeout (`stoptimeout`)

- **Data:** 951 successful stops in the v6/v7/final runs.

  | Median | p90 | p99 | Max |
  |---|---|---|---|
  | 0.33 s | 0.90 s | 3.62 s | 4.0 s |

  41 stops took over 1.5 s. Every one of those would have been a needless
  reboot with the old 1.5 s timeout.
- The timeout only matters when a Ctrl-C really fails, which never happened
  in v7.
- **Chosen: 5 s.** It is above the worst stop seen. When a Ctrl-C does fail,
  the reboot now comes 3.5 s later than before.

- **Not measured, kept as reasonable:**
  - the 1 s INDICATE_DONE timeout. Indications completed in 20–50 ms in
    the debug log, and the timeout must stay below the 2 s supervision
    timeout;
  - the 1 ms and 2 ms kick timer periods;
  - the 2 s `stopping` timeout.

## Behaviour to know about

- **Stops are slower while a busy user timer keeps running.** On the
  RP2040, the `timer` programs took 1.2–3.8 s. The Ctrl-C itself lands in
  0.41 s (measured without the wrapper). The rest is the `finally: import
  XRPLib.resetbot` running on the 20% of the CPU that the still-running
  timer leaves.
- After a stop, timers keep running: IMU, motor and user `Timer`s. The same
  happens over USB. XRPWeb's wrapper runs `XRPLib.resetbot` in `finally`,
  and every test confirmed that it stops the motors. If the program
  catches KeyboardInterrupt itself, the stop does what the program decides.
- Output still queued when a program is interrupted is discarded. Output
  printed after the interrupt, the traceback and the prompt, is kept.
- When `print()` produces output faster than BLE can send it, the program
  slows to BLE speed, as it would with a USB host that reads slowly:
  about 7.5 kB/s at 15 ms intervals. `print()` waits at most 250 ms per
  call, which matters inside timer callbacks, where nothing drains while it
  waits.
- While a Ctrl-C is being delivered, `print()` doesn't wait at all.
- A program that catches KeyboardInterrupt and keeps printing gets
  back-pressure again after 2 s.
- A Ctrl-C more than 64 bytes into a single BLE write is treated as data.

## Open items

0. **The bridge's saved settings** still say `interval 15-30` and
   `stoptimeout 1500`; those override the new firmware defaults (15–15 ms,
   5000 ms). To use the new values, run on the bridge console
   `interval 15 15`, `stoptimeout 5000`, `save`, or use `defaults` then `save`
   (that also resets target, diag and LED settings).
   Decision 2026-11-28: leave the saved settings as they are for now. First
   check which connection interval and MTU Web Bluetooth (XRPWeb's native BLE
   path) actually gets, and set the bridge to match, so both paths behave
   the same. Use `m.link_info()` (see "Seeing the MTU and interval").
   Reminder of why it matters: on 2026-11-28 the bridge restarted and loaded
   the saved 1.5 s stoptimeout. A quick auto-mode run then had 4 of 24 stops
   (`imu`, `timerbusy`) end in a bridge reboot while the XRP was still
   stopping. At 5 s all 32 passed.
1. ~~Test on XRP-8ae2d (RP2040)~~ and ~~rerun cd040 on fresh batteries~~:
   done 2026-11-25 (see Experiments). The 2026-11-24 v6 `imu` failure
   (1/5) did not come back in 15 more `imu` trials on cd040 (the soak).
2. **Test through real XRPWeb** (Run / STOP in the browser via the bridge).
   So far, XRPWeb's stop sequence was only replayed by the test runner.
3. **XRPWeb's own Bluetooth connection: done on XRPWeb branch `FranksDev`,
   2026-11-28** (not committed). See "XRPWeb over Web Bluetooth" below.
   v2 (2026-11-29): the program's `finally` runs with Ctrl-C off, so no
   post-STOP `reset_hard()` is needed (see "v2" below). Still to do: try it
   in the browser on both robots, and the 2 unexplained `timer` hangs. Both robots now have
   the `CTRL_C_STOP = 1` build (8ae2d installed 2026-11-28; `CTRLC 1`
   verified; webble policy 12/12 stopped, medians 0.19–0.29 s, motors 0).
4. Reinstall XRPLib on XRP-8ae2d (missing `buzzer.py`).
5. To ship this, the two files go into XRP_MicroPython `ble/`. Old XRPWeb
   versions keep working, since `##XRPSTOP##` is unchanged.

## XRPWeb over Web Bluetooth (2026-11-28)

The goal is XRPWeb → XRP over Web Bluetooth with no bridge. These changes are
in the local XRPWeb checkout (branch `FranksDev`) and are not committed:

- `src/connections/bluetoothconnection.ts`:
  - `getToREPL()` first checks for a prompt, as before. Then, unless the XRP
    is known to have old BLE code, `stopWithCtrlC()` sends `\r` + Ctrl-C every
    300 ms until it sees `>>> `, the raw REPL banner or `\x04>`, for up to
    5 s. Only after that does it send `##XRPSTOP##` (reboot), as before.
  - `readData()` keeps the last 256 received characters for that check, so
    it doesn't disturb the `startReaduntil`/`haltUntilRead` state that
    `goCommand` uses at the same time.
- `src/managers/commandstoxrpmgr.ts`, `getVersionInfo()`: one more line
  prints `CTRLC <n>` from `blerepl.CTRL_C_STOP`. It reads it through
  `sys.modules`, because importing `ble.blerepl` over USB would start BLE.
  `0` (older XRP code) means STOP reboots at once, as today, with no 5 s
  wait. If the value isn't known yet (for example, when connecting while a
  program runs), it tries Ctrl-C first.
- `src/connections/connection.ts`:
  - stores that value (`setCtrlCStopVersion`);
  - the STOP clean-up now runs `reset_motors()` before `reset_hard()`. This
    also affects USB.
- XRP side: `xrp/ble/blerepl.py` has `CTRL_C_STOP = 1`.
- XRPWeb checks: `tsc -b`, eslint and `vitest` (51 tests) pass.

**Test (`ctrlc_test.py --policy webble`).** It replays what the STOP button
now sends, including the Ctrl-C Ctrl-C and Ctrl-A that `goCommand` sends at
the same time, and then `reset_hard`. All 12 programs × 3 on cd040 through
the bridge, with `stopmode off` so the bridge's STOP translation stays out
of it:

| Interval | Stopped | Median | Max | Reboots |
|---|---|---|---|---|
| 30 ms (Mac) | 36/36 | 0.19–0.34 s | 0.44 s | 0 |
| 60 ms (Windows) | 36/36 | 0.28–0.87 s | 0.95 s | 0 |

The driving programs, rerun with the motors-first clean-up: 12/12, with
the wheels stopped every time.

**Problems found:**
- **Motors kept running after a Ctrl-C stop** (6 of 36 at 30 ms, before
  the motors-first change). XRPWeb's extra Ctrl-Cs can interrupt the
  program's own `finally`/`resetbot`, which is why XRPWeb runs
  `reset_hard()` afterwards. Over BLE, `reset_hard()` took 10–21 s:
  `reset_gamepad` 5.2 s, `reset_dashboard` 3.3 s, and only then
  `reset_motors` 1.2 s. `get_default_gamepad()` *starts* the gamepad, and
  both send XPP packets over BLE. With `##XRPSTOP##` the reboot stopped the
  motors at once, so this only shows up with Ctrl-C.
  - Fixed in XRPWeb by calling `reset_motors()` first.
  - Still open, in XRPLib: `reset_hard()` should not start the gamepad or
    dashboard just to stop them. XRPWeb waits only about 7 s idle
    (`haltUntilRead(…, 80)`) for that command, then carries on while the
    XRP is still busy.
- **Never put the literal stop message in an XRP file.** `_on_rx` reboots
  the XRP when it sees it in any incoming data, including a file upload. A
  comment in `blerepl.py` did exactly that and rebooted cd040 mid-upload.
  The flash file system (littlefs) kept the old complete file because the
  new one was never closed, so nothing broke.
- XRPWeb writes at most 250 bytes (`XRP_SEND_BLOCK_SIZE`), which matches
  the XRP's `rxbuf = 250`. That's safe even with MTU 527.


### v2: let the program's `finally` do the clean-up (2026-11-29)

Why `reset_hard()` was needed at all: the program's `finally` (in XRPWeb's
`main.py`) already imports `XRPLib.resetbot`, but STOP sent more Ctrl-Cs
while that `finally` was running and cut it short. Traced on 8ae2d with
markers in the `finally`:
- The program's `KeyboardInterrupt` traceback is printed only *after* its
  `finally` finishes. So "saw KeyboardInterrupt" can't be used to stop
  resending.
- The `finally` (`import XRPLib.resetbot`) takes 0.05–0.3 s, and about 0.8 s
  while a busy user timer is still running (cd040). That's longer than the
  300 ms resend, and v1's `getToRaw()` also sent `\r^C^C` about 85 ms after
  STOP, because `haltUntilRead(1, -2)` returns as soon as `isRunBusy` goes
  false.
- The `\r` in `\r\x03` ends an `input()`. The program then finishes
  normally, and the Ctrl-C lands in its `finally`.
- The timer programs ignore a single Ctrl-C (it lands in the busy callback),
  so resending is still needed.

Changes (XRPWeb `FranksDev`, not committed):
- `commandstoxrpmgr.ts`: `main.py`'s `finally` starts with
  `micropython.kbd_intr(-1)`. The clean-up can't be interrupted, and any
  later Ctrl-C bytes are plain data. MicroPython turns the interrupt key
  back on when the run ends. This affects USB too, for the same reason.
- `bluetoothconnection.ts`: if STOP is pressed while a program runs,
  `getToREPL()` skips the prompt check. It starts `stopWithCtrlC()` before
  its first `await` and publishes it as `stopInProgress`.
  `stopWithCtrlC()` sends plain `\x03` (no `\r`). The `##XRPSTOP##`
  fallback is now `stopWithReboot()`.
- `connection.ts`: `goCommand` waits for `stopInProgress` before
  `getToRaw()`, so it sends no Ctrl-Cs of its own while the program is
  stopping. After a clean Ctrl-C stop, it skips the post-STOP
  `reset_hard()`; that still runs after a reboot stop and on USB.
- XRPWeb checks: `tsc -b`, eslint and `vitest` (51 tests) pass.

Test runner: `--policy webble` now sends what v2 sends. The test wrapper has
the same `kbd_intr(-1)` and sets `_fin_done = 1` at the end of the `finally`.
After a stop, the runner reads that flag and runs no `reset_hard`. Results,
30 ms, `stopmode off`:

| XRP | Stopped | `finally` cut short | Motors moving after |
|---|---|---|---|
| 8ae2d (RP2040) | 55/56 | 0 | 0 |
| cd040 (RP2350) | 107/108 | 0 | 0 |

- Most programs stop in 0.2–0.5 s. `timer`/`timerbusy` take about 0.9 s on
  cd040 and about 1.4 s on 8ae2d (3–6 Ctrl-Cs), against about 0.3 s in v1,
  where the `finally` was being cut short.
- **Open: 2 hangs, both `timer`, both the first timer trial of the first
  v2 run on each robot.** There was no output at all for 4–5 s (14–17
  Ctrl-Cs), and the REPL stayed silent until `##XRPSTOP##` rebooted it. It
  didn't come back in 120 more timer trials, including 3 runs straight
  after a reboot. In XRPWeb, that case ends in the 5 s fallback reboot, as
  every STOP did before. The cause is not known. A `finally` that hangs
  can't be interrupted now, so the fallback reboot is the only way out.

**Browser test, first try (user, 2026-11-29):** the prompt came back
quickly, but the STOP button never went back to RUN and the "stopping"
dialog stayed up. `navbar.tsx` kept both on Bluetooth until
`EVENT_HIDE_SPINNER_CONNECTING`, which is only sent after the reboot
reconnect. Fix: `EVENT_PROGRAM_EXECUTED` now ends the stop on Bluetooth too,
unless `isWaitingForReconnect()` says a `##XRPSTOP##` reboot is still
pending. That's `BluetoothConnection`'s `!reconnectSuccess`, reached through
`CommandToXRPMgr`. It also clears `connectingSpinnerShownRef`, so a later
reconnect event can't close some other dialog.
Confirmed in the browser by the user (2026-11-29): after STOP over Web
Bluetooth, the prompt comes back, the dialog closes and the button
returns to RUN.

**No `reset_hard()` after a reboot stop either (2026-11-29).** The reboot
already stopped everything. `stopWithReboot()` sets `stopEndedInReboot`,
which `goCommand` clears at the start of each run and checks before the
post-STOP clean-up. That clean-up now runs only on USB. Before this, it
could also run on the freshly reconnected XRP, at the same time as the
reconnect's own commands.
