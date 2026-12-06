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

# Builds the cl_coralnpu design checkpoint (DCP) on the AWS build instance (F2_DEPLOYMENT.md,
# step 4) from a package made by `bazel build //fpga:cl_coralnpu_hdk_vector`:
#
#   aws_build_dcp.sh <package.tar.gz> <tag> [aws-fpga dir, default ~/coralnpu-f2/aws-fpga]
#
# It unpacks a fresh CL into the HDK, runs aws_build_dcp_from_cl.py (hours: run it in tmux), and
# then prints the checkpoint, the post-route timing summary and the warning counts. Logs go to
# $F2_LOG_DIR (default ~/coralnpu-f2/logs): dcp_<tag>.log, dcp_<tag>_vivado.log.
# Exits non-zero if the build fails, makes no checkpoint or does not meet timing, so
# `aws_build_dcp.sh ... && aws_create_afi.sh ...` never turns a failing build into an AFI.
# F2_DCP_ARGS adds options for aws_build_dcp_from_cl.py, e.g. "--flow SynthCL --no-encrypt" to
# synthesize only, with readable messages (encrypted sources report errors only as encrypted).
#
# The body is in main() so that editing this file while it runs does not change the run.

main() {
  if [[ $# -lt 2 ]]; then
    awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
    exit 1
  fi
  local pkg tag aws_fpga logs
  pkg=$(readlink -f "${1}")
  tag=${2}
  aws_fpga=$(readlink -f "${3:-${HOME}/coralnpu-f2/aws-fpga}")
  logs=${F2_LOG_DIR:-${HOME}/coralnpu-f2/logs}
  mkdir -p "${logs}"
  local log=${logs}/dcp_${tag}.log vlog=${logs}/dcp_${tag}_vivado.log
  exec > >(tee -a "${log}") 2>&1
  echo "=== start $(date -u +%FT%TZ) package=${pkg} tag=${tag} aws-fpga=${aws_fpga}"
  df -h / "${aws_fpga}" | tail -n +2

  # On the FPGA Developer AMI, Vivado is set up by ~/.bash_aliases, which only interactive shells
  # read. Xilinx's settings64.sh fails under `set -u`, so nothing here uses it.
  if ! command -v vivado > /dev/null; then
    # shellcheck disable=SC1090
    source ~/.bash_aliases > /dev/null 2>&1
  fi
  command -v vivado > /dev/null || { echo "FAILED: no vivado"; exit 1; }

  export AWS_FPGA_REPO_DIR=${aws_fpga}
  cd "${aws_fpga}" || exit 1
  set --  # hdk_setup.sh rejects the arguments of the script that sources it
  # shellcheck disable=SC1091
  source hdk_setup.sh > "${logs}/dcp_${tag}_hdk_setup.log" 2>&1 || {
    tail -5 "${logs}/dcp_${tag}_hdk_setup.log"
    echo "FAILED: hdk_setup"
    exit 1
  }
  echo "HDK_DIR=${HDK_DIR} $(vivado -version | head -1)"

  local designs=${HDK_DIR}/cl/developer_designs
  rm -rf "${designs:?}/cl_coralnpu"
  tar -xzf "${pkg}" -C "${designs}" || { echo "FAILED: unpack"; exit 1; }
  export CL_DIR=${designs}/cl_coralnpu
  chmod -R u+w "${CL_DIR}"

  echo "=== aws_build_dcp_from_cl.py $(date -u +%FT%TZ), log ${vlog}"
  cd "${CL_DIR}/build/scripts" || exit 1
  local -a extra
  read -ra extra <<< "${F2_DCP_ARGS:-}"
  local failed=0 rc=0
  python3 ./aws_build_dcp_from_cl.py --cl cl_coralnpu --tag "${tag}" "${extra[@]}" > "${vlog}" 2>&1 || rc=$?
  echo "=== build exit ${rc} $(date -u +%FT%TZ)"
  [[ ${rc} = 0 ]] || { echo "FAILED: aws_build_dcp_from_cl.py exited ${rc}"; failed=1; }

  ls -l "${CL_DIR}"/build/checkpoints/*Developer_CL.tar 2> /dev/null || {
    echo "FAILED: no Developer_CL.tar"
    failed=1
  }
  # The HDK's post-route report lists the worst paths only (report_timing), with no overall
  # verdict. Take the totals from Vivado's log and the verdict from the HDK's own slack check.
  local summary
  summary=$(grep 'Post Routing Timing Summary' "${vlog}" | tail -1)
  if [[ -n "${summary}" ]]; then
    echo "post-route timing: ${summary#*Summary | }"
    grep -m1 -E '^AWS FPGA: .*(Design has no negative slack|Found .* negative)' "${vlog}"
    grep -qE '^AWS FPGA: .*SUCCESS: Design has no negative slack path' "${vlog}" || {
      echo "FAILED: timing not met"
      failed=1
    }
  else
    echo "FAILED: no post-route timing summary in ${vlog}"
    failed=1
  fi
  echo "critical warnings: $(grep -c '^CRITICAL WARNING' "${vlog}"), errors: $(grep -c '^ERROR' "${vlog}")"
  df -h / "${aws_fpga}" | tail -n +2
  echo "=== done $(date -u +%FT%TZ), $([[ ${failed} = 0 ]] && echo passed || echo FAILED)"
  return "${failed}"
}
main "$@"
exit
