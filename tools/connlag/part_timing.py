"""Time each part of XRPWeb's connect-info command on the XRP, cold (right
after a ##XRPSTOP## reboot) vs warm (second run)."""
import sys, time
sys.path.insert(0, __file__.rsplit('/', 2)[0] + '/ctrlc')
from xrplink import Bridge
from connect_timing import FS_TREE_CMD, VERSION_INFO_CMD

def ind(s):
    return '\n'.join(('    ' + l) if l else l for l in s.split('\n'))

CMD = ("import time\nT=[('start',time.ticks_ms())]\n"
       "import gc\ngc.collect()\nT.append(('gc.collect',time.ticks_ms()))\n" +
       FS_TREE_CMD.replace('gc.collect()\n', '') + "T.append(('fs tree+statvfs',time.ticks_ms()))\n" +
       "try:\n    with open('/lib/ble/isrunning', 'r+b') as file:\n        file.write(b'\\x00')\nexcept Exception:\n    pass\n"
       "T.append(('isrunning write',time.ticks_ms()))\n" +
       VERSION_INFO_CMD + "T.append(('version info',time.ticks_ms()))\n"
       "try:\n    import json\n    with open('/lib/plugins/plugins.json') as f:\n        print('PLUGINS', json.dumps(f.read()))\n"
       "except OSError:\n    print('PLUGINS null')\nT.append(('plugins',time.ticks_ms()))\n"
       "print('TIMES', [(T[i][0], time.ticks_diff(T[i][1], T[i-1][1])) for i in range(1, len(T))], 'uptime', time.ticks_ms())\n")

def main():
  b = Bridge()
  b.select('XRP-cd040')
  for trial in range(2):
      b.reboot_xrp()
      for run in ('cold', 'warm', 'warm2'):
          b.enter_raw()
          t = time.time()
          out = b.raw_exec(CMD, timeout=30)
          dt = time.time() - t
          line = [l for l in out.splitlines() if l.startswith('TIMES')][0]
          print('%d %-5s host %.2f s, %d B out | %s' % (trial, run, dt, len(out), line))
      b.friendly_prompt()

if __name__ == '__main__':
    main()
