// Diagnostics: logging, event history, persisted settings, statistics and
// BLE error/disconnect reason decoding.
#pragma once

#include <Arduino.h>

enum LogLevel : uint8_t {
    LOG_ERROR = 0,  // always printed, always kept in history
    LOG_WARN = 1,   // always printed, always kept in history
    LOG_INFO = 2,   // always printed, always kept in history
    LOG_DEBUG = 3,  // printed only in diagnostic mode, always kept in history
    LOG_TRACE = 4,  // printed only when trace is on, never kept in history
};

enum StopMode : uint8_t {
    STOP_OFF = 0,     // pure pass-through, never send ##XRPSTOP##
    STOP_AUTO = 1,    // Ctrl-C with no REPL response -> send ##XRPSTOP## (mimics XRPWeb over BLE)
    STOP_ALWAYS = 2,  // every Ctrl-C burst from the host sends ##XRPSTOP##
};

struct Settings {
    char target[32];         // advertised name to connect to ("" = first XRP* found)
    bool diag;               // diagnostic (verbose) mode
    bool trace;              // hex/ascii dump of all traffic
    uint8_t stopMode;        // StopMode
    uint16_t stopTimeoutMs;  // how long to wait for a prompt after Ctrl-C in auto mode
    uint16_t mtu;            // requested ATT MTU
    uint16_t connIntervalMinMs;
    uint16_t connIntervalMaxMs;
    uint16_t supervisionMs;  // link supervision timeout
    uint16_t connectTimeoutMs;
    bool autoConnect;        // connect at power-up / reconnect after drops
    bool holdWhileDown;      // keep host->XRP bytes while BLE is down and send on reconnect
    int8_t ledPin;           // onboard RGB LED GPIO (-1 = none)
};

struct Stats {
    // traffic
    uint32_t hostToXrpBytes;
    uint32_t hostToXrpXppPackets;
    uint32_t xrpToHostBytes;
    uint32_t xrpToHostXppPackets;
    uint32_t replNotifications;
    uint32_t replIndications;
    uint32_t dataNotifications;
    uint32_t bleWrites;
    uint32_t bleWriteFailures;
    uint32_t bleWriteMaxMs;
    uint32_t bleWriteTotalMs;
    // losses
    uint32_t droppedHostBytes;    // host->XRP buffer overflow
    uint32_t droppedXrpBytes;     // XRP->host while USB port closed or queue full
    uint32_t rxQueueOverflows;
    uint32_t badXppFromXrp;
    uint32_t fullSizeIndications; // notifications exactly MTU-3 long (possible truncation)
    // link
    uint32_t connectAttempts;
    uint32_t connectSuccesses;
    uint32_t connectFailures;
    uint32_t disconnects;
    uint32_t unexpectedDisconnects;
    uint32_t stopsSent;
    uint32_t rebootCycles;
    uint32_t rebootCycleFailures;
    uint32_t rebootCycleMinMs;
    uint32_t rebootCycleMaxMs;
    uint32_t rebootCycleTotalMs;
    uint32_t lastDisconnectReason;
    uint32_t lastConnectFailReason;
};

extern Settings g_settings;
extern Stats g_stats;

void diagBegin();
// Second console sink: the diagnostic USB serial port (written only while a
// terminal has it open).
void diagSetUsbConsole(Print *out, bool (*isOpen)());
void settingsLoad();
void settingsSave();
void settingsDefaults();
void statsReset();

// printf-style logging to the diagnostic console + history ring.
void logf(LogLevel level, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
// Same as logf but never stored in history (for periodic/noisy output).
void logfNoHistory(LogLevel level, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
// Hex + ASCII dump when trace is on.
void traceBytes(const char *tag, const uint8_t *data, size_t len);
void printHistory(size_t maxEntries);
// Raw console output (no prefix), thread safe.
void consolePrintf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

bool logEnabled(LogLevel level);

// Decode NimBLE return codes / HCI disconnect reasons.
const char *bleReasonName(int rc);
const char *bleReasonHint(int rc);

#define LOGE(...) logf(LOG_ERROR, __VA_ARGS__)
#define LOGW(...) logf(LOG_WARN, __VA_ARGS__)
#define LOGI(...) logf(LOG_INFO, __VA_ARGS__)
#define LOGD(...) logf(LOG_DEBUG, __VA_ARGS__)
