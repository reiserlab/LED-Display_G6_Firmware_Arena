#!/bin/bash
# Keep-and-mark test of the Analog In 2 calibration on the bench controller (Teensy 20852340 only).
# Flashes the old firmware (Analog In 2 on ADC1), calibrates, flashes the firmware under test and checks.
#
#   keep-mark-run.sh <sha of the build under test>      (hex/<sha>-pd-boot.hex and hex/68d20be-pd-boot.hex)
#
# The old firmware cannot read a calibration record of the new one and reports the inputs as
# not calibrated, so the calibration is read HERE, on the firmware the board runs now, before
# the first flash: a board with a calibration or with points that are not committed is refused.
# Any step that fails ends the run; the board may then be on the old firmware with a test
# calibration stored (the last line says so).
cd "$(dirname "$0")/../../.." || exit 2
O=bench-10-10-v2/logs/overnight-2026-12-30
P=/dev/cu.usbmodem208523401
NEW=$1; OLD=68d20be
[ -n "$NEW" ] || { echo "usage: keep-mark-run.sh <sha of the build under test>"; exit 2; }
for h in $OLD $NEW; do
  [ -f $O/hex/$h-pd-boot.hex ] || { echo "no $O/hex/$h-pd-boot.hex: nothing sent"; exit 2; }
done
st=$(pixi run python scripts/analog_cal.py $P status 2>&1) || { echo "$st"; echo "the calibration could not be read: nothing flashed"; exit 2; }
echo "$st"
# Only a firmware that knows the record of today can say that the board is not calibrated.
if echo "$st" | grep -q "^firmware $OLD" || ! echo "$st" | grep -q "^record v2"; then
  echo "the board runs the old firmware ($OLD) or one with another calibration record: it cannot show a calibration"
  echo "of the new firmware. Flash the build under test first. Nothing flashed."; exit 2
fi
if [ "$(echo "$st" | grep -c ": not calibrated")" -ne 2 ] || echo "$st" | grep -q "held in RAM"; then
  echo "the board holds a calibration or points that are not committed: nothing flashed"; exit 2
fi
STARTED=0
bail() {
  echo "== STOPPED: $1"
  [ $STARTED -eq 1 ] && echo "   the board may run firmware $OLD or $NEW with a test calibration stored: flash $NEW-pd-boot.hex, then 'cal_keep_mark.py $P clear status'"
  exit ${2:-1}
}
flash() {   # <hex name> <sha the build record must show>
  for i in 1 2 3; do
    pixi run python bench-10-10-v2/flash_one.py 20852340 $O/hex/$1 > /dev/null 2>&1
    sleep 12
    got=$(pixi run python -u bench-10-10-v2/controller_snapshot.py $P --label keepmark 2>/dev/null | grep -m1 "build record" | sed 's/.*sha \([0-9a-f]*\).*/\1/')
    echo "== flashed $1: the controller reports sha $got"
    case "$got" in $2*) return 0;; esac
  done
  bail "the controller does not report sha $2" 2
}
cal() { pixi run python -u bench-10-10-v2/cal_keep_mark.py $P "$@"; rc=$?; echo "-- exit $rc"; [ $rc -eq 0 ] || bail "cal_keep_mark.py $* ended with $rc" $rc; }
STARTED=1
flash $OLD-pd-boot.hex $OLD
cal status calibrate status
flash $NEW-pd-boot.hex $NEW
cal expect-marked levels deadband expect-marked reset expect-marked calibrate1 expect-marked calibrate2 expect-clean levels
flash $OLD-pd-boot.hex $OLD
cal calibrate
flash $NEW-pd-boot.hex $NEW
cal expect-marked clear2 expect-ch2-gone reset expect-ch2-gone clear status
echo "== done"
