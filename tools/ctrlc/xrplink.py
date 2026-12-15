"""Talk to an XRP through the ESP32-S3 BLE bridge.

Bridge port  (…1): the XRP's REPL, exactly as XRPWeb sees it.
Console port (…3): the bridge's diagnostic console (target, stop, stopmode…).

Used by the Ctrl-C-over-BLE experiments (see docs/ctrl-c-over-ble.md).
"""
import binascii
import glob
import threading
import time

import serial


def find_ports():
    ports = sorted(glob.glob('/dev/cu.usbmodem*'))
    bridge = [p for p in ports if p.endswith('1') and p[:-1] + '3' in ports]
    if not bridge:
        raise SystemExit('bridge not found (need /dev/cu.usbmodem…1 and …3)')
    return bridge[0], bridge[0][:-1] + '3'


def strip_xpp(buf):
    """Drop XPP data packets (AA 55 type len payload 55 AA) from the stream."""
    out = bytearray()
    i, n = 0, len(buf)
    while i < n:
        if buf[i] == 0xAA and i + 3 < n and buf[i + 1] == 0x55:
            end = i + 6 + buf[i + 3]
            if end <= n and buf[end - 2] == 0x55 and buf[end - 1] == 0xAA:
                i = end
                continue
        out.append(buf[i])
        i += 1
    return bytes(out)


class Port:
    """Serial port with a background reader that keeps every byte received."""

    def __init__(self, path):
        self.ser = serial.Serial(path, 115200, timeout=0.05)
        self.ser.dtr = True
        self.ser.rts = True
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.log = None  # optional file object; raw bytes are appended
        self._stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self._stop:
            try:
                d = self.ser.read(4096)
            except serial.SerialException:
                time.sleep(0.5)
                continue
            if d:
                with self.lock:
                    self.buf.extend(d)
                if self.log:
                    self.log.write(d)
                    self.log.flush()

    def mark(self):
        with self.lock:
            return len(self.buf)

    def since(self, mark):
        with self.lock:
            return strip_xpp(bytes(self.buf[mark:]))

    def write(self, data):
        if isinstance(data, str):
            data = data.encode()
        self.ser.write(data)
        self.ser.flush()

    def wait(self, pred, timeout, mark):
        """Wait until pred(text_since_mark) is true. Returns (ok, text)."""
        end = time.time() + timeout
        while True:
            t = self.since(mark)
            if pred(t):
                return True, t
            if time.time() > end:
                return False, t
            time.sleep(0.01)

    def close(self):
        self._stop = True
        self.ser.close()


class Bridge:
    def __init__(self, repl_path=None, console_path=None):
        if not repl_path:
            repl_path, console_path = find_ports()
        self.con = Port(console_path)
        self.repl = Port(repl_path)

    # ---- bridge console -------------------------------------------------
    def console(self, cmd, wait=0.6):
        m = self.con.mark()
        self.con.write(cmd + '\r')
        time.sleep(wait)
        return self.con.since(m).decode('utf-8', 'replace')

    def wait_connected(self, timeout=30):
        m = self.con.mark()
        end = time.time() + timeout
        while time.time() < end:
            if 'BLE link     : CONNECTED' in self.console('status', 0.5):
                return True
            time.sleep(0.5)
        return False

    def connected_to(self):
        for line in self.console('status', 0.6).splitlines():
            if line.startswith('Connected to'):
                return line.split(':', 1)[1].strip().split()[0]
        return None

    def select(self, name, timeout=40):
        """Make the bridge talk to XRP `name`."""
        if self.connected_to() == name:
            return True
        self.console('target ' + name)
        self.console('disconnect', 1.0)
        self.console('connect', 0.5)
        end = time.time() + timeout
        while time.time() < end:
            if self.connected_to() == name:
                time.sleep(1.0)
                return True
            time.sleep(1.0)
        return False

    def reboot_xrp(self, timeout=30):
        """Reboot the XRP with ##XRPSTOP## (bridge `stop`) and wait for the link."""
        m = self.con.mark()
        self.con.write('stop\r')
        ok, _ = self.con.wait(lambda t: b'STOP/reboot cycle complete' in t or b'CONNECTED to' in t,
                              timeout, m)
        time.sleep(1.5)
        return ok

    # ---- REPL ----------------------------------------------------------
    def friendly_prompt(self, timeout=3):
        m = self.repl.mark()
        self.repl.write('\r\x02')
        ok, _ = self.repl.wait(lambda t: t.rstrip().endswith(b'>>>'), timeout, m)
        return ok

    def enter_raw(self, timeout=6):
        m = self.repl.mark()
        self.repl.write('\r\x03\x03')
        time.sleep(0.3)
        self.repl.write('\r\x01')
        ok, _ = self.repl.wait(lambda t: b'raw REPL; CTRL-B to exit\r\n>' in t, timeout, m)
        time.sleep(0.1)
        return ok

    def raw_exec(self, code, timeout=15, check=True):
        """Run code in the raw REPL, return stdout. Raises on XRP error."""
        m = self.repl.mark()
        self.repl.write(code.encode() + b'\x04')
        ok, t = self.repl.wait(lambda t: t.count(b'\x04') >= 2 and t.endswith(b'>'), timeout, m)
        if not ok:
            raise TimeoutError('raw_exec timeout; got %r' % t[-300:])
        i = t.find(b'OK')
        body = t[i + 2:] if i >= 0 else t
        out, err = (body.split(b'\x04') + [b''])[:2]
        if check and err.strip():
            raise RuntimeError('XRP error: ' + err.decode('utf-8', 'replace').strip())
        return out.decode('utf-8', 'replace')

    def upload(self, local, remote):
        data = open(local, 'rb').read()
        self.raw_exec('f=open(%r,"wb")' % remote)
        for i in range(0, len(data), 300):
            self.raw_exec('f.write(%r)' % data[i:i + 300])
        self.raw_exec('f.close()')
        # CRC in 512-byte pieces: reading the whole file at once can raise
        # MemoryError on an RP2040 with a fragmented heap
        crc = self.raw_exec('import binascii\nc = 0\nf = open(%r, "rb")\nwhile True:\n'
                            '    d = f.read(512)\n    if not d:\n        break\n'
                            '    c = binascii.crc32(d, c)\nf.close()\nprint(c)' % remote).strip()
        if int(crc) & 0xFFFFFFFF != binascii.crc32(data) & 0xFFFFFFFF:
            raise RuntimeError('upload CRC mismatch for ' + remote)

    def download(self, remote):
        size = int(self.raw_exec('import os\nprint(os.stat(%r)[6])' % remote).strip())
        parts, CH = [], 400
        for off in range(0, size, CH):
            for _ in range(6):
                out = self.raw_exec("import binascii\nf=open(%r,'rb');f.seek(%d);d=f.read(%d);f.close()\n"
                                    "print(binascii.hexlify(d).decode());print(binascii.crc32(d))"
                                    % (remote, off, CH)).strip().splitlines()
                try:
                    raw = binascii.unhexlify(out[0].strip())
                    if binascii.crc32(raw) & 0xFFFFFFFF == int(out[1]) & 0xFFFFFFFF:
                        parts.append(raw)
                        break
                except (ValueError, IndexError, binascii.Error):
                    pass
            else:
                raise RuntimeError('download failed at %d' % off)
        return b''.join(parts)
