// See Metronome.h.
#include "Metronome.h"

#ifdef PERF_ASYNC_FRAME

#include "AinSampler.h"
#include "Health.h"
#include "PowerInput.h"
#include "SpiManager.h"

// The core's pin -> ADC channel table (cores/teensy4/analog.c). Bit 7 set
// means "ADC2 only"; the two analog-in pins are on ADC1.
extern "C" const uint8_t pin_to_channel[];

namespace Metronome {
namespace {

using AC::constants::adc_averaging;
using AC::constants::adc_full_scale_counts;
using AC::constants::ain2_pin;
using AC::constants::ain_over_range_guard_counts;
using AC::constants::mode4_ain_pin;

constexpr uint8_t kMetroAveraging = 4;        // hardware averaging of the metronome's conversions
constexpr uint8_t kSupplyAdc2Channel = 15;    // IMON, D20 (PowerInput.cpp)
constexpr uint8_t kAdcChannelOff = 0x1F;      // conversion disabled
constexpr uint32_t kSupplyFreshMs = 20;

IntervalTimer timer_;
bool          started_ = false;
uint8_t       begin_error_ = kBeginOk;
uint32_t      cycles_per_tick_ = 0;
uint32_t      cycles_rem_ = 0;                // F_CPU % kHz: the part of a tick the whole count leaves out
uint32_t      cycles_per_us_ = 1;
uint32_t      adc_budget_cycles_ = 0;
uint8_t       adc_ch_[2] = {0, 0};
bool          supply_fitted_ = false;         // this build has the supply-current input

// Shared with the interrupts.
volatile uint32_t tick_cyc_ = 0;              // cycle counter at the last tick
// Interrupt side only: when the tick being served was due, in CPU cycles.
// Anchored to the earliest tick seen, so `c0 - due` is how late the interrupt
// started.
uint32_t      due_cyc_ = 0;
uint32_t      due_frac_ = 0;                  // running remainder, in 1/kHz cycles
bool          due_valid_ = false;
volatile uint8_t  tick_in_ms_ = 0;
constexpr uint8_t kConvAdc1 = 0x01, kConvAdc2 = 0x02;
volatile uint8_t  conv_mask_ = 0;             // converters with a conversion started and not yet collected
volatile uint8_t  conv_drop_ = 0;             // converters whose conversion a blocking transfer started into
volatile uint8_t  conv_ch_ = 0;               // analog input of the ADC1 conversion in progress (0, 1)
volatile uint8_t  next_ch_ = 0;
volatile bool     bus_busy_ = false;
volatile bool     deferred_ = false;          // a tick left its conversion to the end of the pair on the wire
volatile bool     paused_ = false;
volatile bool     supply_hold_ = false;
volatile bool     supply_fresh_ = false;
volatile uint16_t supply_x16_ = 0;
volatile uint32_t supply_ms_ = 0;
volatile uint32_t supply_no_ = 0;             // number of the 1 ms sample supply_x16_ came from

volatile uint32_t ticks_lost_ = 0;
volatile uint32_t ticks_ = 0, conversions_ = 0, conv_skipped_ = 0, conv_missed_ = 0, samples_held_ = 0;
volatile uint16_t isr_max_us_ = 0;

MsAvg::Window win_(ain_over_range_guard_counts,
                   (uint16_t)(adc_full_scale_counts - ain_over_range_guard_counts));
DMAMEM MsAvg::Sample store_buf_[kStoreSamples];
MsAvg::Store<kStoreSamples> store_(store_buf_);

// Hardware averaging of one ADC: 4, 8, 16 or 32 samples (averaging stays enabled).
void setAveraging(bool adc2, uint8_t n) {
  const uint32_t avgs = n >= 32 ? 3 : n >= 16 ? 2 : n >= 8 ? 1 : 0;
  if (adc2) ADC2_CFG = (ADC2_CFG & ~0xC000u) | ADC_CFG_AVGS(avgs);
  else      ADC1_CFG = (ADC1_CFG & ~0xC000u) | ADC_CFG_AVGS(avgs);
}

// Both run in the tick interrupt or the pair-done interrupt (same priority).
FASTRUN uint8_t wanted() {
  return (uint8_t)((paused_ ? 0 : kConvAdc1) | ((supply_fitted_ && !supply_hold_) ? kConvAdc2 : 0));
}

FASTRUN void startConversion() {
  const uint8_t mask = wanted();
  if (mask == 0) return;                      // nothing to convert: not a skipped conversion
  if (bus_busy_) { conv_skipped_ = conv_skipped_ + 1; return; }
  if (mask & kConvAdc1) {
    conv_ch_ = next_ch_;
    next_ch_ = (uint8_t)(next_ch_ ^ 1);
    ADC1_HC0 = adc_ch_[conv_ch_];
  }
  if (mask & kConvAdc2) ADC2_HC0 = kSupplyAdc2Channel;
  conv_drop_ = 0;
  conv_mask_ = mask;
}

FASTRUN void collect() {
  const uint8_t mask = conv_mask_;
  if (mask == 0) return;
  conv_mask_ = 0;
  // Each converter on its own: one that is not finished (or that a blocking
  // transfer started into) is stopped and its result register read, so that
  // no stale "complete" flag stays set; the other one's result still counts.
  const uint8_t drop = conv_drop_;
  bool missed = false;
  if (mask & kConvAdc1) {
    if (!(drop & kConvAdc1) && (ADC1_HS & ADC_HS_COCO0)) win_.add(conv_ch_, (uint16_t)ADC1_R0);
    else { ADC1_HC0 = kAdcChannelOff; (void)ADC1_R0; missed = true; }
  }
  if (mask & kConvAdc2) {
    if (!(drop & kConvAdc2) && (ADC2_HS & ADC_HS_COCO0)) win_.add(MsAvg::kChSupply, (uint16_t)ADC2_R0);
    else { ADC2_HC0 = kAdcChannelOff; (void)ADC2_R0; missed = true; }
  }
  if (missed) conv_missed_ = conv_missed_ + 1;
  else        conversions_ = conversions_ + 1;
}

FASTRUN void closeWindow() {
  const MsAvg::Closed c = win_.close();
  store_.push(c.s);
  if (!(c.s.flags & MsAvg::kFlagHeldSup)) {
    supply_x16_ = c.s.mean_x16[MsAvg::kChSupply];
    supply_no_ = store_.next() - 1;
    supply_ms_ = millis();
    supply_fresh_ = true;
  }
  if (paused_) return;                        // ADC1 belongs to someone else: no analog-in sample
  if (c.s.flags & MsAvg::kFlagHeldAny) samples_held_ = samples_held_ + 1;
  // A millisecond with no conversion of either input gives the consumers nothing new.
  if ((c.s.flags & MsAvg::kFlagHeldAny) == MsAvg::kFlagHeldAny) { AinSampler::metroMissed(); return; }
  AinSampler::metroFeed(c, micros() - 1000u);
}

FASTRUN void tickISR() {
  const uint8_t prev = Health::isrEnter(Health::ISR_REFRESH);
  const uint32_t c0 = ARM_DWT_CYCCNT;
  tick_cyc_ = c0;
  ticks_ = ticks_ + 1;
  // Lost ticks: advance the due time by one period; an interrupt that starts
  // a whole period or more after it was served once for two or more ticks.
  if (!due_valid_) {
    due_cyc_ = c0;
    due_valid_ = true;
  } else {
    due_cyc_ += cycles_per_tick_;
    due_frac_ += cycles_rem_;
    if (due_frac_ >= kHz) { due_frac_ -= kHz; due_cyc_ += 1; }
    const int32_t late = (int32_t)(c0 - due_cyc_);
    if (late < 0) {
      due_cyc_ = c0;                          // earlier than any tick so far: the new anchor
    } else if ((uint32_t)late >= cycles_per_tick_) {
      const uint32_t lost = (uint32_t)late / cycles_per_tick_;
      ticks_lost_ = ticks_lost_ + lost;
      due_cyc_ += lost * cycles_per_tick_;
    }
  }
  collect();
  const bool on_wire = SpiManager::metroTick();
  if (!on_wire) {
    startConversion();
  } else {
    // A pair is on the wire: this tick's conversion waits for pairDone(). If
    // the tick before already waited (a pair longer than a tick), that one
    // was not taken.
    if (deferred_ && wanted()) conv_skipped_ = conv_skipped_ + 1;
    deferred_ = true;
  }
  uint8_t t = (uint8_t)(tick_in_ms_ + 1);
  if (t >= kTicksPerMs) { t = 0; closeWindow(); }
  tick_in_ms_ = t;
  const uint32_t us = (ARM_DWT_CYCCNT - c0) / cycles_per_us_;
  if (us > isr_max_us_) isr_max_us_ = (uint16_t)(us > 0xFFFF ? 0xFFFF : us);
  Health::isrExit(prev);
}

// Wait until this converter's conversion in progress was collected (main
// loop). The caller has already stopped new ones (paused_ / supply_hold_), so
// this ends at the next tick.
void quiesce(uint8_t converter) {
  const uint32_t t0 = micros();
  while ((conv_mask_ & converter) && (uint32_t)(micros() - t0) < 2000) {}
}

// The interrupts that touch the send state: the timer and the DMA channels
// (the SPI library completes a transfer in a DMA-channel interrupt). The core
// starts every interrupt at priority 128 and nothing in this firmware changes
// these; a change would let one of them interrupt another in the middle of
// the send state. Checked once, before the timer starts.
bool prioritiesEqual() {
  const uint32_t want = NVIC_GET_PRIORITY(IRQ_PIT);
  for (uint32_t irq = IRQ_DMA_CH0; irq <= IRQ_DMA_CH15; ++irq) {
    if (NVIC_GET_PRIORITY(irq) != want) return false;
  }
  return true;
}

}  // namespace

uint8_t beginError() { return begin_error_; }

bool begin() {
  if (started_) return true;
  adc_ch_[0] = pin_to_channel[mode4_ain_pin];
  adc_ch_[1] = pin_to_channel[ain2_pin];
  // One ordinary read of each pin: it waits for the ADC self-calibration and
  // switches off the pad keeper, which the direct conversions skip.
  (void)analogRead(mode4_ain_pin);
  (void)analogRead(ain2_pin);
  if ((adc_ch_[0] | adc_ch_[1]) & 0x80) paused_ = true;   // not on ADC1: never sampled (no such board)
  supply_fitted_ = PowerInput::compiledIn();
  setAveraging(false, kMetroAveraging);
  if (supply_fitted_) setAveraging(true, kMetroAveraging);
  cycles_per_tick_ = F_CPU_ACTUAL / kHz;
  cycles_rem_ = F_CPU_ACTUAL % kHz;
  cycles_per_us_ = F_CPU_ACTUAL / 1000000u;
  adc_budget_cycles_ = cycles_per_us_ * kAdcBudgetUs;
  // A float period: the timer takes the exact count (24 MHz / kHz) from it,
  // also for a rate whose period is not a whole number of microseconds.
  if (!timer_.begin(tickISR, 1000000.0f / (float)kHz)) { begin_error_ = kBeginNoTimer; return false; }
  Health::wrapPitVector();   // begin() re-attached the core's PIT vector
  // After begin(), which sets the timer interrupt's priority. Not equal: the
  // interrupt is switched off again (the channel keeps counting, unserved)
  // and the metronome counts as not started.
  if (!prioritiesEqual()) {
    NVIC_DISABLE_IRQ(IRQ_PIT);
    begin_error_ = kBeginPriorities;
    return false;
  }
  started_ = true;
  return true;
}

bool running() { return started_; }

FASTRUN void pairDone() {
  if (!started_) return;
  deferred_ = false;
  // Time left until the next tick is DUE (not until one period after this
  // tick's interrupt started, which may have been late).
  const uint32_t elapsed = ARM_DWT_CYCCNT - (due_valid_ ? due_cyc_ : tick_cyc_);
  if (elapsed < cycles_per_tick_ && cycles_per_tick_ - elapsed >= adc_budget_cycles_) {
    startConversion();
  } else if (wanted()) {
    conv_skipped_ = conv_skipped_ + 1;
  }
}

void busBusy(bool on) {
  noInterrupts();
  bus_busy_ = on;
  if (on) {
    // A conversion still running when the transfer starts is dropped; one
    // that has finished and only waits to be collected is good.
    const uint8_t mask = conv_mask_;
    uint8_t drop = conv_drop_;
    if ((mask & kConvAdc1) && !(ADC1_HS & ADC_HS_COCO0)) drop |= kConvAdc1;
    if ((mask & kConvAdc2) && !(ADC2_HS & ADC_HS_COCO0)) drop |= kConvAdc2;
    conv_drop_ = drop;
  }
  interrupts();
}

void adcPause() {
  if (paused_) return;
  paused_ = true;
  quiesce(kConvAdc1);
  // The next tick has collected or dropped it; ADC1 is idle from here on.
  setAveraging(false, adc_averaging);
}

void adcResume() {
  if (!paused_ || ((adc_ch_[0] | adc_ch_[1]) & 0x80)) return;
  noInterrupts();
  setAveraging(false, kMetroAveraging);
  paused_ = false;
  interrupts();
}

bool adcPaused() { return paused_; }

bool supplySampled() { return supply_fitted_ && !supply_hold_; }

void supplyHold(bool on) {
  if (!supply_fitted_ || on == supply_hold_) return;
  if (on) {
    supply_hold_ = true;
    quiesce(kConvAdc2);
    setAveraging(true, adc_averaging);
  } else {
    noInterrupts();
    setAveraging(true, kMetroAveraging);
    supply_hold_ = false;
    interrupts();
  }
}

bool latestSupply(uint16_t &counts, uint32_t *sample_no) {
  noInterrupts();
  const bool ok = supply_fresh_ && (uint32_t)(millis() - supply_ms_) < kSupplyFreshMs;
  const uint16_t x16 = supply_x16_;
  const uint32_t no = supply_no_;
  interrupts();
  if (ok) {
    counts = (uint16_t)((x16 + 8u) >> 4);
    if (sample_no) *sample_no = no;
  }
  return ok;
}

uint32_t tickCount() { return ticks_; }

Stats stats() {
  Stats s;
  noInterrupts();
  s.ticks = ticks_;
  s.ticks_lost = ticks_lost_;
  s.conversions = conversions_;
  s.conv_skipped = conv_skipped_;
  s.conv_missed = conv_missed_;
  s.samples = store_.next();
  s.samples_held = samples_held_;
  s.isr_max_us = isr_max_us_;
  interrupts();
  return s;
}

void clearCounters() {
  noInterrupts();
  conversions_ = 0; conv_skipped_ = 0; conv_missed_ = 0; samples_held_ = 0; isr_max_us_ = 0;
  ticks_lost_ = 0;
  interrupts();
}

uint32_t readSamples(uint32_t &first, uint32_t max, MsAvg::Sample *out, uint32_t &next) {
  noInterrupts();
  next = store_.next();
  if (first == 0xFFFFFFFFu) first = next > max ? next - max : 0;
  const uint32_t n = store_.read(first, max, out);
  interrupts();
  return n;
}

}  // namespace Metronome

#endif  // PERF_ASYNC_FRAME
