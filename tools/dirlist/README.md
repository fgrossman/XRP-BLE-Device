# Faster directory reads for XRPWeb

These experiments look at how XRPWeb reads the XRP's file tree
(`getOnBoardFSTree` in `src/managers/commandstoxrpmgr.ts`) and at ways to
speed it up.

## Test setup (2026-11-29)

- **Robot:** XRP-b5727, a Beta board with an RP2040 running MicroPython 1.28.0.
  It has the **old** BLE REPL: 200-byte indications, and no Ctrl-C fix.
- **Tree:** 169 files in 21 folders, max depth 2.
- **Link:** through the ESP32 bridge at 30 ms interval and MTU 517, with
  stopmode off.
- **Method:** each run follows XRPWeb's sequence: `getToRaw`, then the script
  in 250-byte writes, then Ctrl-D, wait for `>`, then `getToNormal`.

| Script | XRP work only | End to end | Output | Notes |
|---|---|---|---|---|
| XRPWeb today | 3.52 s | **5.7 s** | 4041 B | |
| `ilistdir`, same output | 0.40 s | **2.15 s** | 4041 B | drop-in: the XRPWeb parser is unchanged |
| `ilistdir`, printed as it goes | 0.52 s | 1.85 s | **3841 B** | loses 200 B on every run (old BLE REPL bug) |
| `ilistdir`, "slash" format | 0.36 s | **1.55 s** | 2592 B | needs a new parser; safe for any file name |
| slash + direct Ctrl-B to normal | 0.36 s | **1.48 s** | 2592 B | skips the second `getToRaw` |

### With the new BLE driver (`xrp/ble`, v7)

Later the same day, files were cleared off b5727 to make room. The new BLE
driver was installed with `ctrlc_test.py install`. The tree is now **174
entries in 17 folders**, so compare speeds as rates, not just totals.

| Script | XRP work only | End to end | Output |
|---|---|---|---|
| XRPWeb today | 2.80 s | **4.55 s** | 3687 B |
| `ilistdir`, same output | 0.34 s | **1.80 s** | 3687 B |
| `ilistdir`, printed as it goes | — | 1.58 s | 3687 B, **intact** |
| `ilistdir`, slash format | 0.31 s | **1.42 s** | 2390 B |
| **as now in XRPWeb** (slash + `getToNormalFromRaw`) | 0.31 s | **1.26 s** (1.21–1.33) | 2390 B |

- **Output speed:** about 4.5–4.8 KB/s with the new driver, against about
  3.4 KB/s with the old one.
- **Streaming:** printing as it goes no longer loses data, so the bug is
  only in the old driver. XRPWeb still uses one print so that old boards
  keep working.
- **Correctness:** `verify.py` gives the identical tree, with all 174
  entries.

`@micropython.native` and leaving out `gc.collect()` made no measurable
difference. The firmware's `deflate` module only decompresses, so the XRP
can't compress the output.

## Why XRPWeb's script is slow

1. **`os.stat` twice per entry.** The script calls `os.listdir`, then
   `os.stat(path)` for each name, and a second `os.stat` for every directory.
   Each stat on littlefs looks the path up again from the root. That accounts
   for about 3.1 s of the 3.5 s.

   `os.ilistdir` already returns the type in `entry[1]`
   (`0x4000` = dir, `0x8000` = file), so no stat is needed.

2. **String concatenation.** `outstr = outstr + …` copies the whole string
   for each entry. Collecting pieces in a list and calling `''.join` once
   avoids that. It's a smaller cost here, but it grows with the square of
   the tree size.

3. **Output size.** Every entry repeats its parent's name and an index.
   Over the old BLE REPL the output moves at about 3.4 KB/s, so 4 KB takes
   about 1.2 s. The slash format is 36% smaller.

## The "slash" format

Tokens are joined with `/`, which can't appear in a file name:

- `F<name>` is a file.
- `D<name>` is a directory; its contents follow.
- An empty token (`//`) ends the current directory.

Example: `Fmain.py/Dlib/Fa.py/DXRPLib/Fb.py///Fz.py`

Today's format splits on `,` and `;`, so a file name containing either one
breaks the tree. This format has no such problem.

XRP side (225 bytes, one BLE write):

```python
import os,gc
gc.collect()
o=[]
def w(p):
 for e in os.ilistdir(p):
  n=e[0]
  if e[1]==16384:
   o.append('D'+n);w(p+'/'+n);o.append('')
  else:o.append('F'+n)
w('')
print('/'.join(o))
a=os.statvfs('/')
print(a[0],a[2],a[3])
```

`verify.py` parses both outputs into full paths. On b5727 the results are
identical: the same 190 entries, in the same order.

## Keep the output in one print

On the old BLE REPL (`blerepl.py` before the v6 work), many small prints lose
data. When a write arrives just after the buffer empties, and the previous
indication is still unconfirmed, a new 50 ms timer flush starts on top of it,
and 200 bytes disappear. One big `print` at the end avoids that window.
XRPWeb's current script already prints once, so don't switch it to streaming.

## Other findings

- On b5727, `os.statvfs('/')` reported **−41 free blocks** even though a test
  write still found about 4 KB free. littlefs's block count is only an
  estimate, so XRPWeb's storage meter can show more than 100%. The board
  really was nearly full: every small file takes at least one 4 KB block, and
  it held about 190 files.
- With an ~800-byte script, XRPWeb's `getToRaw` + send + `getToNormal`
  overhead is about 0.6 s. With a ~225-byte script it drops to about 0.45 s.

## Files

- `variants.py`: every script tested.
- `compute.py`: times the XRP-side work only. Output is captured on the XRP.
- `e2e.py`: the XRPWeb-style end-to-end run, with phase timings and an
  integrity check (`--fast-normal` skips the second `getToRaw`).
- `verify.py`: checks that the slash and XRPWeb trees are identical.
- `variants.py` also loads the script currently in XRPWeb's source as
  `xrpweb_new`, if the XRPWeb checkout is found.
- `probe.py`: counts the tree.

## Wrong directory on old-driver robots (2026-12-03)

XRP-da321 (Cytron NanoXRP, RP2040, old BLE REPL, 726-character tree) showed a
wrong directory in XRPWeb. The single print above was not enough:

- The raw REPL sends "OK" when a script starts. On the old driver that goes
  out after a 50 ms timer and then waits for its confirmation.
- With a small tree, the faster script prints while the OK is unconfirmed and
  the buffer is empty. The old driver then loses one 200-byte chunk. On
  b5727 the walk took ~0.36 s, so it missed that window.

| Script on da321 | 30 ms | 60 ms | 15 ms |
|---|---|---|---|
| `FS_TREE_CMD` as it was | 0/11 intact | not scored | — |
| connect read as it was | 3/6 | — | — |
| tree with a 100, 200 or 400 ms pause | 18/18 | — | — |
| **`oneWriteCmd` tree** | 16/16 | 10/10 | 6/6 |
| **`oneWriteCmd` connect read** | 16/16 | 10/10 | 6/6 |

The fix (`oneWriteCmd`, `takeVerifiedLines` in commandstoxrpmgr.ts): collect
all output, wait until 250 ms after the start (old driver only), send it in
one write with a `LEN` line, and read again if the length doesn't match.

`gen_connect_cmd.cjs` prints the current scripts; `repro.py` runs one
repeatedly and checks the LEN line. Never send Ctrl-D outside raw mode: at the
normal prompt it is a soft reset.
