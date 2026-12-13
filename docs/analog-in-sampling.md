# Analog-in sampling and logging

**Status: built, not yet run on hardware (2026-12-13).** Opcodes 0xB2/0xB3 are
provisional until `g6_03-controller.md` lists them. Source: `src/AinSampler.h`.

## What it does

When the host marks an analog input as active, the controller samples both
inputs in the background at a fixed **1 kHz per channel**. With no channel
active nothing is sampled and the analog-in commands convert on request, as
before.

| Consumer | With the sampler running |
|---|---|
| `GET_ANALOG_IN` 0xA4 | the latest lightly filtered value (calibrated mV); no conversion at request time |
| `GET_ANALOG_IN_RAW` 0xA5 | the latest single conversion (counts) |
| Mode 4 closed loop | every second sample of Analog In 1 (500 Hz on the sampler's clock), whichever channels are active. It uses the single conversions and its own smoother, so the loop behaves the same with or without the sampler |
| Logging | block means at 10, 50, 100, 250 or 500 Hz into the telemetry ring |
| Calibration sampling (0xA6) | pauses the sampler for its 200 ms, then restarts it |

The filter is an exponential average with weight 0.4 on the new sample. At
1 kHz it settles in about 5 ms. Higher sample rates are possible on this
hardware (one conversion takes tens of microseconds); 1 kHz is fixed here on
purpose, so every consumer sees the same clock.

Channel 2 is converted 0.5 ms after channel 1 (one converter takes the two
inputs in turn, the same converter the calibration used).

## Commands

`SET_ANALOG_IN_CONFIG` 0xB2: `[04 B2 active_mask log_hz_lo log_hz_hi]`

- `active_mask`: bit0 = Analog In 1, bit1 = Analog In 2. 0 stops sampling.
- `log_hz`: 0 (off), 10, 50, 100, 250 or 500.
- Not stored: the host sends it after connecting, from its rig configuration.
- Refused during a closed-loop trial.

`GET_ANALOG_IN_CONFIG` 0xB3: `[01 B3]`. Both commands reply with 21 bytes,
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

## Still to check on the bench

- Sample rate, no missed conversions, interrupt time (`tests/test_analog_sampler.py`).
- Display refresh timing with the sampler running (frame intervals with and
  without it).
- Readings with the display dark, all-on and running a pattern (the check in
  `docs/analog-calibration.md` section 5).
- Mode 4 frame rate against input voltage and gain.
