#pragma once
// Stand-in for the Teensy Wire library, for host tests that compile a firmware source file as
// it is (tests/host/power_input_host_test.cpp). Only what src/PowerInput.cpp uses. The test
// supplies the bodies: a fake I2C bus with a fake FUSB302 on it.
#include <stddef.h>
#include <stdint.h>

struct HostWire {
  void beginTransmission(uint8_t addr);
  size_t write(uint8_t b);
  size_t write(const uint8_t *buf, size_t len);
  uint8_t endTransmission(bool stop = true);
  uint8_t requestFrom(uint8_t addr, uint8_t n);
  int read();
  int available();
};
extern HostWire Wire;
