# Analog sampler on two converters: bench run, 2026-12-29

Board: arena_10-10 v2 bench arena, Teensy serial 20852340, 20 panels fitted, 4 active rows
(20 panel pairs are sent, so every metronome tick has a send). Build
`teensy41-10-10-async-pd-boot`. Tool: `bench-10-10-v2/sampler_bench.py`. Logs and raw samples:
`bench-10-10-v2/logs/sampler_bench_*_20261229_*` and `sampler_bench_paired-{3,4,5,6}_20261230_*`;
flash logs and controller snapshots: `sampler-2026-12-29-*`, `controller_snapshot_snapshot_20261229_*`.

The tool was reviewed four times (Codex, 2026-12-30) and changed after each review. The
reviews found faults in the tool, not in the figures, which they reproduced from the raw
samples:

| Run | Tool | What that version could do wrong |
|---|---|---|
| `paired-rest`, `paired-full`, `alternate-68d20be`, `paired-2` (2026-12-29) | first version | stop a running display it had refused; discard calibration points somebody had waiting; pass an incomplete record |
| `paired-3` (00:08) | after the first review | pass with Analog In 2 nearly disconnected, with a sampler at another rate, with a nearly empty `0x9B` window |
| `paired-4` (00:20) | after the second review | ask a command first that a build without the LED scan does not know (error glyph on its panels; not on this bench build); stop another tool's display after it had seen it; pass a `0x9B` window with the right count and wrong values; go on to all-on after a failed check |
| `paired-5` (00:30) | after the third review | pass when the supply input went away between two records; compare the `0x9B` window with a mean that weighs every sample alike; stop another tool's display when a read failed after the first sign of it; leave a wrong range lit for the 15 s record; write over a mode another tool had selected |
| `paired-6` (00:38) | as committed (the changes after the fourth review were not reviewed again) | see "Not tested" |

All eight runs ended with every check passed. For the first seven that says less than for the
last one. `paired-rest` read the `0x9B` window after it had expired (count 0, not judged then)
and its raw file has no request numbers: its window and its USB comparison are not used below.
The raw files of the first four runs listed the condition unquoted although it holds commas;
they are rewritten as valid CSV, no value changed.

Cabling: **Analog Out -> BNC tee -> Analog In 1 and Analog In 2.** Both inputs see the same
voltage, so their difference shows the two channels and converters, not the source. Analog Out
is no reference (0 to 5 V, it follows the 5 V rail). No instrument.

Firmware compared, same cabling, within 7 minutes:

| | `68d20be` (before) | `84ddb2f` (new sampler) |
|---|---|---|
| Analog In 1 / Analog In 2 | both on ADC1, in turn, one tick apart, 4 conversions a millisecond each | ADC1 / ADC2 at the same moment, 7 a millisecond each (6 in every seventh millisecond) |
| Supply current | every tick (8 a millisecond) | every seventh tick |

Order of the runs: `84ddb2f` (twice), `68d20be`, `84ddb2f` (five more; 23:53 to 00:40). The
board was found on `1c366ad` and is left on `84ddb2f`.

## Results

All figures are of the 1 ms samples (`0x97`), in ADC counts (1 count = 4.9 mV at the BNC).
Neither input is calibrated on this board.

### Noise, Analog Out at 2.5 V

| Condition | Firmware | SD Analog In 1 | SD Analog In 2 | SD of the difference |
|---|---|---|---|---|
| display stopped, 10 s | `68d20be` | 1.82 | 1.82 | **3.20** |
| display stopped, 10 s | `84ddb2f` (7 runs) | 0.79, 1.14, 0.78, 0.99, 0.85, 0.92, 0.89 | 0.97, 1.16, 0.90, 1.15, 0.96, 1.04, 1.12 | **0.63, 0.77, 0.53, 0.61, 0.53, 0.55, 0.70** |
| all-on range 4, 15 s | `68d20be` | 1.74 | 1.57 | **2.91** |
| all-on range 4, 15 s | `84ddb2f` (6 runs) | 0.97, 1.07, 1.14, 1.23, 1.20, 1.03 | 1.13, 1.23, 1.34, 1.37, 1.34, 1.19 | **0.72, 0.64, 0.68, 0.63, 0.63, 0.68** |
| display stopped, six Analog Out levels 0 to 5 V, 3 s each | `68d20be` (1 run) | 0.92 to 2.01 | 0.94 to 2.05 | **1.35 to 3.52** |
| the same | `84ddb2f` (7 runs) | 0.57 to 1.75 | 0.69 to 1.70 | **0.49 to 0.87** |

- The difference of the two inputs, which the closed loop on Analog In 1 - Analog In 2 uses, is
  quieter at every level: at 2.5 V 3.2 counts (16 mV) before and 0.5 to 0.8 counts (3 to 4 mV)
  now, 4 to 6 times. The gain depends on the Analog Out level: about 2 times at 1, 4 and 5 V
  (1.4 counts before), 4 to 5 times at 2 and 3 V (2.9 to 3.5 counts before). There is one
  `68d20be` run, so its level-to-level spread is not separated from run-to-run spread.
- Before, the difference was noisier than either input, as it would be when something that
  alternates from tick to tick goes into the two inputs with opposite sign (they were sampled
  on alternate ticks). Now it is quieter than either input: what the two inputs have in
  common drops out.
- One input alone: at 2.5 V 1.8 counts before and 0.8 to 1.1 now. Over the six levels the two
  firmwares overlap (0.9 to 2.0 before, 0.6 to 1.8 now), and the noise of one input varies
  between levels and between runs at the same level by a factor of 2 in both. Not explained;
  the source may be Analog Out. So for one input the run shows no more than "not worse".
- Three things changed together (same moment, 7 conversions in place of 4, supply current on
  every seventh tick). The run shows their combined effect and does not separate them, and it
  has one `68d20be` run.

### The two converters

| | `68d20be` (both on ADC1) | `84ddb2f` (Analog In 2 on ADC2) |
|---|---|---|
| Analog In 2 - Analog In 1, mean over 0 to 5 V out (1 ms samples) | -0.29 | +0.52, +0.69, +0.53, +0.74, +0.56, +0.72, +0.95 |
| The same from the calibration's direct readings (`0xA6`, 1024 conversions, 2.5 V) | -0.31 | +0.31, +0.37, +0.38, +0.31, +0.31, +0.44, +0.32 |
| Slope of the difference over the span (per 1000 counts) | -0.15 | -0.09, +0.29, -0.23, -0.16, +0.07, +0.02, -0.04 |

- **With Analog In 2 on ADC2 the input reads about 0.6 to 1.3 counts (3 to 6 mV) higher against
  Analog In 1 than it did on ADC1.** The offset moved within the evening (+0.5 to +0.95 over
  47 minutes). No difference in gain is resolved (under 0.3 counts over 1000 counts).
- So a calibration of Analog In 2 made on ADC1 would be a few mV off after the update: an
  estimate from one board, one evening and one `68d20be` run, with the converter not separated
  from the other changes. The uncalibrated (nominal) scale reads about 150 mV with Analog Out
  at 0 V here.

### Calibration reading against operating reading

The calibration's direct readings (averaging 16) are 0.4 to 1.2 counts (2 to 6 mV) lower than
the 1 ms samples (averaging 4) of the same voltage, on both inputs and in both firmwares. Not
new, and not caused by the two converters; a calibration carries this offset.

### Slow slots and supply current

- Display stopped: no mark of the slow slot's place in the means. By sample number mod 7 the
  means of both inputs agree within 0.15 counts in every run, also for the samples that follow
  two slow slots.
- **The noise is not the same in the seven groups, and that is new.** In the 10 s stopped
  record the SD of Analog In 1 by group spans 0.57 to 1.06, 1.02 to 1.31, 0.65 to 0.87, 0.85
  to 1.21, 0.67 to 1.06, 0.72 to 1.05 and 0.67 to 1.06 counts in the seven `84ddb2f` runs (a
  factor of 1.3 to 1.9; 1429 samples a group, so 2 % would be chance), against 1.79 to 1.84
  in `68d20be` (1.03). Which groups are the noisy ones stays the same for some tens of seconds
  (three records in a row in the last run) and changes within minutes (4 and 5, then 0 and
  1, then 3 and 6), so it is not the place of the slow slot alone. Not explained. A guess, not tested:
  something outside the metronome that repeats near a multiple of 1 kHz (USB frames run on the
  host's clock) is averaged out by 8 equal conversions and not by 7 of 8.
- All-on: the mean of each input differs by up to 0.6 counts between the seven groups, the
  same in both inputs, and not in their difference. With 7 of 8 conversions a ripple that
  repeats within the millisecond is no longer averaged out completely.
- **A single 1 ms supply value now depends on where in the frame it was taken.** All-on range
  4: the seven groups read 1154 to 1167 mA (SD within a group 2.3 mA); over all samples SD
  5.0 mA, against 1.7 mA before. Stopped: 1.6 mA against 1.0 mA.
- The mean is not changed: 1160.4, 1160.5, 1161.3, 1161.1, 1161.0 and 1161.2 mA against
  1162.3 mA before (0.15 %); the `0x9B` window 708.8, 708.7, 708.7, 708.6, 708.6 and 708.7
  counts against 709.6. So the seventh-tick schedule measures the same
  mean as every tick did. Use a mean over 7 ms or more, not one sample.
- `0x9B` window: 1.143 to 1.145 values per millisecond over 1 s (8/7 = 1.143), in the six
  runs that read it in time: the count is that of every 1 ms value with its conversions,
  within the 0.2 % that the timing of the two reads allows. The last run also compares the
  window's mean with the 1 ms samples of the same second, weighed by their conversions: 892.6
  against 892.6 mA stopped, 1160.7 against 1160.6 mA all-on.

### Counters and rates

In every record of both firmwares: every conversion slot taken (for example 120,075 of 120,075
in 15 s all-on), none skipped, none missed, no sample held, no tick lost, 6,003 or 6,004 frames
in 15 s, no late slot. Tick interrupt at most 1 us stopped and 4 us all-on. With a send in
every tick, the conversion after each pair fits. Last three runs, by the host's clock: 999.6 to
1000.5 samples and 8000 ticks a second in every record.

### Calibration sample and requests

- `0xA6` sample of each input (taken, then discarded): both answered; the sampler ran again
  afterwards with the same readings; the stored record did not change. Each sample holds the
  main loop 200 ms. On USB-C power a message of the source can go unanswered in that time
  (open point of `84ddb2f`); no restart was seen in 16 samples (the last three runs check
  the uptime).
- No disturbance by the USB reads was found. The test is weak: the time of a request is not
  recorded, so the last sample of one `0x97` reply and the first of the next stand in for it,
  and with a reply about every 5 ms these are 39 % of all samples. Their SD agrees with that of
  the others within 0.07 counts in every record of 3 s or longer, for Analog In 1, Analog In 2
  and the difference (for example 0.98 against 0.99 counts), in both firmwares (seven runs; the
  first has no request numbers).

## Not tested

- An input that returns the other input's value: on a tee both read the same, so a firmware
  fault that copies Analog In 1 into Analog In 2 would give a very quiet difference and pass.
  The 0.5 count offset between the inputs and their different noise speak against it here; a
  second source on one input would test it.
- The tool's own refusals and aborts (running display, waiting calibration points, lost
  reply, another tool taking the display, each fault it must not pass) are tested against a
  simulated controller (`tests/test_bench_tools.py`), not on the arena. The simulated
  controller is written from the same reading of the wire formats as the tool.
- What the tool cannot guard: a second host on the network port between two of its commands
  (nothing reserves the controller), and a host that dies during all-on (the arena stays lit
  at range 4 until the next Stop; the firmware has no time limit for all-on).
- On a bench build the tool's first read (`0xC2`) ends a running LED scan, like every other
  bench tool and Studio. The firmware's list of reads that a scan allows does not hold `0xC2`.

- The calibration record's converter bit: this board has no calibration, so nothing was
  dropped and nothing was saved. (Later change, 2026-12-30: such points are kept and
  marked with `0xA7` flags bit 6, not dropped. Also not tested on a board.)
- The LED scan's hand-over of ADC2, a converter that does not answer, a metronome that does
  not start.
- 40 fitted panels, ranges brighter than 4, 2P imaging mode, a slow SPI clock, 10 pairs.
- Negative voltages, absolute accuracy and noise with terminators: Analog Out cannot give them.
- One board, one evening, room temperature.

## State of the board

Found: firmware `1c366ad`, display stopped, Standard mode, 4 active rows stored, all-on range 0.
Left: firmware `84ddb2f`, display stopped, Standard mode, 4 active rows, Analog Out 0 V, all-on
range 4 (in memory; 0 again after a restart). Flashed three times (`84ddb2f`, `68d20be`,
`84ddb2f`). Nothing stored on the controller or the SD card, nothing sent to the panels except
all-on frames at range 4 (seven times, about 17 s each). Each run sent Stop, cleared the metronome
counters before every record, and took and discarded one calibration sample per input.

## Standard test set-up without an instrument (proposal)

| From | To | Used here |
|---|---|---|
| Analog Out | BNC tee: Analog In 1 and Analog In 2 | yes |
| Digital IO 1 | Digital IO 3 | no |
| Digital IO 2 | Digital IO 4 | no |
| Qwiic light sensor | (fitted) | no |

It is the no-instrument kit of the bring-up plan (LAB-391) with Analog In 2 on the tee in place
of an analog light sensor. `sampler_bench.py` is its first automated check: about 65 s, exit
code 0 only when every check passed. It is a procedure for a controller nobody else uses, and
it changes the controller's state (Stop, Analog Out, counters, all-on at range 4, two
calibration samples that are discarded); it refuses a running display after reads only. It
needs the supply current input of the arena_10-10 v2.
