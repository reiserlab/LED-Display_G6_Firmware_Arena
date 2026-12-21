// 1 ms averages of the conversions the metronome takes (src/Metronome.h).
//
// The metronome converts Analog In 1, Analog In 2 and the supply current
// between panel sends, so the number of conversions in a millisecond is not
// fixed: a conversion that would fall inside a send is skipped. Every
// millisecond the window is closed into one sample: per channel the mean of
// that millisecond's conversions, as counts x 16.
//   - A channel with no conversion in the window repeats its previous value
//     and is flagged held, so the 1 kHz record has no holes and a reader can
//     tell a measured value from a repeated one.
//   - Analog In 1 and 2 are flagged when a conversion of the window was at an
//     end of the ADC range (the input is clipped).
//
// Pure logic (no hardware): tests/host/stage1_host_test.cpp runs it.
#pragma once

#include <stdint.h>

namespace MsAvg {

constexpr uint8_t kChannels   = 3;   // 0 = Analog In 1, 1 = Analog In 2, 2 = supply current
constexpr uint8_t kChSupply   = 2;

// Sample flags (also the flags byte of GET_ANALOG_SAMPLES 0x97).
constexpr uint8_t kFlagHeld1    = 0x01;  // Analog In 1: no conversion, previous value repeated
constexpr uint8_t kFlagHeld2    = 0x02;  // Analog In 2: the same
constexpr uint8_t kFlagHeldSup  = 0x04;  // supply current: the same, or the board has none
constexpr uint8_t kFlagClip1    = 0x08;  // Analog In 1 at an end of the ADC range
constexpr uint8_t kFlagClip2    = 0x10;  // Analog In 2 at an end of the ADC range
constexpr uint8_t kFlagHeldAny  = kFlagHeld1 | kFlagHeld2;

struct Sample {
  uint16_t mean_x16[kChannels];  // counts x 16
  uint8_t  flags;
  uint8_t  n;                    // conversions of Analog In 1 in the window (saturating)
};
static_assert(sizeof(Sample) == 8, "the sample store is sized for 8-byte samples");

// One closed window: the stored sample, and the lowest and highest single
// conversion of the two analog inputs (for the over-range test of the log).
struct Closed {
  Sample   s;
  uint16_t min[2];
  uint16_t max[2];
};

class Window {
 public:
  // lo/hi: a conversion at or below lo, or at or above hi, counts as clipped.
  constexpr Window(uint16_t lo, uint16_t hi) : lo_(lo), hi_(hi) {}

  void add(uint8_t ch, uint16_t raw) {
    if (ch >= kChannels) return;
    sum_[ch] += raw;
    if (n_[ch] < 0xFFFF) ++n_[ch];
    if (raw < min_[ch]) min_[ch] = raw;
    if (raw > max_[ch]) max_[ch] = raw;
  }

  Closed close() {
    Closed c;
    c.s.flags = 0;
    for (uint8_t ch = 0; ch < kChannels; ++ch) {
      if (n_[ch] == 0) {
        c.s.flags |= (uint8_t)(kFlagHeld1 << ch);
      } else {
        last_x16_[ch] = (uint16_t)((sum_[ch] * 16u + n_[ch] / 2u) / n_[ch]);
      }
      c.s.mean_x16[ch] = last_x16_[ch];
      if (ch < 2) {
        // A held channel reports its previous value as min and max.
        c.min[ch] = n_[ch] ? min_[ch] : (uint16_t)(last_x16_[ch] >> 4);
        c.max[ch] = n_[ch] ? max_[ch] : (uint16_t)(last_x16_[ch] >> 4);
        if (n_[ch] && (min_[ch] <= lo_ || max_[ch] >= hi_)) c.s.flags |= (uint8_t)(kFlagClip1 << ch);
      }
    }
    c.s.n = (uint8_t)(n_[0] > 255 ? 255 : n_[0]);
    for (uint8_t ch = 0; ch < kChannels; ++ch) { sum_[ch] = 0; n_[ch] = 0; min_[ch] = 0xFFFF; max_[ch] = 0; }
    return c;
  }

 private:
  uint16_t lo_, hi_;
  uint32_t sum_[kChannels]      = {0, 0, 0};
  uint16_t n_[kChannels]        = {0, 0, 0};
  uint16_t min_[kChannels]      = {0xFFFF, 0xFFFF, 0xFFFF};
  uint16_t max_[kChannels]      = {0, 0, 0};
  uint16_t last_x16_[kChannels] = {0, 0, 0};
};

// A ring of the latest samples, numbered from 0 at boot. One writer (the
// metronome interrupt), readers in the main loop with the interrupt masked.
// The numbers are 32-bit: they wrap after 2^32 ms (49.7 days of uptime). The
// wrap is not handled (oldest() and read() then give wrong ranges until the
// next boot), and number 0xFFFFFFFF is not a sample a reader can ask for: on
// the wire it means "the latest" (GET_ANALOG_SAMPLES).
template <uint32_t N>   // N: a power of two
class Store {
 public:
  explicit constexpr Store(Sample *buf) : buf_(buf) {}
  void push(const Sample &s) { buf_[next_ & (N - 1)] = s; ++next_; }
  uint32_t next() const { return next_; }                      // number the next sample gets
  uint32_t oldest() const { return next_ > N ? next_ - N : 0; }  // lowest number still held
  // Copy up to `max` samples starting at number `first` (clamped to the
  // oldest held). Returns the count and sets `first` to the first returned.
  uint32_t read(uint32_t &first, uint32_t max, Sample *out) const {
    if (first < oldest()) first = oldest();
    if (first >= next_) { first = next_; return 0; }
    uint32_t n = next_ - first;
    if (n > max) n = max;
    for (uint32_t i = 0; i < n; ++i) out[i] = buf_[(first + i) & (N - 1)];
    return n;
  }

 private:
  Sample  *buf_;
  uint32_t next_ = 0;
};

}  // namespace MsAvg
