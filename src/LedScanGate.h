#pragma once
// Why an LED scan (0xDB, src/LedScan.h) may not start now: the three kinds of
// panel traffic the controller starts by itself after a restart, which use
// the same panels. The start is refused while one is due or running; nullptr
// when the scan may start.
//
//   start-up scan  the blank and presence scan (CommandProcessor::
//                  serviceLateBootBlank), due 3.5 s after the restart and once
//                  more 4 s later when a panel did not answer. It runs whatever
//                  the scan does and starts the fingerprints, which end a
//                  running scan with no error code. Flag 0x20 of the 0xD1 reply.
//   fingerprints   end a running scan (CommandProcessor::serviceLedScan).
//                  Flag 0x04 of the 0xD1 reply.
//   identity       waits while a scan runs (serviceIdentity); refused all the
//                  same, as before. Flag 0x02 of the 0xDE summary.
//
// A pure header: also compiled on the host (tests/host/stage1_host_test.cpp).
// The display check (CE_DISPLAY_ACTIVE) comes before this one, in the command.

namespace LedScanGate {

inline const char *startRefusal(bool boot_scan_pending, bool fingerprint_active, bool identity_active) {
  if (boot_scan_pending)  return "Start-up panel scan not done yet";
  if (fingerprint_active) return "Panel fingerprint sweep in progress";
  if (identity_active)    return "Panel identity sweep in progress";
  return nullptr;
}

}  // namespace LedScanGate
