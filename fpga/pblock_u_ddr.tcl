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
# DDR4 Controller & Interface Logic Pblock Configuration for VU13P
# ==============================================================================
# Floorplanning the DDR4 memory interface logic to SLR2 (where DDR4 I/O banks
# and hard memory controllers reside) avoids cross-SLR routing congestion.
# ==============================================================================

# Check if DDR4 controller exists in the netlist
if {[llength [get_cells -quiet -hierarchical -filter {NAME =~ *u_ddr4_mem_intfc*}]] == 0} {
    puts "INFO: No DDR4 memory interface detected. Skipping DDR4 Pblock creation."
    return
}

if {[llength [get_pblocks -quiet pblock_ddr4]] > 0} {
    delete_pblocks [get_pblocks pblock_ddr4]
}

# Find top DDR4 subsystem/controller, hardware ECC scrubber, 195 MHz DDR AXI
# bridges/FIFOs (ddr_mem_* and ddr_ctrl_*), AXI4->AXI4-Lite ID bridge, and ready gate.
set ddr_cells [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE == 0 && (NAME =~ i_ddr4 || NAME =~ u_ddr4_subsys || NAME =~ u_ddr_ecc_scrubber || NAME =~ u_ddr_ready_gate || NAME =~ u_ddr_ctrl_axi_id_bridge || NAME =~ *ddr_mem_buf* || NAME =~ *ddr_mem_bridge* || NAME =~ *ddr_mem_axi_conv* || NAME =~ *ddr_ctrl_buf* || NAME =~ *ddr_ctrl_axi_conv* || NAME =~ *ddr_ctrl_bridge*)}]

if {[llength $ddr_cells] == 0} {
    return -code error "ERROR: DDR4 memory interface (*u_ddr4_mem_intfc*) exists in netlist, but pblock_ddr4 matched 0 hierarchy cells!"
}

set ddr_mem_cells [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE == 0 && (NAME =~ *ddr_mem_buf* || NAME =~ *ddr_mem_bridge* || NAME =~ *ddr_mem_axi_conv*)}]
if {[llength $ddr_mem_cells] == 0} {
    return -code error "ERROR: pblock_ddr4 failed to match any ddr_mem_* bridge/FIFO cells (check CoralNPUChiselSubsystem hierarchy names)!"
}

create_pblock pblock_ddr4
add_cells_to_pblock [get_pblocks pblock_ddr4] $ddr_cells

# Full VU13P SLR2 width (X0..X7, Y=8..11) covering DDR4 Hard Blocks on both sides of I/O col X4
resize_pblock [get_pblocks pblock_ddr4] -add {CLOCKREGION_X0Y8:CLOCKREGION_X7Y11}

# Soft constraint allows router to utilize neighboring routing resources
set_property CONTAIN_ROUTING false [get_pblocks pblock_ddr4]
puts "INFO: Successfully configured Pblock pblock_ddr4 in SLR2 for [llength $ddr_cells] cells (including [llength $ddr_mem_cells] ddr_mem_* bridge cells)."
