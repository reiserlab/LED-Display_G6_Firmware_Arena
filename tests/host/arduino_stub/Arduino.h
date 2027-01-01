#pragma once
// Stand-in for the Teensy core, for host tests that compile a firmware source file as it is
// (tests/host/serial_framing_host_test.cpp, file_upload_host_test.cpp). Only what those files and
// the headers they include use. The clock and the USB serial port are fakes the test drives.
#include <stddef.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

uint32_t millis();
uint32_t micros();
template <typename T> constexpr T min(T a, T b) { return b < a ? b : a; }

struct HostSerial {
  void begin(long) {}
  int available();
  int availableForWrite();
  size_t write(const uint8_t *buf, size_t len);
  size_t write(uint8_t b) { return write(&b, 1); }
  void flush() {}
};
extern HostSerial Serial;

struct Print {
  virtual ~Print() = default;
  virtual size_t write(uint8_t b) = 0;
  virtual size_t write(const uint8_t *buffer, size_t size) = 0;
};
