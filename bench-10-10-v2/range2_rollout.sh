#!/bin/zsh
# Stage B roll-out of the range2 panel images (overnight-panel-test-plan-2026-12-20.md).
#   zsh bench-10-10-v2/range2_rollout.sh <port> <image dir> v04 "11"            one v0.4 panel first (B1)
#   zsh bench-10-10-v2/range2_rollout.sh <port> <image dir> v04 "12 13 ... 20"
#   zsh bench-10-10-v2/range2_rollout.sh <port> <image dir> v05 "1 2 4 5 6 7 8 9 10"
# Each panel: up to 6 attempts (ALL_OFF and 1 s after a failed one), then verify. Stops at the first panel that fails.
P=$1; S=$2; REV=$3; PANELS=$4
[[ -n $P && -d $S && ( $REV == v04 || $REV == v05 ) && -n ${PANELS// /} ]] || { echo "usage: $0 <port> <image dir> v04|v05 \"<panels>\""; exit 2; }
[[ -f $S/bankon-$REV-range2.bin ]] || { echo "no $S/bankon-$REV-range2.bin"; exit 2; }
# The panel revision is NOT checked here: on this arena v0.5 = panels 1-10, v0.4 = panels 11-20.
pl() { pixi run python bench-10-10-v2/panel_led.py $P "$@"; }
echo "=== upload bankon-$REV-range2.bin $(date +%T)"
pl upload "$S/bankon-$REV-range2.bin" $REV-range2 && pl fwinfo || { echo "UPLOAD FAILED"; exit 1; }
for p in ${=PANELS}; do
  ok=0
  for k in 1 2 3 4 5 6; do
    echo "--- panel $p attempt $k $(date +%T)"
    if pl program $p; then pl verify $p && { ok=1; break; }; fi
    pixi run python bench-10-10-v2/all_off.py $P; sleep 1
  done
  [[ $ok == 1 ]] || { echo "PANEL $p FAILED"; exit 1; }
done
echo "=== rollout $REV done $(date +%T)"
