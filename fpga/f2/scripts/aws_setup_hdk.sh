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

# One-time setup of the AWS HDK on the build instance (FPGA Developer AMI): clones aws-fpga on the
# f2 branch and checks that hdk_setup.sh finds Vivado.
#
#   aws_setup_hdk.sh [work dir, default ~/coralnpu-f2]
#
# Creates <work dir>/aws-fpga and <work dir>/logs. Changes nothing outside the work dir. Keep the
# work dir on the instance's persistent project volume (~/src/project_data), not on the root disk.

main() {
  local work=${1:-${HOME}/coralnpu-f2}

  # Check for Vivado first, so this does nothing on a machine that is not the build instance.
  # Vivado comes from ~/.bash_aliases on the AMI, which only interactive shells read.
  if ! command -v vivado > /dev/null; then
    # shellcheck disable=SC1090
    source ~/.bash_aliases > /dev/null 2>&1
  fi
  command -v vivado > /dev/null || { echo "FAILED: no vivado"; exit 1; }

  if [[ ! -d "${work}/aws-fpga/.git" ]]; then
    git clone --depth 1 -b f2 https://github.com/aws/aws-fpga.git "${work}/aws-fpga" || {
      echo "FAILED: clone aws-fpga"
      exit 1
    }
  fi
  mkdir -p "${work}/logs"
  work=$(readlink -f "${work}")
  echo "aws-fpga: $(cat "${work}/aws-fpga/release_version.txt") $(git -C "${work}/aws-fpga" log --oneline -1)"

  export AWS_FPGA_REPO_DIR=${work}/aws-fpga
  cd "${work}/aws-fpga" || exit 1
  set --
  # shellcheck disable=SC1091
  source hdk_setup.sh > "${work}/logs/hdk_setup.log" 2>&1 || {
    tail -5 "${work}/logs/hdk_setup.log"
    echo "FAILED: hdk_setup"
    exit 1
  }
  echo "HDK_DIR=${HDK_DIR}, $(vivado -version | head -1)"
  df -h / "${work}" | tail -n +2
}
main "$@"
exit
