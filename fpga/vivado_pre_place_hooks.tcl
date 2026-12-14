# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# ==============================================================================
# Pre-Place Hook: Unplace cells in modified Pblocks during Incremental P&R
# ==============================================================================
# Prevents Vivado [Place 46-12] from silently ignoring updated pblock ranges
# when reusing placement from an INCREMENTAL_CHECKPOINT.
# ==============================================================================

set workroot [file normalize "../.."]
if {[file exists "${workroot}/vivado_build_config.tcl"]} {
    source "${workroot}/vivado_build_config.tcl"
}

set unplace_list [list]
if {[info exists ::CORALNPU_UNPLACE_PBLOCKS]} {
    set unplace_list $::CORALNPU_UNPLACE_PBLOCKS
}
if {[info exists ::env(CORALNPU_UNPLACE_PBLOCKS)] && $::env(CORALNPU_UNPLACE_PBLOCKS) ne ""} {
    set unplace_list [split [string map {"," " "} $::env(CORALNPU_UNPLACE_PBLOCKS)]]
}

foreach pb_name $unplace_list {
    if {$pb_name eq ""} { continue }
    set pb [get_pblocks -quiet $pb_name]
    if {[llength $pb] == 0} {
        puts "WARNING: \[PrePlace\] Requested unplace pblock '${pb_name}' not found in design."
        continue
    }
    set pb_cells [get_cells -quiet -of_objects $pb -filter {IS_PRIMITIVE && LOC != ""}]
    if {[llength $pb_cells] > 0} {
        puts "INFO: \[PrePlace\] Unplacing [llength $pb_cells] placed cell(s) in pblock '${pb_name}' to enforce updated floorplan during incremental P&R."
        unplace_cell $pb_cells
    } else {
        puts "INFO: \[PrePlace\] Pblock '${pb_name}' has 0 pre-placed primitive cells."
    }
}
