"""Time XRPWeb's Bluetooth connect from the Mac's own Bluetooth (bleak),
normal reconnect vs the first connect after a ##XRPSTOP## reboot.

Same GATT steps as XRPWeb's BluetoothConnection.connect (service, the four
characteristics, startNotifications on REPL + data), then XRPWeb's
connectCallback over the REPL with its own timings (see connect_timing.py).

usage: python3 mac_connect_timing.py XRP-cd040 [trials]
"""
import asyncio
import sys
import time

from bleak import BleakClient, BleakScanner

sys.path.insert(0, __file__.rsplit('/', 1)[0])
from connect_timing import CONNECT_INFO_CMD, DONE  # noqa: E402

UART = '6e400001-b5a3-f393-e0a9-e50e24dcca9e'
REPL_TX = '6e400002-b5a3-f393-e0a9-e50e24dcca9e'   # we write
REPL_RX = '6e400003-b5a3-f393-e0a9-e50e24dcca9e'   # XRP notifies/indicates
DATA_A = '92ae6088-f24d-4360-b1b1-a432a8ed36ff'
DATA_B = '92ae6088-f24d-4360-b1b1-a432a8ed36fe'


class Link:
    def __init__(self):
        self.buf = bytearray()
        self.client = None
        self.dropped_at = None

    def on_rx(self, _c, data):
        self.buf.extend(data)

    def on_disc(self, _c):
        self.dropped_at = time.time()

    async def write(self, s):
        if isinstance(s, str):
            s = s.encode()
        await self.client.write_gatt_char(REPL_TX, s, response=True)

    async def wait(self, pred, timeout, mark):
        end = time.time() + timeout
        while time.time() < end:
            if pred(bytes(self.buf[mark:])):
                return True
            await asyncio.sleep(0.01)
        return False


async def find(name, timeout=30):
    """Scan until the first advert from `name`. Returns (device, seconds)."""
    t0 = time.time()
    found = asyncio.Event()
    hit = {}

    def cb(dev, adv):
        if (adv.local_name or dev.name) == name and not found.is_set():
            hit['d'] = dev
            found.set()
    async with BleakScanner(detection_callback=cb):
        try:
            await asyncio.wait_for(found.wait(), timeout)
        except asyncio.TimeoutError:
            return None, time.time() - t0
    return hit['d'], time.time() - t0


async def gatt_connect(link, dev):
    steps = []
    t = time.time()
    link.client = BleakClient(dev, disconnected_callback=link.on_disc)
    link.dropped_at = None
    await link.client.connect()
    steps.append(('gatt.connect + discovery', time.time() - t))
    t = time.time()
    await link.client.start_notify(REPL_RX, link.on_rx)
    for u in (DATA_B, DATA_A):
        ch = link.client.services.get_characteristic(u)
        if ch and ('notify' in ch.properties or 'indicate' in ch.properties):
            await link.client.start_notify(u, lambda c, d: None)
    steps.append(('startNotifications', time.time() - t))
    mtu = link.client.mtu_size
    return steps, mtu


async def xrpweb_sequence(link):
    steps = []
    # checkPrompt: '\r', wait for '>>>', 10 idle 85 ms ticks
    t = time.time()
    m = len(link.buf)
    await link.write('\r')
    got, last, idle = False, 0, 0
    while idle < 10:
        await asyncio.sleep(0.085)
        s = bytes(link.buf[m:])
        if b'>>>' in s:
            got = True
            break
        idle = idle + 1 if len(s) == last else 0
        last = len(s)
    steps.append(('checkPrompt' + ('' if got else ' (no prompt)'), time.time() - t))
    if not got:
        t = time.time()
        m = len(link.buf)
        ok = False
        while time.time() - t < 5 and not ok:
            await link.write('\x03')
            ok = await link.wait(lambda s: b'>>> ' in s or b'raw REPL; CTRL-B to exit' in s
                                 or b'\x04>' in s, 0.3, m)
        steps.append(('stopWithCtrlC' + ('' if ok else ' FAILED'), time.time() - t))
    # readConnectInfo: getToRaw
    t = time.time()
    m = len(link.buf)
    await link.write('\r\x03\x03')
    await link.write('\r\x01')
    ok = await link.wait(lambda s: b'raw REPL; CTRL-B to exit' in s, 10, m)
    steps.append(('getToRaw' + ('' if ok else ' TIMEOUT'), time.time() - t))
    t = time.time()
    m = len(link.buf)
    for i in range(0, len(CONNECT_INFO_CMD), 250):
        await link.write(CONNECT_INFO_CMD[i:i + 250])
    await link.write('\x04')
    ok = await link.wait(lambda s: DONE.encode() in s, 20, m)
    steps.append(('connect-info command' + ('' if ok else ' TIMEOUT'), time.time() - t))
    t = time.time()
    m = len(link.buf)
    await link.write('\r\x02')
    ok = await link.wait(lambda s: b'MicroPython' in s and s.rstrip().endswith(b'>>>'), 10, m)
    steps.append(('getToNormalFromRaw' + ('' if ok else ' TIMEOUT'), time.time() - t))
    return steps


def show(title, steps, mtu=None):
    print('\n=== %s ===%s' % (title, '  (MTU %s)' % mtu if mtu else ''))
    for n, s in steps:
        print('  %-30s %6.2f s' % (n, s))
    print('  %-30s %6.2f s' % ('TOTAL', sum(s for _, s in steps)))


async def connect_and_run(link, name, pre_steps):
    dev, dt = await find(name)
    steps = pre_steps + [('scan: first advert', dt)]
    if dev is None:
        return steps + [('NOT FOUND', 0)], None
    gs, mtu = await gatt_connect(link, dev)
    steps += gs
    steps += await xrpweb_sequence(link)
    return steps, mtu


async def main():
    name = sys.argv[1] if len(sys.argv) > 1 else 'XRP-cd040'
    trials = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    link = Link()
    steps, mtu = await connect_and_run(link, name, [])
    show('first connect of this run (warm-up)', steps, mtu)
    for i in range(trials):
        # normal: disconnect, short pause, reconnect
        await link.client.disconnect()
        await asyncio.sleep(2)
        steps, mtu = await connect_and_run(link, name, [])
        show('normal reconnect #%d' % (i + 1), steps, mtu)

        # ##XRPSTOP## reboot, then connect (XRPWeb's first connect after a reset)
        t = time.time()
        link.dropped_at = None
        try:
            await link.write(b'##XRPSTOP#' + b'#')
        except Exception as e:  # the XRP may reboot before the write response
            print('  (STOP write: %r)' % e)
        while link.dropped_at is None and time.time() - t < 15:
            await asyncio.sleep(0.01)
        drop = [('STOP -> link dropped', (link.dropped_at or time.time()) - t)]
        steps, mtu = await connect_and_run(link, name, drop)
        show('after ##XRPSTOP## reboot #%d' % (i + 1), steps, mtu)
    await link.client.disconnect()


if __name__ == '__main__':
    asyncio.run(main())
