#include "host_link.h"

#include <USB.h>
#include <USBCDC.h>

#include "tusb.h"

#include "ble_link.h"
#include "config.h"
#include "diag.h"

// Two CDC serial ports on the native USB connector. Definition order sets the
// interface numbers: the bridge port must be first (CDC 0).
static USBCDC HostSerial(0);  // what XRPWeb opens - the "XRP"
static USBCDC DiagSerial(1);  // diagnostic console

static volatile bool s_usbMounted = false;
static bool s_dtr = false;      // bridge port line state (polled)
static bool s_diagOpen = false; // diagnostic port line state (polled)
static uint32_t s_portOpenedAt = 0;

// CDC events from the Arduino core don't say which port they came from, so
// line state is polled per interface instead.
static void usbEvent(void *, esp_event_base_t base, int32_t id, void *) {
    if (base != ARDUINO_USB_EVENTS) return;
    if (id == ARDUINO_USB_STARTED_EVENT || id == ARDUINO_USB_RESUME_EVENT) s_usbMounted = true;
    if (id == ARDUINO_USB_STOPPED_EVENT || id == ARDUINO_USB_SUSPEND_EVENT) s_usbMounted = false;
}

// Chrome's Web Serial asserts DTR on open; also treat "host sent us data" as
// open in case some host never asserts DTR.
static volatile bool s_hostSentData = false;
bool hostPortOpen() { return s_dtr || s_hostSentData; }

static bool diagPortOpen() { return tud_cdc_n_connected(1); }

void hostBegin() {
    USB.VID(BRIDGE_USB_VID);
    USB.PID(BRIDGE_USB_PID);
    USB.productName(BRIDGE_USB_PRODUCT);
    USB.manufacturerName(BRIDGE_USB_MANUFACTURER);
    USB.onEvent(usbEvent);

    // Bridge port: never let the host's DTR/RTS or 1200-baud touch reboot us.
    HostSerial.enableReboot(false);
    HostSerial.setRxBufferSize(4096);
    HostSerial.setTxTimeoutMs(20);
    HostSerial.begin(115200);

    // Diagnostic port: keeps the core's 1200-baud-touch / esptool reset so
    // firmware can be uploaded through it (see platformio.ini).
    DiagSerial.enableReboot(true);
    DiagSerial.setRxBufferSize(256);
    DiagSerial.setTxTimeoutMs(50);
    DiagSerial.begin(115200);
    diagSetUsbConsole(&DiagSerial, diagPortOpen);

    USB.begin();
    LOGI("USB: bridge port %04X:%04X \"%s\" (CDC 0) + diagnostic console (CDC 1)", BRIDGE_USB_VID,
         BRIDGE_USB_PID, BRIDGE_USB_PRODUCT);
}

Stream &hostDiagStream() { return DiagSerial; }

// ---------------------------------------------------------------------------
// XRP -> host
// ---------------------------------------------------------------------------
static void writeToHost(const uint8_t *data, size_t len, bool isXpp) {
    if (!hostPortOpen()) {
        g_stats.droppedXrpBytes += len;
        return;
    }
    size_t written = 0;
    uint32_t t0 = millis();
    while (written < len && millis() - t0 < 200) {
        size_t n = HostSerial.write(data + written, len - written);
        written += n;
        if (n == 0) vTaskDelay(1);
    }
    if (written < len) {
        g_stats.droppedXrpBytes += len - written;
        LOGW("USB host not reading: dropped %u of %u %s bytes", (unsigned)(len - written), (unsigned)len,
             isXpp ? "XPP" : "REPL");
    }
    g_stats.xrpToHostBytes += written;
}

// Data channel reassembly: the browser only ever processed complete XPP
// packets from this characteristic, so forward complete packets atomically
// (never interleaved with REPL text).
static uint8_t s_xppIn[XPP_MAX_PACKET * 2];
static size_t s_xppInLen = 0;
static uint32_t s_xppInSince = 0;

static void dropXppIn(size_t n, const char *why) {
    if (n == 0) return;
    g_stats.badXppFromXrp++;
    LOGD("data channel: discarded %u bytes (%s)", (unsigned)n, why);
    memmove(s_xppIn, s_xppIn + n, s_xppInLen - n);
    s_xppInLen -= n;
}

static void handleDataFromXrp(const uint8_t *data, size_t len) {
    if (s_xppInLen + len > sizeof(s_xppIn)) {
        dropXppIn(s_xppInLen, "reassembly overflow");
    }
    if (len > sizeof(s_xppIn)) return;
    if (s_xppInLen == 0) s_xppInSince = millis();
    memcpy(s_xppIn + s_xppInLen, data, len);
    s_xppInLen += len;

    for (;;) {
        // find start sequence
        size_t start = 0;
        while (start + 1 < s_xppInLen && !(s_xppIn[start] == XPP_START0 && s_xppIn[start + 1] == XPP_START1)) start++;
        if (start + 1 >= s_xppInLen) {
            // keep a trailing 0xAA that might start a packet
            size_t keep = (s_xppInLen && s_xppIn[s_xppInLen - 1] == XPP_START0) ? 1 : 0;
            dropXppIn(s_xppInLen - keep, "no XPP start sequence");
            break;
        }
        if (start) dropXppIn(start, "junk before XPP start");
        if (s_xppInLen < 4) break;
        size_t total = 6 + s_xppIn[3];
        if (s_xppInLen < total) break;
        if (s_xppIn[total - 2] == XPP_END0 && s_xppIn[total - 1] == XPP_END1) {
            traceBytes("XRP->USB data(XPP)", s_xppIn, total);
            writeToHost(s_xppIn, total, true);
            g_stats.xrpToHostXppPackets++;
            memmove(s_xppIn, s_xppIn + total, s_xppInLen - total);
            s_xppInLen -= total;
            s_xppInSince = millis();
        } else {
            dropXppIn(2, "bad XPP end sequence (truncated notification? check MTU)");
        }
    }
}

// ---------------------------------------------------------------------------
// STOP translation
//
// Over BLE, XRPWeb stops a running program by writing ##XRPSTOP## (the XRP
// reboots with "don't auto-run" set). Over USB it just sends Ctrl-C. Because
// XRPWeb thinks we are USB, the bridge decides when a Ctrl-C needs to become
// a STOP:
//   auto   - Ctrl-C and no REPL reaction (">>>", "raw REPL", traceback...)
//            within stopTimeoutMs -> STOP
//   always - first Ctrl-C of a burst -> STOP
//   off    - never
// ---------------------------------------------------------------------------
static bool s_stopPending = false;
static uint32_t s_stopDeadline = 0;
static uint32_t s_lastStopAt = 0;
static uint32_t s_lastCtrlCAt = 0;
static char s_replTail[48];
static size_t s_replTailLen = 0;

// "\x04>" is the raw REPL prompt after a command; without it, a Ctrl-C sent while the
// end of a traceback was still arriving got no "answer" and the XRP was rebooted.
static const char *const kPromptTokens[] = {">>>", "raw REPL", "KeyboardInterrupt", "Traceback", "\r\n>", "\x04>"};

// True while the XRP's last output ended in an idle prompt (">>> ", or the raw
// REPL's ">" after "\x04" or after the "CTRL-B to exit" banner) and the host has
// sent nothing since but CR/LF/Ctrl-C. A Ctrl-C then has nothing to interrupt,
// and in the raw REPL it is answered with silence (it just clears the line), so
// it must not arm the STOP timer - that rebooted idle XRPs.
static bool s_xrpIdleAtPrompt = false;

static bool tailEndsWith(const char *s) {
    size_t n = strlen(s);
    return s_replTailLen >= n && memcmp(s_replTail + s_replTailLen - n, s, n) == 0;
}

static void scanReplForPrompt(const uint8_t *data, size_t len) {
    for (size_t i = 0; i < len; i++) {
        if (s_replTailLen == sizeof(s_replTail) - 1) {
            memmove(s_replTail, s_replTail + 16, s_replTailLen - 16);
            s_replTailLen -= 16;
        }
        s_replTail[s_replTailLen++] = data[i] ? (char)data[i] : ' ';
        s_replTail[s_replTailLen] = 0;
        s_xrpIdleAtPrompt = tailEndsWith(">>> ") || tailEndsWith("\x04>") || tailEndsWith("CTRL-B to exit\r\n>");
        if (!s_stopPending) continue;
        for (const char *tok : kPromptTokens) {
            if (strstr(s_replTail, tok)) {
                LOGD("Ctrl-C answered by XRP (saw \"%s\") - no STOP needed",
                     (tok[0] == '\r' || tok[0] == 4) ? "raw prompt" : tok);
                s_stopPending = false;
                s_replTailLen = 0;
                break;
            }
        }
    }
}

static void onHostCtrlC() {
    uint32_t now = millis();
    bool burst = now - s_lastCtrlCAt < 1000;
    s_lastCtrlCAt = now;
    if (g_settings.stopMode == STOP_OFF || !bleLinkReady() || bleLinkRebootInProgress()) return;
    if (now - s_lastStopAt < 8000) return;  // just rebooted; let XRPWeb's retries reach the REPL
    if (s_xrpIdleAtPrompt) {
        LOGD("host sent Ctrl-C, XRP is idle at a prompt - nothing to stop");
        return;
    }
    if (g_settings.stopMode == STOP_ALWAYS) {
        if (burst && s_lastStopAt) return;
        s_lastStopAt = now;
        bleLinkSendStop("host Ctrl-C, stopmode=always");
        return;
    }
    if (!s_stopPending) {
        s_stopPending = true;
        s_stopDeadline = now + g_settings.stopTimeoutMs;
        s_replTailLen = 0;
        LOGD("host sent Ctrl-C - waiting %u ms for the REPL to respond", g_settings.stopTimeoutMs);
    }
}

static void pollStop() {
    // after a link drop the XRP may have reset and be running main.py
    if (!bleLinkReady()) s_xrpIdleAtPrompt = false;
    if (!s_stopPending) return;
    if (!bleLinkReady()) {
        s_stopPending = false;
        return;
    }
    if ((int32_t)(millis() - s_stopDeadline) >= 0) {
        s_stopPending = false;
        s_lastStopAt = millis();
        char why[64];
        snprintf(why, sizeof(why), "Ctrl-C got no REPL response in %u ms", g_settings.stopTimeoutMs);
        bleLinkSendStop(why);
    }
}

// ---------------------------------------------------------------------------
// host -> XRP demultiplexer: XPP packets go to the data characteristic,
// everything else to the REPL characteristic.
// ---------------------------------------------------------------------------
enum DemuxState { DM_NORMAL, DM_GOT_AA, DM_IN_PACKET };
static DemuxState s_dm = DM_NORMAL;
static uint8_t s_pkt[XPP_MAX_PACKET];
static size_t s_pktLen = 0;
static uint32_t s_pktStart = 0;
static uint8_t s_replOut[512];
static size_t s_replOutLen = 0;

static void flushReplOut() {
    if (s_replOutLen) {
        bleLinkQueueRepl(s_replOut, s_replOutLen);
        s_replOutLen = 0;
    }
}

static void replByteRaw(uint8_t b) {
    if (b == 0x03) onHostCtrlC();
    else if (b != '\r' && b != '\n') s_xrpIdleAtPrompt = false;  // the host asked for something
    s_replOut[s_replOutLen++] = b;
    if (s_replOutLen == sizeof(s_replOut)) flushReplOut();
}

// ---------------------------------------------------------------------------
// Keep the REPL on BLE.
//
// When XRPWeb connects over USB it runs resetTerminal(), which sends
// "os.dupterm(None)" to stop MicroPython mirroring the REPL to Bluetooth.
// Through the bridge, Bluetooth *is* the REPL, so that command would cut the
// link off and leave XRPWeb waiting forever. The bridge rewrites it to
// "os.dupterm" - a valid statement that does nothing - so XRPWeb still gets
// the normal raw-REPL "OK" and the REPL stays on BLE.
// ---------------------------------------------------------------------------
static const char kDuptermDetach[] = "os.dupterm(None)";
static const size_t kDuptermDetachLen = sizeof(kDuptermDetach) - 1;
static const size_t kDuptermKeepLen = 10;  // "os.dupterm"
static size_t s_dtMatch = 0;                // bytes of kDuptermDetach held back so far
static uint32_t s_dtHeldAt = 0;
static uint32_t s_duptermBlocked = 0;

static void flushDuptermHold() {
    for (size_t i = 0; i < s_dtMatch; i++) replByteRaw((uint8_t)kDuptermDetach[i]);
    s_dtMatch = 0;
}

static void replByte(uint8_t b) {
    if (b == (uint8_t)kDuptermDetach[s_dtMatch]) {
        if (s_dtMatch == 0) s_dtHeldAt = millis();
        if (++s_dtMatch == kDuptermDetachLen) {
            for (size_t i = 0; i < kDuptermKeepLen; i++) replByteRaw((uint8_t)kDuptermDetach[i]);
            s_dtMatch = 0;
            s_duptermBlocked++;
            LOGI("blocked XRPWeb's os.dupterm(None) (its USB \"release the BLE terminal\" step) - it would "
                 "disconnect the REPL from Bluetooth");
        }
        return;
    }
    if (s_dtMatch) {
        flushDuptermHold();
        replByte(b);  // b may start a new match
        return;
    }
    replByteRaw(b);
}

static void demuxByte(uint8_t b) {
    switch (s_dm) {
        case DM_NORMAL:
            if (b == XPP_START0) {
                s_dm = DM_GOT_AA;
                s_pktStart = millis();
            } else {
                replByte(b);
            }
            break;
        case DM_GOT_AA:
            if (b == XPP_START1) {
                s_pkt[0] = XPP_START0;
                s_pkt[1] = XPP_START1;
                s_pktLen = 2;
                s_dm = DM_IN_PACKET;
            } else {
                s_dm = DM_NORMAL;
                replByte(XPP_START0);
                demuxByte(b);
            }
            break;
        case DM_IN_PACKET:
            s_pkt[s_pktLen++] = b;
            if (s_pktLen >= 4 && s_pktLen == (size_t)(6 + s_pkt[3])) {
                s_dm = DM_NORMAL;
                if (s_pkt[s_pktLen - 2] == XPP_END0 && s_pkt[s_pktLen - 1] == XPP_END1) {
                    flushReplOut();  // preserve ordering
                    bleLinkQueueXpp(s_pkt, s_pktLen);
                } else {
                    LOGD("host sent AA 55 without a valid XPP end - treating %u bytes as REPL", (unsigned)s_pktLen);
                    for (size_t i = 0; i < s_pktLen; i++) replByte(s_pkt[i]);
                }
            }
            break;
    }
}

static void demuxTimeout() {
    if (s_dm == DM_NORMAL || millis() - s_pktStart < 100) return;
    LOGD("incomplete XPP packet from host timed out - forwarding %u bytes as REPL", (unsigned)(s_dm == DM_GOT_AA ? 1 : s_pktLen));
    if (s_dm == DM_GOT_AA) {
        replByte(XPP_START0);
    } else {
        for (size_t i = 0; i < s_pktLen; i++) replByte(s_pkt[i]);
    }
    s_dm = DM_NORMAL;
}

// ---------------------------------------------------------------------------
void hostPoll() {
    bool dtr = tud_cdc_n_connected(0);
    if (dtr != s_dtr) {
        s_dtr = dtr;
        if (dtr) {
            s_portOpenedAt = millis();
            cdc_line_coding_t coding = {};
            tud_cdc_n_get_line_coding(0, &coding);
            LOGI("host opened the bridge serial port (XRPWeb connected, %lu baud)", (unsigned long)coding.bit_rate);
            if (!bleLinkReady())
                LOGW("  ...but the BLE link is %s - XRPWeb will wait for the REPL", bleLinkStateName(bleLinkState()));
        } else {
            s_hostSentData = false;
            LOGI("host closed the bridge serial port (XRPWeb disconnected) after %lu s",
                 (unsigned long)((millis() - s_portOpenedAt) / 1000));
        }
    }
    bool diagOpen = diagPortOpen();
    if (diagOpen && !s_diagOpen) {
        s_diagOpen = true;
        consolePrintf("\r\n=== XRP BLE Bridge %s diagnostic console === type 'help' for commands, 'history' for "
                      "earlier events. BLE link: %s, diag %s\r\n",
                      BRIDGE_VERSION, bleLinkStateName(bleLinkState()), g_settings.diag ? "on" : "off");
    } else if (!diagOpen) {
        s_diagOpen = false;
    }

    // XRP -> host
    RxChunk chunk;
    for (int i = 0; i < 8 && bleLinkPopRx(chunk); i++) {
        if (chunk.channel == RX_REPL) {
            traceBytes("XRP->USB repl", chunk.data, chunk.len);
            scanReplForPrompt(chunk.data, chunk.len);
            writeToHost(chunk.data, chunk.len, false);
        } else {
            handleDataFromXrp(chunk.data, chunk.len);
        }
    }
    if (s_xppInLen && millis() - s_xppInSince > 1000) dropXppIn(s_xppInLen, "incomplete XPP packet timed out");

    // host -> XRP
    uint8_t buf[256];
    int avail = HostSerial.available();
    if (avail > 0) {
        s_hostSentData = true;
        size_t n = HostSerial.read(buf, avail > (int)sizeof(buf) ? sizeof(buf) : (size_t)avail);
        for (size_t i = 0; i < n; i++) demuxByte(buf[i]);
        flushReplOut();
    }
    demuxTimeout();
    if (s_dtMatch && millis() - s_dtHeldAt > 50) flushDuptermHold();  // partial match, nothing more came
    flushReplOut();
    pollStop();
}

void hostPrintStatus() {
    consolePrintf("USB serial   : %04X:%04X, bridge port %s, console port %s%s\r\n", BRIDGE_USB_VID, BRIDGE_USB_PID,
                  s_dtr ? "OPEN by host" : "closed", s_diagOpen ? "open" : "closed",
                  s_usbMounted ? "" : " (USB not mounted)");
    const char *modes[] = {"off", "auto", "always"};
    consolePrintf("STOP mode    : %s (timeout %u ms)\r\n", modes[g_settings.stopMode % 3], g_settings.stopTimeoutMs);
}
