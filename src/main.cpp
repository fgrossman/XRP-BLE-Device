// XRP BLE Bridge
//
// Makes an XRP robot that is reachable only over Bluetooth LE look like an XRP
// plugged in with a USB cable, so XRPWeb talks to it through Web Serial while
// this board does all the BLE work - and reports in detail on everything that
// happens to the BLE link.
//
//   computer (XRPWeb) <== USB CDC "XRP" ==> ESP32-S3 <== BLE (NUS + XPP) ==> XRP
//                       diagnostic console: 2nd USB serial port, and UART0

#include <Arduino.h>

#include "ble_link.h"
#include "config.h"
#include "console.h"
#include "diag.h"
#include "host_link.h"

// ---------------------------------------------------------------------------
// Status LED (onboard WS2812)
//   blue blink   scanning          yellow     connecting / discovering
//   green        connected         magenta    rebooting after STOP
//   red blink    backoff after a failure     dim white  idle (disconnected)
//   a white flash every 2 s means diagnostic mode is on
// ---------------------------------------------------------------------------
static void setLed(uint8_t r, uint8_t g, uint8_t b) {
    static int8_t lastPin = -1;
    static uint32_t last = 0xFFFFFFFF;
    int8_t pin = g_settings.ledPin;
    if (pin != lastPin) {  // LED pin changed from the console: blank the old one
        if (lastPin >= 0) rgbLedWrite(lastPin, 0, 0, 0);
        lastPin = pin;
        last = 0xFFFFFFFF;
    }
    if (pin < 0) return;
    uint32_t v = (r << 16) | (g << 8) | b;
    if (v == last) return;
    last = v;
    rgbLedWrite(pin, r, g, b);
}

static void updateLed() {
    uint32_t now = millis();
    bool blink = (now / 250) % 2;
    if (g_settings.diag && now % 2000 < 60) {
        setLed(24, 24, 24);
        return;
    }
    if (bleLinkRebootInProgress()) {
        setLed(blink ? 20 : 4, 0, blink ? 20 : 4);
        return;
    }
    switch (bleLinkState()) {
        case LS_SCANNING: setLed(0, 0, blink ? 24 : 2); break;
        case LS_CONNECTING:
        case LS_DISCOVERING: setLed(20, 14, 0); break;
        case LS_READY: setLed(0, 20, 0); break;
        case LS_BACKOFF: setLed(blink ? 24 : 2, 0, 0); break;
        default: setLed(3, 3, 3); break;
    }
}

// ---------------------------------------------------------------------------
// BOOT button: short press toggles diag mode, hold 2 s sends STOP
// ---------------------------------------------------------------------------
static void pollButton() {
    static bool wasDown = false;
    static uint32_t downAt = 0;
    static bool longFired = false;
    bool down = digitalRead(BRIDGE_BUTTON_PIN) == LOW;
    uint32_t now = millis();
    if (down && !wasDown) {
        downAt = now;
        longFired = false;
    }
    if (down && !longFired && now - downAt > 2000) {
        longFired = true;
        if (bleLinkReady())
            bleLinkSendStop("BOOT button held");
        else
            LOGW("BOOT button held but BLE is not connected - no STOP sent");
    }
    if (!down && wasDown && !longFired && now - downAt > 30) consoleSetDiag(!g_settings.diag);
    wasDown = down;
}

void setup() {
    pinMode(BRIDGE_BUTTON_PIN, INPUT_PULLUP);
    settingsLoad();
    diagBegin();
    delay(50);
    consoleBegin();
    hostBegin();
    bleLinkBegin();
    LOGI("bridge started; target %s, stop mode %s", g_settings.target[0] ? g_settings.target : "any XRP",
         g_settings.stopMode == STOP_OFF ? "off" : g_settings.stopMode == STOP_AUTO ? "auto" : "always");
}

void loop() {
    hostPoll();
    consolePoll();
    pollButton();
    updateLed();
    delay(1);
}
