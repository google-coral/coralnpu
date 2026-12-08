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

# On the F2 instance: runs several configurations in one session, one after another on the same
# slot, with f2_run.sh for each (F2_DEPLOYMENT.md, step 6).
#
#   f2_run_all.sh <run list> <results dir> [slot, default 0]
#
# The run list has one configuration per line: "<name> <agfi-id> <run bundle>". Blank lines and
# lines starting with # are skipped. Software-only configurations (for example DMA tiling) reuse
# the AFI of the hardware they run on, with their own bundle:
#
#   B         agfi-0123...  f2_run_<commit>.tar.gz
#   B-tiling  agfi-0123...  f2_run_<commit>-tiling.tar.gz
#   1         agfi-4567...  f2_run_<commit>.tar.gz
#
# An optional fourth column, soak=<seconds>, adds a power soak of about that long to that line
# (F2_SOAK_SEC in f2_run.sh); the repeat of the first line has none:
#
#   B         agfi-0123...  f2_run_<commit>.tar.gz  soak=60
#
# Each configuration's results go to <results dir>/<name>/. A failed configuration does not stop
# the others. With F2_REPEAT_FIRST=1 the first line runs again at the end (as <name>-repeat), to
# check that nothing drifted during the session. Prints a summary (also in summary.txt) and exits
# non-zero if any configuration failed. Stop the instance afterwards (aws_instance.sh stop).

main() {
  if [[ $# -lt 2 ]]; then
    awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
    exit 1
  fi
  local list out slot=${3:-0} here
  list=$(readlink -f "${1}")
  out=$(mkdir -p "${2}" && readlink -f "${2}")
  here=$(dirname "$(readlink -f "${0}")")
  [[ -f "${list}" ]] || { echo "FAILED: no run list ${list}"; exit 1; }

  local -a names agfis bundles soaks
  local name agfi bundle opt rest list_dir sec
  list_dir=$(dirname "${list}")
  while read -r name agfi bundle opt rest; do
    [[ -z "${name}" || "${name}" == \#* ]] && continue
    sec=0
    [[ "${opt}" =~ ^soak=([0-9]+)$ ]] && sec=${BASH_REMATCH[1]}
    if [[ -z "${bundle}" || -n "${rest}" || (-n "${opt}" && "${sec}" == 0) ]]; then
      echo "FAILED: bad line in ${list}: ${name} ${agfi} ${bundle} ${opt} ${rest}"
      exit 1
    fi
    [[ "${bundle}" == /* ]] || bundle=${list_dir}/${bundle}
    [[ -f "${bundle}" ]] || { echo "FAILED: ${name}: no bundle ${bundle}"; exit 1; }
    names+=("${name}")
    agfis+=("${agfi}")
    bundles+=("${bundle}")
    soaks+=("${sec}")
  done < "${list}"
  [[ ${#names[@]} -gt 0 ]] || { echo "FAILED: ${list} lists no configurations"; exit 1; }
  if [[ "${F2_REPEAT_FIRST:-0}" == 1 ]]; then
    names+=("${names[0]}-repeat")
    agfis+=("${agfis[0]}")
    bundles+=("${bundles[0]}")
    soaks+=(0)
  fi

  exec > >(tee -a "${out}/f2_run_all.log") 2>&1
  echo "=== start $(date -u +%FT%TZ): ${#names[@]} runs from ${list}, slot ${slot}"
  local i status failed=0 t0 secs report watts summary=()
  for i in "${!names[@]}"; do
    name=${names[${i}]}
    echo
    echo "##### ${name}: ${agfis[${i}]} $(basename "${bundles[${i}]}")"
    t0=${SECONDS}
    if F2_SOAK_SEC=${soaks[${i}]} "${here}/f2_run.sh" "${agfis[${i}]}" "${bundles[${i}]}" \
      "${out}/${name}" "${slot}"; then
      status=PASS
    else
      status=FAIL
      failed=1
    fi
    secs=$((SECONDS - t0))
    report=$(head -1 "${out}/${name}/mobilenet/report.txt" 2> /dev/null)
    watts=$(awk '/Max measured:/ {print $3 "W"; exit}' "${out}/${name}/power_mobilenet.txt" 2> /dev/null)
    if [[ -f "${out}/${name}/power_soak.txt" ]]; then
      watts+=" (soak: max $(awk '/Max measured:/ {print $3; exit}' "${out}/${name}/power_soak.txt")W,"
      watts+=" avg $(awk '/Average:/ {print $2; exit}' "${out}/${name}/power_soak.txt")W)"
    fi
    summary+=("$(printf '%-16s %-4s %5ss  %s  Vccint max %s  %s' "${name}" "${status}" "${secs}" "${agfis[${i}]}" "${watts:--}" "${report:--}")")
  done

  {
    echo
    echo "=== summary $(date -u +%FT%TZ)"
    printf '%s\n' "${summary[@]}"
  } | tee "${out}/summary.txt"
  sudo fpga-describe-local-image -S "${slot}" -H | tail -n +2
  echo "=== done: $([[ ${failed} == 0 ]] && echo all passed || echo FAILURES). Stop the instance now."
  return "${failed}"
}
main "$@"
exit
