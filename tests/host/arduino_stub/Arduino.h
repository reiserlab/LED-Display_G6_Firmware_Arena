#pragma once
// Stand-in for the Teensy core, for host tests that compile a firmware source file as it is
// (tests/host/serial_framing_host_test.cpp). Only what src/SerialManager.cpp and the headers it
// includes use. The clock and the USB serial port are fakes the test drives.
#include <stddef.h>
#include <stdint.h>
#include <string.h>

uint32_t millis();
inline void yield() {}
template <typename T> constexpr T min(T a, T b) { return b < a ? b : a; }

struct HostSerial {
  void begin(long) {}
  int available();
  int availableForWrite();
  size_t write(const uint8_t *buf, size_t len);
  size_t write(uint8_t b) { return write(&b, 1); }
  void flush() {}
  int printf(const char *, ...) { return 0; }
};
extern HostSerial Serial;
