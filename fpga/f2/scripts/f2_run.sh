#!/bin/bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SC2312: command substitutions whose exit status is not needed, as in utils/run_linters.sh.
# shellcheck disable=SC2312

# On the F2 instance: loads an AFI, then runs the smoke test and MobileNet with the run bundle from
# build_f2_artifacts.sh (F2_DEPLOYMENT.md, step 6).
#
#   f2_run.sh <agfi-id> <f2_run_<commit>.tar.gz> <results dir> [slot, default 0]
#
# Loading replaces whatever is on the slot. Results: <results dir>/smoke.log and the MobileNet
# run.log, f2_mnet.bin and report.txt. Exits non-zero if the AFI does not load or a run fails.
# power_idle.txt and power_mobilenet.txt hold the Shell's metrics with the FPGA's Vccint power in
# whole watts, from load to just before MobileNet and during MobileNet (cleared on read in between).
#
# Power soak (#17): with F2_SOAK_SEC=<seconds>, once MobileNet has passed, the program runs again
# with the optimized model repeated for about that long (run_f2_mobilenet --soak, no checked pass),
# into <results dir>/soak. power_soak.txt holds the metrics over that run, and
# power_soak_samples.txt the Vccint power read every 2 s during it. A failed soak is reported but
# does not fail the configuration.
# Stop the instance afterwards (aws_instance.sh stop).

main() {
  if [[ $# -lt 3 ]]; then
    awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
    exit 1
  fi
  local agfi=${1} bundle out slot=${4:-0}
  bundle=$(readlink -f "${2}")
  out=$(mkdir -p "${3}" && readlink -f "${3}")
  # The runs are under sudo; give the results back to the user however the script ends.
  # shellcheck disable=SC2064  # expand now: ${out} is local to main
  trap "sudo chown -R $(id -u):$(id -g) $(printf %q "${out}")" EXIT
  exec > >(tee -a "${out}/f2_run.log") 2>&1
  echo "=== start $(date -u +%FT%TZ) agfi=${agfi} bundle=${bundle} slot=${slot}"

  local run=${out}/bundle
  rm -rf "${run:?}"
  mkdir -p "${run}"
  tar -xzf "${bundle}" -C "${run}" 2> /dev/null || { echo "FAILED: unpack bundle"; exit 1; }
  local loader=${run}/run_f2_mobilenet.runfiles/_main/sw/utils/f2_loader/f2_loader

  echo "=== loaded before"
  sudo fpga-describe-local-image -S "${slot}" -H
  sudo fpga-load-local-image -S "${slot}" -I "${agfi}" || { echo "FAILED: load ${agfi}"; exit 1; }
  sudo fpga-describe-local-image -S "${slot}" -H | tee "${out}/loaded.txt"
  grep -q "${agfi}" "${out}/loaded.txt" || { echo "FAILED: ${agfi} is not loaded on slot ${slot}"; exit 1; }

  echo "=== smoke test $(date -u +%FT%TZ)"
  sudo "${loader}" --slot="${slot}" --load_elf="${run}/f2_smoke_test.elf" --verify --start_core \
    --poll_halt=10 --console 2>&1 | tee "${out}/smoke.log"
  if [[ "${PIPESTATUS[0]}" != 0 ]] || ! grep -qx 'CONSOLE: PASS' "${out}/smoke.log"; then
    echo "FAILED: smoke test"
    exit 1
  fi

  # Power: -C reads and clears the metrics, so the second read covers only the MobileNet run.
  # A failed read only loses the power numbers, not the run.
  sudo fpga-describe-local-image -S "${slot}" -C 2>&1 | tee "${out}/power_idle.txt" > /dev/null
  echo "=== MobileNet $(date -u +%FT%TZ)"
  sudo "${run}/run_f2_mobilenet" --slot="${slot}" --out_dir="${out}/mobilenet" \
    --loader="${loader}" --elf="${run}/run_f2_mobilenet.runfiles/_main/fpga/f2_mobilenet.elf" || {
    echo "FAILED: MobileNet"
    exit 1
  }
  sudo fpga-describe-local-image -S "${slot}" -M 2>&1 | tee "${out}/power_mobilenet.txt" > /dev/null
  echo "=== Vccint power during MobileNet"
  grep -A3 'Power consumption' "${out}/power_mobilenet.txt" || echo "(not reported)"
  [[ "${F2_SOAK_SEC:-0}" -gt 0 ]] && soak "${slot}" "${out}" "${run}" "${loader}"
  echo "=== done $(date -u +%FT%TZ): smoke test and MobileNet passed; results in ${out}"
}

# Runs the optimized model for about F2_SOAK_SEC seconds and reads the FPGA's power meanwhile.
soak() {
  local slot=${1} out=${2} run=${3} loader=${4} cycles n sampler
  cycles=$(awk 'NR == 1 {print $2}' "${out}/mobilenet/report.txt")
  [[ "${cycles}" =~ ^[0-9]+$ ]] || { echo "SOAK FAILED: no cycle count in report.txt"; return; }
  # Runs at 50 MHz, rounded up.
  n=$(((F2_SOAK_SEC * 50000000 + cycles - 1) / cycles))
  echo "=== soak $(date -u +%FT%TZ): ${n} runs of ${cycles} cycles, about ${F2_SOAK_SEC} s"
  sudo fpga-describe-local-image -S "${slot}" -C 2>&1 | tee "${out}/power_presoak.txt" > /dev/null
  while :; do
    printf '%s %s\n' "$(date -u +%T)" "$(sudo fpga-describe-local-image -S "${slot}" -M 2> /dev/null \
      | awk '/Last measured/ {print $3; exit}')"
    sleep 2
  done > "${out}/power_soak_samples.txt" &
  sampler=$!
  if sudo "${run}/run_f2_mobilenet" --slot="${slot}" --out_dir="${out}/soak" --soak="${n}" \
    --loader="${loader}" --elf="${run}/run_f2_mobilenet.runfiles/_main/fpga/f2_mobilenet.elf"; then
    echo "=== soak passed $(date -u +%FT%TZ)"
  else
    echo "SOAK FAILED (MobileNet results above are unaffected)"
  fi
  kill "${sampler}" 2> /dev/null
  wait "${sampler}" 2> /dev/null
  sudo fpga-describe-local-image -S "${slot}" -M 2>&1 | tee "${out}/power_soak.txt" > /dev/null
  echo "=== Vccint power during the soak (samples: watts and count)"
  grep -A3 'Power consumption' "${out}/power_soak.txt" || echo "(not reported)"
  awk '$2 != "" {print $2}' "${out}/power_soak_samples.txt" | sort -n | uniq -c
}
main "$@"
exit
