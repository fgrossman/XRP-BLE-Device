// USB side: presents the bridge to the computer as an XRP USB-serial port,
// multiplexes REPL bytes and XPP packets the same way a cable-connected XRP
// does, and implements the STOP translation.
#pragma once

#include <Arduino.h>

void hostBegin();
void hostPoll();  // call from loop()
bool hostPortOpen();
Stream &hostDiagStream();  // diagnostic console on the second USB serial port
void hostPrintStatus();
