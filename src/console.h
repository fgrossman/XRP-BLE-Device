// Diagnostic console on UART0 (the board's "UART"/"COM" USB connector).
#pragma once

void consoleBegin();
void consolePoll();
void consoleSetDiag(bool on);
