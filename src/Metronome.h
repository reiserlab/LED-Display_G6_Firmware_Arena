// The metronome: ONE timer that paces everything periodic in the non-blocking
// builds (PERF_ASYNC_FRAME).
//
// It ticks at AC::constants::metronome_hz (one build constant, 8 kHz, set in
// constants.h) from boot and is never stopped. On every tick,
// in this order:
//   1. the conversion started in the tick before is collected;
//   2. the spread send (SpiManager, SpreadSchedule.h) puts this tick's panel
//      pair on the wire, if one is due;
//   3. if nothing is on the wire, this tick's conversion starts: Analog In 1
//      and Analog In 2 at the same moment, or, in every seventh tick (the
//      slow slot, MsAverage.h), the supply current in their
//      place. After a pair, the same conversion starts from the pair-done
//      interrupt if the rest of the tick is long enough (kAdcBudgetUs);
//      otherwise it is not taken and is counted as skipped.
// A conversion never overlaps a send: one that is not finished at the next
// tick, or that a blocking transfer started into, is dropped (missed).
//
// Every millisecond the conversions of that millisecond are averaged into one
// sample (MsAverage.h): Analog In 1, Analog In 2, supply current. The samples
// go to a store of the last kStoreSamples (GET_ANALOG_SAMPLES 0x97) and to
// the analog-in sampler's consumers (AinSampler.h: 0xA4, Mode 4, the log).
// Sampling does not depend on whether a display runs.
//
// The two converters. Analog In 1 is converted on ADC1 and Analog In 2 on
// ADC2 (both pins are inputs of both converters), started together, so the
// two samples are of the same moment: 7 conversions a millisecond each (6 in
// one millisecond of seven). The two are taken as a pair: when one converter
// did not finish, the other one's result is dropped too. In a slow slot both
// inputs rest and ADC2 converts the supply current (boards with the power
// input); ADC1 is free there for a second slow signal (a supply voltage, on a
// later board). A board without a slow signal has no slow slots: 8
// conversions a millisecond. All with hardware averaging 4 (about 20 us; the
// rest of the firmware uses 16).
//   - adcPause() gives both converters to code that converts itself (the
//     calibration, readInputDirect()) and restores averaging 16; nothing is
//     sampled until adcResume(), the supply current included.
//   - supplyHold() gives ADC2 to the LED scan: Analog In 1 is still sampled
//     (8 a millisecond), Analog In 2 and the supply current are held (0x97
//     flags them; 0xA4, 0xA5 and the log repeat the last Analog In 2 value).
//     ADC2 changes hands between two 1 ms windows, so every sample is either
//     of pairs or of Analog In 1 alone.
// Analog In 2 on ADC2 reads a few counts differently from ADC1: a calibration
// of that input must be made with this sampler's own readings
// (readInputDirect()). The calibration record says which converter its
// Analog In 2 points were taken on, and a build that samples on the other one
// keeps them in force and marks them "repeat the calibration" (constants.h,
// ai_cal_adc_tag, ai_cal_flag_ch2_repeat).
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
// A conversion starts only when this much of the tick is left. One conversion
// of the two inputs takes 20.9 us (measured 2026-12-30, averaging 4; the
// converters run from their own oscillator, so a tenth is allowed on top).
// One that is not finished at the next tick is stopped there and counted as
// missed: it never runs into a send. It was 26 us until 2026-12-30: a pair of
// 40 panels ends 91 to 95 us after its tick, and 96 to 100 us while the main
// loop talks to the USB-C controller (every 250 ms on a v2 board without a
// PD contract), which was past the 99 us that 26 us allowed.
constexpr uint32_t kAdcBudgetUs  = 23;

static_assert(kHz % 1000 == 0, "the metronome rate must be a whole number of ticks per millisecond");
static_assert(24000000u % kHz == 0, "the metronome period must be a whole number of 24 MHz timer counts");
// No frame length (a divisor of the rate) is a multiple of the slow-slot
// period, so the slow slots take every tick of a frame in turn; and the slow
// slot moves through the millisecond.
static_assert(kHz % MsAvg::kSlowPeriod != 0 && kTicksPerMs % MsAvg::kSlowPeriod != 0,
              "the slow-slot period must not divide the metronome rate");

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

// Both converters for code that converts itself. Nothing is sampled in between.
void adcPause();
void adcResume();
bool adcPaused();
// One conversion of analog input `input` (0, 1) with the firmware's ordinary
// averaging, on the converter the metronome samples that input with (0: ADC1,
// 1: ADC2), so that a calibration made from these readings fits the samples.
// Main loop, and only while the metronome converts nothing itself: between
// adcPause() and adcResume(), or when it did not start. False otherwise,
// while the LED scan has ADC2 (input 1), or when the converter does not
// finish within 2 ms.
bool readInputDirect(uint8_t input, uint16_t &counts);

// Supply current (ADC2, in the slow slots).
bool supplySampled();                    // this board has it and the metronome converts it now
// The LED scan takes ADC2 / gives it back (Analog In 2 is held meanwhile).
// Taking it waits for the next 1 ms window (up to about 1 ms).
void supplyHold(bool on);
// Mean of the last millisecond with a supply conversion, ADC counts; false
// while none is fresh. sample_no = the number of that 1 ms sample, so a caller
// can take each one once. conversions = how many conversions the mean is of
// (1, or 2 in one millisecond of seven): its weight in a longer mean, so that
// every conversion, and with it every tick of the frame, counts the same.
bool latestSupply(uint16_t &counts, uint32_t *sample_no = nullptr, uint8_t *conversions = nullptr);

struct Stats {
  uint32_t ticks;
  uint32_t ticks_lost;        // ticks the timer made and the interrupt never served
  uint32_t conversions;       // conversion slots taken with every converter finished (both inputs, or the slow slot's signals)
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
