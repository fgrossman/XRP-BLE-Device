#!/usr/bin/env python3
"""Edge cases for the Ctrl-C-over-BLE change (see docs/ctrl-c-over-ble.md).

  python edge_tests.py --xrp XRP-cd040

1. XRPWeb-style binary upload (kbd_intr(-1), 250-byte blocks) of data full of
   0x03 bytes: must arrive intact (a 0x03 here is data, not an interrupt).
2. Ctrl-C at the idle friendly REPL: new prompt, REPL still works.
3. Ctrl-C while the program waits in input().
4. Ctrl-C while the program floods the BLE link with output.
5. XRPWeb's own USB stop sequence ("\r\x03", then "\r\x03\x03" retries) on an IMU program.
"""
import argparse
import binascii
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import xrplink  # noqa: E402
import ctrlc_test as ct  # noqa: E402


def upload_xrpweb_style(b, data, path='/ct_upload.bin', block=250):
    script = ("import micropython\nimport sys\nimport time\nblocksize = %d\n"
              "micropython.kbd_intr(-1)\ntime.sleep(0.035)\nprint('started')\n"
              "w = open('%s','wb')\nbyte_count_to_read = %d\nread_byte_count = 0\n"
              "read_buffer = bytearray(blocksize)\nspecialEndIndex = blocksize\n"
              "if byte_count_to_read > 0:\n  while True:\n"
              "    read_byte_count = read_byte_count + sys.stdin.buffer.readinto(read_buffer, blocksize)\n"
              "    if read_byte_count >= byte_count_to_read:\n"
              "        specialEndIndex = blocksize - (read_byte_count - byte_count_to_read)\n"
              "        read_byte_count = read_byte_count - blocksize + specialEndIndex\n"
              "    w.write(bytearray(read_buffer[0:specialEndIndex]))\n"
              "    if read_byte_count >= byte_count_to_read:\n        break\n"
              "w.close()\nmicropython.kbd_intr(0x03)\n") % (block, path, len(data))
    m = b.repl.mark()
    b.repl.write(script.encode() + b'\x04')
    ok, _ = b.repl.wait(lambda t: b'started' in t, 5, m)
    if not ok:
        return 'script did not start'
    padded = data + bytes((-len(data)) % block)
    for i in range(0, len(padded), block):
        b.repl.write(padded[i:i + block])
        time.sleep(0.03)
    ok, t = b.repl.wait(lambda t: t.count(b'\x04') >= 2 and t.endswith(b'>'), 20, m)
    if not ok:
        return 'upload did not finish: %r' % t[-200:]
    crc = int(b.raw_exec("import binascii\nprint(binascii.crc32(open(%r,'rb').read()))" % path).strip())
    good = crc & 0xFFFFFFFF == binascii.crc32(data) & 0xFFFFFFFF
    b.raw_exec("import os\nos.remove(%r)" % path)
    return 'OK' if good else 'CRC MISMATCH'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--xrp', required=True)
    args = ap.parse_args()
    b = xrplink.Bridge()
    b.console('stopmode off')
    assert b.select(args.xrp), 'cannot connect'
    assert b.enter_raw(), 'no raw REPL'
    results = []

    # 1. binary upload with 0x03 bytes everywhere, including first byte of blocks
    rnd = random.Random(3)
    for name, data in [('every byte 0x03 (1000 B)', b'\x03' * 1000),
                       ('random + 0x03 at block starts (3000 B)',
                        bytes(3 if i % 250 in (0, 1, 7) else rnd.randrange(256) for i in range(3000))),
                       ('random bytes (5000 B)', bytes(rnd.randrange(256) for _ in range(5000)))]:
        results.append(('upload: ' + name, upload_xrpweb_style(b, data)))

    # 2. Ctrl-C at the idle friendly REPL
    b.friendly_prompt()
    m = b.repl.mark()
    b.repl.write(b'\x03')
    ok1, _ = b.repl.wait(lambda t: t.rstrip().endswith(b'>>>'), 3, m)
    m = b.repl.mark()
    b.repl.write(b'6*7\r')
    ok2, _ = b.repl.wait(lambda t: b'42' in t and t.rstrip().endswith(b'>>>'), 3, m)
    results.append(('Ctrl-C at idle >>> prompt', 'OK' if ok1 and ok2 else 'FAIL'))
    b.enter_raw()

    # 3-4. programs that wait in input() / flood output
    ct.PROGS['input'] = "x = input('type something: ')\nprint('got', x)\n"
    ct.PROGS['flood'] = "while True:\n    print('x' * 60)\n"
    for prog in ('input', 'flood'):
        for _ in range(3):
            r = ct.run_trial(b, prog, 'single', 1.5, 6)
            results.append(('Ctrl-C during %s' % prog,
                            'OK %.2f s' % r['secs'] if r.get('ok') and r.get('healthy') else 'FAIL %s' % r))
            if not r.get('healthy'):
                b.reboot_xrp()
                b.select(args.xrp)
                b.enter_raw()

    # 5. XRPWeb's stop sequence
    for _ in range(3):
        r = ct.run_trial(b, 'imu', 'xrpweb', 1.5, 6)
        results.append(('XRPWeb stop sequence, imu',
                        'OK %.2f s, %d sends' % (r['secs'], r['ctrl_c']) if r.get('ok') and r.get('healthy')
                        else 'FAIL %s' % r))

    print('\nedge tests on %s:' % args.xrp)
    for name, res in results:
        print('  %-45s %s' % (name, res))
    b.friendly_prompt()


if __name__ == '__main__':
    main()
