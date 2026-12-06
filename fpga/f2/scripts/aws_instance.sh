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

# Controls the team's AWS instance through the AWS API (F2_DEPLOYMENT.md, step 2). The same instance
# is the build machine as m7a.2xlarge and the FPGA machine as f2.6xlarge; only its type changes.
#
#   aws_instance.sh status          type, state and public DNS
#   aws_instance.sh start           start it, wait until running, print the public DNS
#   aws_instance.sh stop            stop it and wait until stopped
#   aws_instance.sh type <type>     change the type of the stopped instance (m7a.2xlarge, f2.6xlarge)
#
# The account is shared by every team in the course: this script only acts on F2_INSTANCE_ID
# (default: the instance named $F2_INSTANCE_NAME, default mlxlo-team-5). The public DNS changes on
# every start. Starting the F2 type uses the course budget: stop it as soon as the run is done.
# Needs the AWS CLI with the team's credentials (AWS_SHARED_CREDENTIALS_FILE if not in ~/.aws).

main() {
  local region=us-east-1 cmd=${1:-status}
  local id=${F2_INSTANCE_ID:-}
  if [[ -z "${id}" ]]; then
    id=$(aws ec2 describe-instances --region "${region}" \
      --filters "Name=tag:Name,Values=${F2_INSTANCE_NAME:-mlxlo-team-5}" \
      "Name=instance-state-name,Values=pending,running,stopping,stopped" \
      --query 'Reservations[].Instances[].InstanceId' --output text) || exit 1
    [[ "$(wc -w <<< "${id}")" = 1 ]] || { echo "FAILED: expected one instance, got '${id}'"; exit 1; }
  fi
  local ec2=(aws ec2 --region "${region}")
  status() {
    "${ec2[@]}" describe-instances --instance-ids "${id}" --output text --query \
      'Reservations[0].Instances[0].[InstanceId,InstanceType,State.Name,PublicDnsName]'
  }
  case ${cmd} in
    status) status ;;
    start)
      "${ec2[@]}" start-instances --instance-ids "${id}" > /dev/null || exit 1
      "${ec2[@]}" wait instance-running --instance-ids "${id}" || exit 1
      status
      ;;
    stop)
      "${ec2[@]}" stop-instances --instance-ids "${id}" > /dev/null || exit 1
      "${ec2[@]}" wait instance-stopped --instance-ids "${id}" || exit 1
      status
      ;;
    type)
      [[ -n "${2:-}" ]] || { echo "usage: ${0} type <instance type>"; exit 1; }
      "${ec2[@]}" modify-instance-attribute --instance-id "${id}" --instance-type "Value=${2}" || exit 1
      status
      ;;
    *)
      awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
      exit 1
      ;;
  esac
}
main "$@"
exit
