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
# SC2154: HDK_DIR is set by the HDK's hdk_setup.sh, which shellcheck does not follow.
# shellcheck disable=SC2154,SC2312

# Runs the HDK simulations of cl_coralnpu (xsim) on the build instance from a package and smoke test
# image made by build_f2_artifacts.sh (README.md, "Building and simulating on AWS"):
#
#   aws_hdk_sim.sh <package.tar.gz> <f2_smoke_test.f2img> [runs]
#
# runs is a ';'-separated list of "<test> [make args]". The default runs both tests on the fast AXI
# memory model (about 10 minutes each):
#   "test_coralnpu_regs AXI_MEMORY_MODEL=1;test_coralnpu_smoke AXI_MEMORY_MODEL=1"
# Without AXI_MEMORY_MODEL=1 the HDK's DDR4 model is used: about 30 minutes per simulated ms.
#
# make exits 0 even when xsim crashes, so each run passes only if the simulator log has
# "TEST PASSED" and no FATAL_ERROR. Exits non-zero if any run fails. Environment:
# F2_WORK (default ~/coralnpu-f2: aws-fpga/ and logs/ in it).

main() {
  if [[ $# -lt 2 ]]; then
    awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
    exit 1
  fi
  local pkg image work logs
  pkg=$(readlink -f "${1}")
  image=$(readlink -f "${2}")
  work=${F2_WORK:-${HOME}/coralnpu-f2}
  logs=${work}/logs
  local runs_arg=${3:-"test_coralnpu_regs AXI_MEMORY_MODEL=1;test_coralnpu_smoke AXI_MEMORY_MODEL=1"}
  mkdir -p "${logs}"
  exec > >(tee -a "${logs}/hdk_sim.log") 2>&1
  echo "=== start $(date -u +%FT%TZ) package=${pkg} image=${image}"

  if ! command -v vivado > /dev/null; then
    # shellcheck disable=SC1090
    source ~/.bash_aliases > /dev/null 2>&1
  fi
  export AWS_FPGA_REPO_DIR=${work}/aws-fpga
  cd "${AWS_FPGA_REPO_DIR}" || exit 1
  set --
  # shellcheck disable=SC1091
  source hdk_setup.sh > "${logs}/hdk_setup_sim.log" 2>&1 || { echo "FAILED: hdk_setup"; exit 1; }

  local designs=${HDK_DIR}/cl/developer_designs
  rm -rf "${designs:?}/cl_coralnpu"
  tar -xzf "${pkg}" -C "${designs}" || { echo "FAILED: unpack"; exit 1; }
  export CL_DIR=${designs}/cl_coralnpu
  chmod -R u+w "${CL_DIR}"
  cd "${CL_DIR}/verif/scripts" || exit 1

  local failed=0 run test args dir log
  local -a runs words
  IFS=";" read -ra runs <<< "${runs_arg}"
  for run in "${runs[@]}"; do
    read -ra words <<< "${run}"
    test=${words[0]}
    args=("${words[@]:1}")
    dir=${CL_DIR}/verif/sim/xsim/${test}_sv
    [[ " ${args[*]} " == *" AXI_MEMORY_MODEL=1 "* ]] && dir=${dir}_fast
    log=${logs}/sim_${test}$([[ ${dir} == *_fast ]] && echo _axi).log
    echo "=== ${test} ${args[*]:-(DDR4 model)} $(date -u +%FT%TZ)"
    rm -rf "${dir}"
    if [[ "${test}" = test_coralnpu_smoke ]]; then
      make "${test}" "${args[@]}" PLUSARGS="+image=${image} +timeout_us=3000" > "${log}" 2>&1
    else
      make "${test}" "${args[@]}" > "${log}" 2>&1
    fi
    grep -E '^\[|TEST' "${dir}/${test}.log" 2> /dev/null | cut -c1-200 | tail -12
    if grep -q 'TEST PASSED' "${dir}/${test}.log" 2> /dev/null && ! grep -q FATAL_ERROR "${dir}/${test}.log"; then
      echo "PASS: ${test}"
    else
      echo "FAIL: ${test} (simulator log ${dir}/${test}.log, make log ${log})"
      failed=1
    fi
  done
  echo "=== done $(date -u +%FT%TZ), $([[ ${failed} = 0 ]] && echo all passed || echo FAILURES)"
  return "${failed}"
}
main "$@"
exit
