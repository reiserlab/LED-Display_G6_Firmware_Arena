# Analog-in sampling and logging

**Status: built, not yet run on hardware (2026-12-13).** Opcodes 0x90/0x91 were
decided 2026-12-13; `g6_03-controller.md` still has to list them. Source: `src/AinSampler.h`.

## Metronome builds (feature bit 15): what differs

This document describes the blocking builds. In the non-blocking builds the
metronome (`src/Metronome.h`; README.md, "Operating modes and the metronome")
owns the ADC, and these points differ from the text below:

- Both inputs are sampled from boot, whether or not a channel is active. The
  mask of `0x90` selects only the channels that are logged; mask 0 stops the
  logging. Flag bit 0 (sampling) of `0x91` is always set.
- A sample is the mean of that millisecond's conversions, not one conversion.
  The two inputs are converted at the same moment, Analog In 1 on ADC1 and
  Analog In 2 on ADC2, once per metronome tick between panel sends: 7
  conversions a millisecond each on a board with the supply-current input
  (every seventh tick is used for the supply current instead, so one
  millisecond in seven has 6), 8 on the others. A conversion that would fall
  inside a panel send is not taken, and when one of the two converters did
  not finish neither result is taken, so the number can be lower. `0xA5`
  returns the latest 1 ms mean; the minimum and maximum of a log sample are
  single conversions.
- **`missed` is not always 0.** On these builds `missed` of `0x91` counts
  the milliseconds in which neither input had a conversion: that millisecond
  has no new sample (the 1 ms record repeats the last value, flagged held).
  It happens while a blocking panel exchange holds the SPI bus for longer
  than a millisecond: no conversion is started into a transfer, and one that
  was running when it began is dropped. Blocking exchanges are the panel
  scans, fingerprints and panel reads, which need a stopped display. Measured
  on the arena_10-10 v2 bench board (2026-12-30): 141 such milliseconds in
  three fingerprint sweeps of 20 panels (about 2.4 ms per panel), and about
  195 in the first 12 s after a start (most likely the panel scan at boot; not
  traced). While a display runs it must stay 0. The single conversions are
  counted apart, in `GET_METRONOME` (0x95): skipped (not started) and missed
  (not finished, or dropped for a transfer). A conversion is skipped when its
  panel pair leaves less than 23 us of the tick (one conversion of the two
  inputs takes 20.9 us), or when a blocking transfer has the bus. Measured on
  the same board (2026-12-30, 20 pairs at 400 frames/s, a probe build that
  records every pair's end): a pair ends 91 us after its tick (nine in ten),
  93 to 95 us otherwise, so 7 to 11 us are to spare. Two things were found to
  skip conversions while a display runs. (1) The three dark frames of a Stop
  or of a trial's end are blocking transfers: 13 conversions skipped and at
  most one missed, in 5.5 ms, every time. (2) On a v2 board without a USB-C
  PD contract the main loop reads the USB-C controller over I2C every 250 ms;
  while it does, the pair on the second bus ends 5 to 9 us later (96 to
  100 us; the interrupts are not late, the transfer itself is longer). With
  the 26 us that were asked for until 2026-12-30 (a pair had to end by 99 us)
  that skipped 2 to 4 conversions per second, 250 ms apart, in some runs and
  builds and not in others (in one probe build the same pairs ended at 96 to
  97 us and none was skipped). The write of the frame-number output (I2C,
  once a frame) moves a pair to 94 or 95 us and skips nothing. No 1 ms sample
  was held for a skipped conversion in any run. Streamed frames (0.5 to 1
  skipped per second, measured before the change) were not traced.
  `SET_METRONOME` (0x94) bit 0
  clears those; `missed` of `0x91` restarts when sampling does.
- **Calibration.** The calibration (0xA6) reads each input on the converter
  that samples it. The two converters differ by a few counts, so the stored
  record says which converter its Analog In 2 points were taken on. A record
  made on a blocking build, or on a metronome build from before 2026-12-22
  (both read Analog In 2 on ADC1), keeps its Analog In 2 points when a
  metronome build loads it. They stay in force and are marked: `0xA7` flags
  bit 6 (0x40), "repeat the calibration of Analog In 2". Measured on the
  arena_10-10 v2 bench board (2026-12-29): the input reads 0.6 to 1.3 counts
  (3 to 6 mV at the BNC) higher on ADC2 than on ADC1, against 100 to 150 mV
  of error of the nominal scale. That is one board, one evening, 0 to 5 V: an
  estimate, not a limit, so the mark means what it says. `0xA4`, `0x97` and
  the log show such an input as calibrated; only the record has the mark
  (`0xA7`, and the `0xA6` replies that carry the record), and an
  offset of some mV matters for Mode 4 with a small or zero deadband on a
  difference of the two inputs. The mark stays through a restart and through
  a save for something else (a deadband, a calibration of Analog In 1). A
  commit of new Analog In 2 points, or a clear of that input, removes it. The
  other way round is the same (a blocking build marks Analog In 2 points
  taken on ADC2). A build from before 2026-12-22 does not know the mark: it
  takes a record that a newer build saved with Analog In 2 points of ADC2 for
  another raw scale and drops the points of both inputs. Going back to a build
  between 2026-12-22 and this change (`84ddb2f`) drops marked Analog In 2
  points in memory at its start, and its next save (a deadband, for example)
  stores the record without them. So note the record (`analog_cal.py PORT
  status`) before an older build goes on a calibrated controller.
- **LED scan (bench builds).** While it runs it has ADC2: Analog In 2 and the
  supply current are not converted, and Analog In 1 is still sampled. `0x97`
  flags the held values; `0xA4`, `0xA5` and the log repeat the last Analog
  In 2 value without a flag. ADC2 changes hands between two 1 ms samples.
- **Without the sampler** (the metronome did not start) `0xA4` and `0xA5`
  convert on request, each input on its own converter. When a converter gives
  no reading they answer status 1; they do not read the input on the other
  converter.
- **Supply-current mean.** The window of `0x9B` takes every 1 ms value once
  and counts it with the number of conversions behind it (two in one
  millisecond of seven), so every conversion has the same weight in the
  window mean (sum / count). Its minimum and maximum are of the 1 ms values.
- A millisecond in which an input had no conversion repeats its previous
  value (counted; `0x97` flags it per sample).
- The 1 ms samples themselves are read with `GET_ANALOG_SAMPLES` (0x97).
- `0x90` with an active channel is refused when the metronome did not start.

## What it does

When the host marks an analog input as active, the controller samples both
inputs in the background at a fixed **1 kHz per channel**. With no channel
active nothing is sampled and the analog-in commands convert on request, as
before.

| Consumer | With the sampler running |
|---|---|
| `GET_ANALOG_IN` 0xA4 | the latest lightly filtered value (calibrated mV); no conversion at request time |
| `GET_ANALOG_IN_RAW` 0xA5 | the latest single conversion (counts) |
| Mode 4 closed loop | every second sample (500 Hz on the sampler's clock) of its loop input, whichever channels are active. It uses the single conversions and its own smoother |
| Logging | block means at 10, 50, 100, 250 or 500 Hz into the telemetry ring |
| Calibration sampling (0xA6) | pauses the sampler for its 200 ms, then restarts it |

The filter is an exponential average with weight 0.4 on the new sample. At
1 kHz it settles in about 5 ms. Higher sample rates are possible on this
hardware (one conversion takes tens of microseconds); 1 kHz is fixed here on
purpose, so every consumer sees the same clock.

Channel 2 is converted 0.5 ms after channel 1 (one converter takes the two
inputs in turn, the same converter the calibration used).

## Commands

`SET_ANALOG_IN_CONFIG` 0x90: `[04 90 active_mask log_hz_lo log_hz_hi]`

- `active_mask`: bit0 = Analog In 1, bit1 = Analog In 2. 0 stops sampling.
  Metronome builds (feature bit 15) sample both inputs from boot, whatever the
  mask: there the mask selects the channels that are logged, 0 stops the
  logging, and flag bit 0 (sampling) is always set. See README.md, "Operating
  modes and the metronome".
- `log_hz`: 0 (off), 10, 50, 100, 250 or 500.
- Not stored: the host sends it after connecting, from its rig configuration.
- Refused during a closed-loop trial.

`GET_ANALOG_IN_CONFIG` 0x91: `[01 91]`. Both commands reply with 21 bytes,
little-endian:

| Offset | Type | Field |
|---|---|---|
| 0 | u8 | version = 1 |
| 1 | u8 | active_mask |
| 2 | u16 | sample rate, Hz (1000) |
| 4 | u16 | log rate, Hz |
| 6 | u8 | flags: bit0 sampling, bit1 log samples are being recorded (telemetry events on) |
| 7 | u32 | sample pairs taken since sampling last started |
| 11 | u32 | missed: a conversion was not finished at the next tick (expect 0) |
| 15 | u32 | log samples lost because the main loop did not collect them in time |
| 19 | u16 | longest sampler interrupt, microseconds |

Hosts detect the feature with `GET_CONTROLLER_INFO` 0xC2 feature bit 2.

`missed` counts a tick that found the previous conversion unfinished; that
sample pair is dropped. A conversion needs most of the 500 microsecond tick, so
anything that holds interrupts off for long delays one tick into the next. One
such place was found and fixed (2026-12-14): reprogramming the watchdog for a
long operation waited for the watchdog with interrupts off, which dropped 1 to
3 pairs in about half of the panel fingerprint sweeps (`PANEL_INVENTORY_SCAN`
0xD0 action 1; 10 pairs in 15 sweeps of 20 panels before, 0 in 60 after). The
same wait ran at the start and end of an SD format and of a panel firmware
update. New code that masks interrupts must stay well under 100 microseconds.

## Logged samples

One telemetry STATE record (kind 18, `ain_sample`) per active channel per log
interval, read with `GET_TELEMETRY_BLOCK` 0xA9:

- `t_us`: start of the log interval.
- `code`: bits 1:0 channel (1 or 2); bit 7 the board's calibration was applied;
  bit 6 a conversion in the interval was at an end of the ADC range (clipped).
- `arg`: the mean of the interval, int16 mV.

A logged value is the plain mean of the 1 kHz samples in the interval (at
100 Hz, 10 samples), not the filtered value. The mean reduces fast noise but
is not a sharp filter: a signal component above half the log rate is
attenuated, not removed, and can appear at a false lower frequency (for
example 60 Hz hum logged at 100 Hz keeps about half its amplitude). Log at
500 Hz when that matters.

The millivolt value uses the calibration in force when the record is written.
A stop (`active_mask` 0) keeps the counters and still delivers the log samples
already taken; the next start clears both.

Ring budget: a record is 14 bytes. Two channels at 500 Hz write 14 kB per
second and fill the 64 KiB ring in under 5 s if the host does not drain it; at
100 Hz it takes about 23 s. Logging stops recording while telemetry events are
off (`SET_TELEMETRY` 0xA8).

## Closed loop without a separate DAQ

Mode 4 can take its input from one input or from the difference of the two.
Trial-params (0x08) `param[12]` selects it (0x0E frame length; hosts gate on
0xC2 feature bit 4):

| `param[12]` | Loop input | Frame rate |
|---|---|---|
| 0, or absent | Analog In 1 | `fps = V1 × gain / 10` |
| 1 | Analog In 1 − Analog In 2 | `fps = (V1 − V2) × gain / 10` |

`gain` is the signed int16 in tenths of fps per volt, so the sign of the gain
sets the direction. Each input is converted to volts with its own calibration
before the subtraction. Analog In 1's deadband applies to the loop input in
both cases. The difference is limited to ±20 V.

For a record of the experiment, set both channels active with a log rate
(0x90, mask 3) before the trial: both inputs are then logged whichever loop
input is used, next to the FRAME records that give the displayed frame index
and time. Each closed-loop trial also writes a STATE record (kind 19,
`loop_config`: code = loop input, arg = gain as int16), because the CMD
record of trial-params keeps only its first 8 parameter bytes.

Limits of the difference:

- **Timing.** With the sampler running, Analog In 2 is converted 0.5 ms after
  Analog In 1 (without it, about 40 microseconds). A fast signal present on
  both inputs therefore does not cancel completely: 1 V of 60 Hz hum on both
  leaves a false difference of roughly 0.1 V after the loop's smoother
  (calculated, not measured). For slow signals this does not matter.
- **Calibration.** Calibrate both inputs. An uncalibrated input reads about
  0.1 V high, which appears directly in the difference as a steady drift.
- **Range.** Each input clips near +9.8 V. Two clipped (or open) inputs
  subtract to about zero whatever the real voltages are; the logged samples
  carry the clipped flag per channel.
- The logged values are interval means, the loop uses single conversions with
  its own smoother: the log shows what the inputs did, not the exact numbers
  the loop used.

## Still to check on the bench

- Sample rate, no missed conversions, interrupt time (`tests/test_analog_sampler.py`).
- Display refresh timing with the sampler running (frame intervals with and
  without it).
- Readings with the display dark, all-on and running a pattern (the check in
  `docs/analog-calibration.md` section 5).
- Mode 4 frame rate against input voltage and gain.
