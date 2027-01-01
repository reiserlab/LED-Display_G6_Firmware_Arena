// See AinSampler.h.
#include "AinSampler.h"

#include "Health.h"
#include "Metronome.h"
#include "constants.h"

// The core's pin -> ADC channel table (cores/teensy4/analog.c). Bit 7 set means
// "ADC2 only"; the two analog-in pins are on ADC1.
#ifndef PERF_ASYNC_FRAME
extern "C" const uint8_t pin_to_channel[];
#endif

namespace AinSampler {
namespace {

#ifndef PERF_ASYNC_FRAME
using AC::constants::ain2_pin;
using AC::constants::mode4_ain_pin;
#endif

// Filter weight on the new sample, as a fraction (0.4 = 2/5), in integers.
constexpr int32_t kFilterNum = 2;
constexpr int32_t kFilterDen = 5;

#ifndef PERF_ASYNC_FRAME
// Blocking builds: this file's own timer converts (two ticks per sample pair).
constexpr uint32_t kTickUs = 1000000UL / (2UL * kSampleRateHz);   // 500 us
IntervalTimer timer_;
bool timer_started_ = false;

uint8_t  adc_ch_[2] = {0, 0};
volatile bool     running_ = false;
volatile uint8_t  phase_ = 0;          // 0: next tick starts channel 1; 1: next tick starts channel 2
volatile bool     converting_ = false; // a conversion was started and not yet collected
volatile bool     pair_ok_ = false;    // channel 1 of the current pair was collected
volatile uint16_t pair_raw1_ = 0;
volatile uint32_t pair_t_us_ = 0;      // start of the channel 1 conversion of the current pair
volatile uint16_t isr_max_us_ = 0;
#endif
volatile uint8_t active_mask_ = 0;
uint16_t log_hz_ = 0;

// Shared with the interrupt.
volatile bool     have_latest_ = false;
volatile uint32_t seq_ = 0;
volatile uint32_t latest_t_us_ = 0;
volatile uint16_t latest_raw_[2] = {0, 0};
volatile uint16_t latest_lo_[2] = {0, 0}, latest_hi_[2] = {0, 0};
volatile int32_t  filt_x16_[2] = {0, 0};

volatile uint16_t log_div_ = 0;        // sample pairs per log sample; 0 = logging off
volatile uint16_t log_n_ = 0;
volatile uint32_t log_sum_[2] = {0, 0};
volatile uint16_t log_min_[2] = {0xFFFF, 0xFFFF};
volatile uint16_t log_max_[2] = {0, 0};
volatile uint32_t log_t_us_ = 0;

LogSample q_[kLogQueueLen];
volatile uint8_t q_head_ = 0, q_tail_ = 0;

volatile uint32_t samples_ = 0, missed_ = 0, log_lost_ = 0;

// One sample pair for every consumer. x16 = the value in counts x 16 (a
// single conversion x 16, or the mean of a millisecond's conversions); lo and
// hi = the lowest and highest single conversion behind it, for the over-range
// test of the log.
FASTRUN void finish(const uint16_t x16[2], const uint16_t lo[2], const uint16_t hi[2], uint32_t t_us) {
  for (int i = 0; i < 2; ++i) {
    latest_raw_[i] = (uint16_t)((x16[i] + 8u) >> 4);
    latest_lo_[i] = lo[i];
    latest_hi_[i] = hi[i];
    const int32_t v = (int32_t)x16[i];
    filt_x16_[i] = have_latest_ ? filt_x16_[i] + ((v - filt_x16_[i]) * kFilterNum) / kFilterDen : v;
  }
  latest_t_us_ = t_us;
  seq_ = seq_ + 1;
  samples_ = samples_ + 1;
  have_latest_ = true;

  const uint16_t div = log_div_;
  if (div == 0) return;
  if (log_n_ == 0) log_t_us_ = t_us;
  for (int i = 0; i < 2; ++i) {
    log_sum_[i] = log_sum_[i] + x16[i];   // at most 100 samples of 65520: fits in 32 bits
    if (lo[i] < log_min_[i]) log_min_[i] = lo[i];
    if (hi[i] > log_max_[i]) log_max_[i] = hi[i];
  }
  log_n_ = log_n_ + 1;
  if (log_n_ < div) return;
  const uint8_t next = (uint8_t)((q_head_ + 1) & (kLogQueueLen - 1));
  if (next == q_tail_) {
    log_lost_ = log_lost_ + 1;
  } else {
    LogSample &s = q_[q_head_];
    s.t_us = log_t_us_;
    s.mask = active_mask_;
    for (int i = 0; i < 2; ++i) {
      s.mean_x16[i] = (uint16_t)((log_sum_[i] + div / 2) / div);
      s.min[i] = log_min_[i];
      s.max[i] = log_max_[i];
    }
    q_head_ = next;
  }
  log_n_ = 0;
  for (int i = 0; i < 2; ++i) { log_sum_[i] = 0; log_min_[i] = 0xFFFF; log_max_[i] = 0; }
}

#ifndef PERF_ASYNC_FRAME
FASTRUN void finishPair(uint16_t r1, uint16_t r2, uint32_t t_us) {
  const uint16_t r[2] = { r1, r2 };
  const uint16_t x16[2] = { (uint16_t)(r1 << 4), (uint16_t)(r2 << 4) };
  finish(x16, r, r, t_us);
}

FASTRUN void tickISR() {
  if (!running_) return;
  const uint32_t t0 = micros();
  // Collect the conversion started at the previous tick. Reading the result
  // register clears the "complete" flag.
  bool got = false;
  uint16_t r = 0;
  if (converting_) {
    if (ADC1_HS & ADC_HS_COCO0) {
      r = (uint16_t)ADC1_R0;
      got = true;
    } else {
      missed_ = missed_ + 1;   // still converting: the write below restarts the ADC, this pair is dropped
    }
  }
  if (phase_ == 0) {
    // Collected channel 2 (if any): the pair is complete. Start channel 1.
    if (got && pair_ok_) finishPair(pair_raw1_, r, pair_t_us_);
    pair_ok_ = false;
    pair_t_us_ = t0;
    ADC1_HC0 = adc_ch_[0];
    phase_ = 1;
  } else {
    // Collected channel 1. Start channel 2.
    pair_ok_ = got;
    pair_raw1_ = r;
    ADC1_HC0 = adc_ch_[1];
    phase_ = 0;
  }
  converting_ = true;
  const uint32_t d = micros() - t0;
  if (d > isr_max_us_) isr_max_us_ = (uint16_t)(d > 0xFFFF ? 0xFFFF : d);
}

// Stop the interrupt from touching the ADC and let a conversion in flight end.
void quiesce() {
  running_ = false;
  if (converting_) {
    const uint32_t t0 = micros();
    while (!(ADC1_HS & ADC_HS_COCO0) && (uint32_t)(micros() - t0) < 2000) {}
    (void)ADC1_R0;
    converting_ = false;
  }
}

// Fresh start of the sampling state. Call with running_ false.
void restart() {
  phase_ = 0;
  pair_ok_ = false;
  have_latest_ = false;
  seq_ = 0;
  log_n_ = 0;
  for (int i = 0; i < 2; ++i) { log_sum_[i] = 0; log_min_[i] = 0xFFFF; log_max_[i] = 0; }
  running_ = true;
}
#endif  // !PERF_ASYNC_FRAME

#ifdef PERF_ASYNC_FRAME
// Start of a run for the consumers: the filter, the sample count and the log
// interval begin again.
void restartConsumers() {
  have_latest_ = false;
  seq_ = 0;
  log_n_ = 0;
  for (int i = 0; i < 2; ++i) { log_sum_[i] = 0; log_min_[i] = 0xFFFF; log_max_[i] = 0; }
}
#endif

}  // namespace

bool logRateAllowed(uint16_t hz) {
  return hz == 0 || hz == 10 || hz == 50 || hz == 100 || hz == 250 || hz == 500;
}

#ifdef PERF_ASYNC_FRAME
// ---- Metronome builds: the metronome converts and averages (Metronome.h);
// this file keeps the consumers' view. Sampling is always on; the mask only
// selects the channels that are logged.
FASTRUN void metroFeed(const MsAvg::Closed &c, uint32_t t_us) {
  finish(c.s.mean_x16, c.min, c.max, t_us);
}

FASTRUN void metroMissed() { missed_ = missed_ + 1; }

const char *configure(uint8_t active_mask, uint16_t log_hz) {
  if (active_mask & ~kChannelMask) return "active mask: bit0 Analog In 1, bit1 Analog In 2";
  if (!logRateAllowed(log_hz)) return "log rate must be 0, 10, 50, 100, 250 or 500 Hz";
  if (active_mask == 0 && log_hz != 0) return "logging needs an active channel";
  // No metronome, no samples: a recording that would stay empty is refused.
  if (active_mask != 0 && !Metronome::running()) return "the metronome did not start: no analog samples";
  noInterrupts();
  // A stop keeps the counters and the queued log samples of the run that just
  // ended; a start begins a new run.
  if (active_mask != 0) {
    q_head_ = q_tail_ = 0;
    samples_ = 0; missed_ = 0; log_lost_ = 0;
    log_n_ = 0;
    for (int i = 0; i < 2; ++i) { log_sum_[i] = 0; log_min_[i] = 0xFFFF; log_max_[i] = 0; }
  }
  active_mask_ = active_mask;
  log_hz_ = log_hz;
  log_div_ = log_hz ? (uint16_t)(kSampleRateHz / log_hz) : 0;
  interrupts();
  return nullptr;
}

uint8_t  activeMask() { return active_mask_; }
uint16_t logRateHz()  { return log_hz_; }
bool     running()    { return Metronome::running() && !Metronome::adcPaused(); }

bool latest(Latest &out) {
  noInterrupts();
  const bool ok = running() && have_latest_;
  if (ok) {
    out.seq = seq_;
    out.t_us = latest_t_us_;
    for (int i = 0; i < 2; ++i) {
      out.raw[i] = latest_raw_[i];
      out.lo[i] = latest_lo_[i];
      out.hi[i] = latest_hi_[i];
      out.filt_x16[i] = (uint16_t)filt_x16_[i];
    }
  }
  interrupts();
  return ok;
}

void pause() { Metronome::adcPause(); }

void resume() {
  noInterrupts();
  restartConsumers();
  interrupts();
  Metronome::adcResume();
}

Stats stats() {
  Stats s;
  noInterrupts();
  s.samples = samples_;
  s.missed = missed_;
  s.log_lost = log_lost_;
  interrupts();
  s.isr_max_us = Metronome::stats().isr_max_us;
  return s;
}

#else  // blocking builds: the sampler's own 2 kHz timer

const char *configure(uint8_t active_mask, uint16_t log_hz) {
  if (active_mask & ~kChannelMask) return "active mask: bit0 Analog In 1, bit1 Analog In 2";
  if (!logRateAllowed(log_hz)) return "log rate must be 0, 10, 50, 100, 250 or 500 Hz";
  if (active_mask == 0 && log_hz != 0) return "logging needs an active channel";

  quiesce();
  active_mask_ = 0;
  log_hz_ = 0;
  log_div_ = 0;
  // A stop keeps the counters and the queued log samples of the run that just
  // ended; a start begins a new run.
  if (active_mask == 0) return nullptr;
  q_head_ = q_tail_ = 0;
  samples_ = 0; missed_ = 0; log_lost_ = 0; isr_max_us_ = 0;

  adc_ch_[0] = pin_to_channel[mode4_ain_pin];
  adc_ch_[1] = pin_to_channel[ain2_pin];
  if ((adc_ch_[0] | adc_ch_[1]) & 0x80) return "analog-in pin is not on ADC1";
  // One ordinary read of each pin: it waits for the ADC self-calibration and
  // switches off the pad keeper, which the direct conversions below skip.
  (void)analogRead(mode4_ain_pin);
  (void)analogRead(ain2_pin);

  if (!timer_started_) {
    if (!timer_.begin(tickISR, kTickUs)) return "no free timer for analog-in sampling";
    Health::wrapPitVector();   // begin() re-attached the core's PIT vector
    timer_started_ = true;
  }
  active_mask_ = active_mask;
  log_hz_ = log_hz;
  log_div_ = log_hz ? (uint16_t)(kSampleRateHz / log_hz) : 0;
  restart();
  return nullptr;
}

uint8_t  activeMask() { return active_mask_; }
uint16_t logRateHz()  { return log_hz_; }
bool     running()    { return running_; }

bool latest(Latest &out) {
  noInterrupts();
  const bool ok = running_ && have_latest_;
  if (ok) {
    out.seq = seq_;
    out.t_us = latest_t_us_;
    for (int i = 0; i < 2; ++i) {
      out.raw[i] = latest_raw_[i];
      out.lo[i] = latest_lo_[i];
      out.hi[i] = latest_hi_[i];
      out.filt_x16[i] = (uint16_t)filt_x16_[i];
    }
  }
  interrupts();
  return ok;
}

#endif  // PERF_ASYNC_FRAME

bool popLog(LogSample &out) {
  if (q_tail_ == q_head_) return false;
  out = q_[q_tail_];
  q_tail_ = (uint8_t)((q_tail_ + 1) & (kLogQueueLen - 1));
  return true;
}

#ifndef PERF_ASYNC_FRAME
void pause() {
  if (active_mask_ == 0) return;
  quiesce();
}

void resume() {
  if (active_mask_ == 0) return;
  restart();
}

Stats stats() {
  Stats s;
  noInterrupts();
  s.samples = samples_;
  s.missed = missed_;
  s.log_lost = log_lost_;
  s.isr_max_us = isr_max_us_;
  interrupts();
  return s;
}
#endif  // !PERF_ASYNC_FRAME

}  // namespace AinSampler
