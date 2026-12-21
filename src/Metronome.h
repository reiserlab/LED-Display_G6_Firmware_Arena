// The metronome: ONE timer that paces everything periodic in the non-blocking
// builds (PERF_ASYNC_FRAME).
//
// It ticks at AC::constants::metronome_hz (a build constant: 8 kHz, or 12 kHz
// with -DMETRONOME_HZ=12000) from boot and is never stopped. On every tick,
// in this order:
//   1. the conversion started in the tick before is collected;
//   2. the spread send (SpiManager, SpreadSchedule.h) puts this tick's panel
//      pair on the wire, if one is due;
//   3. if nothing is on the wire, Analog In 1 or Analog In 2 (in turn) and the
//      supply current are converted. After a pair, the same conversion starts
//      from the pair-done interrupt if the rest of the tick is long enough
//      (kAdcBudgetUs); otherwise it is not taken and is counted as skipped.
// A conversion never overlaps a send: one that is not finished at the next
// tick, or that a blocking transfer started into, is dropped (missed).
//
// Every millisecond the conversions of that millisecond are averaged into one
// sample (MsAverage.h): Analog In 1, Analog In 2, supply current. The samples
// go to a store of the last kStoreSamples (GET_ANALOG_SAMPLES 0x97) and to
// the analog-in sampler's consumers (AinSampler.h: 0xA4, Mode 4, the log).
// Sampling does not depend on whether a display runs.
//
// The ADC. ADC1 converts the two analog inputs with hardware averaging 4
// (about 20 us; the rest of the firmware uses 16). adcPause() gives ADC1 back
// to code that converts itself (the calibration) and restores averaging 16;
// adcResume() takes it again. ADC2 converts the supply current (boards with
// the power input) at the same moments; supplyHold() gives it to the LED scan.
//
// Priority. The timer interrupt and the SPI DMA-complete interrupts have the
// same priority (128, the core's default), so neither interrupts the other:
// the send state needs no locks inside the interrupts. begin() checks it and
// does not start the timer otherwise. Main-loop code masks interrupts for the
// few words it shares with them.
//
// Lost ticks. A tick whose interrupt starts a whole period late was lost (the
// timer flag was set twice and served once): the frame clock and the 1 ms
// windows are then one tick behind. It must not happen; it is counted
// (ticks_lost), from the CPU cycle counter, which runs from the same crystal
// as the timer.
//
// Counters: GET_METRONOME 0x95 (CommandProcessor). The blocking builds have no
// metronome: they keep the refresh timer and the 2 kHz analog-in timer.
#pragma once

#include <Arduino.h>

#include "MsAverage.h"
#include "constants.h"

namespace Metronome {

constexpr uint32_t kHz           = AC::constants::metronome_hz;
constexpr uint32_t kTicksPerMs   = kHz / 1000;
constexpr uint32_t kStoreSamples = 4096;   // 1 ms samples kept: about 4 s
constexpr uint32_t kAdcBudgetUs  = 26;     // a conversion starts only when this much of the tick is left

static_assert(kHz % 1000 == 0, "the metronome rate must be a whole number of ticks per millisecond");
static_assert(24000000u % kHz == 0, "the metronome period must be a whole number of 24 MHz timer counts");

#ifdef PERF_ASYNC_FRAME

// Start the timer. Once, after the ADC resolution is set and SpiManager::begin().
// False when it did not start; beginError() then says why. Without the
// metronome no display starts (SpiManager::armRefreshTimer fails).
enum : uint8_t {
  kBeginOk         = 0,
  kBeginNoTimer    = 1,   // no timer channel free
  kBeginPriorities = 2,   // the timer and DMA interrupts do not all have the same priority
};
bool begin();
uint8_t beginError();
bool running();

// From the SPI pair-done interrupt: the wire is free for the rest of the tick.
void pairDone();

// A blocking SPI transfer is about to start / has ended (main loop). No
// conversion is started in between, and one in progress is dropped.
void busBusy(bool on);

// ADC1 for code that converts itself. Nothing is sampled in between.
void adcPause();
void adcResume();
bool adcPaused();

// Supply current (ADC2).
bool supplySampled();                    // this board has it and the metronome converts it
void supplyHold(bool on);                // the LED scan takes ADC2 / gives it back
// Mean of the last millisecond with a supply conversion, ADC counts; false
// while none is fresh. sample_no = the number of that 1 ms sample, so a caller
// can take each one once.
bool latestSupply(uint16_t &counts, uint32_t *sample_no = nullptr);

struct Stats {
  uint32_t ticks;
  uint32_t ticks_lost;        // ticks the timer made and the interrupt never served
  uint32_t conversions;       // conversion slots taken with every converter finished (one input, and the supply current with it)
  uint32_t conv_skipped;      // not started: it would have fallen inside a send
  uint32_t conv_missed;       // slots in which a converter was not finished at the next tick, or dropped for a blocking transfer
  uint32_t samples;           // 1 ms samples stored (= the next sample number)
  uint32_t samples_held;      // samples in which an analog input had no conversion (not counted while Analog In
                              // sampling is paused for a calibration: 0x95 flags bit 2; the 0x97 samples carry the flag)
  uint16_t isr_max_us;        // longest tick interrupt
};
Stats stats();
uint32_t tickCount();   // ticks served since boot; one 32-bit read, for a progress check
void clearCounters();

// Copy up to `max` stored samples starting at number `first` (moved up to the
// oldest held; 0xFFFFFFFF = the latest `max`). Returns the count; `next` = the
// number the next sample gets. One masked step: the samples and both numbers
// belong together.
uint32_t readSamples(uint32_t &first, uint32_t max, MsAvg::Sample *out, uint32_t &next);

#endif  // PERF_ASYNC_FRAME

}  // namespace Metronome
