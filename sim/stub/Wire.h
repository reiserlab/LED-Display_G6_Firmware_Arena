#pragma once
#include <Arduino.h>
void simDacSet();   // arena_sim.cpp: a digital input may see Analog Out
// The one device modeled is the analog-output DAC (MCP4725) on Wire.
struct TwoWire : Stream {
  uint8_t addr = 0, tx[3], n = 0, rx[5], left = 0, code_hi = 0, code_lo = 0;
  bool dac() { return this == &wire0() && addr == 0x60; }
  static TwoWire &wire0();
  void begin() {} void end() {} void setClock(uint32_t) {} void setSDA(uint8_t) {} void setSCL(uint8_t) {}
  void beginTransmission(uint8_t a) { addr = a; n = 0; }
  using Print::write;
  size_t write(uint8_t b) override { if (n < 3) tx[n++] = b; return 1; }
  uint8_t endTransmission(bool = true) {
    if (!dac()) return 2;   // no such device
    if (n == 2) { code_hi = tx[0] & 0x0F; code_lo = tx[1]; simDacSet(); }
    return 0;
  }
  uint8_t requestFrom(uint8_t a, uint8_t, bool = true) {
    addr = a;
    if (!dac()) return left = 0;
    const uint8_t r[5] = {0xC0, uint8_t(code_hi << 4 | code_lo >> 4), uint8_t(code_lo << 4), 0, 0};
    memcpy(rx, r, 5);
    return left = 5;
  }
  int available() override { return left; }
  int read() override { return left ? rx[5 - left--] : -1; }
};
extern TwoWire Wire, Wire1, Wire2;
inline TwoWire &TwoWire::wire0() { return Wire; }
