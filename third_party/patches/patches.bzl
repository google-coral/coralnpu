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

"""MPACT-RiscV patch declarations for com_google_mpact-riscv."""

MPACT_RISCV_PATCH_FILES = [
    "mpact_riscv_mepc_mask.patch",
    "mpact_riscv_mstatus_vs.patch",
    "mpact_riscv_rvv_lsu_legality.patch",
    "mpact_riscv_vector_csr.patch",
    "mpact_riscv_vstart_trap.patch",
    "mpact_riscv_widening_reduction.patch",
    "mpact_riscv_zvt_alignment.patch",
    "mpact_riscv_vslide_unsigned_offset.patch",
]

MPACT_RISCV_PATCHES = [
    "@coralnpu_hw//third_party:mpact-riscv-openat.patch",
] + [
    "@coralnpu_hw//third_party/patches:" + patch
    for patch in MPACT_RISCV_PATCH_FILES
]
