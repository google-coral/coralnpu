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

# Builds everything the AWS instances need, on a machine with Bazel (the LRC servers), and puts it
# in one directory (F2_DEPLOYMENT.md, step 3):
#
#   fpga/f2/scripts/build_f2_artifacts.sh <out dir> [config, default vector] [kernel flags...]
#
# <config> is the hardware: vector or matrix, optionally with the idea switches _dot4, _requant or
# _dot4_requant (//fpga:cl_coralnpu_hdk_<config>, #17). The kernel flags build f2_mobilenet for the
# run bundle, e.g. --//sw/opt/litert-micro:rvv_conv --//sw/opt/litert-micro:dot4; they must match
# the hardware (a dot4 or fused_requant ELF needs the matching switch). F2_RUN_NAME names the
# bundle (f2_run_<commit>-<name>.tar.gz), so several bundles can share one out dir.
#
#   cl_coralnpu_<config>_<commit>.tar.gz   the CL for the HDK (build instance: simulation, DCP)
#   f2_smoke_test.f2img                    smoke test image for the HDK simulation
#   f2_run_<commit>[-<name>].tar.gz        run bundle for F2: run_f2_mobilenet with its runfiles
#                                          (Python, pyelftools, f2_loader, f2_mobilenet.elf) and
#                                          f2_smoke_test.elf, links dereferenced; needs no Bazel
#   manifest.txt                           commit, sha256 of each file, the package content hash
#
# Run it from the repository. The package needs Vivado for its elaboration (F2_DEPLOYMENT.md).

main() {
  if [[ $# -lt 1 ]]; then
    awk '/^# shellcheck disable/ {f = 1; next} f && /^$/ {if (p) exit; next} f {p = 1; sub(/^# ?/, ""); print}' "${0}"
    exit 1
  fi
  local out config commit
  out=$(mkdir -p "${1}" && readlink -f "${1}")
  config=${2:-vector}
  local -a kflags=("${@:3}")
  cd "$(git rev-parse --show-toplevel)" || exit 1
  commit=$(git rev-parse --short HEAD)
  if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    commit=${commit}-dirty
    echo "WARNING: uncommitted changes; artifacts are tagged ${commit}"
  fi

  # The hardware package first, without the kernel flags: they change Bazel's configuration, so
  # with them the package would be rebuilt for every set of flags.
  echo "=== bazel build (hardware) $(date)"
  bazel build "//fpga:cl_coralnpu_hdk_${config}" || { echo "FAILED: bazel build ${config}"; exit 1; }
  local pkg=${out}/cl_coralnpu_${config}_${commit}.tar.gz
  cp -f "$(bazel info bazel-bin)/fpga/cl_coralnpu_${config}.tar.gz" "${pkg}"

  echo "=== bazel build (run bundle) ${kflags[*]:-(default kernel flags)} $(date)"
  bazel build "${kflags[@]}" //fpga:f2_smoke_test_image //fpga:f2_smoke_test.elf \
    //fpga:run_f2_mobilenet //sw/utils/f2_loader || { echo "FAILED: bazel build"; exit 1; }

  local bin exec_root smoke
  bin=$(bazel info "${kflags[@]}" bazel-bin)
  exec_root=$(bazel info "${kflags[@]}" execution_root)
  smoke=${exec_root}/$(bazel cquery "${kflags[@]}" //fpga:f2_smoke_test.elf --output=files 2> /dev/null)

  local bundle=${out}/f2_run_${commit}${F2_RUN_NAME:+-${F2_RUN_NAME}}.tar.gz
  cp -f "${bin}/fpga/f2_smoke_test.f2img" "${out}/"
  tar -chzf "${bundle}" -C "${bin}/fpga" run_f2_mobilenet run_f2_mobilenet.runfiles \
    -C "$(dirname "${smoke}")" f2_smoke_test.elf || { echo "FAILED: run bundle"; exit 1; }
  chmod u+w "${out}"/*

  # Hash the unpacked files, not the tarball: tar and gzip store times, so the tarball's hash
  # changes on every rebuild even when the design does not.
  local tmp hash
  tmp=$(mktemp -d)
  tar -xzf "${pkg}" -C "${tmp}"
  # Links (to the HDK's build scripts) only resolve on the instance: hash their targets instead.
  hash=$(cd "${tmp}" && {
    find . -type f -print0 | sort -z | xargs -0 sha256sum
    find . -type l -printf '%p -> %l\n' | sort
  } | sha256sum | cut -c1-16)
  rm -rf "${tmp:?}"

  {
    echo "commit $(git rev-parse HEAD) (${commit}), config ${config}, built $(date -u +%FT%TZ)"
    echo "kernel flags: ${kflags[*]:-(none)}"
    echo "package content hash ${hash}"
    (cd "${out}" && sha256sum "$(basename "${pkg}")" f2_smoke_test.f2img "$(basename "${bundle}")")
  } | tee "${out}/manifest.txt"
  ls -l "${out}"
}
main "$@"
exit
