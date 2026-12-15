import subprocess, time, re, sys
end = time.time() + float(sys.argv[1] if len(sys.argv) > 1 else 120)
seen = None
while time.time() < end:
    out = subprocess.run(['ioreg', '-p', 'IOUSB', '-l', '-w0'], capture_output=True, text=True).stdout
    devs = sorted(set(re.findall(r'"USB Product Name" = "([^"]+)"', out)))
    ser = subprocess.run(['sh', '-c', 'ls /dev/cu.usbmodem* 2>/dev/null'], capture_output=True, text=True).stdout.split()
    cur = (tuple(devs), tuple(ser))
    if cur != seen:
        print(time.strftime('%H:%M:%S'), 'USB devices:', devs, '| serial:', ser, flush=True)
        seen = cur
    time.sleep(0.5)
