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

# Uploads a DCP tarball to the team's S3 folder, creates an AFI from it in us-east-1 and waits until
# it is available (F2_DEPLOYMENT.md, step 5). Run it only on a build whose timing passed.
#
#   aws_create_afi.sh <timestamp>.Developer_CL.tar <name, e.g. cl_coralnpu-<commit>-vector>
#
# The bucket and team folder are not in the repo. Set them in the environment or in ~/.f2_flow.env:
#   F2_S3_BUCKET=<course bucket>
#   F2_S3_PREFIX=work/mlxlo-team-5
# The DCP and the AFI logs go to s3://$F2_S3_BUCKET/$F2_S3_PREFIX/afi/<name>/. The IDs are written
# to <name>_afi_ids.txt next to the DCP. Needs the AWS CLI with the team's credentials.

main() {
  if [[ $# -lt 2 ]]; then
    awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
    exit 1
  fi
  local dcp name
  dcp=$(readlink -f "${1}")
  name=${2}
  [[ -f "${dcp}" ]] || { echo "FAILED: no ${dcp}"; exit 1; }
  # shellcheck disable=SC1090
  [[ -f ~/.f2_flow.env ]] && source ~/.f2_flow.env
  : "${F2_S3_BUCKET:?set F2_S3_BUCKET (see the header)}" "${F2_S3_PREFIX:?set F2_S3_PREFIX}"
  local region=us-east-1 key=${F2_S3_PREFIX}/afi/${name}
  local ids=${dcp%/*}/${name}_afi_ids.txt

  if aws s3 ls "s3://${F2_S3_BUCKET}/${key}/$(basename "${dcp}")" > /dev/null 2>&1; then
    echo "s3://${F2_S3_BUCKET}/${key}/$(basename "${dcp}") already exists; not uploading again"
  else
    aws s3 cp "${dcp}" "s3://${F2_S3_BUCKET}/${key}/" || { echo "FAILED: upload"; exit 1; }
  fi

  local out afi agfi
  out=$(aws ec2 create-fpga-image --region "${region}" --name "${name}" \
    --description "CoralNPU cl_coralnpu ${name}" \
    --input-storage-location "Bucket=${F2_S3_BUCKET},Key=${key}/$(basename "${dcp}")" \
    --logs-storage-location "Bucket=${F2_S3_BUCKET},Key=${key}/logs/" \
    --query '[FpgaImageId,FpgaImageGlobalId]' --output text) || { echo "FAILED: create-fpga-image"; exit 1; }
  read -r afi agfi <<< "${out}"
  printf 'name %s\nafi %s\nagfi %s\ndcp s3://%s/%s/%s\ncreated %s\n' "${name}" "${afi}" "${agfi}" \
    "${F2_S3_BUCKET}" "${key}" "$(basename "${dcp}")" "$(date -u +%FT%TZ)" | tee "${ids}"

  local state
  while true; do
    state=$(aws ec2 describe-fpga-images --region "${region}" --fpga-image-ids "${afi}" \
      --query 'FpgaImages[0].State.Code' --output text)
    echo "$(date -u +%TZ) ${afi} ${state}"
    case ${state} in
      available) break ;;
      pending) sleep 120 ;;
      *)
        aws ec2 describe-fpga-images --region "${region}" --fpga-image-ids "${afi}" \
          --query 'FpgaImages[0].State'
        echo "FAILED: AFI ${state}; logs in s3://${F2_S3_BUCKET}/${key}/logs/"
        exit 1
        ;;
    esac
  done
  echo "state available $(date -u +%FT%TZ)" >> "${ids}"
  echo "AFI available: ${afi} / ${agfi}"
}
main "$@"
exit
