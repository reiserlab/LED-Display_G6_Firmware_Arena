// Host build of the firmware's reply-tail decoder (src/PanelTail.h), driven by
// tests/test_panel_tail_codec.py. Prints "kind:value" for every 16-bit word,
// then for each spec vector as a 5-byte reply received 0, 1 and 2 bits late.
#include <cstdint>
#include <cstdio>

#include "PanelTail.h"

static void put(const PanelTail::Message &m) { std::printf("%u:%u\n", (unsigned)m.kind, (unsigned)m.value); }

int main() {
  for (uint32_t w = 0; w < 65536; ++w) put(PanelTail::decode((uint16_t)w));

  static const uint16_t vectors[] = { 0x9FA0, 0xB38C, 0x8014, 0xFFD0, 0x100C, 0x1020, 0x1078, 0x206C, 0x0000, 0xFFFF };
  for (uint16_t v : vectors) {
    for (uint8_t bits = 0; bits <= PanelTail::kMaxShiftBits; ++bits) {
      // Confirmation 01 30 62, then the tail; received `bits` late in a 5-byte transaction.
      const uint64_t reply = ((uint64_t)0x013062 << 16) | v;   // 40 bits
      const uint64_t late  = reply >> bits;
      uint8_t rx[5];
      for (int i = 0; i < 5; ++i) rx[i] = (uint8_t)(late >> (8 * (4 - i)));
      put(PanelTail::decode(PanelTail::word(rx, bits)));
    }
  }
  return 0;
}
