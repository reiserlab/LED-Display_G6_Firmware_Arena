# Overnight firmware test, 2026-12-30: logs and one-off scripts

Record of one night on one board (arena 10-10 v2, Teensy 20852340). The results are in
`debug/overnight-test-results-2026-12-30.md`. The lasting bench tools are one folder up
(`bench-10-10-v2/*.py`, with offline tests in `tests/test_bench_tools.py`). What is here was
written during the night to answer one question each. It has no tests. Read a script before
you run it again: most open the serial port, and three of them change what the board stores.
The SD backup and restore tool that came out of the night is `bench-10-10-v2/sd_restore.py`
(with tests).

| File | What it does | Changes on the board |
|---|---|---|
| `timing-run.sh <label> [pattern]` | opcode sweep, sampler, metronome, 40 timed trials forward and backward, noise against USB traffic, pattern for 600 s; one log per step, `<step>-<label>.txt` | none that lasts (ends with Stop) |
| `keep-mark-run.sh <sha>` | keep-and-mark test of the Analog In 2 calibration: flashes the old firmware `68d20be`, calibrates, flashes the build under test, checks; twice | **firmware (four flashes), calibration in EEPROM** (test values, cleared at the end). Refuses a board that holds a calibration. Needs the hex files, which are not in the repository |
| `slow_reply_repro.py <port> <rounds> [cal]` | times every analog read, to find a reply that came late | with `cal`: **calibration in EEPROM** (test values, cleared at the end) |
| `after_reset_latency.py <port>` | reply times in the first 40 s after a restart | **restarts the controller** |
| `conv_skip_probe.py <port>` | skipped analog conversions against four kinds of command traffic (finding 10) | none (all-on at range 4, then Stop) |
| `wrap_gap_probe.py`, `load_probe.py` | frame intervals at any rate and direction; processor load while a pattern plays | none |
| `slip_timeline.py` | time line of one trial from the state records of a probe build (`slip-probe.patch`, `slip-probe-on-fix.patch`: never committed) | none; useless without that build |
| `lead_probe.py <port> [--trials N]` | how long before its frame boundary a frame of an open-loop pattern is handed to the send (request age of the FRAME records), over one long trial or many short ones | none (ends with Stop) |
| `conv_skip_timeline.py <port>` | when, and behind what, an analog conversion is skipped (finding 10): reads the records of a probe build (`conv-probe.patch`: never committed; it was made against the source of `ff16816` and may not apply to a later one) | none; useless without that build |
| `cal-keep-mark-readiness-wip.patch` | unfinished rework of `cal_keep_mark.py` (a readiness check in place of a fixed wait) | not applied |

Logs: `<step>-<label>.txt` for the labels `6e770b6`, `fix8`, `fix9`, `fix9c` (builds of the
working tree before the commits `5a79b9f` and `2a746e7`), `2a746e7-bench` and `2a746e7-v2perf`
(the two committed builds); `soak-*.txt`; `suite1` to `suite7` (the summary of each run of
hardware test files; the per-file logs are not in the repository); `sd-list-before-restore.txt`,
`sd-restore.txt`, `sd-restore-2.txt`, `qwiic-read-final.txt`, `final-snapshot.txt` (the end
state). The run of 07:42 used the first version
of `sd_restore.py`, which deleted before it wrote and took any index; the tool as committed
writes first, deletes only with `--prune` and refuses an index that it can see is not whole.

Not in the repository (on the bench Mac only): `hex/` (the builds that were flashed),
`sd-backup/` (the 20 pattern files of the card as found), `conftest-range5.pat`, the per-file
test logs, and the raw 1 ms samples (`../sampler_bench_*.csv`, `../noise_usb_*.csv`).
