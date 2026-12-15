"""Time reading one file off the XRP over BLE, the way XRPWeb's getFileContents
does it (src/managers/commandstoxrpmgr.ts), and variants of it.

Sequence per run (as XRPWeb): getToRaw -> script in 250-byte writes -> Ctrl-D ->
wait for the end marker -> getToNormal. The bytes received are checked against
the file's CRC32 computed on the XRP.
"""
import argparse, binascii, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink

BLOCK = 250
MARK = '###DONE READING FILE###'


def xrpweb(path, chunk=200, delay=0.1):
    return ("import sys\nimport time\nchunk_size = %d\nonboard_file = open('%s', 'rb')\n"
            "while True:\n    data = onboard_file.read(chunk_size)\n    if not data:\n        break\n"
            "    sys.stdout.buffer.write(data)\n    time.sleep(%s)\nonboard_file.close()\n"
            "sys.stdout.write('%s')\n" % (chunk, path, delay, MARK))


def loop(path, chunk):
    return ("import sys\nf=open('%s','rb')\nb=bytearray(%d)\nw=sys.stdout.buffer.write\n"
            "while 1:\n n=f.readinto(b)\n if not n:break\n w(b[:n] if n<%d else b)\n"
            "f.close()\nsys.stdout.write('%s')\n" % (path, chunk, chunk, MARK))


def oneshot(path):
    return ("import sys\nf=open('%s','rb')\nsys.stdout.buffer.write(f.read())\nf.close()\n"
            "sys.stdout.write('%s')\n" % (path, MARK))


RUN = [0]


def notify(path, k=1, pace_ms=0, d=247):
    # File bytes go out as notifications on the XPP data characteristic: k XPP
    # packets per notification, each AA 55 7E len [run seq_lo seq_hi data<=247] 55 AA.
    # The REPL only carries the end marker (and the packet count).
    RUN[0] = (RUN[0] + 1) & 255
    return ("import sys,time,ble.blerepl as m\nu=m.uart\nf=open('%s','rb')\nK=%d\nb=bytearray(%d*K)\n"
            "mv=memoryview(b)\ns=0\nwhile 1:\n o=0\n for _ in range(K):\n  n=f.readinto(mv[o+7:o+7+%d])\n"
            "  if not n:break\n  b[o]=0xAA;b[o+1]=0x55;b[o+2]=0x7E;b[o+3]=n+3;b[o+4]=%d;b[o+5]=s&255;b[o+6]=s>>8\n"
            "  b[o+7+n]=0x55;b[o+8+n]=0xAA\n  o+=n+9;s+=1\n"
            " if not o:break\n u.write_data(mv[:o])\n time.sleep_ms(%d)\n"
            "f.close()\nsys.stdout.write('%%d%s'%%s)\n" % (path, k, d + 9, d, RUN[0], pace_ms, MARK))


def windowed(path, w, d=235):
    # Like notify(), but at most w packets unacknowledged: the host acks with
    # AA 55 7F 02 cnt_lo cnt_hi 55 AA (cnt = packets received in order) on the
    # data channel. Bounds what btstack has queued (an unbounded burst of 88
    # killed the link at 60 ms).
    RUN[0] = (RUN[0] + 1) & 255
    return ("import sys,time,ble.blerepl as m\nu=m.uart\nA=[0]\n"
            "def cb(d):\n if len(d)>=6 and d[2]==0x7F:A[0]=d[4]|d[5]<<8\n"
            "old=u._data_callback\nu.set_data_callback(cb)\n"
            "f=open('%s','rb')\nb=bytearray(%d)\nmv=memoryview(b)\ns=0\nW=%d\n"
            "b[0]=0xAA;b[1]=0x55;b[2]=0x7E;b[4]=%d\n"
            "try:\n while 1:\n  n=f.readinto(mv[7:7+%d])\n  if not n:break\n"
            "  b[3]=n+3;b[5]=s&255;b[6]=s>>8;b[7+n]=0x55;b[8+n]=0xAA\n"
            "  t=time.ticks_ms()\n  while s-A[0]>=W and time.ticks_diff(time.ticks_ms(),t)<3000:time.sleep_ms(1)\n"
            "  u.write_data(mv[:n+9])\n  s+=1\n"
            " t=time.ticks_ms()\n while A[0]<s and time.ticks_diff(time.ticks_ms(),t)<3000:time.sleep_ms(1)\n"
            "finally:\n f.close()\n u._data_callback=old\n"
            "sys.stdout.write('%%d%s'%%s)\n" % (path, d + 9, w, RUN[0], d, MARK))


def windowed2(path, w, d=235):
    # windowed() trimmed: shorter script, and no wait for the final ack (the
    # host already knows the count; a late ack just goes to the old callback).
    RUN[0] = (RUN[0] + 1) & 255
    return ("import time,ble.blerepl as m\nu=m.uart\nA=[0]\n"
            "def c(d):\n if d[2]==127:A[0]=d[4]|d[5]<<8\n"
            "o=u._data_callback\nu.set_data_callback(c)\n"
            "f=open('%s','rb')\nb=bytearray(%d)\nv=memoryview(b)\ns=0\nb[0:3]=b'\\xaaU~';b[4]=%d\n"
            "while 1:\n n=f.readinto(v[7:%d])\n if not n:break\n"
            " b[3]=n+3;b[5]=s&255;b[6]=s>>8;b[7+n:9+n]=b'U\\xaa'\n"
            " t=time.ticks_ms()\n while s-A[0]>=%d and time.ticks_diff(time.ticks_ms(),t)<3000:time.sleep_ms(1)\n"
            " u.write_data(v[:n+9]);s+=1\n"
            "f.close()\nu._data_callback=o\nprint(s,end='%s')\n" % (path, d + 9, RUN[0], d + 7, w, MARK))


def contiguous(pk):
    n = 0
    while n in pk:
        n += 1
    return n


def parse_frames(raw, run):
    pk, i, n = {}, 0, len(raw)
    while i + 4 <= n:
        if raw[i] == 0xAA and raw[i + 1] == 0x55 and raw[i + 2] == 0x7E:
            ln = raw[i + 3]
            e = i + 6 + ln
            if e <= n and raw[e - 2] == 0x55 and raw[e - 1] == 0xAA:
                if raw[i + 4] == run:
                    pk[raw[i + 5] | raw[i + 6] << 8] = raw[i + 7:e - 2]
                i = e
                continue
            if e > n:
                break
        i += 1
    return pk


def get_to_raw(b):
    m = b.repl.mark()
    b.repl.write('\r\x03\x03')
    b.repl.write('\r\x01')
    ok, _ = b.repl.wait(lambda t: b'raw REPL; CTRL-B to exit' in t, 10, m)
    return ok


def get_to_normal(b, fast):
    if not fast:
        get_to_raw(b)
    m = b.repl.mark()
    b.repl.write('\r\x02')
    ok, _ = b.repl.wait(lambda t: b'MicroPython' in t and t.rstrip().endswith(b'>>>'), 10, m)
    return ok


def run(b, src, fast_normal=False):
    t0 = time.time()
    get_to_raw(b)
    t1 = time.time()
    for i in range(0, len(src), BLOCK):
        b.repl.write(src[i:i + BLOCK])
    m = b.repl.mark()
    b.repl.write('\x04')
    if WINDOWED:
        acked, last_ack = 0, 0
        while MARK.encode() not in b.repl.since(m) and time.time() - t1 < 60:
            with b.repl.lock:
                c = contiguous(parse_frames(bytes(b.repl.buf[m:]), RUN[0]))
            if c > acked and time.time() - last_ack > ACK_EVERY:
                b.repl.write(bytes([0xAA, 0x55, 0x7F, 2, c & 255, c >> 8, 0x55, 0xAA]))
                acked, last_ack = c, time.time()
            time.sleep(0.003)
    ok, t = b.repl.wait(lambda t: MARK.encode() in t, 120, m)
    t2 = time.time()
    npk = 0
    if NOTIFY:
        npk = int(t[t.find(b'OK') + 2:t.find(MARK.encode())] or 0)
        last, cnt = time.time(), -1
        while time.time() - last < 1.0:
            with b.repl.lock:
                pk = parse_frames(bytes(b.repl.buf[m:]), RUN[0])
            if len(pk) != cnt:
                cnt, last = len(pk), time.time()
            if cnt >= npk:
                break
            time.sleep(0.005)
        t2 = last
    get_to_normal(b, fast_normal)
    t3 = time.time()
    i = t.find(b'OK')
    data = t[i + 2:t.find(MARK.encode())] if ok else b''
    if NOTIFY:
        data = b''.join(pk[k] for k in sorted(pk))
        if len(pk) < npk:
            print('   lost %d of %d packets: %s' % (npk - len(pk), npk, sorted(set(range(npk)) - set(pk))[:20]))
    return dict(total=t3 - t0, raw=t1 - t0, read=t2 - t1, normal=t3 - t2, data=data, ok=ok)


def file_info(b, path):
    b.enter_raw()
    out = b.raw_exec("import os,binascii\nc=0\nf=open(%r,'rb')\nwhile 1:\n d=f.read(512)\n"
                     " if not d:break\n c=binascii.crc32(d,c)\nf.close()\nprint(os.stat(%r)[6],c&0xffffffff)"
                     % (path, path)).split()
    b.friendly_prompt()
    return int(out[0]), int(out[1])


VARIANTS = {
    'xrpweb':        lambda p: xrpweb(p),                 # today, RP2040 over BLE
    'xrpweb_nodelay': lambda p: xrpweb(p, delay=0),       # today, other boards
    'loop512':       lambda p: loop(p, 512),
    'loop2048':      lambda p: loop(p, 2048),
    'oneshot':       lambda p: oneshot(p),
    'notify1':       lambda p: notify(p, 1),
    'notify2':       lambda p: notify(p, 2),
    'notify1p10':    lambda p: notify(p, 1, 10),
    'n1x235':        lambda p: notify(p, 1, 0, 235),   # 244 B notification = 1 LL packet
    'n2x238':        lambda p: notify(p, 2, 0, 238),   # 494 B = 2 LL packets
    'n4x238':        lambda p: notify(p, 4, 0, 238),   # 988 B = 4 LL packets
}
_W = {
    'w4':            lambda p: windowed(p, 4),
    'w8':            lambda p: windowed(p, 8),
    'w16':           lambda p: windowed(p, 16),
    'w32':           lambda p: windowed(p, 32),
    'w48':           lambda p: windowed(p, 48),
    'v32':           lambda p: windowed2(p, 32),
}
VARIANTS.update(_W)
NOTIFY = False
WINDOWED = False
ACK_EVERY = 0.03
SIZE = 0

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--path', default='/lib/XRPLib/imu.py')
    ap.add_argument('--variants', default=','.join(VARIANTS))
    ap.add_argument('--trials', type=int, default=2)
    ap.add_argument('--fast-normal', action='store_true')
    a = ap.parse_args()
    b = xrplink.Bridge()
    b.friendly_prompt()
    size, crc = file_info(b, a.path)
    print('%s: %d bytes, crc %08x' % (a.path, size, crc))
    SIZE = size
    for name in a.variants.split(','):
        NOTIFY = name[0] in 'nwv'
        WINDOWED = name.startswith('w') or name.startswith('v')
        for _ in range(a.trials):
            r = run(b, VARIANTS[name](a.path), a.fast_normal)
            d = r['data']
            good = len(d) == size and binascii.crc32(d) & 0xffffffff == crc
            print('%-15s total %5.2fs | raw %.2f read %5.2f normal %.2f | %d B %s | %.1f KB/s'
                  % (name, r['total'], r['raw'], r['read'], r['normal'], len(d),
                     'OK' if good else 'BAD', size / r['read'] / 1000))
