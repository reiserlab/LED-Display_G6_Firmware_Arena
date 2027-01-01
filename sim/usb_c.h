// The PD chip and the power source behind src/PowerInput.cpp (usb_c.cpp).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <sstream>
#include <string>

struct Kept;
namespace UsbC {
struct Cable {
  bool chip = true;       // the board has the PD chip
  bool answers = true;    // and it answers on the I2C bus
  bool source = true;     // a source is seen on CC1
  bool speaks = true;     // it answers PD
  bool pd_on = true;      // the firmware's PD is on
  uint16_t ma = 5000;     // what it offers at 5 V
};
extern Cable cable;
constexpr uint8_t kAddress = 0x22;
bool i2cWrite(const uint8_t *b, size_t n);   // false: no acknowledge
size_t i2cRead(uint8_t *b, size_t n);
// The setting `power ...` after its first word: "" or what is wrong.
std::string set(std::istringstream &is, bool running);
void apply();
void kept(Kept &k, bool power);               // kept.h; `power`: the power was off
}
