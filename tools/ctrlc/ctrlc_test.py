#!/usr/bin/env python3
"""Ctrl-C-over-BLE test runner (see docs/ctrl-c-over-ble.md).

Each trial starts a test program in the XRP's raw REPL (wrapped in the same
try/finally + XRPLib.resetbot that XRPWeb uses), lets it run, then tries to
stop it with Ctrl-C and measures whether and how fast the XRP comes back.

  python ctrlc_test.py --xrp XRP-cd040 install          # upload xrp/ble/*.py, reboot
  python ctrlc_test.py --xrp XRP-cd040 restore          # put the original files back, reboot
  python ctrlc_test.py --xrp XRP-cd040 run --progs tight,imu --trials 10 --policy single
"""
import argparse
import json
import os
import random
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import xrplink  # noqa: E402

PROGS = {
    # pure bytecode loop
    'tight': "while True:\n    pass\n",
    # arithmetic loop, many branches
    'count': "x = 0\nwhile True:\n    x += 1\n",
    # main thread asleep most of the time
    'sleep': "import time\nwhile True:\n    time.sleep(1)\n",
    # steady printing over BLE
    'print': "import time\ni = 0\nwhile True:\n    i += 1\n    print('line', i)\n    time.sleep(0.02)\n",
    # IMU timer running, main loop reads yaw
    'imu': ("from XRPLib.defaults import *\nimport time\n"
            "while True:\n    y = imu.get_yaw()\n    time.sleep(0.05)\n"),
    # IMU timer running, main loop spins without sleeping
    'imubusy': ("from XRPLib.defaults import *\n"
                "while True:\n    y = imu.get_yaw()\n"),
    # drive: IMU-controlled turns in place (motor + encoder + IMU timers)
    'turn': ("from XRPLib.defaults import *\n"
             "while True:\n    drivetrain.turn(90, 0.5)\n    drivetrain.turn(-90, 0.5)\n"),
    # drive: straight with heading correction, back and forth
    'straight': ("from XRPLib.defaults import *\n"
                 "while True:\n    drivetrain.straight(15, 0.5)\n    drivetrain.straight(-15, 0.5)\n"),
    # the program lives in a timer callback that uses ~80% of the CPU
    'timer': ("from machine import Timer\nimport time\n"
              "def _busy(t):\n    s = time.ticks_us()\n"
              "    while time.ticks_diff(time.ticks_us(), s) < 8000:\n        pass\n"
              "_tm = Timer(-1)\n_tm.init(freq=100, callback=_busy)\n"
              "while True:\n    time.sleep(1)\n"),
    # print as fast as possible (output queues up far faster than BLE sends it)
    'flood': "while True:\n    print('x' * 60)\n",
    # waiting in input()
    'input': "x = input('type something: ')\nprint('got', x)\n",
    # same, but main thread spins too
    'timerbusy': ("from machine import Timer\nimport time\n"
                  "def _busy(t):\n    s = time.ticks_us()\n"
                  "    while time.ticks_diff(time.ticks_us(), s) < 8000:\n        pass\n"
                  "_tm = Timer(-1)\n_tm.init(freq=100, callback=_busy)\n"
                  "while True:\n    pass\n"),
}

# like XRPWeb's main.py: always stop the motors etc. afterwards
# XRP-8ae2d's XRPLib (2026.08.2) has a defaults.py that imports XRPLib.buzzer but
# no buzzer.py; give it an in-memory stand-in (nothing on the robot is changed).
BUZZER_STUB = ("import sys\n"
               "try:\n    import XRPLib.buzzer\nexcept ImportError:\n"
               "    class _BuzzerModule:\n        class Buzzer:\n            @staticmethod\n"
               "            def get_default_buzzer():\n                return None\n"
               "    sys.modules['XRPLib.buzzer'] = _BuzzerModule\n")

# finally starts with Ctrl-C off, like XRPWeb's main.py (FranksDev, 2026-11-28),
# and records that it got to the end (_fin_done, read back after the stop)
WRAP = (BUZZER_STUB + "_fin_done = 0\ntry:\n    exec(%r)\nfinally:\n"
        "    import micropython\n    micropython.kbd_intr(-1)\n    import sys\n"
        "    if 'XRPLib.resetbot' in sys.modules:\n        del sys.modules['XRPLib.resetbot']\n"
        "    import XRPLib.resetbot\n    _fin_done = 1\n")

RESET_HARD = ("import sys\nif 'XRPLib.resetbot' in sys.modules:\n   del sys.modules['XRPLib.resetbot']\n"
              "from XRPLib.resetbot import reset_hard, reset_motors\nreset_motors()\nreset_hard()\n")

CLEANUP = ("try:\n    _tm.deinit()\nexcept Exception:\n    pass\n")

# per-trial tuning counters (then reset): longest retry run, cap hits, furthest
# Ctrl-C, biggest output backlog, back-pressure waits/timeouts
TUNE = ("import sys\nm = sys.modules.get('ble.blerepl')\nu = m.uart; st = m.stream\n"
        "print(getattr(u, 'max_retry_run', -1), getattr(u, 'cap_hits', -1), getattr(u, 'max_prefix', -1), "
        "getattr(st, 'max_backlog', -1), getattr(st, 'bp_waits', -1), getattr(st, 'bp_timeouts', -1), getattr(st, 'fast_writes', -1))\n"
        "try:\n    u.max_retry_run = 0; u.cap_hits = 0; u.max_prefix = -1\n"
        "    st.max_backlog = 0; st.bp_waits = 0; st.bp_timeouts = 0; st.fast_writes = 0\nexcept AttributeError:\n    pass\n")

# encoder counts moved in the 0.3 s after the stop (-1 = motors never used)
MOTORCHK = ("import sys, time\n"
            "if 'XRPLib.defaults' in sys.modules:\n"
            "    from XRPLib.defaults import left_motor, right_motor\n"
            "    a = left_motor.get_position_counts(); b = right_motor.get_position_counts()\n"
            "    time.sleep(0.3)\n"
            "    print(abs(left_motor.get_position_counts() - a) + abs(right_motor.get_position_counts() - b))\n"
            "else:\n    print(-1)\n")

STATS = ("import sys\nm = sys.modules.get('ble.blerepl')\n"
         "u = m.uart if m else None\n"
         "st = getattr(m, 'stream', None)\n"
         "print(getattr(u, 'kicks', -1), getattr(u, 'rearms', -1), getattr(u, 'kick_active', None), "
         "getattr(st, 'dropped', -1), getattr(st, 'indicate_errors', -1))")


def install(b, files, xrp):
    # start from a fresh heap (the RP2040 ran out of memory mid-install once)
    b.friendly_prompt()
    b.reboot_xrp()
    b.select(xrp)
    b.enter_raw()
    for f in files:
        print('upload', f)
        b.upload(os.path.join(ROOT, f[0]), f[1])
    b.friendly_prompt()
    print('reboot', b.reboot_xrp())
    return b.select(xrp)


def stop_program(b, policy, timeout):
    """Send Ctrl-C per policy. Returns (ok, seconds, ctrl_c_sent, text)."""
    m = b.repl.mark()
    t0 = time.time()
    sent = 0
    next_send = t0

    def done(t):
        return t.count(b'\x04') >= 2 and t.rstrip().endswith(b'>')

    if policy == 'webble':
        return stop_webble(b, timeout, m, t0)
    while time.time() - t0 < timeout:
        if time.time() >= next_send and (sent == 0 or policy != 'single'):
            b.repl.write(b'\x03' if policy != 'xrpweb' else (b'\r\x03' if sent == 0 else b'\r\x03\x03'))
            sent += 1
            next_send = time.time() + (0.1 if policy == 'repeat' else 0.25)
        t = b.repl.since(m)
        if done(t):
            return True, time.time() - t0, sent, t
        time.sleep(0.005)
    return False, time.time() - t0, sent, b.repl.since(m)


def stop_webble(b, timeout, m, t0):
    """What XRPWeb's STOP button sent over Web Bluetooth in v1 (FranksDev, 2026-11-28):
    stopProgram() -> checkPrompt() sends '\\r' and waits ~0.85 s, while goCommand
    goes on to getToRaw() ('\\r^C^C', '\\r^A'); then BluetoothConnection.
    stopWithCtrlC() sends '\\r^C' every 300 ms until it sees a prompt, for up to
    5 s (then XRPWeb would send ##XRPSTOP##)."""
    markers = (b'>>> ', b'raw REPL; CTRL-B to exit', b'\x04>')
    # v2: STOP goes straight to stopWithCtrlC() ('\x03' every 300 ms) and
    # goCommand waits for it, so no '\r' and no getToRaw '^C^C' meanwhile
    sent, next_send = 0, t0
    while time.time() - t0 < timeout:
        if time.time() >= next_send:
            b.repl.write(b'\x03')
            sent += 1
            next_send = time.time() + 0.3
        t = b.repl.since(m)
        if any(k in t for k in markers):
            return True, time.time() - t0, sent, t
        time.sleep(0.005)
    return False, time.time() - t0, sent, b.repl.since(m)


def run_trial(b, prog, policy, run_s, timeout):
    code = WRAP % PROGS[prog]
    cm = b.con.mark()
    m = b.repl.mark()
    b.repl.write(code.encode() + b'\x04')
    ok, t = b.repl.wait(lambda t: b'OK' in t, 5, m)
    if not ok:
        return {'prog': prog, 'error': 'program did not start', 'tail': t[-200:].decode('latin1')}
    time.sleep(run_s)
    early = b.repl.since(m)
    if early.count(b'\x04') >= 2:
        return {'prog': prog, 'error': 'program ended by itself', 'tail': early[-300:].decode('latin1')}
    ok, secs, sent, text = stop_program(b, policy, timeout)
    fin = None
    if policy == 'webble' and ok:
        # v2: after a clean Ctrl-C stop XRPWeb's goCommand only gets back to the
        # raw REPL (getToRaw); no reset_hard(). The program's finally did it.
        time.sleep(0.1)
        b.enter_raw()
        try:
            fin = b.raw_exec('print(_fin_done)', 5).strip() == '1'
        except Exception:  # noqa: BLE001
            fin = False
    res = {'prog': prog, 'policy': policy, 'ok': ok, 'secs': round(secs, 3), 'ctrl_c': sent, 'fin': fin,
           'kbd': b'KeyboardInterrupt' in text,
           'eaten': text.count(b'KeyboardInterrupt') - 1 if b'KeyboardInterrupt' in text else 0}
    if not ok:
        res['tail'] = text[-300:].decode('latin1')
    # is the REPL healthy? (and clean up timer programs)
    try:
        b.raw_exec(CLEANUP, 5)
        res['motor_counts_after'] = int(b.raw_exec(MOTORCHK, 5).strip())
        res['stats'] = b.raw_exec(STATS, 5).strip()
        res['tune'] = b.raw_exec(TUNE, 5).strip()
        # healthy = the REPL answers, and the answers are not mixed with old output
        clean = re.fullmatch(r'-?\d+ -?\d+ (True|False|None) -?\d+ -?\d+', res['stats']) is not None
        res['healthy'] = clean and b.raw_exec('print(6*7)', 5) == '42\r\n'
    except Exception as e:  # noqa: BLE001
        res['healthy'] = False
        res['health_err'] = str(e)[:200]
    # an XRP reset during the trial (brownout: low batteries + motors) is not a Ctrl-C failure
    con = b.con.since(cm)
    if b'UNEXPECTED DISCONNECT' in con:
        res['xrp_reset'] = True
    if b'STOP sent' in con:
        res['bridge_stop'] = True   # the bridge fell back to ##XRPSTOP## (reboot)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--xrp', required=True)
    ap.add_argument('cmd', choices=['install', 'restore', 'run', 'stats'])
    ap.add_argument('--progs', default='tight,imu')
    ap.add_argument('--trials', type=int, default=5)
    ap.add_argument('--policy', default='single', choices=['single', 'repeat', 'xrpweb', 'webble'])
    ap.add_argument('--run', type=float, default=0, help='seconds to let the program run (0 = random 1-3 s)')
    ap.add_argument('--timeout', type=float, default=4.0)
    ap.add_argument('--label', default='')
    ap.add_argument('--stopmode', default='off', choices=['off', 'auto'],
                    help="bridge STOP translation: off = Ctrl-C only; auto = bridge reboots the XRP "
                         "if Ctrl-C gets no answer in 1.5 s (the XRPWeb default)")
    args = ap.parse_args()

    b = xrplink.Bridge()
    b.console('stopmode ' + args.stopmode)
    if not b.select(args.xrp):
        sys.exit('could not connect to ' + args.xrp)
    if not b.enter_raw():
        print('no raw REPL; trying a reboot')
        b.reboot_xrp()
        b.select(args.xrp)
        if not b.enter_raw():
            sys.exit('no raw REPL')

    tag = '2350' if '2350' in b.raw_exec('import sys\nprint(sys.implementation._machine)') else '2040'
    if args.cmd == 'install':
        # keep this robot's original files for `restore` (only the first time)
        for f in ('ble_uart_peripheral.py', 'blerepl.py'):
            dst = os.path.join(ROOT, 'xrp', 'orig', '%s_%s' % (tag, f))
            if not os.path.exists(dst):
                data = b.download('/lib/ble/' + f)
                if b'dupterm_notify' in data:
                    sys.exit('/lib/ble/%s on the XRP is already the new version; not saving it as original' % f)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                open(dst, 'wb').write(data)
                print('saved original', dst)
        install(b, [('xrp/ble/ble_uart_peripheral.py', '/lib/ble/ble_uart_peripheral.py'),
                    ('xrp/ble/blerepl.py', '/lib/ble/blerepl.py')], args.xrp)
        b.enter_raw()
        print('stats after install:', b.raw_exec(STATS))
        return
    if args.cmd == 'restore':
        install(b, [('xrp/orig/%s_ble_uart_peripheral.py' % tag, '/lib/ble/ble_uart_peripheral.py'),
                    ('xrp/orig/%s_blerepl.py' % tag, '/lib/ble/blerepl.py')], args.xrp)
        return
    if args.cmd == 'stats':
        print(b.raw_exec(STATS))
        return

    os.makedirs(os.path.join(HERE, 'results'), exist_ok=True)
    log = open(os.path.join(HERE, 'results', 'trials.jsonl'), 'a')
    summary = {}
    for n in range(args.trials):
        for prog in args.progs.split(','):
            run_s = args.run or random.uniform(1, 3)
            r = run_trial(b, prog, args.policy, run_s, args.timeout)
            r.update({'xrp': args.xrp, 'label': args.label, 'time': time.strftime('%Y-%m-%d %H:%M:%S'),
                      'run_s': round(run_s, 2)})
            log.write(json.dumps(r) + '\n')
            log.flush()
            print(json.dumps(r), flush=True)
            s = summary.setdefault(prog, [0, 0, [], 0, 0])
            if r.get('xrp_reset'):
                print('XRP reset itself during this trial (brownout?) - not counted', flush=True)
                b.select(args.xrp)
                b.enter_raw()
                continue
            s[1] += 1
            if r.get('ok') and r.get('healthy'):
                s[0] += 1
                s[2].append(r['secs'])
            if r.get('fin') is False:
                s[3] += 1
            if r.get('motor_counts_after', 0) > 0:
                s[4] += 1
            if not r.get('healthy', True) or 'error' in r:
                print('recovering with a reboot', flush=True)
                b.reboot_xrp()
                b.select(args.xrp)
                b.enter_raw()
    print('\nsummary (%s, policy %s):' % (args.xrp, args.policy))
    for prog, (good, total, secs, nofin, moving) in summary.items():
        print('  %-10s %2d/%2d stopped   %-28s finally cut short %d, motors moving %d' % (prog, good, total,
              ('median %.2f s, max %.2f s' % (sorted(secs)[len(secs) // 2], max(secs))) if secs else '',
              nofin, moving))
    b.friendly_prompt()


if __name__ == '__main__':
    main()
