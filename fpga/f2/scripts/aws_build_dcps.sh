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

# Builds the DCPs of several configurations one after another on the AWS build instance, then
# stops the instance (#17). Run it in tmux; it takes about 2 h 15 min per configuration:
#
#   aws_build_dcps.sh <package.tar.gz>...
#
# Each package is a cl_coralnpu_<config>_<commit>.tar.gz from build_f2_artifacts.sh and is built
# by aws_build_dcp.sh with the tag <commit>_<config>. A configuration that fails (build, timing)
# does not stop the others. aws_build_dcp.sh starts each build from a fresh CL directory, so after
# each one the checkpoint and the reports are copied to $F2_DCP_OUT/<tag>/ (default
# ~/coralnpu-f2/dcps). The summary of all builds goes to $F2_LOG_DIR/dcps_<time>.log (default
# ~/coralnpu-f2/logs). No AFI is made: check the timing first, then run aws_create_afi.sh.
#
# When the last build ends, or the script stops early, the instance shuts down after
# F2_SHUTDOWN_MINUTES (default 5; cancel with `sudo shutdown -c`). On EC2 that stops the instance,
# which the script checks before it starts: if the instance would terminate on shutdown, it
# refuses to run. F2_SHUTDOWN=0 skips the shutdown.
#
# The body is in main() so that editing this file while it runs does not change the run.

main() {
  if [[ $# -lt 1 ]]; then
    awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
    exit 1
  fi
  local scripts aws_fpga logs out
  scripts=$(dirname "$(readlink -f "${0}")")
  aws_fpga=$(readlink -f "${F2_AWS_FPGA:-${HOME}/coralnpu-f2/aws-fpga}")
  logs=${F2_LOG_DIR:-${HOME}/coralnpu-f2/logs}
  out=${F2_DCP_OUT:-${HOME}/coralnpu-f2/dcps}
  mkdir -p "${logs}" "${out}"
  local summary
  summary=${logs}/dcps_$(date -u +%Y%m%dT%H%M%SZ).log

  # Check every package and work out its tag before anything runs for hours.
  local -a pkgs tags
  local pkg base
  for pkg in "$@"; do
    [[ -f "${pkg}" ]] || { echo "FAILED: no ${pkg}"; exit 1; }
    base=$(basename "${pkg}" .tar.gz)
    [[ "${base}" =~ ^cl_coralnpu_(.+)_([0-9a-f]+(-dirty)?)$ ]] || {
      echo "FAILED: ${pkg} is not named cl_coralnpu_<config>_<commit>.tar.gz"
      exit 1
    }
    pkgs+=("$(readlink -f "${pkg}")")
    tags+=("${BASH_REMATCH[2]}_${BASH_REMATCH[1]}")
  done

  if [[ "${F2_SHUTDOWN:-1}" != 0 ]]; then
    check_shutdown_stops || exit 1
    trap 'shut_down' EXIT
  fi

  exec > >(tee -a "${summary}") 2>&1
  echo "=== ${#pkgs[@]} DCPs, start $(date -u +%FT%TZ), checkpoints to ${out}"
  local i tag rc start ckpt rpt
  local -a results
  for i in "${!pkgs[@]}"; do
    tag=${tags[i]}
    start=$(date +%s)
    echo "=== [$((i + 1))/${#pkgs[@]}] ${tag} $(date -u +%FT%TZ)"
    rc=0
    F2_LOG_DIR=${logs} "${scripts}/aws_build_dcp.sh" "${pkgs[i]}" "${tag}" "${aws_fpga}" > /dev/null 2>&1 \
      || rc=$?
    # Keep what the next build's fresh CL directory would delete.
    local cl=${aws_fpga}/hdk/cl/developer_designs/cl_coralnpu/build
    mkdir -p "${out}/${tag}"
    ckpt=$(find "${cl}/checkpoints" -name '*Developer_CL.tar' 2> /dev/null | head -1)
    [[ -n "${ckpt}" ]] && cp -f "${ckpt}" "${out}/${tag}/"
    [[ -d "${cl}/reports" ]] && cp -rf "${cl}/reports" "${out}/${tag}/"
    cp -f "${logs}/dcp_${tag}.log" "${out}/${tag}/" 2> /dev/null
    # A build that fails before it unpacks its CL must not find this one's checkpoint.
    rm -rf "${cl:?}"
    rpt=$(find "${out}/${tag}/reports" -name '*post_route_timing*.rpt' 2> /dev/null | head -1)
    results+=("$(printf '%-28s %-6s %4d min  %s  %s' "${tag}" \
      "$([[ ${rc} = 0 ]] && echo passed || echo FAILED)" $((($(date +%s) - start) / 60)) \
      "${ckpt:+$(basename "${ckpt}")}" \
      "$([[ -n "${rpt}" ]] && grep -A6 'Design Timing Summary' "${rpt}" | tail -1 | awk '{print "WNS " $1 ", WHS " $5}')")")
    echo "${results[-1]}"
  done

  echo "=== summary $(date -u +%FT%TZ)"
  printf '%s\n' "${results[@]}"
  df -h "${out}" | tail -n +2
}

# Shutting down from inside an EC2 instance stops it only if its shutdown behavior is "stop";
# otherwise the instance and its root disk are deleted.
check_shutdown_stops() {
  local token id behavior
  token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token \
    -H 'X-aws-ec2-metadata-token-ttl-seconds: 300') || { echo "FAILED: not on EC2 (no metadata)"; return 1; }
  id=$(curl -sf -H "X-aws-ec2-metadata-token: ${token}" \
    http://169.254.169.254/latest/meta-data/instance-id) || { echo "FAILED: no instance ID"; return 1; }
  behavior=$(aws ec2 describe-instance-attribute --region us-east-1 --instance-id "${id}" \
    --attribute instanceInitiatedShutdownBehavior --query 'InstanceInitiatedShutdownBehavior.Value' \
    --output text) || { echo "FAILED: cannot read the shutdown behavior of ${id}"; return 1; }
  [[ "${behavior}" = stop ]] || {
    echo "FAILED: ${id} would ${behavior} on shutdown, not stop. Set F2_SHUTDOWN=0 to build without it."
    return 1
  }
  sudo -n true || { echo "FAILED: shutdown needs passwordless sudo"; return 1; }
  echo "${id} stops on shutdown: shutting down ${F2_SHUTDOWN_MINUTES:-5} min after the last build"
}

# SC2317: called from the EXIT trap.
# shellcheck disable=SC2317
shut_down() {
  echo "=== shutting down in ${F2_SHUTDOWN_MINUTES:-5} min $(date -u +%FT%TZ) (cancel: sudo shutdown -c)"
  sudo -n shutdown -h "+${F2_SHUTDOWN_MINUTES:-5}" "aws_build_dcps.sh finished"
}

main "$@"
exit
