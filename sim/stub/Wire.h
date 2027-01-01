#pragma once
#include <Arduino.h>
void simDacSet();   // arena_sim.cpp: a digital input may see Analog Out
#include "../usb_c.h"
// Two devices, both on Wire: the analog-output DAC (MCP4725) and the PD chip (usb_c.cpp).
struct TwoWire : Stream {
  uint8_t addr = 0, tx[40], n = 0, rx[40], got = 0, left = 0, code_hi = 0, code_lo = 0;
  bool dac() { return this == &wire0() && addr == 0x60; }
  static TwoWire &wire0();
  void begin() {} void end() {} void setClock(uint32_t) {} void setSDA(uint8_t) {} void setSCL(uint8_t) {}
  void beginTransmission(uint8_t a) { addr = a; n = 0; }
  using Print::write;
  size_t write(uint8_t b) override { if (n < sizeof tx) tx[n++] = b; return 1; }
  uint8_t endTransmission(bool = true) {
    if (this == &wire0() && addr == UsbC::kAddress) return UsbC::i2cWrite(tx, n) ? 0 : 2;
    if (!dac()) return 2;   // no such device
    if (n == 2) { code_hi = tx[0] & 0x0F; code_lo = tx[1]; simDacSet(); }
    return 0;
  }
  uint8_t requestFrom(uint8_t a, uint8_t k, bool = true) {
    addr = a;
    if (this == &wire0() && addr == UsbC::kAddress) return got = left = (uint8_t)UsbC::i2cRead(rx, k < sizeof rx ? k : sizeof rx);
    if (!dac()) return left = 0;
    const uint8_t r[5] = {0xC0, uint8_t(code_hi << 4 | code_lo >> 4), uint8_t(code_lo << 4), 0, 0};
    memcpy(rx, r, 5);
    return got = left = 5;
  }
  int available() override { return left; }
  int read() override { return left ? rx[got - left--] : -1; }
};
extern TwoWire Wire, Wire1, Wire2;
inline TwoWire &TwoWire::wire0() { return Wire; }
