#!/bin/bash
# Command, timing and noise checks on the bench controller, one after the other.
# Arguments: label, pattern number (optional). Exit status: 0 when every step passed, else 1.
# A label that was used before writes over that run's files.
cd "$(dirname "$0")/../../.." || exit 2
O=bench-10-10-v2/logs/overnight-2026-12-30
P=/dev/cu.usbmodem208523401
L=$1; PAT=$2
[ -n "$L" ] || { echo "usage: timing-run.sh <label> [pattern number]"; exit 2; }
BAD=0
run() {  # <name> <command...>
  name=$1; shift
  echo "== $name $(date +%H:%M:%S)"
  "$@" > $O/$name-$L.txt 2>&1
  rc=$?
  [ $rc -eq 0 ] || BAD=1
  echo "   exit $rc: $(grep -E "ALL PASS|FAILED|ABORTED|PASS|FAIL|all limits met" $O/$name-$L.txt | tail -1 | cut -c1-200)"
}
run opcode-sweep   pixi run python -u bench-10-10-v2/opcode_sweep.py $P
run sampler        pixi run python -u bench-10-10-v2/sampler_bench.py $P --label $L --range 4
run metronome      pixi run python -u bench-10-10-v2/metronome_bench.py $P --label $L --seconds 60 --range 4
run open-loop      pixi run python -u bench-10-10-v2/open_loop_trial.py $P ${PAT:+--pattern $PAT} --trials 40
run open-loop-back pixi run python -u bench-10-10-v2/open_loop_trial.py $P ${PAT:+--pattern $PAT} --trials 40 --backward
run noise-usb      pixi run python -u bench-10-10-v2/noise_usb.py $P --label $L --rounds 12
run pattern-run    pixi run python -u bench-10-10-v2/pattern_run.py $P --label $L --seconds 600 ${PAT:+--pattern $PAT}
echo "== done $(date +%H:%M:%S), $([ $BAD -eq 0 ] && echo "every step passed" || echo "A STEP FAILED")"
exit $BAD
