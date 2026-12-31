#pragma once
#include <Arduino.h>
struct TwoWire: Stream { void begin(){} void end(){} void setClock(uint32_t){} void beginTransmission(uint8_t){} uint8_t endTransmission(bool=true){return 0;} uint8_t requestFrom(uint8_t,uint8_t,bool=true){return 0;} void setSDA(uint8_t){} void setSCL(uint8_t){} using Print::write; };
extern TwoWire Wire, Wire1, Wire2;
