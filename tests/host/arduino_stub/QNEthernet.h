#pragma once
// Stand-in for QNEthernet: the types src/NetworkManager.h declares members of. SerialManager.h
// includes that header for ParsedCommand only; no network code is compiled or called.
#include <stdint.h>
namespace qindesign { namespace network {
struct EthernetClient {
  explicit operator bool() const { return false; }
  bool connected() { return false; }
};
struct EthernetServer { explicit EthernetServer(uint16_t) {} };
struct EthernetClass { void macAddress(uint8_t *) const {} };
inline EthernetClass Ethernet;
}}
