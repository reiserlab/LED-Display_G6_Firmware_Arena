#pragma once

#include <Arduino.h>
#include <SPI.h>
#include <EventResponder.h>
#include "constants.h"
#include "ArenaConfig.h"
#include "G6PanelProtocol.h"

class SpiManager {
 public:
  void begin();

  // Transmit a full frame buffer once to the panel chain. The frame buffer
  // layout is identical to the streamed payload: [4-byte prefix][panel_count_per_frame
  // panel blocks in row-major panel order], with each block already including the
  // panel-protocol header byte (parity-correct), cmd byte, pixel data, and
  // the range byte. block_byte_count selects GS2 (53) vs GS16 (203).
  void transferFrame(const uint8_t *frame_buf, uint16_t block_byte_count);

  // Non-blocking frame send (perf/frame-path experiment). Copies the frame
  // into the SPI manager's own buffer and returns at once; the panel sets are
  // then chained from the DMA-complete interrupts of the two buses, so the
  // main loop is free (SD read of the next frame, commands) while the frame
  // goes out. Returns false, and sends nothing, while the previous frame is
  // still on the wire or the block size is unknown. The caller may reuse or
  // overwrite `frame_buf` as soon as this returns.
  // Every blocking transfer (transferFrame, transferSinglePanel) and every
  // clock change first waits for a frame in flight to finish.
  // A frame that cannot finish (a bus refuses a transfer, or a completion
  // never arrives) is a fault: the frame stays in flight, the next
  // startFrame() after async_stall_ms or the next waitFrameDone() stops the
  // main loop, and the watchdog resets the controller. A blocking transfer
  // that never completes ends the same way.
#ifdef PERF_ASYNC_FRAME
  bool startFrame(const uint8_t *frame_buf, uint16_t block_byte_count);
  bool frameInFlight() const { return async_busy_; }
  void waitFrameDone();
  uint32_t lastAsyncFrameUs() const { return async_last_us_; }
#else
  bool frameInFlight() const { return false; }
  void waitFrameDone() {}
#endif

  // Single-panel ISP transaction (g6-program-panel / 0xC8). Asserts ONLY the
  // target panel's CS, clocks `len` bytes full-duplex on that panel's bus, and
  // captures the CIPO return into `cipo` (may be nullptr to ignore the reply).
  // Uses a blocking full-duplex transfer, so `cipo` may be any buffer (a DMA
  // receive needs one in the DMAMEM area, see transferPanelSet).
  // The panel's next frame reply is not judged by the panel reply check
  // (PanelReply.h). Returns false if `panel_index` isn't in the arena map.
  // Run ISP at a conservative clock (≤18 MHz) so the CIPO return path doesn't
  // need the high-clock 1-bit realign.
  bool transferSinglePanel(uint8_t panel_index, const uint8_t *copi,
                           uint8_t *cipo, size_t len);

  // Display refresh timer — fires refreshFlag from ISR; main loop drains.
  // FREE-RUNNING refresh timer (2026-09-13, wedge #5 caught by the watchdog at
  // IntervalTimer::end()'s PIT register store, prev_breadcrumb OP_CMD_DISARM/0x70):
  // arm is IDEMPOTENT — already running at this rate = no PIT access at all;
  // a different rate on a running timer updates LDVAL (IntervalTimer::update),
  // from a stopped timer begin()s the channel. Callers on the per-command hot
  // path (0x70, 0x3A) never disarm; only geometry/mode changes do.
  // Returns false only when the timer could not be started (no free PIT
  // channel — STATE(timer_fail) is recorded); callers that enter a display
  // state must not acknowledge it in that case. A rate change on a running
  // timer uses IntervalTimer::update() (LDVAL only, phase-preserving, no end()).
  bool armRefreshTimer(uint32_t frequency_hz);
  void disarmRefreshTimer();
  bool     refreshArmed() const            { return armed_hz_ != 0; }
  bool     refreshArmedAt(uint32_t hz) const { return armed_hz_ == hz && hz != 0; }

  // SPI clock — runtime-adjustable in whole MHz (1..30). CS setup/hold delays
  // and the CIPO realign shift are recomputed proportionally on each change.
  void     setSpiClockMhz(uint16_t mhz);
  uint16_t getSpiClockMhz() const { return (uint16_t)(spi_clock_hz_ / 1'000'000UL); }

  // Frames-sent counter — incremented by transferFrame(); zeroed by host command.
  uint32_t framesSent() const { return frames_sent_; }
  void     resetFramesSent()  { frames_sent_ = 0; }

  // Frame-scan debug gate (DIO role out_debug_framescan, #135): gate pins are
  // driven HIGH when transferFrame() starts clocking panel data and LOW after
  // the last panel set completes — a scope envelope spanning ALL SPI comms for
  // one frame, LOW between frames. -1 = disabled. Set by
  // CommandProcessor::applyDioRole (pins already configured as outputs there);
  // one slot per DIO port so both ports may gate simultaneously.
  void setFramescanGatePins(int16_t pin_a, int16_t pin_b) {
    framescan_pin_a_ = pin_a;
    framescan_pin_b_ = pin_b;
  }

  volatile bool refreshFlag = false;
  volatile uint32_t isr_count_ = 0;  // refresh ISRs since boot (debug counter)

 private:
  SPIClass *region_spi_[AC::constants::region_count_per_frame] = { &SPI, &SPI1 };

  // Runtime SPI timing — all derived from spi_clock_hz_; updated together by
  // setSpiClockMhz() so the invariant (delays == f(clock)) always holds.
  // One exception: short blocks have a fixed minimum hold (csHoldNsFor).
  uint32_t spi_clock_hz_      = AC::constants::spi_clock_speed;
  // SCK rate each bus last ran at; 0 = never (see beginBus).
  uint32_t bus_clock_hz_[AC::constants::region_count_per_frame] = {};
  void beginBus(uint8_t r, const SPISettings &settings);
  uint32_t cs_setup_delay_ns_ = AC::constants::cs_setup_delay_ns;
  uint32_t cs_hold_delay_ns_  = AC::constants::cs_hold_delay_ns;
  // Hold for a frame block of this size: short blocks get at least
  // cs_hold_short_block_ns (constants.h), so the panel sees the pulse.
  uint32_t csHoldNsFor(uint16_t block_byte_count) const {
    using namespace AC::constants;
    return (block_byte_count <= cs_hold_short_block_max_bytes && cs_hold_short_block_ns > cs_hold_delay_ns_)
               ? cs_hold_short_block_ns : cs_hold_delay_ns_;
  }
  uint32_t frames_sent_       = 0;
  uint32_t armed_hz_          = 0;   // refresh rate the PIT channel is running at; 0 = disarmed
  int16_t  framescan_pin_a_   = -1;  // frame-scan gate pins (setFramescanGatePins)
  int16_t  framescan_pin_b_   = -1;
#ifdef DEBUG_SERIAL
  uint8_t  cipo_realign_bits_ = AC::constants::cipo_realign_left_bits;
#endif

  IntervalTimer refreshTimer_;

  static SpiManager *instance_;
  static void refreshISR();

  // DMA completion for parallel SPI transfers.
  EventResponder dmaEvent_;
  static volatile bool dmaComplete_;
  static void dmaISR(EventResponderRef event);

  // Non-blocking frame send state (startFrame). Written by startFrame() only
  // while !async_busy_, then by the DMA-complete interrupts until the frame ends.
  // The two DMA-complete interrupts have the same priority (the core's
  // default), so one never interrupts the other; the count below relies on it.
#ifdef PERF_ASYNC_FRAME
  static constexpr uint32_t async_stall_ms = 250;   // longest frame (40 panels, 1 MHz) is about 35 ms
  EventResponder asyncEvent_[AC::constants::region_count_per_frame];
  static void asyncBusISR(EventResponderRef event);
  void asyncStartNextSet();   // from startFrame() and from the interrupt
  void asyncEndSet();         // release the chip select, end the bus transactions
  uint8_t  async_buf_[AC::constants::frame_buf_byte_count_max];
  volatile bool    async_busy_    = false;
  volatile bool    async_fault_   = false; // a bus refused its transfer: the frame never completes
  bool     async_check_    = false;        // panel reply check on for the frame in flight (PanelReply.h)
  volatile uint8_t async_pending_ = 0;     // buses still clocking the current set
  uint8_t  async_set_      = 0;            // panel-set index being sent / next to try
  uint8_t  async_cs_       = 0;            // chip select of the set on the wire
  uint8_t  async_panels_   = 0;            // active panels, latched at frame start
  uint16_t async_blk_      = 0;
  uint32_t async_t0_       = 0;            // micros() at frame start
  uint32_t async_t0_ms_    = 0;            // millis() at frame start, for the stall check
  volatile uint32_t async_last_us_ = 0;    // duration of the last completed frame
#endif

  void beginPanelSetTransaction();
  void endPanelSetTransaction();
  void transferPanelSet(const uint8_t *block_b0,
                        const uint8_t *block_b1,
                        uint16_t block_byte_count,
                        uint8_t *miso_b0 = nullptr,
                        uint8_t *miso_b1 = nullptr);

};
