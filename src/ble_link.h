// BLE central link to the XRP: scan, connect, discover, subscribe, reconnect,
// STOP/reboot handling, and all of the link diagnostics.
#pragma once

#include <Arduino.h>

#include "config.h"

enum LinkState : uint8_t {
    LS_IDLE,         // auto-connect off / manually disconnected
    LS_SCANNING,     // looking for the XRP's advertisement
    LS_CONNECTING,   // GAP connect in progress
    LS_DISCOVERING,  // service / characteristic discovery + subscribe
    LS_READY,        // bridging data
    LS_BACKOFF,      // waiting before the next attempt
};

enum RxChannel : uint8_t { RX_REPL = 0, RX_DATA = 1 };

struct RxChunk {
    uint8_t channel;
    uint16_t len;
    uint8_t data[BLE_RX_MAX_CHUNK];
};

void bleLinkBegin();

// --- data path (called from the USB side) ---
bool bleLinkReady();
// Queue REPL bytes for the XRP. Returns the number of bytes accepted.
size_t bleLinkQueueRepl(const uint8_t *data, size_t len);
// Queue one complete XPP packet for the XRP data characteristic.
bool bleLinkQueueXpp(const uint8_t *data, size_t len);
// Pop one chunk received from the XRP. Returns false if none waiting.
bool bleLinkPopRx(RxChunk &out);
// Send ##XRPSTOP## (XRP saves "don't auto-run" and reboots). why is logged.
void bleLinkSendStop(const char *why);
// True from STOP until the bridge has reconnected (or given up waiting).
bool bleLinkRebootInProgress();

// --- control (console / button) ---
void bleLinkRequestConnect();
void bleLinkRequestDisconnect();
void bleLinkRequestScanReport(uint32_t ms);
void bleLinkStartCycleTest(uint32_t count, uint32_t settleMs);
void bleLinkStopCycleTest();
void bleLinkApplySettings();  // after mtu / interval / target changes
void bleLinkForgetLocked();   // forget the XRP we locked onto (for 'target any')
void bleLinkSetRssiLog(uint16_t ms);  // log RSSI every ms while connected (0 = off)
uint16_t bleLinkRssiLog();

LinkState bleLinkState();
const char *bleLinkStateName(LinkState s);
void bleLinkPrintStatus();
void bleLinkPrintSeen();
