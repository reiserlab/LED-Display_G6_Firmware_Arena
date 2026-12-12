#pragma once

#include <Arduino.h>

// Non-blocking I2C master for the Qwiic / STEMMA QT jack (Wire1 = LPI2C3,
// SDA D17 / SCL D16).
//
// The Teensy Wire library busy-waits for a whole transaction, so a 0xB1
// transfer used to hold loop() for its wire time and a scan on a faulted bus
// for up to qwiic_i2c_scan_budget_ms. This module runs one transaction at a
// time from the LPI2C3 interrupt instead: start*() queues it and returns,
// the interrupt feeds the 4-entry command FIFO and drains received bytes,
// and poll() (called every loop()) only enforces the timeouts. loop() is
// never held for wire time; the cost per pass is a few register reads.
//
// The interrupt runs at a low priority (below the display's SPI/timer
// interrupts) and does a few hundred nanoseconds of work per FIFO event.
//
// One client at a time: the caller checks busy(), starts an operation, waits
// for done(), reads the result, and calls release(). Wire1.begin()/setClock()
// is still used for the pin and clock setup; nothing else may use Wire1.
namespace QwiicBus {

// Result codes. These are the I2C_TRANSFER (0xB1) status bytes.
constexpr uint8_t kOk        = 0;
constexpr uint8_t kNack      = 2;  // address or data byte not acknowledged
constexpr uint8_t kBusError  = 4;  // arbitration lost, FIFO error, pin stuck low, timeout
constexpr uint8_t kShortRead = 5;

constexpr uint8_t  kWriteMax = 251;  // largest wlen the 0xB1 length byte allows (hosts must stay <= 45, see tests/qwiic_sensors.py)
constexpr uint8_t  kReadMax  = 112;  // >= qwiic_i2c_read_byte_count_max and one scan result
constexpr uint32_t kOpTimeoutUs    = 50000;  // one transaction (a 251-byte write is 23 ms at 100 kHz)
constexpr uint32_t kDrainTimeoutUs = 5000;   // waiting for the bus to go idle after a NACK

void begin(uint32_t clock_hz);

// True from start*() until release().
bool busy();

// Write wlen bytes, then read rlen bytes under a repeated start, then STOP.
// wlen = 0 is a plain read, rlen = 0 a plain write, both zero an ACK probe.
// Returns false (and does nothing) if the bus is busy or an argument is out
// of range.
bool startTransfer(uint8_t addr, const uint8_t *wdata, uint8_t wlen, uint8_t rlen);

// ACK-probe every address in [addr_min, addr_max]. The result data is the
// list of addresses that answered. Aborts with kBusError on a bus fault or
// when budget_ms runs out.
bool startScan(uint8_t addr_min, uint8_t addr_max, uint32_t budget_ms);

// Call every loop(). Enforces the timeouts and recovers a stuck bus.
void poll();

// True once the started operation has a result.
bool done();

uint8_t        status();   // kOk / kNack / kBusError / kShortRead
const uint8_t *data();     // bytes read, or the scan's address list
uint8_t        dataLen();

// Back to idle; call after reading the result.
void release();

}  // namespace QwiicBus
