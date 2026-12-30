#include "SpiManager.h"
#include "G6PanelProtocol.h"
#include "Health.h"
#include "Metronome.h"
#include "PanelReply.h"
#include "Telemetry.h"

#include "ArenaRows.h"

using namespace AC;
using namespace AC::constants;

namespace {
constexpr bool panelSetsShareRow() {
  for (uint8_t i = 0; i < panel_set_count; ++i) {
    if (panel_sets[i].panel_b0 / panel_count_per_frame_col != panel_sets[i].panel_b1 / panel_count_per_frame_col) return false;
  }
  return true;
}
}  // namespace

SpiManager   *SpiManager::instance_     = nullptr;
volatile bool SpiManager::dmaComplete_  = false;

void SpiManager::dmaISR(EventResponderRef) {
  uint8_t p = Health::isrEnter(Health::ISR_DMA);
  dmaComplete_ = true;
  Health::isrExit(p);
}

// --- Spread send on the metronome (see SpiManager.h) -------------------------
#ifdef PERF_ASYNC_FRAME
namespace {
// The frame being sent and the frame the main loop hands over next. In the
// DMAMEM area: the SPI library writes a transmit buffer there back from the
// cache before it starts the DMA. That area is not cached (DmaCache.cpp), so
// the processor only copies into these buffers and never computes over them:
// a byte loop here runs about five times slower than on the caller's buffer
// (check bytes of an 8120-byte frame: 363 us here, 68 us there).
DMAMEM uint8_t spread_buf_[2][frame_buf_byte_count_max] __attribute__((aligned(32)));
}  // namespace

uint8_t SpiManager::pairsFor(uint8_t panels) {
  uint8_t n = 0;
  for (uint8_t i = 0; i < panel_set_count; ++i) {
    if (panel_sets[i].panel_b0 < panels) ++n;
  }
  return n;
}

bool SpiManager::submitFrame(const uint8_t *frame_buf, uint16_t block_byte_count, uint32_t tag,
                             bool *replaced, Presented *before) {
  if (replaced) *replaced = false;
  if (before) *before = Presented();
  if (frame_buf == nullptr) return false;
  if (block_byte_count != G6::block_byte_count_gs2 &&
      block_byte_count != G6::block_byte_count_gs16 &&
      block_byte_count != G6::block_byte_count_psram &&
      block_byte_count != G6::block_byte_count_psram_range) {
    return false;
  }
  checkStall();
  // Take the staged frame back first: from here the interrupt leaves the
  // inactive buffer alone and does not change which one is active. In the
  // same masked step, read what has started going out: nothing more can
  // start until this call sets staged_ready_ again, so the caller sees every
  // frame it handed over either as presented here or as replaced.
  __disable_irq();
  const bool was_ready = staged_ready_;
  staged_ready_ = false;
  const uint8_t idx = (uint8_t)(active_idx_ ^ 1);
  if (before && presented_n_ != 0) {
    before->any     = true;
    before->t_us    = presented_us_;
    before->tag     = presented_tag_;
    before->prev_us = presented_prev_us_;
    presented_n_ = 0;
  }
  __enable_irq();
  const uint8_t panels = ArenaRows::panels();
  memcpy(spread_buf_[idx], frame_buf + stream_frame_prefix_byte_count, (size_t)panels * block_byte_count);
  staged_panels_ = panels;
  staged_pairs_  = pairsFor(panels);
  staged_blk_    = block_byte_count;
  staged_tag_    = tag;
  // Panel reply check (PanelReply.h): latched for the whole frame. The
  // expected replies wait with the frame until the interrupt takes both.
  // Computed from the caller's buffer, which holds the bytes just copied:
  // the copy is in memory that is not cached (see spread_buf_).
  staged_check_ = PanelReply::enabled();
  if (staged_check_) {
    PanelReply::stageFrame(frame_buf + stream_frame_prefix_byte_count, panels, block_byte_count);
  }
  staged_ready_ = true;
  if (replaced) *replaced = was_ready;
  return true;
}

bool SpiManager::takePresented(Presented &out) {
  __disable_irq();
  out.any     = presented_n_ != 0;
  presented_n_ = 0;
  out.t_us    = presented_us_;
  out.tag     = presented_tag_;
  out.prev_us = presented_prev_us_;
  __enable_irq();
  return out.any;
}

void SpiManager::asyncEndSet() {
  delayNanoseconds(csHoldNsFor(async_blk_));
  digitalWriteFast(async_cs_, HIGH);
  endPanelSetTransaction();
}

bool SpiManager::metroTick() { return instance_ ? instance_->spreadTick() : false; }

// One metronome tick. Runs in the tick interrupt; the DMA-complete interrupts
// have the same priority, so none of them runs in between.
FASTRUN bool SpiManager::spreadTick() {
  if (spread_cfg_pending_ && sched_.idle()) {
    sched_.configure(spread_cfg_tpf_);   // restarts the frame clock
    spread_cfg_pending_ = false;
  }
  if (spread_abort_) {
    sched_.finishNow();   // Stop or disarm: the rest of the frame in flight goes out one pair per tick
    spread_abort_ = false;
  }
  // Armed and the first frame is not here yet: keep the frame clock at a
  // boundary, so that frame starts on the tick where it is ready (a trial
  // does not begin with up to a frame period of nothing).
  if (want_frames_ && !spread_cfg_pending_ && !staged_ready_ && !active_valid_ && sched_.idle()) {
    sched_.configure(sched_.ticksPerFrame());
    return pair_on_wire_;
  }
  const bool ready = want_frames_ && !spread_cfg_pending_ && (staged_ready_ || active_valid_);
  const Spread::Scheduler::Action a =
      sched_.onTick(ready, staged_ready_ ? staged_pairs_ : active_pairs_, bus_hold_ || async_fault_);
  if (a.frame_start) spreadBeginFrame();
  if (a.send_pair >= 0) spreadStartPair(pair_set_[a.send_pair]);
  return pair_on_wire_;
}

// First slot of a frame: take the staged frame if there is one (else the
// active frame goes out again), list its panel sets, raise the frame-start
// output.
FASTRUN void SpiManager::spreadBeginFrame() {
  if (staged_ready_) {
    active_idx_   = (uint8_t)(active_idx_ ^ 1);
    async_panels_ = staged_panels_;
    active_pairs_ = staged_pairs_;
    async_blk_    = staged_blk_;
    async_check_  = staged_check_;
    staged_ready_ = false;
    active_valid_ = true;
    if (async_check_) PanelReply::takeStaged(async_panels_);
    active_tag_      = staged_tag_;
    present_pending_ = true;   // reported when its first pair goes on the wire
  }
  uint8_t n = 0;
  for (uint8_t i = 0; i < panel_set_count; ++i) {
    if (panel_sets[i].panel_b0 < async_panels_) pair_set_[n++] = i;
  }
  ++frames_sent_;
  isr_count_ = isr_count_ + 1;
  if (framescan_pin_a_ >= 0) digitalWrite((uint8_t)framescan_pin_a_, HIGH);
  if (framescan_pin_b_ >= 0) digitalWrite((uint8_t)framescan_pin_b_, HIGH);
  async_t0_    = micros();
  async_busy_  = true;
}

FASTRUN void SpiManager::spreadEndFrame() {
  if (framescan_pin_a_ >= 0) digitalWrite((uint8_t)framescan_pin_a_, LOW);
  if (framescan_pin_b_ >= 0) digitalWrite((uint8_t)framescan_pin_b_, LOW);
  async_last_us_ = micros() - async_t0_;
  async_busy_ = false;
}

// Put one panel set on the wire. Runs in the tick interrupt, where no DMA
// completion can run: the SPI library enables the DMA channels before it
// records the transfer as active, so a completion that ran in between (a
// 4-byte block takes about 1 us) would leave the bus marked active for good.
FASTRUN void SpiManager::spreadStartPair(uint8_t set) {
  const PanelSet &ps = panel_sets[set];
  const uint8_t *buf = spread_buf_[active_idx_];
  async_set_ = set;
  async_cs_  = ps.cs_pin;
  pair_t0_ms_   = millis();
  pair_on_wire_ = true;
  const uint32_t t_first = micros();
  beginPanelSetTransaction();
  digitalWriteFast(async_cs_, LOW);
  delayNanoseconds(cs_setup_delay_ns_);
  async_pending_ = region_count_per_frame;
  // transfer() returns false, and no completion follows, when the bus has no
  // DMA channels or still has a transfer marked active. That is a fault: the
  // chip select is released (after bus 0 finishes, if it started) and the
  // pair stays "on the wire", so the next submitFrame(), waitFrameDone() or
  // holdSend() stops the main loop and the watchdog resets the controller.
  // With the reply check on, each bus receives into its own buffer; the
  // receive DMA channel runs either way, so this costs no bus time.
  uint8_t *rx0 = async_check_ ? PanelReply::rxBuffer(0) : nullptr;
  uint8_t *rx1 = async_check_ ? PanelReply::rxBuffer(1) : nullptr;
  if (!region_spi_[0]->transfer(buf + (uint32_t)ps.panel_b0 * async_blk_, rx0, async_blk_, asyncEvent_[0])) {
    async_fault_   = true;
    async_pending_ = 0;   // nothing is clocking
    asyncEndSet();
    PanelReply::forgetAll();
    return;
  }
  if (!region_spi_[1]->transfer(buf + (uint32_t)ps.panel_b1 * async_blk_, rx1, async_blk_, asyncEvent_[1])) {
    async_fault_   = true;
    async_pending_ = 1;   // bus 0 only
    PanelReply::forgetAll();
    return;
  }
  if (present_pending_) {
    // The first pair of a frame the main loop handed over is clocking on both
    // buses: from here it is on the panels. (A pair that a bus refused is a
    // fault and reports nothing.)
    present_pending_   = false;
    presented_us_      = t_first;
    presented_tag_     = active_tag_;
    presented_prev_us_ = async_last_us_;
    if (presented_n_ < 0xFF) presented_n_ = presented_n_ + 1;
  }
}

FASTRUN void SpiManager::asyncBusISR(EventResponderRef) {
  uint8_t p = Health::isrEnter(Health::ISR_DMA);
  SpiManager *m = instance_;
  if (m && m->pair_on_wire_ && m->async_pending_ > 0 && --m->async_pending_ == 0) {
    m->asyncEndSet();
    if (!m->async_fault_) {
      if (m->async_check_ && PanelReply::enabled()) {
        // Both buses are done and the chip select is released: judge the two
        // replies before the next pair overwrites the receive buffers.
        const PanelSet &ps = panel_sets[m->async_set_];
        PanelReply::check(ps.panel_b0, PanelReply::rxBuffer(0), m->async_blk_);
        PanelReply::check(ps.panel_b1, PanelReply::rxBuffer(1), m->async_blk_);
      }
      m->pair_on_wire_ = false;
      if (m->sched_.onPairDone()) m->spreadEndFrame();
      Metronome::pairDone();   // the rest of this tick is free for a conversion
    }
  }
  Health::isrExit(p);
}

void SpiManager::abortFrame() {
  __disable_irq();
  want_frames_  = false;
  if (staged_ready_) dropped_staged_ = true;
  staged_ready_ = false;
  active_valid_ = false;
  armed_hz_     = 0;
  spread_abort_ = Metronome::running();   // taken at the next tick
  __enable_irq();
  // Until the frame in flight has ended: one tick per pair left (under 3 ms
  // for 40 panels). A pair that never finishes holds the main loop here and
  // the watchdog resets the controller.
  const uint32_t t0 = millis();
  bool marked = false;
  while (spread_abort_ || async_busy_) {
    if (!marked && (uint32_t)(millis() - t0) > async_stall_ms) {
      Health::mark(Health::OP_SPI_FRAME);   // breadcrumb for the watchdog report
      marked = true;
    }
  }
}

void SpiManager::holdSend(bool on) {
  if (!on) {
    if (hold_depth_ > 0 && --hold_depth_ == 0) {
      Metronome::busBusy(false);
      bus_hold_ = false;
    }
    return;
  }
  if (hold_depth_++ > 0) return;
  bus_hold_ = true;            // no new pair from the next tick on
  Metronome::busBusy(true);    // and no conversion into the transfer that follows
  waitPairDone();
}

// Returns when no pair is on the wire: normally under 100 us. A pair that
// never finishes holds the main loop here and the watchdog resets the
// controller.
void SpiManager::waitPairDone() {
  const uint32_t t0 = millis();
  bool marked = false;
  while (pair_on_wire_) {
    if (!marked && (uint32_t)(millis() - t0) > async_stall_ms) {
      Health::mark(Health::OP_SPI_FRAME);   // breadcrumb for the watchdog report
      marked = true;
    }
  }
}

// Every main-loop pass. A pair that has been on the wire for pair_stall_ms
// cannot finish (a bus refused its transfer, or a completion never came):
// nothing more would be sent, and a static display would stay frozen with the
// main loop still running. Stop here instead, as a blocking transfer that
// never completes does, so the watchdog resets the controller.
// The same for the metronome itself: when its tick count has not moved for
// pair_stall_ms nothing is sent and nothing is sampled any more.
void SpiManager::checkStall() {
  if (pair_on_wire_ && (uint32_t)(millis() - pair_t0_ms_) > pair_stall_ms) waitPairDone();
  if (!Metronome::running()) return;
  const uint32_t ticks = Metronome::tickCount();
  const uint32_t now = millis();
  if (ticks != stall_ticks_ || !stall_seen_) {
    stall_ticks_ = ticks;
    stall_ms_    = now;
    stall_seen_  = true;
    return;
  }
  if ((uint32_t)(now - stall_ms_) <= pair_stall_ms) return;
  Health::mark(Health::OP_SPI_FRAME);   // breadcrumb for the watchdog report
  for (;;) {}
}

// A frame that never finishes (a bus refused a transfer, or a completion never
// came) holds the main loop here, as a blocking transfer that never completes
// does, and the watchdog resets the controller. Frames keep starting while
// the display runs: this returns between two of them.
void SpiManager::waitFrameDone() {
  const uint32_t t0 = millis();
  bool marked = false;
  while (async_busy_) {   // normally <= one frame period
    if (!marked && (uint32_t)(millis() - t0) > async_stall_ms) {
      Health::mark(Health::OP_SPI_FRAME);   // breadcrumb for the watchdog report
      marked = true;
    }
  }
}

SpiManager::SpreadStats SpiManager::spreadStats() {
  SpreadStats st;
  __disable_irq();
  st.c = sched_.counters();
  st.ticks_per_frame = spread_cfg_pending_ ? spread_cfg_tpf_ : sched_.ticksPerFrame();
  st.sending = want_frames_;
  const uint32_t us = async_last_us_;
  __enable_irq();
  st.pairs = pairsFor(ArenaRows::panels());
  st.last_frame_us = (uint16_t)(us > 0xFFFF ? 0xFFFF : us);
  return st;
}

void SpiManager::clearSpreadCounters() {
  __disable_irq();
  sched_.clearCounters();
  __enable_irq();
}

bool SpiManager::armRefreshTimer(uint32_t frequency_hz) {
  if (frequency_hz == 0) return false;
  // The frame period must be a whole number of ticks, at least one per panel
  // pair; and the metronome must be running.
  if (!Metronome::running() ||
      !Spread::rate_valid(metronome_hz, frequency_hz, pairsFor(ArenaRows::panels()))) {
    Telemetry::state(Telemetry::ST_TIMER_FAIL, 0, (uint16_t)(frequency_hz > 0xFFFF ? 0xFFFF : frequency_hz));
    return false;
  }
  if (armed_hz_ == frequency_hz) return true;   // already at this rate: the frame clock keeps its phase
  __disable_irq();
  spread_cfg_tpf_     = (uint16_t)(metronome_hz / frequency_hz);
  spread_cfg_pending_ = true;    // taken by the tick interrupt once the frame in flight has ended
  want_frames_        = true;
  armed_hz_           = frequency_hz;
  __enable_irq();
  return true;
}

// No further frame starts; the frames held are forgotten, so the next arm
// sends nothing until a frame was submitted. A frame in flight is finished at
// once, one pair per tick (under 4 ms for 40 panels), as abortFrame() does:
// at a slow refresh rate its slots could lie most of a frame period ahead,
// and the display that replaces it (a trial with its own clock, a reset)
// must not wait that long. This does not wait; abortFrame() does. The timer
// itself never stops.
void SpiManager::disarmRefreshTimer() {
  __disable_irq();
  want_frames_  = false;
  if (staged_ready_) dropped_staged_ = true;
  staged_ready_ = false;
  active_valid_ = false;
  armed_hz_     = 0;
  spread_abort_ = Metronome::running();   // taken at the next tick
  __enable_irq();
}
#endif  // PERF_ASYNC_FRAME

#ifndef PERF_ASYNC_FRAME
void SpiManager::refreshISR() {
  uint8_t p = Health::isrEnter(Health::ISR_REFRESH);  // restores the PIT trampoline's marker on exit
  if (instance_) {
    instance_->refreshFlag = true;
    instance_->isr_count_++;
  }
  Health::isrExit(p);
}
#endif

// CS and CS-decode pads: output with a 22k pull-up. A warm reset (software,
// watchdog) resets GPIO direction but not the IOMUXC pad config, so with
// pinMode()'s plain DSE(7) pad every CS line floats (no keeper, no pull) from
// the reset until begin() drives it again, ~3.5 s later; the pull-up keeps
// them deselected through that window.
static constexpr uint32_t cs_pad_config =
    IOMUXC_PAD_DSE(7) | IOMUXC_PAD_PKE | IOMUXC_PAD_PUE | IOMUXC_PAD_PUS(3) | IOMUXC_PAD_HYS;

void SpiManager::begin() {
  instance_ = this;

  // Let panel-side supplies settle before this controller drives ANYTHING
  // onto the shared bus -- SPI peripheral bring-up (below) configures SCK/
  // COPI/CIPO pin modes, and the CS-HIGH loop after it starts driving logic
  // levels into every panel. Doing either before a panel's own rail has come
  // up can inject current through its input protection diodes and leave it
  // in an undefined state (see panel_power_settle_ms in constants.h).
  delay(AC::constants::panel_power_settle_ms);

  dmaEvent_.attachImmediate(dmaISR);
#ifdef PERF_ASYNC_FRAME
  for (uint8_t r = 0; r < region_count_per_frame; ++r) asyncEvent_[r].attachImmediate(asyncBusISR);
#endif

  // Bring up both SPI buses. Explicitly route each region's CIPO pin to the
  // peripheral's SDI (MISO) input *before* begin() — otherwise the LPSPI
  // samples a different/unconnected SDI and reads the panel's confirmation as
  // all-zeros, even though the panel drives CIPO on this pin (confirmed on a
  // logic analyzer). setMISO() must precede begin().
  for (uint8_t r = 0; r < region_count_per_frame; ++r) {
    region_spi_[r]->setMISO(region_cipo_pins[r]);
    region_spi_[r]->begin();
  }

  // Drive every CS line HIGH (deselected) before any transaction can run.
  // This covers all panel_set_count CS lines, so every column's MISO
  // OE-decode AND (see ArenaConfig.h) starts at all-HIGH / Hi-Z.
  for (uint8_t i = 0; i < panel_set_count; ++i) {
    // Preload HIGH before switching the pin to OUTPUT: the output register
    // resets to LOW, so pinMode-first drives a brief CS-low pulse on every
    // panel at controller boot (panels see a clockless "transaction" and
    // raise PE02/PE03 glyphs).
    digitalWriteFast(panel_sets[i].cs_pin, HIGH);
    pinMode(panel_sets[i].cs_pin, OUTPUT);
    *(digital_pin_to_info_PGM[panel_sets[i].cs_pin].pad) = cs_pad_config;
  }

  // Hold the 2nd pair of per-column MISO OE-decode inputs HIGH. Without this
  // they float (≈low), the OE̅ = CS0&CS1&CS2&CS3 AND can never reach all-HIGH,
  // and every column's buffer stays enabled — shorting the wired-OR MISO bus so
  // CIPO reads 00. Tied HIGH, OE̅ = CS_row0 & CS_row1, so one buffer per bus
  // drives at a time. See ArenaConfig.h / arena-hardware-bug.md.
  for (uint8_t i = 0; i < cs_decode_tie_high_count; ++i) {
    pinMode(cs_decode_tie_high_pins[i], OUTPUT);
    digitalWriteFast(cs_decode_tie_high_pins[i], HIGH);
    *(digital_pin_to_info_PGM[cs_decode_tie_high_pins[i]].pad) = cs_pad_config;
  }

#ifdef PERF_ASYNC_FRAME
  // Allocate both buses' DMA channels now, with a 1-byte transfer and no chip
  // select asserted. The SPI library allocates them on a bus's first DMA
  // transfer, and that allocation re-enables interrupts: it must not happen
  // inside the tick interrupt that starts the first pair. One byte, not
  // more: the library then allocates the channels and sends the byte without
  // DMA, so no DMA completion can run before the library has recorded the
  // transfer as active (the race that spreadStartPair() avoids by running in
  // the interrupt). A bus that cannot allocate refuses its first pair later:
  // the pair fault stops the main loop and the watchdog resets.
  {
    static uint8_t zero = 0;
    beginPanelSetTransaction();
    for (uint8_t r = 0; r < region_count_per_frame; ++r) {
      (void)region_spi_[r]->transfer(&zero, nullptr, 1, dmaEvent_);
    }
    dmaComplete_ = false;
    endPanelSetTransaction();
  }
#endif
}

#ifndef PERF_ASYNC_FRAME
bool SpiManager::armRefreshTimer(uint32_t frequency_hz) {
  if (frequency_hz == 0) return false;
  if (armed_hz_ == frequency_hz) return true;  // free-running: already ticking at this rate, leave the PIT alone
  uint32_t period_us = microseconds_per_second / frequency_hz;
  if (armed_hz_ != 0) {
    // Rate change on a running timer: IntervalTimer::update() rewrites LDVAL
    // only — the current period completes, the next one uses the new length.
    // No end()/begin() pair, so no PIT disable, no vector re-attach, no phase
    // restart (Codex D7, 2026-09-13).
    refreshTimer_.update(period_us);
    armed_hz_ = frequency_hz;
    return true;
  }
  if (!refreshTimer_.begin(refreshISR, period_us)) {   // starts the channel at the new period
    // No free PIT channel (should be impossible with one timer, but a failed
    // allocation must not become a sticky "already armed at this rate" — D5).
    armed_hz_ = 0;
    Telemetry::state(Telemetry::ST_TIMER_FAIL, 0, (uint16_t)(frequency_hz > 0xFFFF ? 0xFFFF : frequency_hz));
    return false;
  }
  // begin() re-attached the core's pit_isr: put the ISR_PIT breadcrumb trampoline back.
  Health::wrapPitVector();
  armed_hz_ = frequency_hz;
  return true;
}

// SAFE SHUTDOWN of the refresh timer — the leading mechanism candidate for the
// #50 wedge (2026-09-13, wedge #5 wdog_pc at IntervalTimer::end()'s TCTRL store).
// framework-arduinoteensy 1.160.0, cores/teensy4/IntervalTimer.cpp:
//   end():    funct_table[index] = nullptr;   // FIRST
//             channel->TCTRL = 0; channel->TFLG = 1;   // THEN
//   pit_isr(): if (funct_table[n] != nullptr && channel->TFLG) { channel->TFLG = 1; funct_table[n](); }
// If the PIT interrupt is taken between the nullptr store and the TCTRL store,
// pit_isr runs with a null callback, never clears TFLG, and re-enters forever
// at priority 128 — the main context is starved with its stacked PC exactly
// at the TCTRL store (what the watchdog captured). SDHC (priority 96, see
// main.cpp) preempts the storm outright; USB (128, IRQ 113 < 122) wins the
// equal-priority NVIC tie-break between iterations — so USB stays enumerated
// and the bootloader route works. Fix: mask ONLY the PIT at the NVIC around
// end() — NOT PRIMASK, which would also mask the watchdog IRQ and, if the
// alternative reading (a genuinely stalled peripheral store) were true, lose
// the PC capture exactly where it matters. A PIT interrupt that pends during
// the window runs pit_isr afterwards with a null callback AND an already-
// cleared TFLG -> no storm. begin() re-enables IRQ_PIT itself (and the core's
// TODO leaves it enabled after end()). Nothing else inside (no SD, no SPI).
void SpiManager::disarmRefreshTimer() {
  if (armed_hz_ != 0) {
    // Preserve the NVIC enable state rather than unconditionally re-enabling:
    // the PIT IRQ is shared by all four channels, and the owner of that line
    // is the core, not this driver (Codex round-3 F6 / hygiene item, 2026-09-13).
    const bool was_enabled = NVIC_IS_ENABLED(IRQ_PIT);
    NVIC_DISABLE_IRQ(IRQ_PIT);
    asm volatile("dsb\n\tisb" ::: "memory");
    refreshTimer_.end();
    asm volatile("dsb" ::: "memory");
    if (was_enabled) NVIC_ENABLE_IRQ(IRQ_PIT);
  }
  armed_hz_   = 0;
  refreshFlag = false;
}
#endif  // !PERF_ASYNC_FRAME

void SpiManager::setSpiClockMhz(uint16_t mhz) {
  if (mhz < 1)  mhz = 1;
  if (mhz > 30) mhz = 30;
  // Between two pairs: the send interrupts read these three together.
  holdSend(true);
  spi_clock_hz_      = (uint32_t)mhz * 1'000'000UL;
  cs_setup_delay_ns_ = (uint32_t)((1'000'000'000ULL * cs_setup_sck_periods) / spi_clock_hz_);
  cs_hold_delay_ns_  = (uint32_t)((1'000'000'000ULL * cs_hold_sck_periods)  / spi_clock_hz_);
  holdSend(false);
#ifdef DEBUG_SERIAL
  cipo_realign_bits_ = (spi_clock_hz_ >= 20'000'000UL) ? 1 : 0;
#endif
}

// The first transfer after a bus's SCK rate changes (25 MHz frames vs the
// 2 MHz ISP/COMM_CHECK readback) reached the first panel on that bus shifted by
// 3 bits (G6_2x10 bench, panel SPI_DIAG: GS2 blank 0x11 received as 0x88,
// parity fail -> PE02 -> 3 s lockout; panels 1 and 6 after every reset). So
// after a rate change the bus clocks one throwaway byte while every CS is still
// HIGH; callers begin the transaction before asserting any CS.
void SpiManager::beginBus(uint8_t r, const SPISettings &settings) {
  region_spi_[r]->beginTransaction(settings);
  if (bus_clock_hz_[r] != spi_clock_hz_) {
    region_spi_[r]->transfer((uint8_t)0x00);
    bus_clock_hz_[r] = spi_clock_hz_;
  }
}

void SpiManager::beginPanelSetTransaction() {
  SPISettings settings(spi_clock_hz_, spi_bit_order, spi_data_mode);
  for (uint8_t r = 0; r < region_count_per_frame; ++r) {
    beginBus(r, settings);
  }
}

void SpiManager::endPanelSetTransaction() {
  for (uint8_t r = 0; r < region_count_per_frame; ++r) {
    region_spi_[r]->endTransaction();
  }
}

void SpiManager::transferPanelSet(const uint8_t *block_b0,
                                  const uint8_t *block_b1,
                                  uint16_t block_byte_count,
                                  uint8_t *miso_b0,
                                  uint8_t *miso_b1) {
  // Receive buffers, when given, must be in the DMAMEM area and aligned to
  // the cache line (PanelReply::rxBuffer): bus 0 receives by DMA, and the SPI
  // library discards the cached copy of a receive buffer only there.
  // Async DMA on region 0 (SPI) — non-const cast is safe; SPI driver only
  // reads the buffer.
  dmaComplete_ = false;
  region_spi_[0]->transfer(const_cast<uint8_t *>(block_b0),
                           miso_b0, block_byte_count, dmaEvent_);

  // Blocking transfer on region 1 (SPI1) runs simultaneously with the DMA.
  region_spi_[1]->transfer(const_cast<uint8_t *>(block_b1),
                           miso_b1, block_byte_count);

  // Wait for region 0 DMA to drain before releasing CS.
  while (!dmaComplete_) { /* spin */ }
}

#ifdef DEBUG_SERIAL
// Recover the CIPO confirmation when the buffered return path delays MISO by a
// whole bit at high SCK (see constants::cipo_realign_bits_). Left-shifts the
// captured byte stream by `bits` (0..7), pulling in the MSBs of the following
// byte; `raw` must hold at least n+1 valid bytes. bits==0 is a plain copy.
static inline void realignCipo(const uint8_t *raw, uint8_t *out,
                               uint8_t n, uint8_t bits) {
  if (bits == 0) {
    for (uint8_t k = 0; k < n; ++k) out[k] = raw[k];
    return;
  }
  for (uint8_t k = 0; k < n; ++k) {
    out[k] = (uint8_t)((raw[k] << bits) | (raw[k + 1] >> (8 - bits)));
  }
}
#endif

bool SpiManager::transferSinglePanel(uint8_t panel_index, const uint8_t *copi,
                                     uint8_t *cipo, size_t len) {
  // Map panel_index -> (panel set, bus). Each CS gates one panel on each bus;
  // clocking only the target panel's bus leaves the bus-paired panel idle
  // (it sees CS low but no SCK on its own bus, so it ingests nothing).
  // A row above the active-rows setting is never addressed (ArenaRows.h).
  if (panel_index >= ArenaRows::panels()) return false;
  int set = -1;
  uint8_t bus = 0;
  for (uint8_t i = 0; i < panel_set_count; ++i) {
    if (panel_sets[i].panel_b0 == panel_index) { set = i; bus = 0; break; }
    if (panel_sets[i].panel_b1 == panel_index) { set = i; bus = 1; break; }
  }
  if (set < 0) return false;

  SPIClass *region = region_spi_[bus];
  const uint8_t cs = panel_sets[set].cs_pin;

  holdSend(true);   // the spread send keeps off the wire; a pair on it ends first
  SPISettings settings(spi_clock_hz_, spi_bit_order, spi_data_mode);
  beginBus(bus, settings);
  digitalWriteFast(cs, LOW);
  delayNanoseconds(cs_setup_delay_ns_);
  // Blocking full-duplex: copi clocked out, cipo captured in lock-step. The
  // Teensy 3-arg transfer takes a non-const tx buffer (it only reads it when a
  // retbuf is supplied) — const_cast as transferPanelSet does.
  region->transfer(const_cast<uint8_t *>(copi), cipo, len);
  delayNanoseconds(csHoldNsFor(len > 0xFFFF ? (uint16_t)0xFFFF : (uint16_t)len));  // a short message needs the long hold too
  digitalWriteFast(cs, HIGH);
  region->endTransaction();
  // The next frame's reply from this panel confirms this message, not a frame
  // block; the panel on the other bus saw the chip select without a clock.
  // Neither is judged on its next reply (PanelReply.h).
  PanelReply::forget(panel_sets[set].panel_b0);
  PanelReply::forget(panel_sets[set].panel_b1);
  holdSend(false);
  return true;
}

void SpiManager::transferFrame(const uint8_t *frame_buf,
                               uint16_t block_byte_count) {
  if (frame_buf == nullptr) return;
  if (block_byte_count != G6::block_byte_count_gs2 &&
      block_byte_count != G6::block_byte_count_gs16 &&
      block_byte_count != G6::block_byte_count_psram &&
      block_byte_count != G6::block_byte_count_psram_range) {
    return;
  }
  holdSend(true);   // the spread send keeps off the wire; a pair on it ends first
  ++frames_sent_;
  Health::mark(Health::OP_SPI_FRAME);  // #50 breadcrumb; cleared at function end

  // Frame-scan gate HIGH: envelope opens just before the first panel set's
  // SPI transaction (out_debug_framescan, #135). digitalWrite (not Fast):
  // runtime pin numbers, and the ns-scale overhead is invisible against a
  // multi-hundred-µs frame transfer.
  if (framescan_pin_a_ >= 0) digitalWrite((uint8_t)framescan_pin_a_, HIGH);
  if (framescan_pin_b_ >= 0) digitalWrite((uint8_t)framescan_pin_b_, HIGH);

#ifdef DEBUG_SERIAL
  uint32_t t0 = micros();
#endif

  const uint8_t *blocks_base = frame_buf + stream_frame_prefix_byte_count;

#ifdef DEBUG_SERIAL
  // Print every panel's reply on every 300th frame while diagnostics are
  // unmuted. The bytes come from the panel reply check (PanelReply.h), which
  // captures every panel on every frame; printing ALL sets — not just set 0 —
  // is what makes an edge/reworked port visible: e.g. silk P3 is panel set 4
  // (CS pin 9), not set 0 (P1, CS pin 0).
  static uint32_t tf_count = 0;
  ++tf_count;
  const bool capture = g_dbg_on && (tf_count % 300) == 0;
#endif

  // Panel reply check (PanelReply.h): store what every panel must answer next
  // time, then judge each set's replies once its chip select is released.
  const bool check = PanelReply::enabled();

  static_assert(panelSetsShareRow(), "both panels of a panel set must be in the same row: the active-rows skip tests panel_b0 only");
  const uint8_t active_panels = ArenaRows::panels();
  if (check) PanelReply::expectFrame(blocks_base, active_panels, block_byte_count);
  for (uint8_t i = 0; i < panel_set_count; ++i) {
    const PanelSet &ps = panel_sets[i];
    // Rows above the active-rows setting have no block in the frame and are
    // never addressed (ArenaRows.h). Both panels of a set share a row.
    if (ps.panel_b0 >= active_panels) continue;
    const uint8_t *block_b0 = blocks_base + (uint32_t)ps.panel_b0 * block_byte_count;
    const uint8_t *block_b1 = blocks_base + (uint32_t)ps.panel_b1 * block_byte_count;

    beginPanelSetTransaction();
    digitalWriteFast(ps.cs_pin, LOW);
    // CS-to-SCK setup time. Sized as ~cs_setup_sck_periods of SCK at the
    // currently configured spi_clock_speed (see constants.h). Lets the
    // PL022 peripheral's TX shift register load bit 0 before the first edge,
    // preventing the off-by-one-bit corruption we hit early in bring-up.
    delayNanoseconds(cs_setup_delay_ns_);
    if (check) {
      transferPanelSet(block_b0, block_b1, block_byte_count,
                       PanelReply::rxBuffer(0), PanelReply::rxBuffer(1));
    } else {
      transferPanelSet(block_b0, block_b1, block_byte_count);
    }
    // SCK-to-CS hold time. Sized as ~cs_hold_sck_periods of SCK at the
    // currently configured spi_clock_speed (see constants.h). Covers both
    // the PL022 shift-register-to-FIFO transfer for the final byte AND a
    // few polling-loop iterations on the peripheral to actually drain the FIFO
    // before the peripheral sees cs_pin go HIGH and exits its read loop.
    delayNanoseconds(csHoldNsFor(block_byte_count));
    digitalWriteFast(ps.cs_pin, HIGH);
    endPanelSetTransaction();
    if (check) {
      PanelReply::check(ps.panel_b0, PanelReply::rxBuffer(0), block_byte_count);
      PanelReply::check(ps.panel_b1, PanelReply::rxBuffer(1), block_byte_count);
    }
  }

  // Frame-scan gate LOW: last panel set clocked out — envelope closes here,
  // BEFORE the (slow, debug-only) CIPO dump below, so the pulse width measures
  // actual SPI time.
  if (framescan_pin_a_ >= 0) digitalWrite((uint8_t)framescan_pin_a_, LOW);
  if (framescan_pin_b_ >= 0) digitalWrite((uint8_t)framescan_pin_b_, LOW);
  Health::clear();  // SPI frame done (the diag dump below is USB, not SPI)
  holdSend(false);

#ifdef DEBUG_SERIAL
  if (capture) {
    DBG_PRINTF("[spi] transferFrame count=%lu us=%lu refresh_ticks=%lu cipo_realign=%u reply_check=%u\n",
               (unsigned long)tf_count,
               (unsigned long)(micros() - t0),
               (unsigned long)isr_count_,
               (unsigned)cipo_realign_bits_,
               (unsigned)check);
    for (uint8_t i = 0; check && i < panel_set_count; ++i) {
      if (panel_sets[i].panel_b0 >= active_panels) continue;
      // Recover the 3-byte confirmation from the (possibly bit-delayed) return path.
      uint8_t b0[3], b1[3];
      realignCipo(PanelReply::lastRaw(panel_sets[i].panel_b0), b0, 3, cipo_realign_bits_);
      realignCipo(PanelReply::lastRaw(panel_sets[i].panel_b1), b1, 3, cipo_realign_bits_);
      DBG_PRINTF("[spi] CIPO set%-2u cs=%-2u B0=%02X %02X %02X  B1=%02X %02X %02X\n",
                 (unsigned)i, (unsigned)panel_sets[i].cs_pin,
                 b0[0], b0[1], b0[2], b1[0], b1[1], b1[2]);
    }
  }
#endif
}
