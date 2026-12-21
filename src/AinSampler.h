// Background sampling of "Analog In 1 (±10V)" and "Analog In 2 (±10V)".
//
// While at least one channel is ACTIVE (the host sets this from its rig
// configuration, SET_ANALOG_IN_CONFIG), a timer samples both inputs at a fixed
// 1 kHz each. Everything that needs an analog-in value then takes it from
// here, so nothing else converts on the ADC:
//   - GET_ANALOG_IN (0xA4)      the latest lightly filtered value
//   - GET_ANALOG_IN_RAW (0xA5)  the latest single conversion
//   - Mode 4 closed loop        every second sample of Analog In 1 (500 Hz)
//   - logging                   block means at 10/50/100/250/500 Hz into the
//                               telemetry ring (CommandProcessor::serviceAnalogIn)
// With no channel active the sampler is idle and those paths read the ADC
// directly, as before.
//
// How it samples. One ADC (ADC1, the one analogRead() and the calibration use)
// converts the two inputs in turn. The timer ticks at 2 kHz: an even tick
// collects channel 2 and starts channel 1, an odd tick collects channel 1 and
// starts channel 2. So each channel is converted every 1 ms, and channel 2 is
// taken 0.5 ms after channel 1. A conversion is 16 hardware-averaged samples
// (adc_averaging) and is finished long before the next tick; the interrupt
// only reads a result register and starts the next conversion (no waiting).
//
// The timer is started once, at the first activation, and never stopped: when
// no channel is active the interrupt returns at once. (IntervalTimer::end() has
// a known hazard on this core, see SpiManager::disarmRefreshTimer.)
//
// Filter: per channel an exponential average with weight 0.4 on the new
// sample, in the interrupt, on raw counts (x16). At 1 kHz it settles in about
// 5 ms. Logging does NOT use it: a logged value is the plain mean of the
// samples in that log interval.
//
// Limits:
//   - Sample times carry the timer interrupt's latency (other interrupts,
//     normally a few microseconds).
//   - Log samples wait in a queue for the main loop. If the main loop is held
//     longer than the queue covers (kLogQueueLen - 1 samples), log samples are
//     lost and counted (Stats::log_lost), whether or not anyone is recording.
//   - Stats::missed counts conversions that were not finished at the next
//     tick. A tick that is merely late is not counted; compare sample times.
//   - latest() returns the last good pair. If conversions stopped completing,
//     that pair goes stale while Stats::missed grows.
//   - pause()/resume() bracket code that must convert on the ADC itself (the
//     calibration sampling). Nothing is sampled in between.
//
// METRONOME BUILDS (PERF_ASYNC_FRAME). The metronome (Metronome.h) owns the
// ADC: it converts both inputs between panel sends, from boot, and averages
// each millisecond's conversions into one sample. This file then only keeps
// the consumers' view of those samples:
//   - sampling is always on (running() is true except inside pause()/resume());
//     the mask of configure() selects the channels that are LOGGED;
//   - Latest::raw is the mean of the last millisecond (rounded counts), not a
//     single conversion; min/max of a log sample are single conversions;
//   - Stats::missed counts milliseconds without a conversion of either input;
//   - the 1 ms samples themselves are read with GET_ANALOG_SAMPLES (0x97).
#pragma once

#include <Arduino.h>

#include "MsAverage.h"

namespace AinSampler {

#ifdef PERF_ASYNC_FRAME
// From the metronome's tick interrupt, once per millisecond.
void metroFeed(const MsAvg::Closed &c, uint32_t t_us);
void metroMissed();
#endif

constexpr uint16_t kSampleRateHz = 1000;  // per channel, fixed
constexpr uint8_t  kChannelMask  = 0x03;  // bit0 Analog In 1, bit1 Analog In 2
constexpr uint8_t  kLogQueueLen  = 128;   // power of two; holds kLogQueueLen - 1 log samples

// Allowed log rates (Hz): 0 = off, else 10, 50, 100, 250 or 500.
bool logRateAllowed(uint16_t hz);

// Set the active channels and the log rate. Returns nullptr, or a message.
// active_mask 0 stops sampling (and logging): the counters keep their final
// values and log samples already queued are still delivered. A start (any
// other mask) clears the queue and the counters. Call from the main loop only.
// Metronome builds: sampling does not stop; mask 0 stops the logging only.
const char *configure(uint8_t active_mask, uint16_t log_hz);

uint8_t  activeMask();
uint16_t logRateHz();
bool     running();    // sampling now (a channel is active and not paused)

// Latest sample pair. raw = single conversions (counts); filt_x16 = filtered
// counts x 16; seq counts sample pairs since sampling last (re)started; t_us =
// start of the channel 1 conversion. False until the first pair after a start.
struct Latest {
  uint32_t seq;
  uint32_t t_us;
  uint16_t raw[2];
  uint16_t filt_x16[2];
  uint16_t lo[2], hi[2];   // lowest and highest single conversion behind raw (counts): the over-range test
};
bool latest(Latest &out);

// One log interval: mean of the samples in it (counts x 16), the lowest and
// highest single conversion in it (for the over-range flag), t_us = start of
// the first channel 1 conversion of the interval.
struct LogSample {
  uint32_t t_us;
  uint8_t  mask;         // channels that were active when the interval was taken
  uint16_t mean_x16[2];
  uint16_t min[2];
  uint16_t max[2];
};
bool popLog(LogSample &out);   // main loop only

// For code that converts on the ADC itself. pause() returns after any
// conversion in flight has finished; resume() restarts sampling (filter and
// log interval start again). Both are no-ops when no channel is active.
void pause();
void resume();

// Counters since sampling was last started.
struct Stats {
  uint32_t samples;      // sample pairs taken
  uint32_t missed;       // ticks at which a conversion was not finished (pair skipped)
  uint32_t log_lost;     // log samples dropped because the queue was full
  uint16_t isr_max_us;   // longest interrupt
};
Stats stats();

}  // namespace AinSampler
