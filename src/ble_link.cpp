#include "ble_link.h"

#include <NimBLEDevice.h>
#include <freertos/stream_buffer.h>

#include "diag.h"

// ---------------------------------------------------------------------------
// State shared between the link task, the TX task, NimBLE callbacks and the
// main loop.
// ---------------------------------------------------------------------------
static volatile LinkState s_state = LS_IDLE;
static volatile bool s_ready = false;  // characteristics valid and subscribed
static SemaphoreHandle_t s_linkMutex;  // guards characteristic pointers during (re)connect vs writes

static NimBLEClient *s_client = nullptr;
static NimBLERemoteCharacteristic *s_replWrite = nullptr;
static NimBLERemoteCharacteristic *s_replNotify = nullptr;
static NimBLERemoteCharacteristic *s_dataWrite = nullptr;
static NimBLERemoteCharacteristic *s_dataNotify = nullptr;
static volatile uint16_t s_mtu = 23;

static StreamBufferHandle_t s_replTx;  // host -> XRP REPL bytes
struct XppItem {
    uint16_t len;
    uint8_t data[XPP_MAX_PACKET];
};
static QueueHandle_t s_xppTx;  // host -> XRP XPP packets
static QueueHandle_t s_rx;     // XRP -> host chunks

// Control requests (set by console/button, consumed by link task)
static volatile bool s_reqConnect = false;
static volatile bool s_reqDisconnect = false;
static volatile bool s_manualOff = false;
static volatile bool s_reqStop = false;
static char s_stopWhy[96];
static volatile uint32_t s_scanReportUntil = 0;
static volatile uint32_t s_cycleRemaining = 0;
static uint32_t s_cycleSettleMs = 3000;
static uint32_t s_cycleTotal = 0;

// Candidate found by the scanner
static volatile bool s_candidateFound = false;
static NimBLEAddress s_candidateAddr;
static char s_candidateName[32];
static volatile int s_candidateRssi = 0;
static NimBLEAddress s_lastAddr;  // last XRP we connected to
static bool s_haveLastAddr = false;
static char s_connectedName[32] = "";

// Advertisement bookkeeping for "why can't I reconnect?" analysis
struct SeenDevice {
    char name[32];
    char addr[20];
    int8_t rssi;
    uint32_t firstSeen;
    uint32_t lastSeen;
    uint32_t count;
};
#define MAX_SEEN 10
static SeenDevice s_seen[MAX_SEEN];
static size_t s_seenCount = 0;
static portMUX_TYPE s_seenMux = portMUX_INITIALIZER_UNLOCKED;

// Timeline of the current outage / reboot cycle
struct Outage {
    bool active;
    bool expected;  // caused by our STOP
    uint32_t stopAt;
    uint32_t disconnectAt;
    uint32_t firstAdvAt;
    uint32_t connectStartAt;
    uint32_t connectedAt;
    uint32_t readyAt;
    int disconnectReason;
    uint32_t attempts;
    int lastFailReason;
    char lastFailStage[24];
};
static Outage s_outage;
static volatile bool s_rebootInProgress = false;
static volatile uint32_t s_stopSentAt = 0;
static volatile bool s_awaitingRebootDisconnect = false;

// Disconnect info captured in the NimBLE callback, reported by the link task
static volatile bool s_disconnectEvent = false;
static volatile int s_disconnectReason = 0;
static volatile uint32_t s_disconnectAt = 0;
static uint32_t s_readySince = 0;
static uint32_t s_consecutiveFailures = 0;
static uint32_t s_backoffUntil = 0;
static uint32_t s_scanStartedAt = 0;
static uint32_t s_lastNotSeenReport = 0;

// RSSI history while connected
#define RSSI_HISTORY 16
static int8_t s_rssiHist[RSSI_HISTORY];
static size_t s_rssiCount = 0;
static size_t s_rssiHead = 0;
static uint32_t s_lastRssiPoll = 0;
static uint32_t s_lastLowRssiWarn = 0;
static uint32_t s_lastRxAt = 0;

static uint16_t msToInterval(uint16_t ms) { return (uint16_t)((ms * 4 + 4) / 5); }  // 1.25 ms units

const char *bleLinkStateName(LinkState s) {
    switch (s) {
        case LS_IDLE: return "IDLE";
        case LS_SCANNING: return "SCANNING";
        case LS_CONNECTING: return "CONNECTING";
        case LS_DISCOVERING: return "DISCOVERING";
        case LS_READY: return "CONNECTED";
        case LS_BACKOFF: return "BACKOFF";
    }
    return "?";
}

LinkState bleLinkState() { return s_state; }
bool bleLinkReady() { return s_ready; }
bool bleLinkRebootInProgress() { return s_rebootInProgress; }

static void setState(LinkState s) {
    if (s_state == s) return;
    LOGD("link state %s -> %s", bleLinkStateName(s_state), bleLinkStateName(s));
    s_state = s;
}

// With no explicit target the bridge locks onto the first XRP it connects to,
// so a reboot never hops to a different robot. 'target any' clears the lock.
static bool nameMatchesTarget(const std::string &name) {
    if (name.empty()) return false;
    if (g_settings.target[0]) return strcasecmp(name.c_str(), g_settings.target) == 0;
    if (s_connectedName[0]) return strcasecmp(name.c_str(), s_connectedName) == 0;
    return strncasecmp(name.c_str(), XRP_NAME_PREFIX, strlen(XRP_NAME_PREFIX)) == 0;
}

static volatile uint16_t s_rssiLogMs = 0;  // 0 = off
void bleLinkSetRssiLog(uint16_t ms) { s_rssiLogMs = ms; }
uint16_t bleLinkRssiLog() { return s_rssiLogMs; }

void bleLinkForgetLocked() {
    s_connectedName[0] = 0;
    s_haveLastAddr = false;
}

// ---------------------------------------------------------------------------
// Scanner callbacks (NimBLE host task)
// ---------------------------------------------------------------------------
class ScanCallbacks : public NimBLEScanCallbacks {
    void onResult(const NimBLEAdvertisedDevice *dev) override {
        if (!dev->haveName()) return;
        std::string name = dev->getName();
        if (strncasecmp(name.c_str(), XRP_NAME_PREFIX, strlen(XRP_NAME_PREFIX)) != 0) return;
        uint32_t now = millis();
        std::string addr = dev->getAddress().toString();
        bool isNew = false;

        portENTER_CRITICAL(&s_seenMux);
        SeenDevice *slot = nullptr;
        for (size_t i = 0; i < s_seenCount; i++) {
            if (strcmp(s_seen[i].addr, addr.c_str()) == 0) slot = &s_seen[i];
        }
        if (!slot) {
            isNew = true;
            if (s_seenCount < MAX_SEEN) {
                slot = &s_seen[s_seenCount++];
            } else {  // replace the stalest
                slot = &s_seen[0];
                for (size_t i = 1; i < MAX_SEEN; i++)
                    if (s_seen[i].lastSeen < slot->lastSeen) slot = &s_seen[i];
            }
            strlcpy(slot->name, name.c_str(), sizeof(slot->name));
            strlcpy(slot->addr, addr.c_str(), sizeof(slot->addr));
            slot->firstSeen = now;
            slot->count = 0;
        }
        slot->rssi = dev->getRSSI();
        slot->lastSeen = now;
        slot->count++;
        portEXIT_CRITICAL(&s_seenMux);

        if (isNew) LOGD("advert: %s [%s] rssi %d dBm", name.c_str(), addr.c_str(), dev->getRSSI());

        if (s_state == LS_SCANNING && !s_candidateFound && nameMatchesTarget(name)) {
            s_candidateAddr = dev->getAddress();
            strlcpy(s_candidateName, name.c_str(), sizeof(s_candidateName));
            s_candidateRssi = dev->getRSSI();
            if (s_outage.active && s_outage.firstAdvAt == 0) s_outage.firstAdvAt = now;
            s_candidateFound = true;
        }
    }
};
static ScanCallbacks s_scanCallbacks;

// ---------------------------------------------------------------------------
// Client callbacks (NimBLE host task)
// ---------------------------------------------------------------------------
class ClientCallbacks : public NimBLEClientCallbacks {
    void onConnect(NimBLEClient *c) override {
        LOGD("GAP connected (handle %u)", c->getConnHandle());
    }
    void onConnectFail(NimBLEClient *c, int reason) override {
        LOGD("GAP connect failed: %s", bleReasonName(reason));
    }
    void onDisconnect(NimBLEClient *c, int reason) override {
        s_ready = false;
        s_disconnectReason = reason;
        s_disconnectAt = millis();
        s_disconnectEvent = true;
    }
    bool onConnParamsUpdateRequest(NimBLEClient *c, const ble_gap_upd_params *p) override {
        LOGI("XRP requested connection params: interval %.2f-%.2f ms, latency %u, supervision %u ms - accepted",
             p->itvl_min * 1.25f, p->itvl_max * 1.25f, p->latency, p->supervision_timeout * 10);
        return true;
    }
    void onMTUChange(NimBLEClient *c, uint16_t mtu) override {
        s_mtu = mtu;
        LOGD("ATT MTU negotiated: %u (max payload %u bytes)", mtu, mtu - 3);
    }
    void onPhyUpdate(NimBLEClient *c, uint8_t txPhy, uint8_t rxPhy) override {
        LOGD("PHY update: tx %s, rx %s", txPhy == 2 ? "2M" : txPhy == 3 ? "Coded" : "1M",
             rxPhy == 2 ? "2M" : rxPhy == 3 ? "Coded" : "1M");
    }
};
static ClientCallbacks s_clientCallbacks;

static void pushRx(uint8_t channel, const uint8_t *data, size_t len) {
    s_lastRxAt = millis();
    while (len > 0) {
        RxChunk chunk;
        chunk.channel = channel;
        chunk.len = len > BLE_RX_MAX_CHUNK ? BLE_RX_MAX_CHUNK : len;
        memcpy(chunk.data, data, chunk.len);
        if (xQueueSend(s_rx, &chunk, 0) != pdTRUE) {
            g_stats.rxQueueOverflows++;
            g_stats.droppedXrpBytes += chunk.len;
        }
        data += chunk.len;
        len -= chunk.len;
    }
}

static void onReplNotify(NimBLERemoteCharacteristic *, uint8_t *data, size_t len, bool isNotify) {
    if (isNotify)
        g_stats.replNotifications++;
    else
        g_stats.replIndications++;
    uint16_t maxPayload = s_mtu - 3;
    if (maxPayload < XRP_MAX_INDICATION && len == maxPayload) g_stats.fullSizeIndications++;
    pushRx(RX_REPL, data, len);
}

static void onDataNotify(NimBLERemoteCharacteristic *, uint8_t *data, size_t len, bool) {
    g_stats.dataNotifications++;
    pushRx(RX_DATA, data, len);
}

// ---------------------------------------------------------------------------
// Public data-path API
// ---------------------------------------------------------------------------
size_t bleLinkQueueRepl(const uint8_t *data, size_t len) {
    if (!s_ready && !g_settings.holdWhileDown) {
        g_stats.droppedHostBytes += len;
        LOGD("dropped %u host bytes: BLE link down (hold is off)", (unsigned)len);
        return 0;
    }
    size_t n = xStreamBufferSend(s_replTx, data, len, 0);
    if (n < len) {
        g_stats.droppedHostBytes += len - n;
        logf(s_ready ? LOG_WARN : LOG_DEBUG, "host->XRP buffer full, dropped %u bytes (BLE %s)", (unsigned)(len - n),
             bleLinkStateName(s_state));
    }
    return n;
}

bool bleLinkQueueXpp(const uint8_t *data, size_t len) {
    if (len > XPP_MAX_PACKET) return false;
    if (!s_ready) {  // joystick packets are only useful live
        g_stats.droppedHostBytes += len;
        return false;
    }
    XppItem item;
    item.len = len;
    memcpy(item.data, data, len);
    if (xQueueSend(s_xppTx, &item, 0) != pdTRUE) {
        g_stats.droppedHostBytes += len;
        LOGD("XPP TX queue full, packet dropped");
        return false;
    }
    return true;
}

bool bleLinkPopRx(RxChunk &out) { return xQueueReceive(s_rx, &out, 0) == pdTRUE; }

void bleLinkSendStop(const char *why) {
    strlcpy(s_stopWhy, why ? why : "requested", sizeof(s_stopWhy));
    s_reqStop = true;
}

void bleLinkRequestConnect() {
    s_manualOff = false;
    s_reqConnect = true;
}
void bleLinkRequestDisconnect() {
    s_manualOff = true;
    s_reqDisconnect = true;
}
void bleLinkRequestScanReport(uint32_t ms) { s_scanReportUntil = millis() + ms; }

void bleLinkStartCycleTest(uint32_t count, uint32_t settleMs) {
    s_cycleSettleMs = settleMs;
    s_cycleTotal = count;
    s_cycleRemaining = count;
    LOGI("STOP/reconnect cycle test: %lu cycles, %lu ms settle time after each reconnect", (unsigned long)count,
         (unsigned long)settleMs);
}
void bleLinkStopCycleTest() {
    if (s_cycleRemaining) LOGI("cycle test cancelled with %lu cycles left", (unsigned long)s_cycleRemaining);
    s_cycleRemaining = 0;
}

void bleLinkApplySettings() {
    NimBLEDevice::setMTU(g_settings.mtu);
    if (s_client) {
        s_client->setConnectionParams(msToInterval(g_settings.connIntervalMinMs),
                                      msToInterval(g_settings.connIntervalMaxMs), 0, g_settings.supervisionMs / 10);
        s_client->setConnectTimeout(g_settings.connectTimeoutMs);
    }
}

// ---------------------------------------------------------------------------
// TX task: drains host->XRP queues into GATT writes (with response, as the
// XRP characteristics only allow acknowledged writes).
// ---------------------------------------------------------------------------
static bool gattWrite(NimBLERemoteCharacteristic *chr, const uint8_t *data, size_t len, const char *what) {
    uint32_t t0 = millis();
    bool ok = chr->writeValue(data, len, true);
    uint32_t dt = millis() - t0;
    g_stats.bleWrites++;
    g_stats.bleWriteTotalMs += dt;
    if (dt > g_stats.bleWriteMaxMs) g_stats.bleWriteMaxMs = dt;
    if (!ok) {
        g_stats.bleWriteFailures++;
        int rc = s_client ? s_client->getLastError() : -1;
        LOGW("%s write of %u bytes FAILED after %lu ms: %s", what, (unsigned)len, (unsigned long)dt,
             bleReasonName(rc));
    } else if (dt > 500) {
        LOGW("%s write of %u bytes took %lu ms (XRP slow to acknowledge)", what, (unsigned)len, (unsigned long)dt);
    }
    return ok;
}

static void txTask(void *) {
    static uint8_t pending[256];
    size_t pendingLen = 0;
    uint8_t pendingTries = 0;
    for (;;) {
        if (!s_ready) {
            if (!g_settings.holdWhileDown) {
                uint8_t junk[64];
                size_t n;
                while ((n = xStreamBufferReceive(s_replTx, junk, sizeof(junk), 0)) > 0) g_stats.droppedHostBytes += n;
                pendingLen = 0;
            }
            xQueueReset(s_xppTx);
            vTaskDelay(pdMS_TO_TICKS(10));
            continue;
        }

        if (s_reqStop) {
            s_reqStop = false;
            xSemaphoreTake(s_linkMutex, portMAX_DELAY);
            bool ok = s_ready && s_replWrite &&
                      gattWrite(s_replWrite, (const uint8_t *)XRP_STOP_MSG, strlen(XRP_STOP_MSG), "STOP");
            xSemaphoreGive(s_linkMutex);
            if (ok) {
                uint32_t now = millis();
                g_stats.stopsSent++;
                s_stopSentAt = now;
                s_awaitingRebootDisconnect = true;
                s_rebootInProgress = true;
                memset(&s_outage, 0, sizeof(s_outage));
                s_outage.active = true;
                s_outage.expected = true;
                s_outage.stopAt = now;
                LOGI("STOP sent (%s) - XRP should reboot and the bridge will reconnect", s_stopWhy);
            }
            continue;
        }

        XppItem item;
        if (xQueueReceive(s_xppTx, &item, 0) == pdTRUE) {
            xSemaphoreTake(s_linkMutex, portMAX_DELAY);
            if (s_ready && s_dataWrite) {
                traceBytes("USB->XRP data(XPP)", item.data, item.len);
                if (gattWrite(s_dataWrite, item.data, item.len, "XPP")) g_stats.hostToXrpXppPackets++;
            } else if (s_ready) {
                LOGD("XPP packet dropped: XRP has no data characteristic (old firmware?)");
            }
            xSemaphoreGive(s_linkMutex);
            continue;
        }

        if (pendingLen == 0) {
            size_t maxChunk = s_mtu - 3;
            if (maxChunk > 240) maxChunk = 240;  // XRP REPL rx buffer is 250 bytes
            if (maxChunk > sizeof(pending)) maxChunk = sizeof(pending);
            pendingLen = xStreamBufferReceive(s_replTx, pending, maxChunk, pdMS_TO_TICKS(5));
            pendingTries = 0;
        }
        if (pendingLen > 0) {
            xSemaphoreTake(s_linkMutex, portMAX_DELAY);
            bool ok = false;
            if (s_ready && s_replWrite) {
                traceBytes("USB->XRP repl", pending, pendingLen);
                ok = gattWrite(s_replWrite, pending, pendingLen, "REPL");
            }
            xSemaphoreGive(s_linkMutex);
            if (ok) {
                g_stats.hostToXrpBytes += pendingLen;
                pendingLen = 0;
            } else if (++pendingTries >= 3) {
                LOGW("giving up on %u REPL bytes after 3 failed writes", (unsigned)pendingLen);
                g_stats.droppedHostBytes += pendingLen;
                pendingLen = 0;
            }
            // else: retried once the link is ready again
        }
    }
}

// ---------------------------------------------------------------------------
// Link task: connection state machine
// ---------------------------------------------------------------------------
static void releaseCharacteristics() {
    xSemaphoreTake(s_linkMutex, portMAX_DELAY);
    s_ready = false;
    s_replWrite = s_replNotify = s_dataWrite = s_dataNotify = nullptr;
    xSemaphoreGive(s_linkMutex);
}

static void describeChar(const char *label, NimBLERemoteCharacteristic *c) {
    if (!c) {
        LOGD("  %-12s : MISSING", label);
        return;
    }
    LOGD("  %-12s : handle %u  props%s%s%s%s", label, c->getHandle(), c->canWrite() ? " WRITE" : "",
         c->canWriteNoResponse() ? " WRITE_NR" : "", c->canNotify() ? " NOTIFY" : "",
         c->canIndicate() ? " INDICATE" : "");
}

static bool subscribeChar(NimBLERemoteCharacteristic *c, NimBLERemoteCharacteristic::notify_callback cb,
                          const char *label) {
    // Web Bluetooth's startNotifications() prefers notifications; do the same.
    bool useNotify = c->canNotify() || !c->canIndicate();
    if (!c->subscribe(useNotify, cb, true)) {
        LOGE("subscribe to %s (%s) failed: %s", label, useNotify ? "notify" : "indicate",
             bleReasonName(s_client->getLastError()));
        return false;
    }
    LOGD("subscribed to %s via %s", label, useNotify ? "notifications" : "indications");
    return true;
}

static void recordFailure(const char *stage, int rc) {
    g_stats.connectFailures++;
    g_stats.lastConnectFailReason = rc;
    s_consecutiveFailures++;
    if (s_outage.active) {
        s_outage.attempts++;
        s_outage.lastFailReason = rc;
        strlcpy(s_outage.lastFailStage, stage, sizeof(s_outage.lastFailStage));
    }
    LOGW("connect attempt failed at %s: %s", stage, bleReasonName(rc));
    const char *hint = bleReasonHint(rc);
    if (hint[0]) LOGW("  hint: %s", hint);
    // backoff: 0, 250, 500, 1000, 2000 ms (cap)
    uint32_t backoff = s_consecutiveFailures <= 1 ? 0 : (125u << (s_consecutiveFailures > 5 ? 4 : s_consecutiveFailures - 1));
    if (backoff > 2000) backoff = 2000;
    s_backoffUntil = millis() + backoff;
    if (backoff) LOGD("retrying in %lu ms (failure #%lu in a row)", (unsigned long)backoff,
                      (unsigned long)s_consecutiveFailures);
    setState(LS_BACKOFF);
}

static bool doDiscovery() {
    uint32_t t0 = millis();
    xSemaphoreTake(s_linkMutex, portMAX_DELAY);
    NimBLERemoteService *svc = s_client->getService(XRP_UART_SERVICE_UUID);
    if (!svc) {
        xSemaphoreGive(s_linkMutex);
        LOGE("XRP UART service %s not found (is this really an XRP running the BLE REPL?)", XRP_UART_SERVICE_UUID);
        recordFailure("service discovery", s_client->getLastError());
        return false;
    }
    s_replWrite = svc->getCharacteristic(XRP_REPL_WRITE_UUID);
    s_replNotify = svc->getCharacteristic(XRP_REPL_NOTIFY_UUID);
    s_dataWrite = svc->getCharacteristic(XRP_DATA_WRITE_UUID);
    s_dataNotify = svc->getCharacteristic(XRP_DATA_NOTIFY_UUID);
    uint32_t tDisc = millis() - t0;
    LOGD("discovery took %lu ms:", (unsigned long)tDisc);
    describeChar("REPL write", s_replWrite);
    describeChar("REPL notify", s_replNotify);
    describeChar("DATA write", s_dataWrite);
    describeChar("DATA notify", s_dataNotify);

    if (!s_replWrite || !s_replNotify) {
        xSemaphoreGive(s_linkMutex);
        LOGE("XRP REPL characteristics missing - cannot bridge");
        releaseCharacteristics();
        recordFailure("characteristic discovery", s_client->getLastError());
        return false;
    }
    if (!s_dataWrite || !s_dataNotify)
        LOGW("XRP data (XPP) characteristics missing - joystick/table data unavailable (older XRP firmware)");

    bool ok = subscribeChar(s_replNotify, onReplNotify, "REPL notify");
    if (ok && s_dataNotify) ok = subscribeChar(s_dataNotify, onDataNotify, "DATA notify");
    xSemaphoreGive(s_linkMutex);
    if (!ok) {
        releaseCharacteristics();
        recordFailure("subscribe", s_client->getLastError());
        return false;
    }
    return true;
}

static void logConnInfo() {
    NimBLEConnInfo info = s_client->getConnInfo();
    s_mtu = s_client->getMTU();
    LOGI("link params: interval %.2f ms, latency %u, supervision timeout %u ms, ATT MTU %u", info.getConnInterval() * 1.25f,
         info.getConnLatency(), info.getConnTimeout() * 10, s_mtu);
    if (s_mtu - 3 < XRP_MAX_INDICATION)
        LOGW("ATT MTU %u is too small: the XRP sends REPL output in %u-byte indications, anything past %u bytes "
             "per packet will be lost/truncated",
             s_mtu, XRP_MAX_INDICATION, s_mtu - 3);
}

static void finishOutage() {
    uint32_t now = millis();
    if (!s_outage.active) return;
    s_outage.readyAt = now;
    if (s_outage.expected) {
        uint32_t total = now - s_outage.stopAt;
        g_stats.rebootCycles++;
        g_stats.rebootCycleTotalMs += total;
        if (total < g_stats.rebootCycleMinMs) g_stats.rebootCycleMinMs = total;
        if (total > g_stats.rebootCycleMaxMs) g_stats.rebootCycleMaxMs = total;
        LOGI("STOP/reboot cycle complete in %lu ms:", (unsigned long)total);
        if (s_outage.disconnectAt)
            LOGI("  STOP -> link dropped    %6lu ms  (%s)", (unsigned long)(s_outage.disconnectAt - s_outage.stopAt),
                 bleReasonName(s_outage.disconnectReason));
        else
            LOGI("  STOP -> link dropped       n/a  (link never dropped?)");
        uint32_t base = s_outage.disconnectAt ? s_outage.disconnectAt : s_outage.stopAt;
        if (s_outage.firstAdvAt) {
            LOGI("  drop -> first advert    %6lu ms  (XRP boot + BLE start)", (unsigned long)(s_outage.firstAdvAt - base));
            base = s_outage.firstAdvAt;
        }
        if (s_outage.connectedAt)
            LOGI("  advert -> connected     %6lu ms", (unsigned long)(s_outage.connectedAt - base));
        if (s_outage.connectedAt)
            LOGI("  connected -> ready      %6lu ms  (discovery + subscribe)", (unsigned long)(now - s_outage.connectedAt));
        LOGI("  failed attempts         %6lu%s%s", (unsigned long)s_outage.attempts,
             s_outage.attempts ? "    last failure: " : "", s_outage.attempts ? bleReasonName(s_outage.lastFailReason) : "");
    } else {
        LOGI("reconnected after unexpected drop: outage %lu ms, %lu failed attempts", (unsigned long)(now - s_outage.disconnectAt),
             (unsigned long)s_outage.attempts);
    }
    s_outage.active = false;
    s_rebootInProgress = false;
}

static void handleDisconnectEvent() {
    if (!s_disconnectEvent) return;
    s_disconnectEvent = false;
    int reason = s_disconnectReason;
    uint32_t at = s_disconnectAt;
    bool wasReady = s_state == LS_READY;
    releaseCharacteristics();
    g_stats.disconnects++;
    g_stats.lastDisconnectReason = reason;

    bool expected = s_awaitingRebootDisconnect;
    s_awaitingRebootDisconnect = false;
    uint32_t upFor = wasReady ? at - s_readySince : 0;
    if (expected) {
        s_outage.disconnectAt = at;
        s_outage.disconnectReason = reason;
        LOGI("link dropped %lu ms after STOP (expected - XRP rebooting): %s", (unsigned long)(at - s_stopSentAt),
             bleReasonName(reason));
    } else if (s_manualOff) {
        LOGI("disconnected by request: %s", bleReasonName(reason));
    } else {
        g_stats.unexpectedDisconnects++;
        LOGW("UNEXPECTED DISCONNECT from %s after %lu ms connected: %s", s_connectedName, (unsigned long)upFor,
             bleReasonName(reason));
        const char *hint = bleReasonHint(reason);
        if (hint[0]) LOGW("  hint: %s", hint);
        if (s_rssiCount) {
            char buf[RSSI_HISTORY * 6];
            size_t off = 0;
            size_t start = (s_rssiHead + RSSI_HISTORY - s_rssiCount) % RSSI_HISTORY;
            for (size_t i = 0; i < s_rssiCount; i++)
                off += snprintf(buf + off, sizeof(buf) - off, " %d", s_rssiHist[(start + i) % RSSI_HISTORY]);
            LOGW("  RSSI before drop (oldest->newest, dBm):%s", buf);
        }
        if (s_lastRxAt) LOGW("  last data from XRP %lu ms before the drop", (unsigned long)(at - s_lastRxAt));
        memset(&s_outage, 0, sizeof(s_outage));
        s_outage.active = true;
        s_outage.disconnectAt = at;
        s_outage.disconnectReason = reason;
    }
    s_rssiCount = 0;
    s_consecutiveFailures = 0;
    s_backoffUntil = millis();
    setState(s_manualOff || !g_settings.autoConnect ? LS_IDLE : LS_BACKOFF);
}

static void startScan() {
    s_candidateFound = false;
    s_scanStartedAt = millis();
    s_lastNotSeenReport = s_scanStartedAt;
    NimBLEScan *scan = NimBLEDevice::getScan();
    if (!scan->isScanning()) {
        if (!scan->start(0, false, true)) LOGE("failed to start BLE scan");
    }
    setState(LS_SCANNING);
    LOGD("scanning for %s", g_settings.target[0] ? g_settings.target : "any XRP-*");
}

static void reportNotSeen() {
    uint32_t now = millis();
    if (now - s_lastNotSeenReport < 5000) return;
    s_lastNotSeenReport = now;
    uint32_t waited = now - s_scanStartedAt;
    LOGW("%s not seen for %lu s of scanning", g_settings.target[0] ? g_settings.target : "no XRP-* device",
         (unsigned long)(waited / 1000));
    bool any = false;
    portENTER_CRITICAL(&s_seenMux);
    SeenDevice copy[MAX_SEEN];
    size_t n = s_seenCount;
    memcpy(copy, s_seen, sizeof(copy));
    portEXIT_CRITICAL(&s_seenMux);
    for (size_t i = 0; i < n; i++) {
        if (now - copy[i].lastSeen < 10000) {
            any = true;
            LOGW("  but seeing %s [%s] rssi %d (target mismatch? use 'target any' or 'target %s')", copy[i].name,
                 copy[i].addr, copy[i].rssi, copy[i].name);
        }
    }
    if (!any) {
        if (s_outage.active && s_outage.expected)
            LOGW("  XRP still not advertising after STOP: still booting, main.py crashed before BLE started, or the "
                 "isrunning flag made it auto-run a program that disabled BLE");
        else
            LOGW("  possible causes: XRP off / low battery, out of range, BLE REPL not started, or another device "
                 "(Chrome tab, phone) is already connected to it (XRP stops advertising while connected)");
    }
}

static void doConnect() {
    NimBLEScan *scan = NimBLEDevice::getScan();
    if (scan->isScanning()) scan->stop();
    setState(LS_CONNECTING);
    g_stats.connectAttempts++;
    uint32_t t0 = millis();
    if (s_outage.active && !s_outage.connectStartAt) s_outage.connectStartAt = t0;
    LOGI("connecting to %s [%s] rssi %d dBm ...", s_candidateName, s_candidateAddr.toString().c_str(), s_candidateRssi);

    bleLinkApplySettings();
    xSemaphoreTake(s_linkMutex, portMAX_DELAY);
    s_replWrite = s_replNotify = s_dataWrite = s_dataNotify = nullptr;
    bool ok = s_client->connect(s_candidateAddr, true, false, true);
    xSemaphoreGive(s_linkMutex);
    s_disconnectEvent = false;  // ignore stale disconnects from the previous session
    if (!ok) {
        recordFailure("GAP connect", s_client->getLastError());
        return;
    }
    uint32_t tConn = millis();
    if (s_outage.active) s_outage.connectedAt = tConn;
    LOGD("GAP connect took %lu ms", (unsigned long)(tConn - t0));

    setState(LS_DISCOVERING);
    if (!doDiscovery()) {
        if (s_client->isConnected()) s_client->disconnect();
        s_disconnectEvent = false;
        return;
    }
    logConnInfo();
    strlcpy(s_connectedName, s_candidateName, sizeof(s_connectedName));
    s_lastAddr = s_candidateAddr;
    s_haveLastAddr = true;
    s_consecutiveFailures = 0;
    s_readySince = millis();
    s_lastRssiPoll = 0;
    s_lastRxAt = 0;
    g_stats.connectSuccesses++;
    s_ready = true;
    setState(LS_READY);
    LOGI("CONNECTED to %s - bridging (connect+discovery %lu ms)", s_connectedName, (unsigned long)(millis() - t0));
    finishOutage();
}

static void readyHousekeeping() {
    uint32_t now = millis();
    if (now - s_lastRssiPoll >= (s_rssiLogMs ? s_rssiLogMs : 1000)) {
        s_lastRssiPoll = now;
        int rssi = s_client->getRssi();
        if (s_rssiLogMs) logfNoHistory(LOG_INFO, "RSSI %d", rssi);
        if (rssi != 0) {
            s_rssiHist[s_rssiHead] = (int8_t)rssi;
            s_rssiHead = (s_rssiHead + 1) % RSSI_HISTORY;
            if (s_rssiCount < RSSI_HISTORY) s_rssiCount++;
            if (rssi < -85 && now - s_lastLowRssiWarn > 30000) {
                s_lastLowRssiWarn = now;
                LOGW("weak signal: RSSI %d dBm - drops are likely below about -90 dBm", rssi);
            }
        }
        static uint32_t lastPeriodic = 0;
        if (g_settings.diag && now - lastPeriodic >= 5000) {
            lastPeriodic = now;
            logfNoHistory(LOG_DEBUG, "up %lus rssi %d | to XRP %lu B, %lu xpp | from XRP %lu B, %lu xpp | writes %lu "
                                     "(max %lu ms, %lu failed) | dropped host %lu / xrp %lu",
                          (unsigned long)((now - s_readySince) / 1000), rssi, (unsigned long)g_stats.hostToXrpBytes,
                          (unsigned long)g_stats.hostToXrpXppPackets, (unsigned long)g_stats.xrpToHostBytes,
                          (unsigned long)g_stats.xrpToHostXppPackets, (unsigned long)g_stats.bleWrites,
                          (unsigned long)g_stats.bleWriteMaxMs, (unsigned long)g_stats.bleWriteFailures,
                          (unsigned long)g_stats.droppedHostBytes, (unsigned long)g_stats.droppedXrpBytes);
        }
    }
    // STOP sent but the XRP never dropped the link
    if (s_awaitingRebootDisconnect && now - s_stopSentAt > 5000) {
        s_awaitingRebootDisconnect = false;
        s_rebootInProgress = false;
        s_outage.active = false;
        g_stats.rebootCycleFailures++;
        LOGE("STOP was acknowledged but the XRP did not reboot within 5 s. The XRP only acts on ##XRPSTOP## "
             "written to the REPL characteristic by ble_uart_peripheral.py - check its firmware version.");
    }
    // cycle test
    if (s_cycleRemaining && !s_rebootInProgress && !s_reqStop && now - s_readySince >= s_cycleSettleMs) {
        uint32_t n = s_cycleTotal - s_cycleRemaining + 1;
        s_cycleRemaining = s_cycleRemaining - 1;
        char why[48];
        snprintf(why, sizeof(why), "cycle test %lu/%lu", (unsigned long)n, (unsigned long)s_cycleTotal);
        bleLinkSendStop(why);
        if (!s_cycleRemaining) s_cycleTotal = 0;
    }
}

static void linkTask(void *) {
    for (;;) {
        uint32_t now = millis();
        handleDisconnectEvent();

        if (s_reqDisconnect) {
            s_reqDisconnect = false;
            NimBLEDevice::getScan()->stop();
            if (s_client->isConnected()) {
                LOGI("disconnecting (manual)");
                s_client->disconnect();
            } else {
                setState(LS_IDLE);
            }
        }
        if (s_reqConnect) {
            s_reqConnect = false;
            if (s_state == LS_IDLE || s_state == LS_BACKOFF) {
                s_consecutiveFailures = 0;
                startScan();
            }
        }

        // reboot cycle watchdog
        if (s_outage.active && s_outage.expected && !s_ready && s_outage.stopAt && now - s_outage.stopAt > 30000 &&
            s_rebootInProgress) {
            s_rebootInProgress = false;
            g_stats.rebootCycleFailures++;
            LOGE("XRP has not come back 30 s after STOP (%lu failed attempts, last: %s at %s). Still trying.",
                 (unsigned long)s_outage.attempts, s_outage.attempts ? bleReasonName(s_outage.lastFailReason) : "none",
                 s_outage.attempts ? s_outage.lastFailStage : "-");
        }

        switch (s_state) {
            case LS_IDLE:
                if (g_settings.autoConnect && !s_manualOff) startScan();
                break;
            case LS_BACKOFF:
                if ((int32_t)(now - s_backoffUntil) >= 0) startScan();
                break;
            case LS_SCANNING:
                if (s_candidateFound) {
                    doConnect();
                } else {
                    reportNotSeen();
                    if (!NimBLEDevice::getScan()->isScanning()) NimBLEDevice::getScan()->start(0, false, true);
                }
                break;
            case LS_READY:
                if (s_client->isConnected())
                    readyHousekeeping();
                break;
            default:
                break;
        }

        // on-demand scan report (console "scan")
        if (s_scanReportUntil) {
            NimBLEScan *scan = NimBLEDevice::getScan();
            if (!scan->isScanning() && s_state != LS_CONNECTING && s_state != LS_DISCOVERING)
                scan->start(0, false, true);
            if ((int32_t)(now - s_scanReportUntil) >= 0) {
                s_scanReportUntil = 0;
                if (s_state != LS_SCANNING) scan->stop();
                bleLinkPrintSeen();
            }
        }
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

void bleLinkBegin() {
    s_linkMutex = xSemaphoreCreateMutex();
    s_replTx = xStreamBufferCreate(HOST_TO_XRP_BUFFER, 1);
    s_xppTx = xQueueCreate(8, sizeof(XppItem));
    s_rx = xQueueCreate(BLE_RX_QUEUE_DEPTH, sizeof(RxChunk));

    NimBLEDevice::init("XRP-Bridge");
    NimBLEDevice::setPower(9);
    NimBLEDevice::setMTU(g_settings.mtu);

    NimBLEScan *scan = NimBLEDevice::getScan();
    scan->setScanCallbacks(&s_scanCallbacks, true);  // want duplicates: lets us time adverts after reboot
    scan->setActiveScan(true);
    scan->setInterval(60);
    scan->setWindow(60);
    scan->setMaxResults(0);  // don't store results, callbacks only

    s_client = NimBLEDevice::createClient();
    s_client->setClientCallbacks(&s_clientCallbacks, false);
    bleLinkApplySettings();

    xTaskCreatePinnedToCore(linkTask, "bleLink", 8192, nullptr, 3, nullptr, 0);
    xTaskCreatePinnedToCore(txTask, "bleTx", 6144, nullptr, 4, nullptr, 0);
}

// ---------------------------------------------------------------------------
// Status output
// ---------------------------------------------------------------------------
void bleLinkPrintSeen() {
    uint32_t now = millis();
    portENTER_CRITICAL(&s_seenMux);
    SeenDevice copy[MAX_SEEN];
    size_t n = s_seenCount;
    memcpy(copy, s_seen, sizeof(copy));
    portEXIT_CRITICAL(&s_seenMux);
    consolePrintf("XRP devices heard since boot (%u):\r\n", (unsigned)n);
    for (size_t i = 0; i < n; i++) {
        consolePrintf("  %-20s [%s] rssi %4d dBm  adverts %-6lu last heard %lu ms ago%s\r\n", copy[i].name,
                      copy[i].addr, copy[i].rssi, (unsigned long)copy[i].count, (unsigned long)(now - copy[i].lastSeen),
                      nameMatchesTarget(copy[i].name) ? "  <- matches target" : "");
    }
    if (n == 0) consolePrintf("  none - is the XRP powered on and running its BLE REPL?\r\n");
}

void bleLinkPrintStatus() {
    uint32_t now = millis();
    consolePrintf("BLE link     : %s%s\r\n", bleLinkStateName(s_state), s_manualOff ? " (manually disconnected)" : "");
    consolePrintf("Target       : %s\r\n", g_settings.target[0] ? g_settings.target : "any XRP-* (first found)");
    if (s_state == LS_READY && s_client->isConnected()) {
        NimBLEConnInfo info = s_client->getConnInfo();
        consolePrintf("Connected to : %s [%s] for %lu s\r\n", s_connectedName, info.getAddress().toString().c_str(),
                      (unsigned long)((now - s_readySince) / 1000));
        consolePrintf("RSSI         : %d dBm\r\n", s_client->getRssi());
        consolePrintf("Link params  : interval %.2f ms, latency %u, supervision %u ms, MTU %u\r\n",
                      info.getConnInterval() * 1.25f, info.getConnLatency(), info.getConnTimeout() * 10, s_mtu);
        consolePrintf("Data channel : %s\r\n", s_dataWrite && s_dataNotify ? "yes (XPP)" : "no");
    } else if (s_haveLastAddr) {
        consolePrintf("Last XRP     : %s [%s]\r\n", s_connectedName, s_lastAddr.toString().c_str());
    }
    if (s_rebootInProgress) consolePrintf("Reboot       : in progress (STOP sent %lu ms ago)\r\n", (unsigned long)(now - s_stopSentAt));
    if (s_cycleRemaining) consolePrintf("Cycle test   : %lu cycles remaining\r\n", (unsigned long)s_cycleRemaining);
    consolePrintf("Host buffer  : %u bytes waiting for the XRP\r\n", (unsigned)xStreamBufferBytesAvailable(s_replTx));
}
