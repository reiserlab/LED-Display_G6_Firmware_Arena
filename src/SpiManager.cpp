#include "SpiManager.h"
#include "G6PanelProtocol.h"
#include "Health.h"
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

// --- Non-blocking frame send (see SpiManager.h) ------------------------------
#ifdef PERF_ASYNC_FRAME
bool SpiManager::startFrame(const uint8_t *frame_buf, uint16_t block_byte_count) {
  if (frame_buf == nullptr) return false;
  if (async_busy_) {
    if ((uint32_t)(millis() - async_t0_ms_) <= async_stall_ms) return false;
    waitFrameDone();   // stalled: stop here until the watchdog resets the controller
  }
  if (block_byte_count != G6::block_byte_count_gs2 &&
      block_byte_count != G6::block_byte_count_gs16 &&
      block_byte_count != G6::block_byte_count_psram &&
      block_byte_count != G6::block_byte_count_psram_range) {
    return false;
  }
  async_panels_ = ArenaRows::panels();
  async_blk_    = block_byte_count;
  memcpy(async_buf_, frame_buf + stream_frame_prefix_byte_count,
         (size_t)async_panels_ * block_byte_count);
  // Panel reply check (PanelReply.h): latched for the whole frame.
  async_check_ = PanelReply::enabled();
  if (async_check_) PanelReply::expectFrame(async_buf_, async_panels_, block_byte_count);
  ++frames_sent_;
  if (framescan_pin_a_ >= 0) digitalWrite((uint8_t)framescan_pin_a_, HIGH);
  if (framescan_pin_b_ >= 0) digitalWrite((uint8_t)framescan_pin_b_, HIGH);
  async_t0_    = micros();
  async_t0_ms_ = millis();
  async_set_   = 0;
  async_fault_ = false;
  async_busy_  = true;
  // The chain runs in the DMA interrupts from here on. Start the first set
  // with interrupts masked: the SPI library enables the DMA channels before it
  // records the transfer as active, so a completion that runs in between (a
  // 4-byte block takes about 1 us) would leave the bus marked active for good.
  // Later sets start inside the DMA interrupt, where no completion can run.
  __disable_irq();
  asyncStartNextSet();
  __enable_irq();
  return true;
}

void SpiManager::asyncEndSet() {
  delayNanoseconds(csHoldNsFor(async_blk_));
  digitalWriteFast(async_cs_, HIGH);
  endPanelSetTransaction();
}

// Runs with the DMA interrupts unable to run: from startFrame() with
// interrupts masked, or inside a DMA interrupt.
void SpiManager::asyncStartNextSet() {
  while (async_set_ < panel_set_count && panel_sets[async_set_].panel_b0 >= async_panels_) ++async_set_;
  if (async_set_ >= panel_set_count) {
    if (framescan_pin_a_ >= 0) digitalWrite((uint8_t)framescan_pin_a_, LOW);
    if (framescan_pin_b_ >= 0) digitalWrite((uint8_t)framescan_pin_b_, LOW);
    async_last_us_ = micros() - async_t0_;
    async_busy_ = false;
    return;
  }
  const PanelSet &ps = panel_sets[async_set_];
  async_cs_ = ps.cs_pin;
  beginPanelSetTransaction();
  digitalWriteFast(async_cs_, LOW);
  delayNanoseconds(cs_setup_delay_ns_);
  async_pending_ = region_count_per_frame;
  // transfer() returns false, and no completion follows, when the bus has no
  // DMA channels or still has a transfer marked active. That is a fault: the
  // chip select is released (after bus 0 finishes, if it started) and the
  // frame stays in flight, so the next startFrame() or waitFrameDone() stops
  // the main loop and the watchdog resets the controller.
  // With the reply check on, each bus receives into its own buffer; the
  // receive DMA channel runs either way, so this costs no bus time.
  uint8_t *rx0 = async_check_ ? PanelReply::rxBuffer(0) : nullptr;
  uint8_t *rx1 = async_check_ ? PanelReply::rxBuffer(1) : nullptr;
  if (!region_spi_[0]->transfer(async_buf_ + (uint32_t)ps.panel_b0 * async_blk_, rx0, async_blk_, asyncEvent_[0])) {
    async_fault_   = true;
    async_pending_ = 0;   // nothing is clocking
    asyncEndSet();
    PanelReply::forgetAll();
    return;
  }
  if (!region_spi_[1]->transfer(async_buf_ + (uint32_t)ps.panel_b1 * async_blk_, rx1, async_blk_, asyncEvent_[1])) {
    async_fault_   = true;
    async_pending_ = 1;   // bus 0 only
    PanelReply::forgetAll();
  }
}

void SpiManager::asyncBusISR(EventResponderRef) {
  uint8_t p = Health::isrEnter(Health::ISR_DMA);
  SpiManager *m = instance_;
  if (m && m->async_busy_ && m->async_pending_ > 0 && --m->async_pending_ == 0) {
    m->asyncEndSet();
    if (!m->async_fault_) {
      if (m->async_check_) {
        // Both buses are done and the chip select is released: judge the two
        // replies before the next set overwrites the receive buffers.
        const PanelSet &ps = panel_sets[m->async_set_];
        PanelReply::check(ps.panel_b0, PanelReply::rxBuffer(0), m->async_blk_);
        PanelReply::check(ps.panel_b1, PanelReply::rxBuffer(1), m->async_blk_);
      }
      ++m->async_set_;
      m->asyncStartNextSet();
    }
  }
  Health::isrExit(p);
}

// A frame that never finishes (a bus refused a transfer, or a completion never
// came) holds the main loop here, as a blocking transfer that never completes
// does, and the watchdog resets the controller.
void SpiManager::waitFrameDone() {
  const uint32_t t0 = millis();
  bool marked = false;
  while (async_busy_) {   // normally <= one frame time
    if (!marked && (uint32_t)(millis() - t0) > async_stall_ms) {
      Health::mark(Health::OP_SPI_FRAME);   // breadcrumb for the watchdog report
      marked = true;
    }
  }
}
#endif  // PERF_ASYNC_FRAME

void SpiManager::refreshISR() {
  uint8_t p = Health::isrEnter(Health::ISR_REFRESH);  // restores the PIT trampoline's marker on exit
  if (instance_) {
    instance_->refreshFlag = true;
    instance_->isr_count_++;
  }
  Health::isrExit(p);
}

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
  // Allocate both buses' DMA channels now, with a 2-byte transfer and no chip
  // select asserted. The SPI library allocates them on a bus's first DMA
  // transfer, and that allocation re-enables interrupts, which would open the
  // masked section in startFrame().
  {
    static uint8_t zeros[2] = {0, 0};
    beginPanelSetTransaction();
    for (uint8_t r = 0; r < region_count_per_frame; ++r) {
      dmaComplete_ = false;
      if (region_spi_[r]->transfer(zeros, nullptr, sizeof(zeros), dmaEvent_)) {
        while (!dmaComplete_) { /* two bytes */ }
      }
    }
    endPanelSetTransaction();
  }
#endif
}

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

void SpiManager::setSpiClockMhz(uint16_t mhz) {
  waitFrameDone();  // never retime a frame that is on the wire
  if (mhz < 1)  mhz = 1;
  if (mhz > 30) mhz = 30;
  spi_clock_hz_      = (uint32_t)mhz * 1'000'000UL;
  cs_setup_delay_ns_ = (uint32_t)((1'000'000'000ULL * cs_setup_sck_periods) / spi_clock_hz_);
  cs_hold_delay_ns_  = (uint32_t)((1'000'000'000ULL * cs_hold_sck_periods)  / spi_clock_hz_);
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
  waitFrameDone();  // a non-blocking frame may still be on the wire
  int set = -1;
  uint8_t bus = 0;
  for (uint8_t i = 0; i < panel_set_count; ++i) {
    if (panel_sets[i].panel_b0 == panel_index) { set = i; bus = 0; break; }
    if (panel_sets[i].panel_b1 == panel_index) { set = i; bus = 1; break; }
  }
  if (set < 0) return false;

  SPIClass *region = region_spi_[bus];
  const uint8_t cs = panel_sets[set].cs_pin;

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
  waitFrameDone();  // a non-blocking frame may still be on the wire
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
