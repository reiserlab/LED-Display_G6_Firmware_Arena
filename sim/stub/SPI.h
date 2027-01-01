#pragma once
#include <Arduino.h>
#include <EventResponder.h>
#define MSBFIRST 1
#define SPI_MODE0 0
#define SPI_MODE3 3
struct SPISettings{ SPISettings(){} SPISettings(uint32_t,uint8_t,uint8_t){} };
struct SPIClass;
// What is sent is counted and hashed (arena_sim.cpp); the panels answer (world.cpp).
namespace SimSpi { void sent(const void *data, size_t n); void transfer(const SPIClass *bus, const void *tx, void *rx, size_t n); void complete(EventResponder *e); }
struct SPIClass {
  void begin() {} void end() {} void beginTransaction(SPISettings) {} void endTransaction() {}
  uint8_t transfer(uint8_t v) { SimSpi::sent(&v, 1); return 0; }
  void transfer(const void *tx, void *rx, size_t n) { if (tx) SimSpi::sent(tx, n); SimSpi::transfer(this, tx, rx, n); }
  bool transfer(const void *tx, void *rx, size_t n, EventResponderRef e) { transfer(tx, rx, n); SimSpi::complete(&e); return true; }
  void setMOSI(uint8_t) {} void setMISO(uint8_t) {} void setSCK(uint8_t) {} void setCS(uint8_t) {}
};
extern SPIClass SPI, SPI1, SPI2;
