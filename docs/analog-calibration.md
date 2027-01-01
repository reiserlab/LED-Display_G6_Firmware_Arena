# Analog input calibration and analog output characterization

**Status: DRAFT 2026-12-13. Run once, on the first arena 10-14 v1.0 board (Teensy
21605560): both inputs calibrated at ±5.502 V; Analog In 1 then read within 6 mV at
+0.05, +4, +5.5 and +8 V. Not yet done: negative verification points, the power-cycle
check, and the analog output characterization.** Written for the arena 10-14 v1.0;
the input circuit is the same on the 10-10 (with the LAB-209 resistor rework) and the
12-18, so the procedure should carry over. Numbers marked *provisional* are replaced by
measured values after the first bench run (GitHub issue 63). The firmware commands in
section 4 are those of pull 47 as revised (not yet on `main`).

Tickets: LAB-86, LAB-209, LAB-344; GitHub issues 63 and 64; firmware pulls 46 and 47.

## 1. What is calibrated, and what is not

| Item | Treatment | Why |
|---|---|---|
| Analog In 1 and 2 | Two-point calibration per channel, stored on the controller | Offset and gain errors are fixed properties of the board and the Teensy |
| Analog Out | Characterized and recorded, **not corrected** | The DAC uses the 5 V panel rail as its reference, so the output moves about 2 % with display brightness. A stored correction cannot follow that |

The calibration belongs to the **pair** of arena board and Teensy. The board sets the
resistor ratios and the 10 V reference. The Teensy's 3.3 V rail is the ADC reference, and
a 1 % difference there shifts the zero by about 100 mV. Calibrate again after swapping
either part.

### The input circuit and its limits

BNC, 10 k, node pulled to the 10 V reference through 10 k, buffer, 20 k / 10 k divider,
buffer, Teensy pin (D14 = Analog In 1, D15 = Analog In 2). So

    V_adc = (V_in + 10 V) / 6

- The ADC full scale is 3.3 V, so the input **clips at about +9.8 V**. The lower end
  reaches −10 V.
- An **open input reads as +10 V**, which is above the clip level. An open input therefore
  cannot serve as a calibration point (the original recipe in pull 47 used it).
- The source sees about 20 k to +10 V. A source with output resistance R reads
  `(10 V − V_in) × R / 20 k` too high: 25 mV for 50 Ω at 0 V. Use a low-impedance source
  and measure the voltage at the BNC, not at the source.

## 2. Equipment

- Bench power supply with a floating output (do not strap either terminal to earth).
  It is the voltage **source**. It is not trusted as the reference.
- Multimeter on DC volts. It is the **reference**. Note its model, serial number and its
  accuracy on the range used (it must be 5 mV or better at 8 V).
- BNC to banana adapter, one BNC ground cap (or shorting plug). With two BNC tees and a
  cable both channels can be driven together; without them, do one channel at a time.
- If the meter reading at a positive voltage sits above the supply's setting or creeps
  upward, put 1 kΩ across the supply output: the input pushes up to 0.5 mA back into
  the source, and some supplies cannot absorb it.

Bench supply used in the lab: FNIRSI DPS-150P (it can be scripted over USB for
positive voltages). Measured 2026-12-13: it agrees with the meter within 2 mV at
4 V and 8 V and needs no load resistor. **Its output is not isolated from its USB port
while powered.** With the leads swapped for negative voltages and USB connected, both
inputs read wrong by about a third of the applied voltage. For negative points unplug
its USB cable and set it from the front panel.
- Oscilloscope for the noise check (section 7).

## 3. Before starting

1. Firmware: a build with 12-bit analog input (pull 46) and calibration (pull 47). Read
   the version back (0xCB) and record the git hash.
2. Display stopped, panels dark. Let the controller run for 10 minutes.
3. **Check the meter against the board.** Measure TP3 (10 V reference). It must read
   10.000 V ± 0.010 V. Two independent references that agree are the check on the meter.
   Also record TP4 (+15 V) and TP5 (−15 V).
4. Connect the supply to the input under calibration through the BNC to banana
   adapter, with the meter across the banana posts. The other input keeps its ground
   cap: it must not move while the first is driven (a check on the wiring). With tees,
   wire both inputs in parallel and one meter reading serves both channels.
5. Supply: current limit at its lowest setting (20 mA is plenty), over-voltage limit
   12 V if it has one. Never apply more than ±10 V.

## 4. Calibration (two driven points per channel)

Points: **−5.5 V and +5.5 V** (point A and point B). They lie on both sides of zero and
keep a 6,000-count meter on its millivolt range; above 6 V such a meter resolves only
10 mV. The input is linear enough (within about 15 mV over −8 V to +9.5 V, uncalibrated
board, measured 2026-12-13) that the shorter span costs little. For the negative point
swap the two supply leads. The supply only has to be within about 50 mV of the target:
the value that counts is the meter reading, typed in to the millivolt.

For each point:

1. Set the voltage. Wait 5 s after the meter stops changing.
2. Type the meter reading. The controller samples each channel: 1,024 conversions spread
   over 200 ms (a whole number of 50 Hz and 60 Hz cycles), and returns mean, standard
   deviation, minimum and maximum in counts.
3. The controller **refuses the point** if any conversion is at or within 64 counts of
   either end of the ADC range (about 0.3 V), with the message "input clipped". A point
   near full scale has a biased mean, so it is never stored.

When both points are in, **commit**. The controller checks the pair and stores it once:

- the two voltages differ by at least 8 V (3 V for the Analog Out methods, section 4.1);
- the gain is within ±3 % of nominal (4.835 mV per count; ±5 % for Analog Out with
  commanded values) and the zero within ±300 mV of nominal (*provisional*). Outside
  that, a voltage was mistyped, the leads were not swapped, or the board has a fault.

Nothing is stored until the commit, so an interrupted calibration leaves the old record
in force (issue 64). The held points stay in RAM until a commit, a discard or a reset, so
**start every calibration with a discard**: a point left by an abandoned attempt must not
pair with a new one. The record is kept in two EEPROM copies; the copy in use is replaced
only after the other copy holds the new record, so a power loss or a failed write during
a commit leaves either the old record or the new one, and the reply says which. If the
record flags show "only one good EEPROM copy", set the deadband again (same value)
to rewrite both.

The non-blocking builds sample Analog In 2 on the second converter (ADC2); other builds,
and every build before 2026-12-22, read it on ADC1. The two differ by some mV at the
BNC (3 to 6 mV on the one board measured, 0 to 5 V). A build that loads a record whose Analog In 2 points were taken on the other
converter keeps them in force and sets record flags bit 6 (0x40): **repeat the
calibration of Analog In 2**. The mark stays through a restart, a deadband change and a
calibration of Analog In 1; a commit or a clear of Analog In 2 removes it.
`scripts/analog_cal.py PORT status` prints it, and `verify 2 MV` prints it and writes
`"repeat_calibration": true` to its log; the residual limits stay the same. `0xA4` and
`0x97` show such an input as calibrated. Details: `docs/analog-in-sampling.md`.

Commands: `SET_ANALOG_CAL` 0xA6 with actions *sample point A*, *sample point B* (each
with the true voltage as int16 mV), *commit* (with the date as Unix time and, after it,
an optional method byte, section 4.1), *discard*,
*set deadband*, *clear*. `GET_ANALOG_CAL` 0xA7 returns the record. `GET_ANALOG_IN` 0xA4
has flag bits for "channel at the end of its range". With the tool:

    scripts/analog_cal.py PORT discard 1            # drop points left by an earlier attempt
    scripts/analog_cal.py PORT sample 1 A -5502     # meter reads -5.502 V
    scripts/analog_cal.py PORT sample 1 B 5498
    scripts/analog_cal.py PORT commit 1
    scripts/analog_cal.py PORT verify 1 -8000 --log record.jsonl

### 4.1 Calibration from Analog Out (short span)

For a rig with no bench supply: loop Analog Out into the input with a BNC cable (a tee
serves both inputs) and use two output levels as the points. Analog Out reaches 0 to 5 V
only, so the commit must say how the points were made. The **method** is one byte after
the time in the commit, `[08 A6 ch 03 time(u32) method]` (send time 0 for "no date"):

| Method | Points | Minimum span | Gain limit |
|---|---|---|---|
| 1 (default, byte absent) | Driven by a supply, meter reading typed | 8 V | ±3 % |
| 2 | Analog Out, meter reading typed | 3 V | ±3 % |
| 3 | Analog Out, commanded value taken as true | 3 V | ±5 % |

Any other value is refused. The method is stored in the channel's `valid` byte of the
record (0 = not calibrated, otherwise the method), so a host reads "nonzero = calibrated"
and the value says how far to trust it. Hosts gate the method byte on **feature bit 7**
(`ai_cal_short_span`) of the `GET_CONTROLLER_INFO` (0xC2) feature bitmap. Firmware
without the bit ignores the byte and judges the pair as method 1 ("need at least 8 V").
Firmware older than this that loads a method 2 or 3 record drops that channel's points,
and its next save (a deadband change, for example) stores the channel as not calibrated:
going back to newer firmware does not bring the points back.

**A commit replaces the stored points, whatever made them.** There is no history, so a
method 3 commit overwrites a supply calibration. A host should warn before it replaces a
method 1 record with method 2 or 3 (`scripts/analog_cal.py` asks for `--replace`). Read
the record first (`status`) and keep a copy.

**Use the same method on both channels when Mode 4 follows Analog In 1 − Analog In 2.**
A method 3 gain is about 2 % low: with one channel on method 1 and the other on method 3,
equal 5 V inputs read about 100 mV apart, which is outside the default deadband.

Steps: display stopped, `SET_AO_MODE` 0, discard, command **500 mV**, wait 100 ms,
sample A, command **4500 mV**, wait, sample B, commit with the method, command 0 mV.
Both levels keep clear of the ends of the DAC range.

    scripts/analog_cal.py PORT sample 1 A 500
    scripts/analog_cal.py PORT sample 1 B 4500
    scripts/analog_cal.py PORT commit 1 --method 3

What to expect. The accuracy figures are estimates from the circuit; **no loopback
calibration has been committed and verified yet**.

- **Method 3 is approximate.** The DAC reference is the 5 V panel rail, and the output
  reads about 2 % high with panels dark (section 6; measured below). The stored gain
  comes out that much low: readings are right near 0 V and about 2 % of reading off
  elsewhere (about 200 mV at ±10 V). The zero should be good to 10 to 20 mV.
- **Method 2** removes the output's error: about 0.3 % of reading (30 mV at −10 V),
  set by the meter and the ADC's linearity over a 4 V span.
- Neither method exercises the negative half of the range.
- The input pulls the source toward +10 V through about 20 k: Analog Out must sink
  0.48 mA at 500 mV. Measured 2026-12-14 on the first 10-14 board, panels dark: the
  meter on Analog Out with nothing connected read 504 mV and 4584 mV for 500 and
  4500 mV commanded (gain +2.0 %); Analog In 1 (supply calibration) through the cable
  read 511 mV and 4590 mV, while Analog In 2 with its ground cap read +7.5 mV. So the
  loading is at most about 7 mV and probably much less. Not yet repeated with a tee
  and the meter on the loaded output.

For a board record (section 8), use method 1.

## 5. Verification and pass limits

With the calibration applied, read each channel (the tool takes the mean of 300 reads) at these inputs, typing
the meter reading each time: **−8, −4, 0 (ground cap), +4, +8 V**, and once with the input
open to confirm the over-range flag is set.

| Check | Pass limit (*provisional*) |
|---|---|
| Residual at each driven check point | within ±20 mV |
| Residual at 0 V (ground cap) | within ±10 mV |
| Noise: standard deviation of 200 single reads, input shorted, panels dark | 15 mV or less |
| Shorted-input mean, all panels on versus dark | changes by 10 mV or less |
| Record survives a power cycle; flags show both channels calibrated | yes |

A board that passes the residuals but fails the noise limit is recorded as
"calibrated, noisy": the stored constants are good, but single readings are not.

## 6. Analog output characterization

The output follows the 5 V rail at the DAC, so three numbers describe it.

1. Meter on the Analog Out BNC and, separately, on the 5 V rail at the power connector.
2. Panels dark: command 0, 1000, 2500, 4000 and 5000 mV. Record the meter reading and the
   rail voltage. Fit gain and offset.
3. All panels on at full brightness: repeat 2500 and 5000 mV, and record the rail and the
   supply current.
4. Record: gain with panels dark, gain with all panels on, offset, and ripple on the
   scope (all on).
5. Cross-check with a loopback cable from Analog Out to the calibrated Analog In 1: the
   input reading must agree with the meter within the limits of section 5.

Expected on the 10-14 v1.0: about +1.7 % with panels dark and −0.7 % with all panels on.
Nothing is stored on the controller. A board whose numbers differ from these by more
than 1 % needs a look at its 5 V distribution.

## 7. Noise check (when the noise limit fails)

Scope, AC coupled, 20 MHz bandwidth limit, 20 mV per division, short ground lead:

1. TP4 (+15 V) and TP5 (−15 V): ripple from the ±15 V converter (U82).
2. TP3 (10 V reference).
3. The Teensy pin D14 with the input shorted.

Ripple on TP4 or TP5 that also shows on D14, but not on TP3, points to the converter and
its output capacitors. Ripple on TP3 points to the reference and its decoupling. Compare
with a board that passes.

## 8. The record

Stored on the controller, in the Teensy EEPROM (the source of truth), with a readable
copy on the SD card (`/config/analog_cal.json`, written at each commit, never read back):
per channel the method (the `valid` byte, section 4.1), the two points (mean counts and
true millivolts), the deadband, and the date.

Kept in the lab, one JSON file per calibration under `docs/calibration/records/` in the
firmware repository, named `<board>_<teensy serial>_<date>.json`:

- board type, revision and the board's label; Teensy serial number
- firmware version and git hash; date; operator
- supply and meter (model, serial number); TP3, TP4, TP5 readings
- the two points per channel with their sample statistics
- the verification table (applied, read, residual), the noise figures, pass or fail
- the analog output numbers from section 6

## 9. Tools

- **Now:** `scripts/analog_cal.py` in the firmware repository. One command per step
  (status, read, sample, commit [--method N], verify, deadband, clear); `verify --log` appends each
  check to a record file.
- **Arena Studio:** the calibration panel from webDisplayTools pull 191 was closed on
  2026-10-18 with its branch kept. It was built for the open-input recipe. When the
  firmware is on `main`, rework it to the same steps (apply, type the meter reading,
  sample, commit, verify) and have it export the same record file. The Studio on `main`
  already names the `ai_cal` capability bit.
