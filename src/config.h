// XRP BLE Bridge - compile-time configuration
#pragma once

#include <Arduino.h>

#define BRIDGE_VERSION "1.0.0"

// ---------------------------------------------------------------------------
// USB identity presented to the computer.
// XRPWeb only lists serial ports whose VID/PID match a real XRP, so the bridge
// enumerates as an XRP (SparkFun XRP controller 0x1B4F:0x0046).
// Override with -DBRIDGE_USB_VID=... -DBRIDGE_USB_PID=... if needed.
// ---------------------------------------------------------------------------
#ifndef BRIDGE_USB_VID
#define BRIDGE_USB_VID 0x1B4F  // 6991
#endif
#ifndef BRIDGE_USB_PID
#define BRIDGE_USB_PID 0x0046  // 70
#endif
#define BRIDGE_USB_PRODUCT "XRP BLE Bridge"
#define BRIDGE_USB_MANUFACTURER "XRP-BLE-Device"

// ---------------------------------------------------------------------------
// Board pins
// ---------------------------------------------------------------------------
#ifndef BRIDGE_RGB_LED_PIN
#define BRIDGE_RGB_LED_PIN 48  // ESP32-S3-DevKitC-1 v1.0 (v1.1 boards use 38)
#endif
#ifndef BRIDGE_BUTTON_PIN
#define BRIDGE_BUTTON_PIN 0  // BOOT button
#endif

// Diagnostic console (UART0 -> the board's "UART"/"COM" USB connector)
#define DIAG_BAUD 115200

// ---------------------------------------------------------------------------
// XRP BLE protocol (matches XRP_MicroPython/ble/ble_uart_peripheral.py and
// XRPWeb/src/connections/bluetoothconnection.ts)
// ---------------------------------------------------------------------------
#define XRP_UART_SERVICE_UUID "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
#define XRP_REPL_WRITE_UUID   "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  // bridge -> XRP (write)
#define XRP_REPL_NOTIFY_UUID  "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  // XRP -> bridge (notify/indicate)
#define XRP_DATA_WRITE_UUID   "92ae6088-f24d-4360-b1b1-a432a8ed36ff"  // bridge -> XRP XPP packets
#define XRP_DATA_NOTIFY_UUID  "92ae6088-f24d-4360-b1b1-a432a8ed36fe"  // XRP -> bridge XPP packets

#define XRP_NAME_PREFIX "XRP"
#define XRP_STOP_MSG "##XRPSTOP##"

// The XRP sends REPL output in indications of up to 200 bytes
// (BLEUARTStream._flush). Any ATT MTU below this truncates output.
#define XRP_MAX_INDICATION 200

// XPP framing: [AA 55] [type] [len] [payload...] [55 AA]
#define XPP_START0 0xAA
#define XPP_START1 0x55
#define XPP_END0 0x55
#define XPP_END1 0xAA
#define XPP_MAX_PACKET (2 + 1 + 1 + 255 + 2)

// Buffers
#define HOST_TO_XRP_BUFFER 8192   // REPL bytes waiting to go to the XRP
#define BLE_RX_QUEUE_DEPTH 32     // notifications waiting to go to USB
#define BLE_RX_MAX_CHUNK 512
