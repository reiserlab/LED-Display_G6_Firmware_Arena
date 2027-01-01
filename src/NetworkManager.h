#pragma once

#include <Arduino.h>
#include <QNEthernet.h>

// The Ethernet port's identity. There is no Ethernet command source: hosts
// speak the framed link over USB only (SerialManager.h). The TCP source of
// earlier firmware versions is in the git history before the framed link.
class NetworkManager {
 public:
  // GET_ETHERNET_IP_ADDRESS (0xC1). Empty: nothing starts the Ethernet interface.
  const char *ipAddress() const { return ""; }
  // Raw hardware MAC (6 bytes), the controller's identity in 0xC2. QNEthernet
  // reads it from the Teensy's HW_OCOTP fuses, so it is valid without a link.
  void macBytes(uint8_t out[6]) const { qindesign::network::Ethernet.macAddress(out); }
};
