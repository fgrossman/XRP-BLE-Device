"""Run XRPWeb's readFileFast script (taken from its source) through the bridge,
acking like the browser does, and check the file arrives intact."""
import binascii, subprocess, sys, time, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink
import bench

TS = os.path.expanduser('~/dev/github/XRPWeb/src/connections/bluetoothconnection.ts')


def read(b, path, run):
    src = subprocess.check_output(['node', os.path.join(os.path.dirname(__file__), 'gen_xrpweb_cmd.cjs'), TS, path, str(run)]).decode()
    t0 = time.time()
    bench.get_to_raw(b)
    for i in range(0, len(src), bench.BLOCK):
        b.repl.write(src[i:i + bench.BLOCK])
    m = b.repl.mark()
    b.repl.write('\x04')
    acked = 0
    while not (b.repl.since(m).count(b'\x04') >= 2 and b.repl.since(m).endswith(b'>')) and time.time() - t0 < 60:
        with b.repl.lock:
            c = bench.contiguous(bench.parse_frames(bytes(b.repl.buf[m:]), run))
        if c > acked:
            b.repl.write(bytes([0xAA, 0x55, 0x7F, 2, c & 255, c >> 8, 0x55, 0xAA]))
            acked = c
            time.sleep(0.03)
        time.sleep(0.003)
    t = b.repl.since(m)
    out = t[t.find(b'OK') + 2:].split(b'\x04')
    w = out[0].split()
    n = int(w[w.index(b'FASTREAD') + 1]) if b'FASTREAD' in w else -1  # FASTREAD <packets> <resends>
    end = time.time() + 2
    while time.time() < end:
        with b.repl.lock:
            pk = bench.parse_frames(bytes(b.repl.buf[m:]), run)
        if bench.contiguous(pk) >= n:
            break
        time.sleep(0.01)
    t1 = time.time()
    bench.get_to_normal(b, True)
    data = b''.join(pk[k] for k in sorted(pk))
    return t1 - t0, time.time() - t0, n, data, out[1].decode(errors='replace').strip()


if __name__ == '__main__':
    b = xrplink.Bridge()
    b.friendly_prompt()
    for path in sys.argv[1:] or ['/lib/XRPLib/imu.py', '/dashboard1.blocks']:
        size, crc = bench.file_info(b, path)
        for run in (11, 12, 13):
            tr, tt, n, d, err = read(b, path, run)
            ok = len(d) == size and binascii.crc32(d) & 0xffffffff == crc
            print('%-22s read %.2fs total %.2fs | %d pkts %d/%d B %s %s' % (path, tr, tt, n, len(d), size, 'OK' if ok else 'BAD', err[:80]))
    # error path: missing file must give no FASTREAD (XRPWeb then falls back)
    tr, tt, n, d, err = read(b, '/no_such_file.py', 14)
    print('missing file -> count %d, error: %s' % (n, err.splitlines()[-1] if err else ''))
