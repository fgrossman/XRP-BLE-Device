#include "diag.h"

#include <Preferences.h>
#include <stdarg.h>

#include "config.h"

Settings g_settings;
Stats g_stats;

static SemaphoreHandle_t s_logMutex;
static Print *s_usbOut = nullptr;
static bool (*s_usbOpen)() = nullptr;

void diagSetUsbConsole(Print *out, bool (*isOpen)()) {
    s_usbOut = out;
    s_usbOpen = isOpen;
}

// Write to every console: UART0 and (if a terminal has it open) the USB
// diagnostic port. Caller holds s_logMutex.
static void outWrite(const char *s, size_t n) {
    Serial.write((const uint8_t *)s, n);
    if (s_usbOut && s_usbOpen && s_usbOpen()) s_usbOut->write((const uint8_t *)s, n);
}

// Format and write to all consoles. Short output uses a stack buffer; longer
// output (e.g. the help text) is formatted into a heap buffer so nothing is
// truncated.
static void voutPrintf(const char *fmt, va_list ap) {
    char buf[320];
    va_list ap2;
    va_copy(ap2, ap);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    if (n < 0) {
        va_end(ap2);
        return;
    }
    if ((size_t)n < sizeof(buf)) {
        outWrite(buf, n);
    } else {
        char *big = (char *)malloc(n + 1);
        if (big) {
            vsnprintf(big, n + 1, fmt, ap2);
            outWrite(big, n);
            free(big);
        } else {
            outWrite(buf, sizeof(buf) - 1);  // out of memory: truncated beats nothing
        }
    }
    va_end(ap2);
}

static void outPrintf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void outPrintf(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    voutPrintf(fmt, ap);
    va_end(ap);
}
static Preferences s_prefs;

// ---------------------------------------------------------------------------
// History ring: keeps recent events even when diagnostic mode is off, so you
// can turn diag on *after* a failure and still see what happened.
// ---------------------------------------------------------------------------
#define HISTORY_ENTRIES 128
#define HISTORY_LEN 168
struct HistoryEntry {
    uint32_t ms;
    uint8_t level;
    char text[HISTORY_LEN];
};
static HistoryEntry s_history[HISTORY_ENTRIES];
static size_t s_historyHead = 0;
static size_t s_historyCount = 0;

static const char *levelTag(uint8_t level) {
    switch (level) {
        case LOG_ERROR: return "ERR ";
        case LOG_WARN: return "WARN";
        case LOG_INFO: return "INFO";
        case LOG_DEBUG: return "DIAG";
        default: return "TRC ";
    }
}

static void formatTime(uint32_t ms, char *out, size_t n) {
    uint32_t s = ms / 1000;
    snprintf(out, n, "%02lu:%02lu:%02lu.%03lu", (unsigned long)(s / 3600), (unsigned long)((s / 60) % 60),
             (unsigned long)(s % 60), (unsigned long)(ms % 1000));
}

void diagBegin() {
    s_logMutex = xSemaphoreCreateRecursiveMutex();
    Serial.begin(DIAG_BAUD);
    statsReset();
}

bool logEnabled(LogLevel level) {
    if (level <= LOG_INFO) return true;
    if (level == LOG_DEBUG) return g_settings.diag || g_settings.trace;
    return g_settings.trace;
}

static void vlog(LogLevel level, bool keep, const char *fmt, va_list ap) {
    bool print = logEnabled(level);
    keep = keep && level <= LOG_DEBUG;
    if (!print && !keep) return;

    char text[HISTORY_LEN];
    vsnprintf(text, sizeof(text), fmt, ap);
    uint32_t now = millis();

    xSemaphoreTakeRecursive(s_logMutex, portMAX_DELAY);
    if (keep) {
        HistoryEntry &e = s_history[s_historyHead];
        e.ms = now;
        e.level = level;
        strlcpy(e.text, text, sizeof(e.text));
        s_historyHead = (s_historyHead + 1) % HISTORY_ENTRIES;
        if (s_historyCount < HISTORY_ENTRIES) s_historyCount++;
    }
    if (print) {
        char ts[20];
        formatTime(now, ts, sizeof(ts));
        outPrintf("[%s] %s %s\r\n", ts, levelTag(level), text);
    }
    xSemaphoreGiveRecursive(s_logMutex);
}

void logf(LogLevel level, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vlog(level, true, fmt, ap);
    va_end(ap);
}

void logfNoHistory(LogLevel level, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vlog(level, false, fmt, ap);
    va_end(ap);
}

void consolePrintf(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    xSemaphoreTakeRecursive(s_logMutex, portMAX_DELAY);
    voutPrintf(fmt, ap);
    xSemaphoreGiveRecursive(s_logMutex);
    va_end(ap);
}

void traceBytes(const char *tag, const uint8_t *data, size_t len) {
    if (!g_settings.trace) return;
    xSemaphoreTakeRecursive(s_logMutex, portMAX_DELAY);
    char ts[20];
    formatTime(millis(), ts, sizeof(ts));
    outPrintf("[%s] TRC  %s %u bytes\r\n", ts, tag, (unsigned)len);
    for (size_t off = 0; off < len; off += 16) {
        char hex[16 * 3 + 1];
        char asc[17];
        size_t n = len - off < 16 ? len - off : 16;
        for (size_t i = 0; i < 16; i++) {
            if (i < n) {
                snprintf(&hex[i * 3], 4, "%02X ", data[off + i]);
                uint8_t c = data[off + i];
                asc[i] = (c >= 0x20 && c < 0x7F) ? (char)c : '.';
            } else {
                memcpy(&hex[i * 3], "   ", 4);
                asc[i] = ' ';
            }
        }
        asc[16] = 0;
        outPrintf("      %04X  %s |%s|\r\n", (unsigned)off, hex, asc);
    }
    xSemaphoreGiveRecursive(s_logMutex);
}

void printHistory(size_t maxEntries) {
    xSemaphoreTakeRecursive(s_logMutex, portMAX_DELAY);
    size_t n = s_historyCount < maxEntries ? s_historyCount : maxEntries;
    outPrintf("---- last %u of %u events ----\r\n", (unsigned)n, (unsigned)s_historyCount);
    size_t start = (s_historyHead + HISTORY_ENTRIES - n) % HISTORY_ENTRIES;
    for (size_t i = 0; i < n; i++) {
        const HistoryEntry &e = s_history[(start + i) % HISTORY_ENTRIES];
        char ts[20];
        formatTime(e.ms, ts, sizeof(ts));
        outPrintf("[%s] %s %s\r\n", ts, levelTag(e.level), e.text);
    }
    outPrintf("---- end of history ----\r\n");
    xSemaphoreGiveRecursive(s_logMutex);
}

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------
void settingsDefaults() {
    memset(&g_settings, 0, sizeof(g_settings));
    g_settings.target[0] = 0;
    g_settings.diag = false;
    g_settings.trace = false;
    g_settings.stopMode = STOP_AUTO;
    // A Ctrl-C stop completes (traceback printed) in up to ~4 s when a busy user
    // timer slows XRPWeb's finally/resetbot; 1500 rebooted XRPs that were already
    // stopping (41 of 951 measured stops). See docs/ctrl-c-over-ble.md.
    g_settings.stopTimeoutMs = 5000;
    g_settings.mtu = 247;
    g_settings.connIntervalMinMs = 15;
    g_settings.connIntervalMaxMs = 15;  // 15 ms doubles REPL output vs 30 (docs/ctrl-c-over-ble.md)
    g_settings.supervisionMs = 2000;
    g_settings.connectTimeoutMs = 5000;
    g_settings.autoConnect = true;
    g_settings.holdWhileDown = true;
    g_settings.ledPin = BRIDGE_RGB_LED_PIN;
}

void settingsLoad() {
    settingsDefaults();
    s_prefs.begin("xrpbridge", true);
    s_prefs.getString("target", g_settings.target, sizeof(g_settings.target));
    g_settings.diag = s_prefs.getBool("diag", g_settings.diag);
    g_settings.trace = s_prefs.getBool("trace", g_settings.trace);
    g_settings.stopMode = s_prefs.getUChar("stopMode", g_settings.stopMode);
    g_settings.stopTimeoutMs = s_prefs.getUShort("stopTmo", g_settings.stopTimeoutMs);
    g_settings.mtu = s_prefs.getUShort("mtu", g_settings.mtu);
    g_settings.connIntervalMinMs = s_prefs.getUShort("ciMin", g_settings.connIntervalMinMs);
    g_settings.connIntervalMaxMs = s_prefs.getUShort("ciMax", g_settings.connIntervalMaxMs);
    g_settings.supervisionMs = s_prefs.getUShort("supTmo", g_settings.supervisionMs);
    g_settings.connectTimeoutMs = s_prefs.getUShort("connTmo", g_settings.connectTimeoutMs);
    g_settings.autoConnect = s_prefs.getBool("auto", g_settings.autoConnect);
    g_settings.holdWhileDown = s_prefs.getBool("hold", g_settings.holdWhileDown);
    g_settings.ledPin = s_prefs.getChar("led", g_settings.ledPin);
    s_prefs.end();
}

void settingsSave() {
    s_prefs.begin("xrpbridge", false);
    s_prefs.putString("target", g_settings.target);
    s_prefs.putBool("diag", g_settings.diag);
    s_prefs.putBool("trace", g_settings.trace);
    s_prefs.putUChar("stopMode", g_settings.stopMode);
    s_prefs.putUShort("stopTmo", g_settings.stopTimeoutMs);
    s_prefs.putUShort("mtu", g_settings.mtu);
    s_prefs.putUShort("ciMin", g_settings.connIntervalMinMs);
    s_prefs.putUShort("ciMax", g_settings.connIntervalMaxMs);
    s_prefs.putUShort("supTmo", g_settings.supervisionMs);
    s_prefs.putUShort("connTmo", g_settings.connectTimeoutMs);
    s_prefs.putBool("auto", g_settings.autoConnect);
    s_prefs.putBool("hold", g_settings.holdWhileDown);
    s_prefs.putChar("led", g_settings.ledPin);
    s_prefs.end();
}

void statsReset() {
    memset(&g_stats, 0, sizeof(g_stats));
    g_stats.rebootCycleMinMs = UINT32_MAX;
}

// ---------------------------------------------------------------------------
// NimBLE return codes. HCI errors arrive as 0x200 + HCI code, ATT errors as
// 0x100 + ATT code.
// ---------------------------------------------------------------------------
const char *bleReasonName(int rc) {
    if (rc == 0) return "OK";
    if (rc >= 0x200 && rc < 0x300) {
        switch (rc - 0x200) {
            case 0x02: return "HCI 0x02 Unknown connection identifier";
            case 0x05: return "HCI 0x05 Authentication failure";
            case 0x06: return "HCI 0x06 PIN or key missing";
            case 0x07: return "HCI 0x07 Memory capacity exceeded";
            case 0x08: return "HCI 0x08 Connection (supervision) timeout";
            case 0x09: return "HCI 0x09 Connection limit exceeded";
            case 0x0C: return "HCI 0x0C Command disallowed";
            case 0x0D: return "HCI 0x0D Rejected - limited resources";
            case 0x13: return "HCI 0x13 Remote user terminated connection";
            case 0x14: return "HCI 0x14 Remote terminated - low resources";
            case 0x15: return "HCI 0x15 Remote terminated - power off";
            case 0x16: return "HCI 0x16 Connection terminated by local host";
            case 0x1A: return "HCI 0x1A Unsupported remote feature";
            case 0x1F: return "HCI 0x1F Unspecified error";
            case 0x22: return "HCI 0x22 LL response timeout";
            case 0x23: return "HCI 0x23 LL procedure collision";
            case 0x28: return "HCI 0x28 Instant passed";
            case 0x2A: return "HCI 0x2A Different transaction collision";
            case 0x3B: return "HCI 0x3B Unacceptable connection parameters";
            case 0x3D: return "HCI 0x3D Connection terminated - MIC failure";
            case 0x3E: return "HCI 0x3E Connection failed to be established";
            default: return "HCI error (see Bluetooth Core spec Vol 1 Part F)";
        }
    }
    if (rc >= 0x100 && rc < 0x200) {
        switch (rc - 0x100) {
            case 0x01: return "ATT 0x01 Invalid handle";
            case 0x02: return "ATT 0x02 Read not permitted";
            case 0x03: return "ATT 0x03 Write not permitted";
            case 0x05: return "ATT 0x05 Insufficient authentication";
            case 0x06: return "ATT 0x06 Request not supported";
            case 0x07: return "ATT 0x07 Invalid offset";
            case 0x0A: return "ATT 0x0A Attribute not found";
            case 0x0D: return "ATT 0x0D Invalid attribute value length";
            case 0x0E: return "ATT 0x0E Unlikely error";
            case 0x11: return "ATT 0x11 Insufficient resources";
            default: return "ATT error";
        }
    }
    switch (rc) {
        case 1: return "BLE_HS_EAGAIN (temporary failure, retry)";
        case 2: return "BLE_HS_EALREADY (operation already in progress)";
        case 3: return "BLE_HS_EINVAL (invalid argument)";
        case 4: return "BLE_HS_EMSGSIZE (message too big)";
        case 5: return "BLE_HS_ENOENT (not found)";
        case 6: return "BLE_HS_ENOMEM (out of memory)";
        case 7: return "BLE_HS_ENOTCONN (not connected)";
        case 8: return "BLE_HS_ENOTSUP (not supported)";
        case 9: return "BLE_HS_EAPP (application callback error)";
        case 10: return "BLE_HS_EBADDATA (malformed response)";
        case 11: return "BLE_HS_EOS (OS error)";
        case 12: return "BLE_HS_ECONTROLLER (controller error)";
        case 13: return "BLE_HS_ETIMEOUT (operation timed out)";
        case 14: return "BLE_HS_EDONE (already done)";
        case 15: return "BLE_HS_EBUSY (stack busy)";
        case 16: return "BLE_HS_EREJECT (peer rejected request)";
        case 17: return "BLE_HS_EUNKNOWN";
        case 19: return "BLE_HS_ETIMEOUT_HCI (controller did not respond)";
        case 20: return "BLE_HS_ENOMEM_EVT";
        case 22: return "BLE_HS_ENOTSYNCED (host not synced with controller)";
        case 29: return "BLE_HS_EPREEMPTED";
        case 30: return "BLE_HS_EDISABLED";
        default: return "unknown code";
    }
}

const char *bleReasonHint(int rc) {
    if (rc >= 0x200 && rc < 0x300) {
        switch (rc - 0x200) {
            case 0x08:
                return "The XRP stopped answering. Expected right after STOP (it is rebooting). Otherwise: XRP "
                       "reset/crash, battery brown-out, out of range, or RF interference. Check RSSI history.";
            case 0x13:
                return "The XRP closed the link itself (program called ble close/gap_disconnect, BLE was "
                       "deactivated, or MicroPython soft-reset).";
            case 0x14: return "The XRP ran out of resources (memory / BLE buffers).";
            case 0x15: return "The XRP reported it is powering off.";
            case 0x16: return "The bridge closed the link (manual disconnect, or bridge detected an error).";
            case 0x22:
                return "The XRP stopped answering link-layer procedures - CPU or interrupts starved, or it reset "
                       "in the middle of a procedure.";
            case 0x3B: return "XRP rejected our connection parameters. Try: interval 30 50 / supervision 4000.";
            case 0x3D: return "Encryption integrity failure (unexpected - the XRP does not use pairing).";
            case 0x3E:
                return "XRP was advertising but never answered the connect request: still booting, busy, "
                       "interference, or another central (Chrome tab / phone) grabbed it first.";
            default: break;
        }
    }
    switch (rc) {
        case 13:
            return "Timed out. During connect: the XRP did not respond in time (not advertising any more?). "
                   "During discovery: the XRP is up but its BLE stack is not servicing requests.";
        case 7: return "The link went down while the operation was running.";
        case 15: return "The BLE stack was busy - usually transient.";
        default: return "";
    }
}
