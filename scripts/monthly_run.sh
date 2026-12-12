#!/bin/bash
# Monthly data refresh (run by the scheduler, 01:00 on the 2nd): fetch last month's GivEnergy energy flows
# (about 3 calls, within even the 48/day Premium-via-Axle allowance), Octopus and weather data, and rebuild everything,
# including <instance>/output/report.html and monthly_check.md. Never changes inverter settings.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"                 # the code
INST="${HOME_ENERGY_DIR:-$ROOT/instance}"                # this household's settings and data
mkdir -p "$INST/output"
LOG="$INST/output/scheduled_$(date +%Y-%m-%d_%H%M).log"
cd "$ROOT" || exit 1
PYTHONWARNINGS=ignore "$ROOT/.venv/bin/python" -m home_energy run >"$LOG" 2>&1
status=$?
echo "exit status: $status" >>"$LOG"
PYTHONWARNINGS=ignore "$ROOT/.venv/bin/python" "$ROOT/scripts/monthly_check.py" --publish --email >>"$LOG" 2>&1
exit $status
