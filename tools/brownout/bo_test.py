# XRP brownout test - runs ON THE XRP (MicroPython).
#
# Question: when the battery sags, does the Bluetooth radio drop out while the
# RP2040 keeps running?
#
# - Samples battery voltage every 20 ms, summarises once a second.
# - Logs every line to flash (/bo_log.csv), opened/closed per line so it
#   survives a reset or brown-out, and prints it to the REPL (which reaches
#   the ESP32 bridge while BLE is up).
# - Loads the battery with motor bursts (spin in place) of increasing effort.
# - Watches the XRP's own view of the BLE link (blerepl's connection set).
#   On a drop: motors off, keep logging, wait for the link to come back; if it
#   doesn't, try re-initialising the BLE stack and log what happens.
# - Stops by itself after MAX_EVENTS drops or MAX_RUN_S seconds.
#
# Line format (CSV):
#   BO,<boot>,<t_ms>,<kind>,<v_now>,<v_min>,<v_max>,<effort>,<conns>,<event#>,<txq>,<note>
#   txq = bytes of REPL output waiting for the radio to acknowledge. It only
#   drains when the radio answers, so it growing while conns=1 means the
#   radio has stopped responding even though the XRP still thinks it's linked.
#   kind: S = 1 s summary, E = event, V = voltage sample dump (pre-event history)

import time, sys, gc, machine
import bluetooth
# Not XRPLib.defaults: on some robots it imports modules that aren't installed.
from XRPLib.board import Board
from XRPLib.differential_drive import DifferentialDrive
board = Board.get_default_board()
drivetrain = DifferentialDrive.get_default_differential_drive()

LOG = '/bo_log.csv'
MAX_EVENTS = 3
MAX_RUN_S = 20 * 60
ON_MS, OFF_MS = 4000, 3000          # motor burst / rest
EFFORT_START, EFFORT_STEP = 0.6, 0.1
WAIT_RECONNECT_S = 40               # before trying a BLE re-init
WAIT_AFTER_REINIT_S = 40
V_FLOOR = 0.0                       # stop loading below this (0 = never; motors stop on a BLE failure)
LOAD_MODE = 'reverse'               # 'spin' = steady spin; 'reverse' = flip direction every REVERSE_MS
REVERSE_MS = 150
HB_MS = 100                         # fast heartbeat while the motors run (0 = off):
                                    # 'BH,<boot>,<t_ms>,<v>' to flash and BLE. The last
                                    # heartbeat in flash vs the last one received over BLE
                                    # shows how long the CPU outlives the radio.
HB_TAIL_MS = 2000                   # keep the heartbeat going this long after a burst                    # reversal current spikes sag the battery far more than steady running

# Per-run overrides written by the Mac runner (--cfg), e.g. LOAD_MODE='spin'
try:
    exec(open('/bo_cfg.py').read())
except OSError:
    pass

boot = time.ticks_ms() & 0xFFFF     # identifies this run in the log
t0 = time.ticks_ms()
br = sys.modules.get('ble.blerepl')

# Grab blerepl's dupterm stream (detaching returns it; re-attach immediately)
import os
_stream = os.dupterm(None, 0)
os.dupterm(_stream, 0)
TXQ_STALL = 3000                    # bytes backlog => radio not acknowledging
TXQ_DROP = 8000                     # clear backlog above this to protect RAM

hist = []                           # (t_ms, v) for the last ~3 s
HIST_LEN = 150


def now():
    return time.ticks_diff(time.ticks_ms(), t0)


def conns():
    try:
        return len(br.uart._connections)
    except Exception:
        return -1


def txq():
    try:
        return len(_stream._tx_buf) - _stream._tx_buf_index
    except Exception:
        return -1


def emit(kind, v, vmin, vmax, effort, c, ev, note=''):
    line = 'BO,%d,%d,%s,%.3f,%.3f,%.3f,%.2f,%d,%d,%d,%s' % (boot, now(), kind, v, vmin, vmax, effort, c, ev, txq(), note)
    try:
        with open(LOG, 'a') as f:
            f.write(line + '\n')
    except Exception as e:
        print('BO_LOGERR', e)
    print(line)


def heartbeat(v):
    line = 'BH,%d,%d,%.3f' % (boot, now(), v)
    try:
        with open(LOG, 'a') as f:
            f.write(line + '\n')
    except Exception:
        pass
    print(line)


def dump_history(ev):
    with open(LOG, 'a') as f:
        for t, v in hist:
            f.write('BO,%d,%d,V,%.3f,,,,,%d,,\n' % (boot, t, v, ev))


_dir = 1


def motors(e):
    drivetrain.set_effort(e * _dir, -e * _dir)    # spin in place


def ble_reinit():
    # Restart the BLE stack and the REPL-over-BLE service the way boot does.
    b = bluetooth.BLE()
    b.active(False)
    time.sleep_ms(500)
    br.background_task()            # BLE().active(True), register NUS, advertise, dupterm
    return True


ISRUNNING = '/lib/ble/isrunning'


def set_isrunning(b):
    # 1 = main.py skips the saved program on the next boot (what STOP uses), so
    # after an unplanned reset the REPL is free and the runner can ask why.
    try:
        with open(ISRUNNING, 'r+b') as f:
            f.write(b)
    except Exception:
        pass


def reset_regs():
    # RP2040: VREG_AND_CHIP_RESET.CHIP_RESET (HAD_POR bit 8 = power-on/brown-out,
    # HAD_RUN bit 16 = RUN pin, HAD_PSM_RESTART bit 20 = debugger) and
    # WATCHDOG.REASON (bit 0 timer, bit 1 force = machine.reset()).
    # RP2350: POWMAN.CHIP_RESET (HAD_POR bit 16, HAD_BOR bit 17 = brown-out,
    # HAD_RUN_LOW bit 18, HAD_GLITCH_DETECT bit 26, watchdog bits 22-24, 28) and
    # WATCHDOG.REASON at 0x400d8008.
    try:
        if 'RP2350' in sys.implementation._machine:
            return machine.mem32[0x4010002c], machine.mem32[0x400d8008]
        return machine.mem32[0x40064008], machine.mem32[0x40058008]
    except Exception:
        return -1, -1


def main():
    global _dir
    chip, wd = reset_regs()
    set_isrunning(b'\x01')
    try:
        with open(LOG, 'a') as f:
            f.write('BO,%d,0,E,,,,,,0,,START reset_cause=%d chip_reset=0x%x wd_reason=0x%x uptime_ms=%d freq=%d\n'
                    % (boot, machine.reset_cause(), chip, wd, time.ticks_ms(), machine.freq()))
    except Exception:
        pass
    print('BO_START', boot)
    effort = EFFORT_START
    events = 0
    phase_on = True
    phase_until = now() + ON_MS
    last_sum = now()
    vmin, vmax, vlast = 99.0, 0.0, 0.0
    prev_c = conns()
    state = 'load'                   # load | wait | reinit_wait
    state_since = now()
    cur_effort = 0.0
    last_rev = 0
    last_hb = 0
    hb_until = 0
    motors(0)
    emit('E', board.get_battery_voltage(), 0, 0, 0, conns(), 0, 'CONFIG load=%s rev_ms=%d on=%d off=%d floor=%.1f' % (LOAD_MODE, REVERSE_MS, ON_MS, OFF_MS, V_FLOOR))

    while True:
        t = now()
        v = board.get_battery_voltage()
        vlast = v
        vmin = min(vmin, v)
        vmax = max(vmax, v)
        hist.append((t, v))
        if len(hist) > HIST_LEN:
            hist.pop(0)

        c = conns()
        q = txq()
        if c > 0 and q > TXQ_STALL and state == 'load':
            # XRP still thinks it's connected but the radio stopped acking
            events += 1
            motors(0)
            cur_effort = 0.0
            emit('E', v, vmin, vmax, 0, c, events, 'BLE_STALL txq=%d' % q)
            dump_history(events)
            state, state_since = 'wait', t
        if q > TXQ_DROP:
            _stream._tx_buf = bytearray()
            _stream._tx_buf_index = 0
        if c != prev_c:
            if prev_c > 0 and c == 0:
                events += 1
                motors(0)
                cur_effort = 0.0
                emit('E', v, vmin, vmax, cur_effort, c, events, 'BLE_LOST')
                dump_history(events)
                state, state_since = 'wait', t
            elif prev_c == 0 and c > 0:
                emit('E', v, vmin, vmax, cur_effort, c, events, 'BLE_BACK after %d ms' % (t - state_since))
                if state != 'load':
                    state, state_since = 'load', t
                    phase_on, phase_until = False, t + OFF_MS
            prev_c = c

        if state == 'load' and LOAD_MODE == 'reverse' and cur_effort > 0 and t - last_rev >= REVERSE_MS:
            _dir = -_dir
            motors(cur_effort)
            last_rev = t
        if state == 'load':
            if v < V_FLOOR:
                motors(0)
                cur_effort = 0.0
            elif time.ticks_diff(t, phase_until) >= 0:
                phase_on = not phase_on
                if phase_on:
                    cur_effort = min(1.0, effort)
                    effort += EFFORT_STEP
                    motors(cur_effort)
                    phase_until = t + ON_MS
                else:
                    motors(0)
                    cur_effort = 0.0
                    phase_until = t + OFF_MS
        elif state != 'load' and c > 0 and q < 200 and t - state_since > 3000:
            emit('E', v, vmin, vmax, 0, c, events, 'BLE_FLOWING after %d ms' % (t - state_since))
            state, state_since = 'load', t
            phase_on, phase_until = False, t + OFF_MS
        elif state == 'wait' and t - state_since > WAIT_RECONNECT_S * 1000:
            emit('E', v, vmin, vmax, 0, c, events, 'REINIT_TRY')
            try:
                ble_reinit()
                emit('E', v, vmin, vmax, 0, conns(), events, 'REINIT_OK')
            except Exception as e:
                emit('E', v, vmin, vmax, 0, conns(), events, 'REINIT_FAIL %s' % e)
            state, state_since = 'reinit_wait', now()
        elif state == 'reinit_wait' and t - state_since > WAIT_AFTER_REINIT_S * 1000:
            emit('E', v, vmin, vmax, 0, c, events, 'NO_RECONNECT_AFTER_REINIT')
            state, state_since = 'load', now()   # keep going; next drop is the next event

        if cur_effort > 0:
            hb_until = t + HB_TAIL_MS
        if HB_MS and t < hb_until and t - last_hb >= HB_MS:
            heartbeat(v)
            last_hb = t

        if t - last_sum >= 1000:
            emit('S', vlast, vmin, vmax, cur_effort, c, events, state)
            vmin, vmax = 99.0, 0.0
            last_sum = t
            gc.collect()

        if (events >= MAX_EVENTS and state == 'load') or t > MAX_RUN_S * 1000:
            break
        time.sleep_ms(20)

    motors(0)
    set_isrunning(b'\x00')
    emit('E', vlast, vlast, vlast, 0, conns(), events, 'DONE')
    print('BO_DONE')


try:
    main()
finally:
    try:
        motors(0)
    except Exception:
        pass
