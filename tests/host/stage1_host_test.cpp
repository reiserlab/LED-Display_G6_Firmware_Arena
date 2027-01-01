// Host build of the pure headers of the stage 1 firmware work, driven by
// tests/test_stage1_host.py. Each check prints nothing; a failed check prints
// the line and makes the exit status 1. Compiled with the same headers the
// firmware uses, so a change there is tested here without a controller.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>

#include <vector>

#include "Crc.h"
#include "G6PanelProtocol.h"
#include "LedScanGate.h"
#include "MsAverage.h"
#include "OperatingMode.h"
#include "PatternFit.h"
#include "SpreadSchedule.h"

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAILED line %d: %s\n", __LINE__, #cond); ++failures; } } while (0)

// ---- Brightness range (G6PanelProtocol.h) ----
static void test_range() {
  CHECK(G6::range_max == 6);
  for (int r = 0; r <= 255; ++r) CHECK(G6::range_valid((uint8_t)r) == (r <= 6));

  // Per-trial byte: 0 = stored, 1..7 = range 0..6, above = refused.
  CHECK(!G6::trial_range_param_overrides(0));
  for (int p = 0; p <= 255; ++p) CHECK(G6::trial_range_param_valid((uint8_t)p) == (p <= 7));
  for (int p = 1; p <= 7; ++p) {
    CHECK(G6::trial_range_param_overrides((uint8_t)p));
    CHECK(G6::trial_range_from_param((uint8_t)p) == p - 1);
    CHECK(G6::range_valid(G6::trial_range_from_param((uint8_t)p)));
  }

  // A frame of blocks: the last byte of each block is the range.
  for (uint16_t blk : { G6::block_byte_count_gs2, G6::block_byte_count_gs16 }) {
    uint8_t frame[3 * 203];
    std::memset(frame, 0xFF, sizeof(frame));               // pixel bytes of any value never count
    for (int p = 0; p < 3; ++p) frame[p * blk + blk - 1] = (uint8_t)(p * 3);   // ranges 0, 3, 6
    CHECK(G6::first_block_with_bad_range(frame, 3, blk) == -1);
    frame[1 * blk + blk - 1] = 7;                           // one above the largest
    CHECK(G6::first_block_with_bad_range(frame, 3, blk) == 1);
    frame[0 * blk + blk - 1] = 255;                         // an old duty byte
    CHECK(G6::first_block_with_bad_range(frame, 3, blk) == 0);
    CHECK(G6::first_block_with_bad_range(frame, 0, blk) == -1);
  }

  // The PSRAM index block carries the range as its last byte, with even parity over the block.
  uint8_t block[G6::block_byte_count_psram_range];
  CHECK(G6::build_psram_index_block(block, 0x1234, G6::cmd_disp_psram_range_oneshot, 5) == G6::block_byte_count_psram_range);
  CHECK(block[G6::block_byte_count_psram_range - 1] == 5);
  unsigned ones = 0;
  for (uint8_t b : block) ones += (unsigned)__builtin_popcount(b);
  CHECK((ones & 1u) == 0);

  // Trigger edge flags of panel command 0x07: bit 0 only.
  CHECK(G6::trig_edge_rising == 0x01);
  CHECK(G6::trig_edge_flags_mask == 0x01);
}

// ---- Header parity (G6PanelProtocol.h) ----
// compute_parity_bit() folds the bytes four at a time. It must give the bit
// the panel checks: even parity over the version bits, the command and every
// payload byte, counted bit by bit here.
static uint8_t parity_bit_by_bit(uint8_t version_byte, uint8_t cmd, const uint8_t *payload, size_t n) {
  unsigned ones = 0;
  for (int b = 0; b < 7; ++b) ones += (version_byte >> b) & 1u;
  for (int b = 0; b < 8; ++b) ones += (cmd >> b) & 1u;
  for (size_t i = 0; i < n; ++i) {
    for (int b = 0; b < 8; ++b) ones += (payload[i] >> b) & 1u;
  }
  return (uint8_t)(ones & 1u);
}

static void test_parity() {
  uint32_t seed = 0x2026C0DEu;
  auto next = [&seed]() { seed = seed * 1664525u + 1013904223u; return (uint8_t)(seed >> 24); };
  uint8_t buf[8 + 300];
  // Every payload length from 0 to 300 (a 16-level block has 201, a panel
  // firmware page 267), at every alignment of its first byte, with random bytes.
  for (size_t len = 0; len <= 300; ++len) {
    for (size_t off = 0; off < 8; ++off) {
      for (size_t i = 0; i < sizeof(buf); ++i) buf[i] = next();
      const uint8_t version = next(), cmd = next();
      CHECK(G6::compute_parity_bit(version, cmd, buf + off, len) == parity_bit_by_bit(version, cmd, buf + off, len));
      // The parity bit of the header byte passed in is not part of the count.
      CHECK(G6::compute_parity_bit((uint8_t)(version ^ 0x80), cmd, buf + off, len) ==
            G6::compute_parity_bit(version, cmd, buf + off, len));
    }
  }
  // One bit changed anywhere in the payload changes the parity.
  for (size_t len : { (size_t)1, (size_t)3, (size_t)4, (size_t)5, (size_t)51, (size_t)201 }) {
    for (size_t i = 0; i < len; ++i) buf[i] = next();
    const uint8_t before = G6::compute_parity_bit(0x01, 0x31, buf, len);
    for (size_t i = 0; i < len; ++i) {
      for (int b = 0; b < 8; ++b) {
        buf[i] ^= (uint8_t)(1u << b);
        CHECK(G6::compute_parity_bit(0x01, 0x31, buf, len) == (before ^ 1));
        buf[i] ^= (uint8_t)(1u << b);
      }
    }
  }
  // A stamped block of each display size validates; a changed bit does not.
  for (uint16_t blk : { G6::block_byte_count_gs2, G6::block_byte_count_gs16, G6::block_byte_count_psram_range }) {
    uint8_t block[203];
    for (size_t i = 0; i < sizeof(block); ++i) block[i] = next();
    block[0] = G6::header_version_v1;
    G6::stamp_header_parity(block, blk);
    CHECK((block[0] & 0x7F) == G6::header_version_v1);
    CHECK(G6::validate_parity(block, blk));
    unsigned ones = 0;
    for (uint16_t i = 0; i < blk; ++i) ones += (unsigned)__builtin_popcount(block[i]);
    CHECK((ones & 1u) == 0);   // even over the whole block, parity bit included
    block[blk - 1] ^= 0x10;
    CHECK(!G6::validate_parity(block, blk));
  }
}

// ---- Spread send (SpreadSchedule.h) ----
// Runs the scheduler for `ticks` ticks. A pair put on the wire at tick t is
// finished `pair_ticks_x10 / 10` ticks later (10 = exactly one tick: it ends
// before the next tick's interrupt). Returns the tick of every pair sent.
struct SpreadRun {
  std::vector<uint32_t> pair_tick;     // tick at which each pair went out
  std::vector<uint32_t> frame_tick;    // tick of each frame start
  std::vector<uint32_t> frame_end;     // tick in which each frame's last pair finished
};
static SpreadRun run_spread(Spread::Scheduler &s, uint32_t ticks, uint16_t pairs, uint32_t pair_ticks_x10,
                            uint32_t hold_from = 0, uint32_t hold_to = 0, bool ready = true) {
  SpreadRun r;
  bool on_wire = false;
  uint32_t done_x10 = 0;   // time (ticks x 10) at which the pair on the wire finishes
  for (uint32_t t = 0; t < ticks; ++t) {
    // Completions that happened before this tick's interrupt.
    if (on_wire && done_x10 <= t * 10) {
      on_wire = false;
      if (s.onPairDone()) r.frame_end.push_back(t - 1);
    }
    const bool hold = t >= hold_from && t < hold_to;
    const Spread::Scheduler::Action a = s.onTick(ready, pairs, hold);
    if (a.frame_start) r.frame_tick.push_back(t);
    if (a.send_pair >= 0) {
      CHECK(!on_wire);                       // never two pairs on the wire
      on_wire = true;
      done_x10 = t * 10 + pair_ticks_x10;
      r.pair_tick.push_back(t);
    }
  }
  return r;
}

static void test_spread() {
  using Spread::rate_valid;
  using Spread::slot_tick;
  // The placements the plan names.
  for (int k = 0; k < 10; ++k) CHECK(slot_tick((uint16_t)k, 20, 10) == 2 * k);          // 8 kHz, 20 panels: every second tick
  {
    // 8 kHz, 30 panels: three ticks in four.
    bool used[20] = {};
    for (int k = 0; k < 15; ++k) { const uint16_t t = slot_tick((uint16_t)k, 20, 15); CHECK(t < 20 && !used[t]); used[t] = true; }
    for (int q = 0; q < 5; ++q) {
      CHECK(used[4 * q] && used[4 * q + 1] && used[4 * q + 2] && !used[4 * q + 3]);
    }
  }
  for (int k = 0; k < 10; ++k) CHECK(slot_tick((uint16_t)k, 80, 10) == 8 * k);          // 100 frames/s (0x16): one tick in eight
  for (int k = 0; k < 10; ++k) CHECK(slot_tick((uint16_t)k, 40, 10) == 4 * k);          // 200 frames/s, 20 panels
  for (int k = 0; k < 20; ++k) CHECK(slot_tick((uint16_t)k, 40, 20) == 2 * k);          // 200 frames/s, 40 panels
  CHECK(slot_tick(3, 20, 0) == 0);

  // Rates the metronome can produce.
  CHECK(rate_valid(8000, 400, 10) && rate_valid(8000, 400, 15) && rate_valid(8000, 400, 20));
  CHECK(!rate_valid(8000, 400, 21));           // fewer ticks than pairs
  CHECK(rate_valid(8000, 100, 15) && rate_valid(8000, 800, 10) && !rate_valid(8000, 800, 15));
  CHECK(!rate_valid(8000, 300, 10) && !rate_valid(8000, 1200, 10) && !rate_valid(8000, 0, 10));
  CHECK(rate_valid(8000, 1, 10));              // 8000 ticks per frame fit the 16-bit count
  CHECK(!rate_valid(96000, 1, 10));            // 96000 do not
  // Every row of the mode table passes the rule at the metronome rate, up to
  // 40 panels. The rule counts ticks, not time: whether the pairs also fit
  // depends on how long a pair is on the wire (the slow-clock case below).
  for (uint8_t m = 0; m < OpMode::kCount; ++m) {
    for (uint16_t pairs : { (uint16_t)10, (uint16_t)15, (uint16_t)20 }) CHECK(rate_valid(8000, OpMode::table[m].refresh_hz, pairs));
  }

  // Nothing is sent before configure(), or with no frame ready.
  {
    Spread::Scheduler s;
    CHECK(s.idle());
    SpreadRun r = run_spread(s, 50, 10, 7);
    CHECK(r.pair_tick.empty() && r.frame_tick.empty());
    s.configure(20);
    r = run_spread(s, 50, 10, 7, 0, 0, /*ready=*/false);
    CHECK(r.pair_tick.empty() && s.idle() && s.counters().frames == 0);
    r = run_spread(s, 50, 0, 7);              // a frame of no pairs is not started
    CHECK(r.pair_tick.empty() && s.counters().frames == 0);
  }

  // 400 frames/s (both modes), 20 and 30 panels: a pair (93 us) is shorter
  // than a tick (125 us). 100 frames/s (a rate set with 0x16). Then 200 and
  // 100 frames/s with a slow SPI clock, where a pair (1.2 ticks) is longer
  // than a tick and takes two. No late or skipped slots.
  struct Case { uint16_t tpf, pairs; uint32_t pair_x10; };
  for (const Case c : { Case{20, 10, 8}, Case{20, 15, 8}, Case{80, 10, 8}, Case{80, 15, 8},
                        Case{40, 10, 12}, Case{40, 15, 12}, Case{80, 15, 12} }) {
    Spread::Scheduler s;
    s.configure(c.tpf);
    const uint32_t frames = 7;
    SpreadRun r = run_spread(s, frames * c.tpf, c.pairs, c.pair_x10);
    CHECK(r.frame_tick.size() == frames);
    CHECK(r.pair_tick.size() == frames * c.pairs);
    for (uint32_t f = 0; f < r.frame_tick.size(); ++f) CHECK(r.frame_tick[f] == f * c.tpf);   // the frame clock is rigid
    for (uint32_t i = 0; i < r.pair_tick.size(); ++i) {
      const uint32_t f = i / c.pairs, k = i % c.pairs;
      CHECK(r.pair_tick[i] == f * c.tpf + Spread::slot_tick((uint16_t)k, c.tpf, c.pairs));
    }
    CHECK(s.counters().frames == frames);
    CHECK(s.counters().late_slots == 0 && s.counters().skipped_slots == 0 && s.counters().skipped_frames == 0);
    // The frame-start output falls well inside the frame period.
    CHECK(r.frame_end.size() >= frames - 1);
    for (uint32_t f = 0; f < r.frame_end.size(); ++f) CHECK(r.frame_end[f] < (f + 1) * c.tpf);
  }

  // 40 panels (20 pairs) at 400 frames/s: a pair (0.75 tick) on every tick,
  // nothing late. With a pair longer than a tick (1.2 ticks: a slow SPI
  // clock) each pair takes two ticks, 20 pairs take 40 ticks and the frame
  // period is 20: every second frame start is dropped. rate_valid() passes
  // both (it counts ticks, not time); the second shows in the counters.
  {
    Spread::Scheduler s;
    s.configure(20);
    SpreadRun r = run_spread(s, 8 * 20, 20, 8);
    CHECK(r.frame_tick.size() == 8 && r.pair_tick.size() == 160);
    CHECK(s.counters().late_slots == 0 && s.counters().skipped_frames == 0);
  }
  {
    Spread::Scheduler s;
    s.configure(20);
    run_spread(s, 8 * 20, 20, 12);
    CHECK(s.counters().frames == 4 && s.counters().skipped_frames == 4);
    CHECK(s.counters().skipped_slots == 4 * 20);
    CHECK(s.counters().late_slots > 0);
  }

  // The bus is held for 5 ticks (a blocking transfer): the pairs due then go
  // out late, one per tick, are counted, and the frame still ends in time.
  {
    Spread::Scheduler s;
    s.configure(20);
    SpreadRun r = run_spread(s, 40, 10, 8, /*hold_from=*/3, /*hold_to=*/8);
    CHECK(r.pair_tick.size() == 20);
    CHECK(r.pair_tick[1] == 2 && r.pair_tick[2] == 8 && r.pair_tick[3] == 9 && r.pair_tick[4] == 10);
    CHECK(r.pair_tick[5] == 11 && r.pair_tick[6] == 12);       // back on its own tick
    CHECK(s.counters().late_slots == 4);                       // pairs 2, 3, 4, 5 (due 4, 6, 8, 10)
    CHECK(s.counters().skipped_frames == 0 && s.counters().frames == 2);
  }
  // Held at the frame boundary: the frame starts (the output rises), its first pair is late.
  {
    Spread::Scheduler s;
    s.configure(20);
    SpreadRun r = run_spread(s, 20, 10, 8, 0, 3);
    CHECK(r.frame_tick.size() == 1 && r.frame_tick[0] == 0);
    CHECK(r.pair_tick[0] == 3 && r.pair_tick[1] == 4 && r.pair_tick[2] == 5 && r.pair_tick[3] == 6);
    CHECK(s.counters().late_slots == 3);                       // pairs 0, 1, 2 (due 0, 2, 4); pair 3 goes on its tick 6
  }

  // A frame that cannot finish in its period: pairs that take 2.5 ticks, one
  // tick apart. The frame keeps going, the next frame start is dropped and
  // its pairs are counted as skipped; the clock does not slip.
  {
    Spread::Scheduler s;
    s.configure(10);
    SpreadRun r = run_spread(s, 60, 10, 25);
    CHECK(!r.frame_tick.empty() && r.frame_tick[0] == 0);
    for (uint32_t f : r.frame_tick) CHECK(f % 10 == 0);        // frames only start on boundaries
    CHECK(s.counters().skipped_frames >= 2);
    CHECK(s.counters().skipped_slots == s.counters().skipped_frames * 10);
    CHECK(s.counters().late_slots > 0);
    CHECK(s.counters().frames + s.counters().skipped_frames == 6);   // every boundary is a frame or a skip
  }

  // Stop: the rest of the frame in flight goes out at once, one pair per
  // tick, and the frame is whole. Nothing is counted late or skipped, and no
  // frame start is counted as dropped while no frame is wanted.
  {
    Spread::Scheduler s;
    s.configure(80);                           // 100 frames/s: one pair every 8 ticks
    uint32_t sent = 0, ticks = 0;
    bool ended = false;
    for (int t = 0; t < 12; ++t, ++ticks) {    // pairs 0 and 1 sent (ticks 0, 8)
      const Spread::Scheduler::Action a = s.onTick(true, 10, false);
      if (a.send_pair >= 0) { ++sent; CHECK(!s.onPairDone()); }
    }
    CHECK(sent == 2 && s.frameActive());
    s.finishNow();
    for (int t = 0; t < 100 && !ended; ++t, ++ticks) {   // no frame is wanted from here on
      const Spread::Scheduler::Action a = s.onTick(false, 10, false);
      CHECK(!a.frame_start);
      if (a.send_pair >= 0) { CHECK(a.send_pair == (int16_t)sent); ++sent; ended = s.onPairDone(); }
    }
    CHECK(ended && sent == 10 && s.idle());
    CHECK(ticks == 12 + 8);                    // the 8 pairs left took 8 ticks, not 64
    CHECK(s.counters().late_slots == 0 && s.counters().skipped_slots == 0 && s.counters().skipped_frames == 0);
    s.finishNow();                             // no frame in flight: no effect on the next frame
    s.configure(20);
    SpreadRun r = run_spread(s, 20, 10, 8);
    CHECK(r.pair_tick.size() == 10 && r.pair_tick[1] == 2 && r.pair_tick[9] == 18);
  }
  // A frame boundary that passes during a long frame with nothing due there is not a skipped frame.
  {
    Spread::Scheduler s;
    s.configure(10);
    bool on_wire = false;
    uint32_t done = 0;
    for (uint32_t t = 0; t < 30; ++t) {
      if (on_wire && done <= t) { on_wire = false; s.onPairDone(); }
      const Spread::Scheduler::Action a = s.onTick(t == 0, 10, false);   // one frame only, pairs of 2 ticks
      if (a.send_pair >= 0) { on_wire = true; done = t + 2; }
    }
    CHECK(s.counters().frames == 1 && s.counters().skipped_frames == 0 && s.counters().skipped_slots == 0);
  }
  // The first frame: the caller keeps the clock at a boundary (configure(),
  // no onTick()) until a frame is ready, so it starts on that tick. Ticked
  // from the start instead, it would start at the next boundary, tick 80.
  {
    Spread::Scheduler s;
    uint32_t start = 0xFFFF;
    for (uint32_t t = 0; t < 40; ++t) {
      const bool ready = t >= 7;
      if (!ready) { s.configure(80); continue; }
      const Spread::Scheduler::Action a = s.onTick(ready, 10, false);
      if (a.frame_start) start = t;
      if (a.send_pair >= 0) s.onPairDone();
    }
    CHECK(start == 7);
  }
  {
    Spread::Scheduler s;
    // The pair count is taken at the frame start: a change during the frame waits.
    s.configure(20);
    Spread::Scheduler::Action a = s.onTick(true, 10, false);
    CHECK(a.frame_start && a.send_pair == 0 && s.pairs() == 10);
    CHECK(!s.onPairDone());
    a = s.onTick(true, 15, false);
    CHECK(!a.frame_start && s.pairs() == 10);
    s.clearCounters();
    CHECK(s.counters().frames == 0 && s.counters().skipped_slots == 0);
  }
}

// ---- 1 ms averages (MsAverage.h) ----
static void test_ms_average() {
  MsAvg::Window w(32, 4095 - 32);
  // Four conversions of Analog In 1, three of Analog In 2, eight of the supply.
  for (uint16_t v : { 1000, 1001, 1002, 1003 }) w.add(0, v);
  for (uint16_t v : { 2000, 2000, 2003 }) w.add(1, v);
  for (int i = 0; i < 8; ++i) w.add(MsAvg::kChSupply, 500);
  MsAvg::Closed c = w.close();
  CHECK(c.s.flags == 0);
  CHECK(c.s.mean_x16[0] == 16024);            // 1001.5 x 16
  CHECK(c.s.mean_x16[1] == 32016);            // 2001 x 16
  CHECK(c.s.mean_x16[2] == 8000);
  CHECK(c.s.n == 4);
  CHECK(c.min[0] == 1000 && c.max[0] == 1003 && c.min[1] == 2000 && c.max[1] == 2003);

  // A millisecond with no conversion of Analog In 2 and none of the supply:
  // the previous values are repeated and flagged held.
  w.add(0, 1200);
  c = w.close();
  CHECK(c.s.flags == (MsAvg::kFlagHeld2 | MsAvg::kFlagHeldSup));
  CHECK(c.s.mean_x16[0] == 1200 * 16 && c.s.mean_x16[1] == 32016 && c.s.mean_x16[2] == 8000);
  CHECK(c.min[1] == 2001 && c.max[1] == 2001);
  CHECK(c.s.n == 1);

  // An empty millisecond: everything held.
  c = w.close();
  CHECK(c.s.flags == (MsAvg::kFlagHeld1 | MsAvg::kFlagHeld2 | MsAvg::kFlagHeldSup));
  CHECK((c.s.flags & MsAvg::kFlagHeldAny) == MsAvg::kFlagHeldAny && c.s.n == 0);
  CHECK(c.s.mean_x16[0] == 1200 * 16);

  // Clipped inputs: at either end of the ADC range, per channel; the supply has no clip flag.
  w.add(0, 4095); w.add(0, 2000); w.add(1, 2000); w.add(MsAvg::kChSupply, 4095);
  c = w.close();
  CHECK(c.s.flags == MsAvg::kFlagClip1);
  w.add(0, 2000); w.add(1, 10); w.add(MsAvg::kChSupply, 1);
  c = w.close();
  CHECK(c.s.flags == MsAvg::kFlagClip2);
  w.add(0, 33); w.add(1, 4095 - 33); w.add(MsAvg::kChSupply, 1);   // just inside the guard
  c = w.close();
  CHECK(c.s.flags == 0);
  w.add(7, 123);                               // a channel that does not exist is ignored
  for (int i = 0; i < 300; ++i) w.add(0, 100);
  c = w.close();
  CHECK(c.s.n == 255 && c.s.mean_x16[0] == 1600);
  // Full scale times 16 fits the 16-bit field.
  for (int i = 0; i < 12; ++i) w.add(0, 4095);
  c = w.close();
  CHECK(c.s.mean_x16[0] == 65520);

  // Slow slots: slot s of window w is the conversion of tick 8 w + s - 1
  // (slot 0 is the last tick of the millisecond before: its conversion is
  // collected in this window), and every seventh tick is a slow slot.
  {
    uint32_t total = 0;
    for (uint32_t w2 = 1; w2 <= 7 * 40; ++w2) {
      int slow = 0;
      for (uint8_t slot = 0; slot < 8; ++slot) {
        const bool is = MsAvg::is_slow_slot(w2, slot, 8);
        CHECK(is == ((8 * w2 + slot - 1) % 7 == 0));
        slow += is;
      }
      // One slow slot in a window, two (slots 0 and 7) in one window of seven:
      // the supply current has a value every millisecond, the inputs 7 or 6.
      CHECK(slow == (w2 % 7 == 1 ? 2 : 1));
      if (slow == 2) CHECK(MsAvg::is_slow_slot(w2, 0, 8) && MsAvg::is_slow_slot(w2, 7, 8));
      total += (uint32_t)slow;
    }
    CHECK(total == 8 * 40);                                    // 8 slow slots in 7 ms
    // The same rule far from 0: window numbers are 32-bit.
    CHECK(MsAvg::is_slow_slot(0xFFFFFFFFu, 2, 8) == ((8ull * 0xFFFFFFFFull + 2 - 1) % 7 == 0));
    CHECK(MsAvg::is_slow_slot(0xFFFFFFF0u, 5, 8) == ((8ull * 0xFFFFFFF0ull + 5 - 1) % 7 == 0));
  }
  // Against the frame: the slow slots take every tick of a frame in turn, each
  // exactly once in 7 frames, at every frame length the metronome can have
  // (20 ticks = 400 frames/s; 32 = 250; 80 = 100; 10 = 800; 16 = 500 ...). A
  // fixed slot of the millisecond would take 5 of the 20 ticks only.
  for (uint32_t frame : { 20u, 32u, 80u, 10u, 16u, 40u, 64u, 160u, 8000u }) {
    std::vector<int> hits(frame, 0);
    // 7 frames = 7 * frame ticks, from tick 8 (window 1, slot 1) on.
    for (uint32_t t = 8; t < 8 + 7 * frame; ++t) {
      const uint32_t w2 = (t + 1) / 8;
      const uint8_t slot = (uint8_t)((t + 1) % 8);
      if (MsAvg::is_slow_slot(w2, slot, 8)) ++hits[t % frame];
    }
    for (uint32_t t = 0; t < frame; ++t) CHECK(hits[t] == 1);
  }
  // The supply mean of a window, weighted with its conversion count
  // (Closed::sup_n, as the 0x9B window does), gives every conversion and so
  // every tick of the frame the same weight. Unweighted, the two conversions
  // of a two-slot window would count half (at 250 frames/s always the same 8
  // of the 32 ticks). Probe: the supply reads 1000 at one tick of the frame
  // and 0 elsewhere; over 56 frames (a whole number of windows) every tick is
  // met 8 times.
  for (uint32_t frame : { 20u, 32u, 80u }) {
    for (uint32_t probe = 0; probe < frame; ++probe) {
      MsAvg::Window win(0, 0xFFFF);
      uint32_t weighted = 0, count = 0, plain_x16 = 0, plain_n = 0;
      for (uint32_t w2 = 1; w2 <= 7 * frame; ++w2) {
        for (uint8_t slot = 0; slot < 8; ++slot) {
          const uint32_t t = 8 * w2 + slot - 1;
          if (MsAvg::is_slow_slot(w2, slot, 8)) win.add(MsAvg::kChSupply, t % frame == probe ? 1000 : 0);
        }
        const MsAvg::Closed c = win.close();
        CHECK(c.sup_n == (w2 % 7 == 1 ? 2 : 1));
        weighted += (uint32_t)c.s.mean_x16[MsAvg::kChSupply] * c.sup_n / 16;
        count += c.sup_n;
        plain_x16 += c.s.mean_x16[MsAvg::kChSupply];
        ++plain_n;
      }
      CHECK(count == 8 * frame && weighted == 8 * 1000);         // the same for every tick of the frame
      if (frame == 32) CHECK(plain_n == 7 * frame && (plain_x16 / 16 == 8000 || plain_x16 / 16 == 4000));
    }
  }
  {
    int fixed[20] = {}, used = 0;
    for (uint32_t w2 = 1; w2 <= 40; ++w2) ++fixed[(8 * w2 + 3 - 1) % 20];
    for (int t = 0; t < 20; ++t) used += fixed[t] != 0;
    CHECK(used == 5);
  }

  // The store: numbered from 0, the oldest are overwritten, a read is clamped.
  static MsAvg::Sample buf[8];
  MsAvg::Store<8> st(buf);
  MsAvg::Sample out[8];
  uint32_t first = 0;
  CHECK(st.next() == 0 && st.oldest() == 0 && st.read(first, 8, out) == 0 && first == 0);
  for (uint16_t i = 0; i < 5; ++i) { MsAvg::Sample smp{}; smp.mean_x16[0] = i; st.push(smp); }
  first = 2;
  CHECK(st.read(first, 8, out) == 3 && first == 2 && out[0].mean_x16[0] == 2 && out[2].mean_x16[0] == 4);
  first = 5;
  CHECK(st.read(first, 8, out) == 0 && first == 5);            // nothing newer yet
  first = 99;
  CHECK(st.read(first, 8, out) == 0 && first == 5);            // ahead of the store: moved back to "next"
  for (uint16_t i = 5; i < 21; ++i) { MsAvg::Sample smp{}; smp.mean_x16[0] = i; st.push(smp); }
  CHECK(st.next() == 21 && st.oldest() == 13);
  first = 0;                                                    // overwritten: the reply starts at the oldest held
  CHECK(st.read(first, 3, out) == 3 && first == 13 && out[0].mean_x16[0] == 13 && out[2].mean_x16[0] == 15);
  first = 16;
  CHECK(st.read(first, 8, out) == 5 && out[4].mean_x16[0] == 20);
}

// ---- Operating modes (OperatingMode.h) ----
static void test_operating_mode() {
  using namespace OpMode;
  // Two modes, ids 0 and 1 (decision of 2026-12-21: no Dim, no High brightness).
  CHECK(kCount == 2 && kBootMode == kStandard && kStandard == 0 && kTwoPhoton == 1);
  CHECK(table[kStandard].panel_disp_mode == kDispOneshot && table[kStandard].refresh_hz == 400);
  CHECK(table[kTwoPhoton].panel_disp_mode == kDispTriggered && table[kTwoPhoton].refresh_hz == 400);
  for (uint8_t m = 0; m < kCount; ++m) {
    CHECK(valid(m));
    CHECK(table[m].tick_source == kTickController);
    CHECK(table[m].dark_on_error == (m == kTwoPhoton));        // only 2P imaging goes dark on an error
    CHECK(effective(m, table[m].panel_disp_mode, table[m].refresh_hz) == m);
    CHECK(effective(m, (uint8_t)(table[m].panel_disp_mode ^ 1), table[m].refresh_hz) == kCustom);
    // Persistent and Gated are reached only with 0x1B, and read back as custom.
    CHECK(effective(m, kDispPersist, table[m].refresh_hz) == kCustom);
    CHECK(effective(m, kDispGated, table[m].refresh_hz) == kCustom);
    CHECK(effective(m, table[m].panel_disp_mode, table[m].refresh_hz + 100) == kCustom);
    // The panel display modes are the low two bits of a display opcode.
    CHECK(G6::disp_opcode_with_mode(G6::cmd_disp_16lvl_oneshot, table[m].panel_disp_mode) ==
          (uint8_t)(G6::cmd_disp_16lvl_oneshot | table[m].panel_disp_mode));
  }
  CHECK(!valid(kCount) && !valid(3) && !valid(kCustom));        // 2 and 3 were modes until 2026-12-21
  CHECK(effective(kCustom, kDispOneshot, 400) == kCustom && effective(9, kDispOneshot, 400) == kCustom);
  // The two modes differ only in the panel display mode: a change of it with
  // 0x1B reads custom, not the other mode, and so does any other rate.
  CHECK(effective(kStandard, kDispTriggered, 400) == kCustom);
  CHECK(effective(kTwoPhoton, kDispOneshot, 400) == kCustom);
  CHECK(effective(kStandard, kDispOneshot, 100) == kCustom);
}

static void test_pattern_fit() {
  using namespace PatternFit;
  // Same size, more rows, fewer rows, other columns.
  CHECK(fit(2, 10, 2, 10) == kExact && fit(4, 10, 4, 10) == kExact);
  CHECK(fit(4, 10, 2, 10) == kLarger && fit(3, 10, 2, 10) == kLarger && fit(4, 12, 1, 12) == kLarger);
  CHECK(fit(1, 10, 2, 10) == kRefused && fit(0, 10, 2, 10) == kRefused);
  CHECK(fit(2, 12, 2, 10) == kRefused && fit(4, 9, 2, 10) == kRefused && fit(4, 10, 0, 10) == kRefused);

  const uint16_t block = 203, prefix = 4;
  // A 4 x 10 build (buffer for 40 panels) that drives 2 rows, 4 x 10 file: one read, nothing after it.
  FrameRead r = frameRead(40, 20, block, prefix, 4 + 40 * 203);
  CHECK(r.ok && r.sent_body == 4 + 20 * 203u && r.file_body == 4 + 40 * 203u && r.first == r.file_body && r.rest == 0);
  // The same size as before this change: unchanged.
  r = frameRead(40, 40, block, prefix, 4 + 40 * 203);
  CHECK(r.ok && r.sent_body == r.file_body && r.first == r.file_body && r.rest == 0);
  // A 2 x 10 build (buffer for 20 panels), 4 x 10 file: the buffer is filled, the rest read past it.
  r = frameRead(40, 20, block, prefix, 4 + 20 * 203);
  CHECK(r.ok && r.first == 4 + 20 * 203u && r.rest == 20 * 203u && r.first + r.rest == r.file_body);
  // 2-level blocks, 48-panel file on a build that drives 12.
  r = frameRead(48, 12, 53, prefix, 4 + 24 * 203);
  CHECK(r.ok && r.sent_body == 4 + 12 * 53u && r.first == r.file_body && r.rest == 0);
  // A buffer too small for what is sent, more panels sent than the file has, nothing sent.
  CHECK(!frameRead(40, 20, block, prefix, 4 + 20 * 203 - 1).ok);
  CHECK(!frameRead(20, 40, block, prefix, 4 + 40 * 203).ok);
  CHECK(!frameRead(20, 0, block, prefix, 4 + 40 * 203).ok);

  // The CRC in pieces is the CRC in one go (readFrame runs it over buffer + skipped pieces).
  std::vector<uint8_t> d(4 + 40 * 203);
  for (size_t i = 0; i < d.size(); ++i) d[i] = (uint8_t)(i * 37 + (i >> 5));
  const uint16_t whole = G6::crc16_ccitt_false(d.data(), d.size());
  for (size_t first : {(size_t)0, (size_t)1, (size_t)(4 + 20 * 203), d.size()}) {
    uint16_t crc = G6::crc16_ccitt_false_update(0xFFFF, d.data(), first);
    for (size_t o = first; o < d.size(); o += 512) {
      crc = G6::crc16_ccitt_false_update(crc, d.data() + o, d.size() - o < 512 ? d.size() - o : 512);
    }
    CHECK(crc == whole);
  }
  const uint8_t check[] = {'1', '2', '3', '4', '5', '6', '7', '8', '9'};
  CHECK(G6::crc16_ccitt_false(check, sizeof(check)) == 0x29B1);
}

// ---- Start of an LED scan (LedScanGate.h) ----
static void test_led_scan_gate() {
  using LedScanGate::startRefusal;
  // Nothing due, nothing running: the scan may start.
  CHECK(startRefusal(false, false, false) == nullptr);
  // The start-up panel scan is still due (the first seconds after a restart, and
  // until its one retry): refused, though no sweep runs yet. Before 2026-12-31 this
  // start was accepted and the start-up scan ended the LED scan with error code 0.
  const char *boot = startRefusal(true, false, false);
  CHECK(boot != nullptr && std::strcmp(boot, "Start-up panel scan not done yet") == 0);
  // Each sweep alone refuses, with its own text.
  const char *fp = startRefusal(false, true, false);
  const char *id = startRefusal(false, false, true);
  CHECK(fp != nullptr && std::strcmp(fp, "Panel fingerprint sweep in progress") == 0);
  CHECK(id != nullptr && std::strcmp(id, "Panel identity sweep in progress") == 0);
  // Every combination with one or more set refuses; the earliest cause names it.
  for (int m = 1; m < 8; ++m) {
    const char *r = startRefusal(m & 1, m & 2, m & 4);
    CHECK(r != nullptr);
    if (r != nullptr) CHECK(std::strcmp(r, (m & 1) ? boot : (m & 2) ? fp : id) == 0);
    // The reply text of a refusal: short enough for one reply and for the 60 bytes
    // the bench tool prints (bench-10-10-v2/led_scan_check.py).
    if (r != nullptr) CHECK(std::strlen(r) > 0 && std::strlen(r) <= 60);
  }
}

int main() {
  test_range();
  test_parity();
  test_spread();
  test_ms_average();
  test_operating_mode();
  test_pattern_fit();
  test_led_scan_gate();
  if (failures == 0) std::printf("ok\n");
  return failures ? 1 : 0;
}
