// Spread send: where each panel pair of a frame goes on the metronome's ticks.
//
// One timer (the metronome, src/Metronome.h) ticks at a fixed rate. A frame
// period is a whole number of ticks. A frame's panel pairs (one chip select =
// one panel on each SPI bus) are placed evenly on those ticks, at most one pair
// per tick:
//
//   pair k of n is due at tick  floor(k * ticks_per_frame / n)
//
//   8 kHz, 400 frames/s (20 ticks):  10 pairs = every second tick,
//                                    15 pairs = three ticks in four
//   8 kHz, 100 frames/s (80 ticks):  10 pairs = one tick in eight (no mode
//                                    has this rate; it is set with 0x16)
//
// The frame clock never slips: a frame boundary is every ticks_per_frame
// ticks, counted from the last configure(). What happens when a send is late:
//   - a pair that cannot start on its tick (the pair before it is still on the
//     wire, or the bus is held for a blocking transfer) starts on the next free
//     tick and is counted in late_slots;
//   - a frame that is not finished at the next boundary keeps going, one pair
//     per tick; the frame that should have started there is not sent
//     (skipped_frames + 1, skipped_slots + its pairs).
//
// Frames are whole: a frame that started is always sent to its last pair.
// Stop (finishNow) sends the rest of the frame in flight at once, one pair per
// tick, instead of on its slots.
//
// The first frame after configure(): the caller does not call onTick() until
// a frame is ready (it calls configure() instead), so the frame clock starts
// at the tick where the first frame is ready and not up to one frame period
// later.
//
// This file is pure logic (no hardware, no Arduino): the firmware's interrupt
// calls it, and tests/host/stage1_host_test.cpp runs it on the host.
#pragma once

#include <stdint.h>

namespace Spread {

// Tick, counted from the frame's first slot, at which pair `k` of `pairs` is due.
constexpr uint16_t slot_tick(uint16_t k, uint16_t ticks_per_frame, uint16_t pairs) {
  return pairs == 0 ? 0 : (uint16_t)(((uint32_t)k * ticks_per_frame) / pairs);
}

// A refresh rate the metronome can produce for `pairs` panel pairs: a whole
// number of ticks per frame, at least one tick per pair. This counts ticks,
// not time. A pair that is on the wire for longer than one tick (93 us at the
// build's 25 MHz SPI clock against the 125 us tick, so only with a slower
// clock set with 0xC5) takes two or more ticks, and a frame whose pairs then
// need more ticks than the frame period has loses frame starts
// (skipped_frames). At 8 kHz, 25 MHz and 400 frames/s, 20, 30 and 40 panels
// fit; 40 panels use every tick. (Measured on the bench 2026-12-21: a 12 kHz
// metronome, 83 us a tick, sent 40 panels at 200 frames/s; that rate was
// dropped.)
constexpr bool rate_valid(uint32_t metronome_hz, uint32_t refresh_hz, uint16_t pairs) {
  return refresh_hz != 0 && metronome_hz % refresh_hz == 0 &&
         metronome_hz / refresh_hz >= pairs && metronome_hz / refresh_hz <= 0xFFFFu;
}

struct Counters {
  uint32_t frames         = 0;   // frames started
  uint32_t late_slots     = 0;   // pairs sent after their tick
  uint32_t skipped_slots  = 0;   // pairs of frames that were not sent
  uint32_t skipped_frames = 0;   // frame starts dropped: the frame before was not finished
};

class Scheduler {
 public:
  // What the caller does on this tick. frame_start comes with send_pair 0
  // unless the bus is held; the caller prepares the frame first, then sends.
  struct Action {
    bool    frame_start = false;
    int16_t send_pair   = -1;     // pair to put on the wire now, or -1
  };

  // Set the frame period and restart the frame clock. Only while idle().
  void configure(uint16_t ticks_per_frame) {
    ticks_per_frame_ = ticks_per_frame;
    tick_in_period_  = 0;
  }
  uint16_t ticksPerFrame() const { return ticks_per_frame_; }

  // One metronome tick.
  //   frame_ready  a frame may start if this tick is a frame boundary
  //   pairs        pairs of the frame that would start (latched at its start)
  //   hold         nothing may be put on the wire on this tick
  Action onTick(bool frame_ready, uint16_t pairs, bool hold) {
    Action a;
    if (ticks_per_frame_ == 0) return a;
    if (tick_in_period_ == 0) {
      if (frame_active_) {
        // The frame before is not finished: a frame that was due here is dropped.
        if (frame_ready && pairs > 0) {
          ++c_.skipped_frames;
          c_.skipped_slots += pairs;
        }
      } else if (frame_ready && pairs > 0) {
        frame_active_ = true;
        finish_now_   = false;
        pairs_        = pairs;
        next_pair_    = 0;
        since_start_  = 0;
        ++c_.frames;
        a.frame_start = true;
      }
    }
    if (frame_active_ && !pair_in_flight_ && !hold && next_pair_ < pairs_) {
      const uint16_t due = slot_tick(next_pair_, ticks_per_frame_, pairs_);
      if (finish_now_ || since_start_ >= due) {
        if (!finish_now_ && since_start_ > due) ++c_.late_slots;
        a.send_pair     = (int16_t)next_pair_;
        pair_in_flight_ = true;
        ++next_pair_;
      }
    }
    if (frame_active_ && since_start_ < 0xFFFFFFFFu) ++since_start_;
    if (++tick_in_period_ >= ticks_per_frame_) tick_in_period_ = 0;
    return a;
  }

  // The pair on the wire is finished. True when it was the frame's last pair.
  bool onPairDone() {
    pair_in_flight_ = false;
    if (frame_active_ && next_pair_ >= pairs_) {
      frame_active_ = false;
      return true;
    }
    return false;
  }

  // Stop: the rest of the frame in flight goes out now, one pair per tick,
  // not on its slots (those pairs are not counted as late). No effect with
  // no frame in flight; it ends with the frame.
  void finishNow() {
    if (frame_active_) finish_now_ = true;
  }

  bool idle() const         { return !frame_active_ && !pair_in_flight_; }
  bool frameActive() const  { return frame_active_; }
  bool pairInFlight() const { return pair_in_flight_; }
  uint16_t pairs() const    { return pairs_; }

  const Counters &counters() const { return c_; }
  void clearCounters() { c_ = Counters(); }

 private:
  uint16_t ticks_per_frame_ = 0;
  uint16_t tick_in_period_  = 0;   // 0 = a frame boundary
  uint16_t pairs_           = 0;   // pairs of the frame being sent
  uint16_t next_pair_       = 0;
  uint32_t since_start_     = 0;   // ticks since the frame's first slot
  bool     frame_active_    = false;
  bool     pair_in_flight_  = false;
  bool     finish_now_      = false;   // Stop: the rest of this frame goes out one pair per tick
  Counters c_;
};

}  // namespace Spread
