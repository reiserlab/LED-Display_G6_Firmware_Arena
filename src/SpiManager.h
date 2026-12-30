#pragma once

#include <Arduino.h>
#include <SPI.h>
#include <EventResponder.h>
#include "constants.h"
#include "ArenaConfig.h"
#include "G6PanelProtocol.h"
#include "SpreadSchedule.h"

class SpiManager {
 public:
  void begin();

  // Transmit a full frame buffer once to the panel chain. The frame buffer
  // layout is identical to the streamed payload: [4-byte prefix][panel_count_per_frame
  // panel blocks in row-major panel order], with each block already including the
  // panel-protocol header byte (parity-correct), cmd byte, pixel data, and
  // the range byte. block_byte_count selects GS2 (53) vs GS16 (203).
  void transferFrame(const uint8_t *frame_buf, uint16_t block_byte_count);

  // Spread send on the metronome (non-blocking builds; SpreadSchedule.h,
  // Metronome.h). The metronome's tick interrupt sends each frame's panel
  // pairs on evenly spaced ticks, from a buffer this class owns. The main
  // loop only hands over the NEXT frame:
  //   submitFrame()   copies the frame into the second buffer and returns at
  //                   once. At the next frame boundary the interrupt takes it
  //                   (the two buffers change places); until then a newer
  //                   submit replaces it (`replaced` = an untaken frame was
  //                   overwritten). With nothing new submitted the frame on
  //                   display is sent again, every frame period, as before.
  //                   `tag` is the caller's number for this frame content.
  //                   `before` receives, read in the same masked step that
  //                   takes the staging buffer back, what takePresented()
  //                   would have returned: so the caller can account for the
  //                   frame it handed over last before it forgets it.
  //   stagedPending() a submitted frame still waits for its frame boundary.
  //   takePresented() true once after the first pair of a submitted frame
  //                   went on the wire, with that time, the frame's tag
  //                   and the length of the frame sent before it. A frame
  //                   still waiting for its frame boundary at a Stop or a
  //                   disarm never goes out and never reports.
  // armRefreshTimer(hz) sets the frame period (it must be a whole number of
  // ticks, at least one per panel pair: false otherwise) and lets frames
  // start; disarmRefreshTimer() lets no further frame start, forgets the
  // frames held and sends the rest of the frame in flight at once, one pair
  // per tick; abortFrame() (Stop) does the same and returns when that frame
  // has ended. Frames are whole: one that started is
  // sent to its last pair, so the panel reply accounting counts whole frames.
  // The frame clock starts at the tick where the first frame after an arm is
  // ready, not up to a frame period later.
  // The frame-start output (out_debug_framescan pins) rises at a frame's
  // first slot and falls when its last pair was sent.
  // holdSend(true) keeps new pairs off the wire and returns when none is on
  // it: for the blocking transfers below, which bracket themselves with it,
  // and for changes to state the send interrupts read. Pairs held back go out
  // late and are counted (late slots).
  // A pair that cannot finish (a bus refuses a transfer, or a completion
  // never arrives) is a fault: the pair stays "on the wire" and no further
  // pair is sent. checkStall(), called on every main-loop pass, stops the
  // main loop once a pair has been on the wire for pair_stall_ms, and the
  // watchdog resets the controller; waitFrameDone(), holdSend() and
  // abortFrame() stop there too. A blocking transfer that never completes
  // ends the same way.
  struct Presented {
    bool     any     = false;
    uint32_t t_us    = 0;   // first pair on the wire
    uint32_t tag     = 0;
    uint32_t prev_us = 0;   // length of the frame sent before it (first slot to last pair), read at t_us
  };
#ifdef PERF_ASYNC_FRAME
  // True once after a disarm or a Stop dropped a frame that was still waiting
  // for its frame boundary: that frame never goes out.
  bool takeDroppedStaged() { const bool d = dropped_staged_; dropped_staged_ = false; return d; }
  // frame_buf is the caller's own buffer (stream prefix, then the panel
  // blocks) and must not change while this runs: the blocks are copied, and
  // the replies the panels must give are computed from the same bytes after
  // the copy. Keep it in cached memory (not DMAMEM, see spread_buf_).
  bool submitFrame(const uint8_t *frame_buf, uint16_t block_byte_count, uint32_t tag,
                   bool *replaced = nullptr, Presented *before = nullptr);
  bool stagedPending() const { return staged_ready_; }
  bool takePresented(Presented &out);
  void checkStall();
  void abortFrame();
  void holdSend(bool on);
  bool frameInFlight() const { return async_busy_; }
  void waitFrameDone();
  uint32_t lastAsyncFrameUs() const { return async_last_us_; }
  static bool metroTick();   // the metronome's tick interrupt; true = a pair is on the wire
  struct SpreadStats {
    Spread::Counters c;
    uint16_t ticks_per_frame;
    uint8_t  pairs;           // panel pairs per frame, for the active rows
    bool     sending;         // frames may start
    uint16_t last_frame_us;   // first slot to last pair sent, last finished frame
  };
  SpreadStats spreadStats();
  void clearSpreadCounters();
  static uint8_t pairsFor(uint8_t panels);   // panel pairs (chip selects) of the first `panels` panels
#else
  bool frameInFlight() const { return false; }
  void waitFrameDone() {}
  void holdSend(bool) {}
  void checkStall() {}
  bool takeDroppedStaged() { return false; }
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

  volatile bool refreshFlag = false;   // blocking builds only: the refresh timer fired
  volatile uint32_t isr_count_ = 0;  // refresh ticks (blocking builds) / frames started (metronome builds) since boot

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

#ifndef PERF_ASYNC_FRAME
  IntervalTimer refreshTimer_;   // blocking builds: the refresh timer. Metronome builds have one timer (Metronome.h)
  static void refreshISR();
#endif

  static SpiManager *instance_;

  // DMA completion for parallel SPI transfers.
  EventResponder dmaEvent_;
  static volatile bool dmaComplete_;
  static void dmaISR(EventResponderRef event);

  // Spread-send state. The metronome's tick interrupt and the two DMA-complete
  // interrupts have the same priority (the core's default), so one never
  // interrupts another: the fields they share need no lock among them.
#ifdef PERF_ASYNC_FRAME
  static constexpr uint32_t async_stall_ms = 250;   // breadcrumb for the watchdog report while a wait does not end
  static constexpr uint32_t pair_stall_ms  = 100;   // one pair takes 0.1 ms at 25 MHz, under 2 ms at 1 MHz
  uint32_t stall_ticks_ = 0, stall_ms_ = 0;         // checkStall(): the tick count last seen and when it last moved
  bool     stall_seen_  = false;
  void waitPairDone();
  EventResponder asyncEvent_[AC::constants::region_count_per_frame];
  static void asyncBusISR(EventResponderRef event);
  void asyncEndSet();         // release the chip select, end the bus transactions
  // Interrupt side (tick and DMA-complete interrupts, same priority).
  bool spreadTick();
  void spreadBeginFrame();
  void spreadStartPair(uint8_t set);
  void spreadEndFrame();
  Spread::Scheduler sched_;
  uint8_t  pair_set_[AC::panel_set_count];  // panel sets of the frame in flight, in send order
  uint8_t  active_idx_     = 0;            // which of the two buffers is being sent
  uint8_t  active_pairs_   = 0;
  volatile bool    async_busy_    = false; // a frame is in flight (first slot to last pair sent)
  volatile bool    async_fault_   = false; // a bus refused its transfer: the frame never completes
  volatile bool    pair_on_wire_  = false;
  bool     async_check_    = false;        // panel reply check on for the frame in flight (PanelReply.h)
  volatile uint8_t async_pending_ = 0;     // buses still clocking the current set
  uint8_t  async_set_      = 0;            // panel-set index on the wire
  uint8_t  async_cs_       = 0;            // chip select of the set on the wire
  uint8_t  async_panels_   = 0;            // active panels of the frame in flight
  uint16_t async_blk_      = 0;
  uint32_t async_t0_       = 0;            // micros() at frame start
  volatile uint32_t pair_t0_ms_ = 0;       // millis() when the pair on the wire started, for the stall check
  bool     present_pending_ = false;       // interrupt side: the frame in flight was handed over and its first pair has not started
  uint32_t active_tag_     = 0;            // interrupt side: tag of the frame in flight
  volatile uint32_t async_last_us_ = 0;    // duration of the last completed frame
  // Shared between the main loop and the interrupts; the main loop masks
  // interrupts where it changes more than one of them.
  volatile bool    want_frames_   = false; // armed: frames may start
  volatile bool    active_valid_  = false; // the active buffer holds a frame that may be sent again
  volatile bool    staged_ready_  = false; // the other buffer holds the next frame
  volatile bool    spread_abort_  = false; // Stop: finish the frame in flight now (taken by the next tick)
  volatile bool    bus_hold_      = false; // no new pair on the wire (holdSend)
  volatile bool    spread_cfg_pending_ = false;  // a new frame period waits for the send to be idle
  volatile uint16_t spread_cfg_tpf_ = 0;
  uint8_t  hold_depth_     = 0;            // main loop only
  bool     dropped_staged_ = false;        // main loop only (takeDroppedStaged)
  // The staged frame's description: written by submitFrame() while
  // staged_ready_ is false, read by the tick interrupt only once it is true.
  // Volatile so that the stores stay ahead of the staged_ready_ store.
  volatile uint8_t  staged_panels_ = 0;
  volatile uint8_t  staged_pairs_  = 0;
  volatile uint16_t staged_blk_    = 0;
  volatile bool     staged_check_  = false;
  volatile uint32_t staged_tag_    = 0;
  volatile uint32_t presented_tag_ = 0;    // tag of that frame
  volatile uint32_t presented_us_ = 0;     // first pair on the wire, last submitted frame that went out
  volatile uint32_t presented_prev_us_ = 0; // length of the frame sent before that one
  volatile uint8_t  presented_n_  = 0;     // submitted frames that started since takePresented()
#endif

  void beginPanelSetTransaction();
  void endPanelSetTransaction();
  void transferPanelSet(const uint8_t *block_b0,
                        const uint8_t *block_b1,
                        uint16_t block_byte_count,
                        uint8_t *miso_b0 = nullptr,
                        uint8_t *miso_b1 = nullptr);

};
