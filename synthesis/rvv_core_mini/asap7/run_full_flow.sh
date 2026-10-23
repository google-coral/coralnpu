#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

set -euo pipefail

# Defensive fallback for non-root container runs
export HOME="${HOME:-/tmp}"
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-/tmp/cache}"
export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-/tmp/config}"

# Normalize VARIANT and FLOW_VARIANT for OpenROAD compatibility
if [[ -n "${VARIANT:-}" && -z "${FLOW_VARIANT:-}" ]]; then
  export FLOW_VARIANT="${VARIANT}"
elif [[ -n "${FLOW_VARIANT:-}" && -z "${VARIANT:-}" ]]; then
  export VARIANT="${FLOW_VARIANT}"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "${SCRIPT_DIR}/run_full_flow.py" "$@"
