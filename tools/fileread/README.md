# Faster file reads over BLE

How XRPWeb reads a file (`getFileContents` in
`src/managers/commandstoxrpmgr.ts`), and how to make it faster.
`bench.py` replays XRPWeb's sequence through the bridge:
`getToRaw` → script in 250-byte writes → Ctrl-D → wait for the end marker →
`getToNormal`. Each run is checked against a CRC32 computed on the XRP.

## Test setup (2026-12-01)

- **File:** `/lib/XRPLib/imu.py`, 20,517 bytes.
- **Robots:** XRP-8ae2d and XRP-b5727, both RP2040 Beta boards on
  MicroPython 1.28.0 with BLE driver v7.
- **Bridge:** MTU 517, stopmode off; interval 30 ms (Mac) unless stated.
- **Totals** include `getToRaw` and getting back to the normal REPL.

## Results, imu.py on 8ae2d

| Method | 15 ms | 30 ms (Mac) | 60 ms (Windows) |
|---|---|---|---|
| XRPWeb today (RP2040 + BLE: 200 B, `sleep(0.1)`) | 11.0 s | **11.4 s** | 11.4 s |
| Same, no sleep | 3.0 s | 5.9 s | 11.4 s |
| Data channel, window 16 | 1.6 s | 1.7 s | 4.1–5.0 s |
| **Data channel, window 32** | — | **1.7 s** | **2.5–2.9 s** |
| Data channel, window 48 | — | 1.8 s | 2.1–2.5 s |
| Data channel, no flow control | — | 1.45 s | **killed the link** (on b5727) |

All the runs in the table arrived intact.

## Recheck: RP2040 and RP2350, two files (2026-12-01, later)

`v32` is the trimmed windowed script: a 517-byte script instead of 696, and
it doesn't wait for the final ack. "Today" is what XRPWeb does on each board:
on the RP2040 it adds `sleep(0.1)`; on the RP2350 it doesn't. Each number is
the median of 3 runs, end to end. Every run was CRC-intact.

| Robot | File | Interval | Today | v32 | Speedup |
|---|---|---|---|---|---|
| 8ae2d (RP2040) | dashboard1.blocks (4.8 KB) | 30 ms | 3.19 s | 1.15 s | 2.8× |
| 8ae2d (RP2040) | dashboard1.blocks | 60 ms | 3.57 s | 1.22 s | 2.9× |
| 8ae2d (RP2040) | imu.py (20.5 KB) | 30 ms | 11.34 s | 1.76 s | 6.4× |
| 8ae2d (RP2040) | imu.py | 60 ms | 11.91 s | 3.11 s | 3.8× |
| cd040 (RP2350) | dashboard1.blocks (5.0 KB) | 30 ms | 1.84 s | 0.83 s | 2.2× |
| cd040 (RP2350) | dashboard1.blocks | 60 ms | 3.46 s | 0.99 s | 3.5× |
| cd040 (RP2350) | imu.py | 30 ms | 5.91 s | 1.50 s | 3.9× |
| cd040 (RP2350) | imu.py | 60 ms | 11.26 s | 2.55 s | 4.4× |

- **Small files:** about 0.6–0.8 s of each v32 read is fixed cost: getting
  into raw mode, sending the script, and getting back to the normal REPL.
- **Slow return at 60 ms:** with imu.py, getting back to the normal REPL took
  0.9–1.3 s. The bridge's ack writes (write-with-response, one at a time)
  queue ahead of the Ctrl-C/Ctrl-B. A browser using write-without-response
  should avoid most of that.
- **b5727** was not advertising during the recheck, so it wasn't tested.

## Why today's read is slow

1. **`time.sleep(0.1)` per 200 bytes.** XRPWeb adds it for the RP2040 over
   BLE. For imu.py that's 103 sleeps, about 5.5 s. The v7 driver has
   back-pressure, so the read arrives intact without the sleep. The sleep was
   probably there for the old driver, which loses 200 B when there are many
   small writes (see `tools/dirlist/README.md`).
2. **The REPL channel uses indications.** Each 244-byte indication waits for
   its confirmation, so you get one per two connection events. That's
   ~3.9 KB/s at 30 ms and ~1.9 KB/s at 60 ms. Writes of 2 KB or more go past
   the driver's 8 KB hard limit and lose data. A single
   `write(f.read())` lost everything, including the end marker.

## The fast way: XPP data-channel notifications with a window

The script on the XRP sends the file on the data characteristic with
`ble.blerepl.uart.write_data()`. Notifications don't wait for a
confirmation, so the controller can send several in each connection event.

- **Packet:** `AA 55 7E len [run seq_lo seq_hi data…] 55 AA`, with up to 235
  data bytes. The whole notification is 244 B, which is one link-layer packet.
- **Flow control:** the host sends `AA 55 7F 02 cnt_lo cnt_hi 55 AA` on the
  data channel, where cnt is the number of packets received in order. It sends
  this about every 30 ms. The XRP keeps at most **W** packets unacknowledged.
- The REPL only carries the end marker and the packet count.
- The script saves `uart._data_callback` and restores it afterwards.

**Flow control is required.** An unthrottled burst (88 notifications) at a
60 ms interval lost 77 of 88 packets on b5727. After that the XRP stopped
advertising until it was power-cycled. At 30 ms the same burst worked.

The window size sets the speed when the ack round trip is long. The bridge
sends host data as write-with-response, about 50 ms at 30 ms and more at
60 ms. A browser could ack with `writeValueWithoutResponse`, which should let
a smaller window do as well.

## The two boards behave differently

On **b5727**, unthrottled notifications reached only ~6.7 KB/s. That's one
244 B notification per connection event, and 2-LL-packet notifications were
slower still. On **8ae2d**, the same test reached ~20 KB/s. Both boards run
the same firmware, so the cause is still unknown: it could be the radio
environment or something specific to the board. Windowed reads were not
tested on b5727, because it died in the 60 ms test before they were written.

## Ideas not pursued

- **Compression on the XRP:** not possible. `deflate` only decompresses
  (see `tools/dirlist`).
- **Notifications instead of indications on the REPL channel** would speed up
  all output, but the driver would lose its flow control. The INDICATE_DONE
  event is what gives the driver its back-pressure.
- **Lower interval:** MicroPython has no API for a peripheral to request one.

## In XRPWeb (FranksDev, uncommitted, 2026-12-01)

- **`BluetoothConnection.readFileFast`** sends the file as data-channel
  packets: window 32, 235 data bytes per packet.
- **Resident helper:** the first read in a raw REPL session defines
  `__xf(path, run)` (~750 B). Later reads send only the ~30 B call, because
  each script byte costs about 1 ms over BLE. After a soft reset the call
  fails with `NameError` and XRPWeb sends the definition again.
- **Safety:** the helper is wrapped in `try/finally`, so the dashboard's data
  callback always comes back. It prints `FASTREAD <packets> <resends>` only
  after every packet is acked.
- **Recovery:** if the ack doesn't move for 2 s, the XRP resends **only the
  oldest unacked packet**. The browser acks every duplicate, so this covers
  both a lost packet and a lost ack. After 3 resends with no progress the
  helper raises, and XRPWeb falls back to the old REPL read.
- **Don't resend a whole window.** One version rewound to the first unacked
  packet after 0.8 s. The originals were still queued in the XRP's BLE stack,
  and their late acks opened the window further. That piled 60+ notifications
  on the XRP and wedged 8ae2d until a power cycle.
- **Acks** go through the same write queue as REPL writes, using
  `queueDataWrite`.
- **`getFileContents`** uses the fast path when `canReadFileFast()` is true:
  the data characteristic exists and `CTRL_C_STOP` ≥ 1. Otherwise, or on any
  failure, it falls back to the old REPL read.
- **Bug fix:** `getBLEData`/`get2BLEData` used to install a resolver even when
  they had already returned buffered data. A notification arriving before the
  next call went to that settled promise and was lost.
- **Checked:** `verify_xrpweb.py` runs the exact script generated from the
  TypeScript (via `gen_xrpweb_cmd.cjs`) through the bridge, checking the CRC.
  A missing file gives no count, so XRPWeb falls back.

## In Chrome on a Mac

Measured from `[fileread]` console logs on XRP-8ae2d.

- **Link:** Chrome uses a 30.6 ms interval and MTU 527.
- **One link-layer packet per connection event:** that's ~250 B per event,
  about 7.3 KB/s, so imu.py takes ~2.8 s of transfer. Packing two XPP packets
  into one notification didn't help. The bridge got ~20 KB/s from the same
  robot, so the limit is the Mac. A peripheral can't ask for a shorter
  interval from MicroPython.
- **Ack writes:** about 60 ms each, sometimes 120–240 ms.
- **Fixed cost:**
  - ~0.5 s to the first packet with the resident helper;
  - ~0.2 s to get back to the normal REPL;
  - ~25 ms to load the editor.
- **Click to file shown:**

  | File | Fast read | Old read |
  |---|---|---|
  | imu.py | ~3.8–4.0 s | ~11.4 s |
  | dashboard1.blocks | ~1.6 s | ~3.2 s |

- **After a crash:** when an XRP's BLE wedged mid-read and was power-cycled,
  Chrome hung at "Getting UART Service..." for that robot only. The bridge
  connected to it normally. Turning the Mac's Bluetooth off and on fixed it.
