#include "console.h"

#include <Arduino.h>

#include "ble_link.h"
#include "config.h"
#include "diag.h"
#include "host_link.h"

static char s_line[96];
static size_t s_lineLen = 0;

static void printHelp() {
    consolePrintf(
        "\r\nXRP BLE Bridge " BRIDGE_VERSION " - diagnostic console commands\r\n"
        "  help                  this list\r\n"
        "  status                link, USB and settings summary\r\n"
        "  stats [reset]         traffic / error / reconnect counters\r\n"
        "  history [n]           last n logged events (default 40, kept even with diag off)\r\n"
        "  diag on|off           detailed diagnostic logging (BOOT button toggles too)\r\n"
        "  trace on|off          hex dump every byte in both directions (very verbose)\r\n"
        "  scan [seconds]        list XRP robots in range (default 5 s)\r\n"
        "  target <name>|any     connect only to e.g. XRP-1a2b3c, or to the first XRP found\r\n"
        "  connect               (re)enable auto-connect and connect now\r\n"
        "  disconnect            drop the BLE link and stay disconnected\r\n"
        "  stop                  send ##XRPSTOP## now (XRP reboots, bridge reconnects)\r\n"
        "  cycle <n> [settle_ms] stress test: STOP + reconnect n times, then report\r\n"
        "  cycle off             cancel a running cycle test\r\n"
        "  stopmode off|auto|always  how host Ctrl-C maps to STOP (default auto)\r\n"
        "  stoptimeout <ms>      auto mode: wait this long for a prompt after Ctrl-C\r\n"
        "  hold on|off           keep host bytes while BLE is down and send on reconnect\r\n"
        "  mtu <23-517>          requested ATT MTU (default 247, XRP needs >= 203)\r\n"
        "  interval <min> <max>  requested connection interval in ms (default 15 15)\r\n"
        "  supervision <ms>      link supervision timeout (default 2000)\r\n"
        "  connecttimeout <ms>   GAP connect timeout (default 5000)\r\n"
        "  rssi <ms>|off         log link RSSI every <ms> while connected (e.g. rssi 250)\r\n"
        "  led <gpio>|off        onboard RGB LED pin (DevKitC-1 v1.0 = 48, v1.1 = 38)\r\n"
        "  save                  store settings in flash\r\n"
        "  defaults              restore default settings (then 'save')\r\n"
        "  reboot                restart the bridge\r\n"
        "BOOT button: short press = diag on/off, hold 2 s = send STOP\r\n\r\n");
}

static void printSettings() {
    consolePrintf("Settings     : diag %s, trace %s, hold %s, autoconnect %s, LED GPIO %d\r\n",
                  g_settings.diag ? "on" : "off", g_settings.trace ? "on" : "off",
                  g_settings.holdWhileDown ? "on" : "off", g_settings.autoConnect ? "on" : "off", g_settings.ledPin);
    consolePrintf("BLE params   : mtu %u, interval %u-%u ms, supervision %u ms, connect timeout %u ms\r\n", g_settings.mtu,
                  g_settings.connIntervalMinMs, g_settings.connIntervalMaxMs, g_settings.supervisionMs,
                  g_settings.connectTimeoutMs);
}

static void printStats() {
    const Stats &s = g_stats;
    consolePrintf("Traffic      : host->XRP %lu bytes + %lu XPP packets | XRP->host %lu bytes + %lu XPP packets\r\n",
                  (unsigned long)s.hostToXrpBytes, (unsigned long)s.hostToXrpXppPackets, (unsigned long)s.xrpToHostBytes,
                  (unsigned long)s.xrpToHostXppPackets);
    consolePrintf("BLE rx       : %lu REPL notifications, %lu REPL indications, %lu data notifications\r\n",
                  (unsigned long)s.replNotifications, (unsigned long)s.replIndications, (unsigned long)s.dataNotifications);
    consolePrintf("BLE writes   : %lu ok-or-failed, %lu failed, avg %lu ms, max %lu ms\r\n", (unsigned long)s.bleWrites,
                  (unsigned long)s.bleWriteFailures, (unsigned long)(s.bleWrites ? s.bleWriteTotalMs / s.bleWrites : 0),
                  (unsigned long)s.bleWriteMaxMs);
    consolePrintf("Losses       : host bytes dropped %lu, XRP bytes dropped %lu, rx queue overflows %lu, bad XPP %lu, "
                  "possibly truncated %lu\r\n",
                  (unsigned long)s.droppedHostBytes, (unsigned long)s.droppedXrpBytes, (unsigned long)s.rxQueueOverflows,
                  (unsigned long)s.badXppFromXrp, (unsigned long)s.fullSizeIndications);
    consolePrintf("Connections  : %lu attempts, %lu ok, %lu failed (last: %s)\r\n", (unsigned long)s.connectAttempts,
                  (unsigned long)s.connectSuccesses, (unsigned long)s.connectFailures,
                  s.connectFailures ? bleReasonName(s.lastConnectFailReason) : "-");
    consolePrintf("Disconnects  : %lu total, %lu unexpected (last: %s)\r\n", (unsigned long)s.disconnects,
                  (unsigned long)s.unexpectedDisconnects, s.disconnects ? bleReasonName(s.lastDisconnectReason) : "-");
    consolePrintf("STOP/reboot  : %lu STOPs sent, %lu cycles completed, %lu failed", (unsigned long)s.stopsSent,
                  (unsigned long)s.rebootCycles, (unsigned long)s.rebootCycleFailures);
    if (s.rebootCycles)
        consolePrintf(", reconnect time min %lu / avg %lu / max %lu ms", (unsigned long)s.rebootCycleMinMs,
                      (unsigned long)(s.rebootCycleTotalMs / s.rebootCycles), (unsigned long)s.rebootCycleMaxMs);
    consolePrintf("\r\n");
}

void consoleSetDiag(bool on) {
    g_settings.diag = on;
    LOGI("diagnostic mode %s", on ? "ON" : "OFF");
}

static bool parseOnOff(const char *arg, bool &out) {
    if (!arg) return false;
    if (!strcasecmp(arg, "on") || !strcmp(arg, "1") || !strcasecmp(arg, "true")) {
        out = true;
        return true;
    }
    if (!strcasecmp(arg, "off") || !strcmp(arg, "0") || !strcasecmp(arg, "false")) {
        out = false;
        return true;
    }
    return false;
}

static void handleLine(char *line) {
    char *cmd = strtok(line, " \t");
    if (!cmd) return;
    char *a1 = strtok(nullptr, " \t");
    char *a2 = strtok(nullptr, " \t");
    bool b;

    if (!strcasecmp(cmd, "help") || !strcmp(cmd, "?")) {
        printHelp();
    } else if (!strcasecmp(cmd, "status")) {
        consolePrintf("XRP BLE Bridge %s, up %lu s, free heap %lu\r\n", BRIDGE_VERSION, (unsigned long)(millis() / 1000),
                      (unsigned long)ESP.getFreeHeap());
        bleLinkPrintStatus();
        hostPrintStatus();
        printSettings();
    } else if (!strcasecmp(cmd, "stats")) {
        if (a1 && !strcasecmp(a1, "reset")) {
            statsReset();
            consolePrintf("stats reset\r\n");
        } else {
            printStats();
        }
    } else if (!strcasecmp(cmd, "history")) {
        printHistory(a1 ? atoi(a1) : 40);
    } else if (!strcasecmp(cmd, "diag") && parseOnOff(a1, b)) {
        consoleSetDiag(b);
    } else if (!strcasecmp(cmd, "trace") && parseOnOff(a1, b)) {
        g_settings.trace = b;
        LOGI("trace %s", b ? "ON" : "OFF");
    } else if (!strcasecmp(cmd, "hold") && parseOnOff(a1, b)) {
        g_settings.holdWhileDown = b;
        consolePrintf("hold %s\r\n", b ? "on" : "off");
    } else if (!strcasecmp(cmd, "scan")) {
        uint32_t secs = a1 ? atoi(a1) : 5;
        consolePrintf("listening for XRP adverts for %lu s...\r\n", (unsigned long)secs);
        bleLinkRequestScanReport(secs * 1000);
    } else if (!strcasecmp(cmd, "target") && a1) {
        if (!strcasecmp(a1, "any")) {
            g_settings.target[0] = 0;
        } else {
            strlcpy(g_settings.target, a1, sizeof(g_settings.target));
        }
        bleLinkForgetLocked();
        LOGI("target set to %s ('save' to keep, 'disconnect' + 'connect' to switch now)",
             g_settings.target[0] ? g_settings.target : "any XRP");
    } else if (!strcasecmp(cmd, "connect")) {
        g_settings.autoConnect = true;
        bleLinkRequestConnect();
    } else if (!strcasecmp(cmd, "disconnect")) {
        bleLinkRequestDisconnect();
    } else if (!strcasecmp(cmd, "stop")) {
        if (!bleLinkReady())
            consolePrintf("not connected - STOP can only be sent over a live link\r\n");
        else
            bleLinkSendStop("console command");
    } else if (!strcasecmp(cmd, "cycle") && a1) {
        if (!strcasecmp(a1, "off"))
            bleLinkStopCycleTest();
        else
            bleLinkStartCycleTest(atoi(a1), a2 ? atoi(a2) : 3000);
    } else if (!strcasecmp(cmd, "stopmode") && a1) {
        if (!strcasecmp(a1, "off")) g_settings.stopMode = STOP_OFF;
        else if (!strcasecmp(a1, "auto")) g_settings.stopMode = STOP_AUTO;
        else if (!strcasecmp(a1, "always")) g_settings.stopMode = STOP_ALWAYS;
        else { consolePrintf("stopmode off|auto|always\r\n"); return; }
        consolePrintf("stopmode %s\r\n", a1);
    } else if (!strcasecmp(cmd, "stoptimeout") && a1) {
        g_settings.stopTimeoutMs = constrain(atoi(a1), 200, 10000);
        consolePrintf("stoptimeout %u ms\r\n", g_settings.stopTimeoutMs);
    } else if (!strcasecmp(cmd, "mtu") && a1) {
        g_settings.mtu = constrain(atoi(a1), 23, 517);
        bleLinkApplySettings();
        consolePrintf("mtu %u (applies on next connect)\r\n", g_settings.mtu);
    } else if (!strcasecmp(cmd, "interval") && a1 && a2) {
        g_settings.connIntervalMinMs = constrain(atoi(a1), 8, 4000);
        g_settings.connIntervalMaxMs = constrain(atoi(a2), g_settings.connIntervalMinMs, 4000);
        bleLinkApplySettings();
        consolePrintf("interval %u-%u ms (applies on next connect)\r\n", g_settings.connIntervalMinMs,
                      g_settings.connIntervalMaxMs);
    } else if (!strcasecmp(cmd, "supervision") && a1) {
        g_settings.supervisionMs = constrain(atoi(a1), 100, 32000);
        bleLinkApplySettings();
        consolePrintf("supervision %u ms (applies on next connect)\r\n", g_settings.supervisionMs);
    } else if (!strcasecmp(cmd, "connecttimeout") && a1) {
        g_settings.connectTimeoutMs = constrain(atoi(a1), 500, 30000);
        bleLinkApplySettings();
        consolePrintf("connecttimeout %u ms\r\n", g_settings.connectTimeoutMs);
    } else if (!strcasecmp(cmd, "rssi") && a1) {
        int ms = !strcasecmp(a1, "off") ? 0 : constrain(atoi(a1), 50, 10000);
        bleLinkSetRssiLog(ms);
        consolePrintf("RSSI logging %s\r\n", ms ? "on" : "off");
    } else if (!strcasecmp(cmd, "led") && a1) {
        int pin = !strcasecmp(a1, "off") ? -1 : atoi(a1);
        if (pin != -1 && (pin < 0 || pin > 48)) {
            consolePrintf("led <0-48>|off\r\n");
            return;
        }
        g_settings.ledPin = (int8_t)pin;
        consolePrintf("LED pin %d ('save' to keep)\r\n", pin);
    } else if (!strcasecmp(cmd, "save")) {
        settingsSave();
        consolePrintf("settings saved\r\n");
    } else if (!strcasecmp(cmd, "defaults")) {
        settingsDefaults();
        bleLinkApplySettings();
        consolePrintf("defaults restored (not saved)\r\n");
    } else if (!strcasecmp(cmd, "reboot")) {
        consolePrintf("rebooting bridge...\r\n");
        delay(100);
        ESP.restart();
    } else {
        consolePrintf("unknown command '%s' - type 'help'\r\n", cmd);
    }
}

void consoleBegin() {
    consolePrintf("\r\n=== XRP BLE Bridge %s === type 'help' for commands, diag is %s\r\n", BRIDGE_VERSION,
                  g_settings.diag ? "ON" : "OFF");
}

static void pollStream(Stream &in) {
    while (in.available()) {
        int c = in.read();
        if (c == '\r' || c == '\n') {
            if (s_lineLen) {
                consolePrintf("\r\n");
                s_line[s_lineLen] = 0;
                handleLine(s_line);
                s_lineLen = 0;
            }
        } else if (c == 0x08 || c == 0x7F) {
            if (s_lineLen) {
                s_lineLen--;
                consolePrintf("\b \b");
            }
        } else if (c >= 0x20 && s_lineLen < sizeof(s_line) - 1) {
            s_line[s_lineLen++] = (char)c;
            consolePrintf("%c", c);  // echo
        }
    }
}

void consolePoll() {
    pollStream(Serial);
    pollStream(hostDiagStream());
}
