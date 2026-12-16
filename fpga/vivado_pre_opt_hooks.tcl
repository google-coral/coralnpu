# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the License);
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an AS IS BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

set script_dir [file dirname [file normalize [info script]]]

# Re-apply session-scoped Vivado parameters inside the impl_1 process
# (set_param values set during project setup do not persist across Vivado invocations).
set build_profile "signoff"
if {[file exists "${script_dir}/vivado_build_config.tcl"]} {
    catch {source "${script_dir}/vivado_build_config.tcl"}
    if {[info exists ::CORALNPU_BUILD_PROFILE]} {
        set build_profile [string tolower $::CORALNPU_BUILD_PROFILE]
    }
}
if {[info exists ::env(CORALNPU_BUILD_PROFILE)] && $::env(CORALNPU_BUILD_PROFILE) ne ""} {
    set build_profile [string tolower $::env(CORALNPU_BUILD_PROFILE)]
}
if {[info exists ::env(VIVADO_THREADS)] && [string is integer -strict $::env(VIVADO_THREADS)]} {
    catch {set_param general.maxThreads $::env(VIVADO_THREADS)}
} else {
    catch {set_param general.maxThreads 8}
}
if {$build_profile eq "fast"} {
    set_param route.enableGlobalHoldIter 0
    puts "INFO: \[PreOpt\] Active build_profile=fast (default sliceLegEffortLimit, enableGlobalHoldIter=0)."
} else {
    set_param place.sliceLegEffortLimit 2000
    set_param route.enableGlobalHoldIter 1
    puts "INFO: \[PreOpt\] Active build_profile=signoff (sliceLegEffortLimit=2000, enableGlobalHoldIter=1)."
}

# Run pin assignment and DDR IO standard check
source "${script_dir}/check_pin_assignments.tcl"

# Run ISP Pblock configuration
source "${script_dir}/pblock_u_isp.tcl"

# Run DDR4 Pblock configuration
source "${script_dir}/pblock_u_ddr.tcl"

# Run VME Pblock configuration (co-locate storage and DSPs in SLR0 + SLR1)
source "${script_dir}/pblock_vme.tcl"

# Fine-Grained Multi-SLR Partitioning (Floorplan Rationalization)
# SLR1: System Crossbar + System SRAM (128 URAM288 blocks = 40% SLR1 URAMs)
set sram_slr1 [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE == 0 && (NAME =~ *sram/sram*)}]
if {[llength $sram_slr1] == 0} {
    return -code error "ERROR: USER_SLR_ASSIGNMENT SLR1 matched 0 System SRAM cells (*sram/sram*)!"
}
set_property USER_SLR_ASSIGNMENT SLR1 $sram_slr1
puts "INFO: Assigned USER_SLR_ASSIGNMENT SLR1 to [llength $sram_slr1] System SRAM cells."

# SLR3: CPU Core + ITCM (32 URAMs) + DTCM (32 URAMs) + ISP Subsystem (16 URAMs)
set tcm_slr3 [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE == 0 && (NAME =~ *bankedItcm* || NAME =~ *bankedDtcm*)}]
if {[llength $tcm_slr3] == 0} {
    return -code error "ERROR: USER_SLR_ASSIGNMENT SLR3 matched 0 TCM cells (*bankedItcm* / *bankedDtcm*)!"
}
set_property USER_SLR_ASSIGNMENT SLR3 $tcm_slr3
puts "INFO: Assigned USER_SLR_ASSIGNMENT SLR3 to [llength $tcm_slr3] TCM cells."

# NOTE: RAM_STYLE and USE_DSP are synthesis-only attributes and have no effect
# in STEPS.OPT_DESIGN.TCL.PRE; they are applied directly in RTL (Sram.v,
# zvt_mt_fpga.sv, zvt_pe_*_int_lane.sv, multi_fifo.sv) before synth_design.

# Remap dense MUX trees in VME and LSU to LUTs while explicitly exempting
# u_zvt_rs so global `opt_design -muxf_remap` preserves its native MUXF7/MUXF8 sharing.
set muxf_remap_cells [get_cells -quiet -hierarchical -filter {REF_NAME =~ MUXF* && (NAME =~ *backend/vme* || NAME =~ *score/lsu*) && NAME !~ *u_zvt_rs*}]
if {[llength $muxf_remap_cells] > 0} {
    set_property MUXF_REMAP TRUE $muxf_remap_cells
    puts "INFO: Enabled MUXF_REMAP on [llength $muxf_remap_cells] VME/LSU MUXF cells."
}
set muxf_exempt_cells [get_cells -quiet -hierarchical -filter {REF_NAME =~ MUXF* && NAME =~ *u_zvt_rs*}]
if {[llength $muxf_exempt_cells] > 0} {
    set_property MUXF_REMAP FALSE $muxf_exempt_cells
    puts "INFO: Exempted [llength $muxf_exempt_cells] u_zvt_rs MUXF cells from MUXF_REMAP."
}

# Replicate high-fanout deqPtr registers in CircularBufferMulti
set deq_ptr_cells [get_cells -quiet -hierarchical -filter {NAME =~ *score/lsu/rs/deqPtr_reg*}]
if {[llength $deq_ptr_cells] > 0} {
    set_property MAX_FANOUT 256 $deq_ptr_cells
}

# Replicate high-fanout DDR UI clock sync reset to close 5.12ns DDR recovery timing
set ddr_rst_cells [get_cells -quiet -hierarchical -filter {NAME =~ *div_clk_rst_r1_reg*}]
if {[llength $ddr_rst_cells] > 0} {
    set_property MAX_FANOUT 256 $ddr_rst_cells
}
set ddr_rst_nets [get_nets -quiet -hierarchical -filter {NAME =~ *c0_ddr4_ui_clk_sync_rst*}]
if {[llength $ddr_rst_nets] > 0} {
    set_property FORCE_MAX_FANOUT 256 $ddr_rst_nets
}

# Replicate high-fanout 195.3 MHz control-FIFO registers driving ddr_ctrl_bridge's
# 256-slot mux tree so mmcm_clkout0 (5.12ns) closes cleanly without bloated routing.
set ddr_ctrl_seq [get_cells -quiet -hierarchical -filter {IS_SEQUENTIAL == 1 && (NAME =~ *ddr_ctrl_buf/rspFifo/* || NAME =~ *ddr_ctrl_bridge/req_info_q/*)}]
if {[llength $ddr_ctrl_seq] > 0} {
    set_property MAX_FANOUT 64 $ddr_ctrl_seq
    puts "INFO: Applied MAX_FANOUT 64 to [llength $ddr_ctrl_seq] ddr_ctrl sequential FIFO cells."
}

# NOTE: Do NOT force blanket USER_SLL_REG on fpga_axi_reg_slice skid buffers;
# Laguna TX_REG/RX_REG sites require dedicated 1-to-1 FF-to-SLL-to-FF paths
# without skid-mux/control feedback loops. Let the placer place skid buffers cleanly.
