// 1 ms averages of the conversions the metronome takes (src/Metronome.h).
//
// The metronome converts Analog In 1, Analog In 2 and the supply current
// between panel sends, so the number of conversions in a millisecond is not
// fixed: a conversion that would fall inside a send is skipped. Every
// millisecond the window is closed into one sample: per channel the mean of
// that millisecond's conversions, as counts x 16.
//
// A window has one conversion slot per metronome tick. In most of them the
// two analog inputs are converted, both at the same moment (one on each
// converter). Every seventh tick is a slow slot (is_slow_slot() below): there
// the converters take the signals that need about one value a millisecond,
// today the supply current. Both inputs give up the same slots, so their
// samples stay the mean of the same moments.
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

// Slow slots: every kSlowPeriod-th metronome tick. Slot `slot` (0 to
// slots - 1) of window (= sample) number `window` is the conversion of tick
// slots * window + slot - 1 (slot 0 is the last tick of the millisecond
// before: its conversion is collected in this window), and it is a slow slot
// when that tick number is a multiple of the period.
//   - With 8 slots a window has one slow slot, one slot earlier each
//     millisecond; one window in seven has two (slots 0 and 7). So a sample
//     is the mean of 7 conversions of each input (6 in one of seven) and of 1
//     conversion of the supply current (2 in one of seven).
//   - Why not a fixed slot: it would fall on the same few ticks of every
//     frame (8 ticks a millisecond, 20 a frame at 400 frames/s: every fourth
//     tick, with 20 panels always one with a panel send), and the supply
//     current would be measured at one point of the load ripple only.
//   - Why 7: a frame is a whole number of ticks that divides the metronome
//     rate (8000 = 2^6 x 5^3), so no frame length is a multiple of 7, and the
//     slow slots take every tick of the frame in turn: each once in 7 frames,
//     at every refresh rate.
// A reader finds the slow slots of a sample from its number.
constexpr uint8_t kSlowPeriod = 7;
constexpr bool is_slow_slot(uint32_t window, uint8_t slot, uint8_t slots) {
  return ((uint32_t)(slots % kSlowPeriod) * (window % kSlowPeriod) + slot + (kSlowPeriod - 1u)) % kSlowPeriod == 0;
}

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
  uint8_t  n;                    // conversions of Analog In 1 in the window (saturating): 7 or 6 with slow slots, else 8
};
static_assert(sizeof(Sample) == 8, "the sample store is sized for 8-byte samples");

// One closed window: the stored sample, and the lowest and highest single
// conversion of the two analog inputs (for the over-range test of the log).
struct Closed {
  Sample   s;
  uint16_t min[2];
  uint16_t max[2];
  uint8_t  sup_n;                // conversions behind the supply-current mean (0 = held): its weight in a longer mean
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
    c.sup_n = (uint8_t)(n_[kChSupply] > 255 ? 255 : n_[kChSupply]);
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
