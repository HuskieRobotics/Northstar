#!/bin/bash

# Runs a Northstar instance with a simulated camera for each camera on the
# 2026 competition robot, against a robot simulation on this computer (refer
# to "Running against a robot simulation" in the README). As on the robot,
# an instance that exits is started again. Ctrl-C stops them all.
#
# This uses the python3 on PATH, so activate Northstar's virtual environment
# first. Each line of output starts with the name of the config it came from.

# Paths are derived from this script's own location, so it can be run from anywhere
REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$REPO" || exit 1

run_instance() {
  local name="$1"
  while true; do
    python3 __init__.py --config "cameras/robots/sim/$name.json"
    echo "Exited with status $?; restarting"
    sleep 1
  done 2>&1 | while IFS= read -r line; do
    printf '[%s] %s\n' "$name" "$line"
  done
}

# Stop every instance, and the loops that restart them, when this script stops
trap 'trap - INT TERM EXIT; kill 0' INT TERM EXIT

for name in configBR configBL configBCL configBCH; do
  run_instance "$name" &
done
wait
