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

# ==============================================================================
# CoralNPU Nexus VU13P Fast DFX RP-Only Iteration Against Abstract Shell
# ==============================================================================
# Re-synthesizes and re-implements ONLY the Reconfigurable Partition (default:
# i_coralnpu_soc/i_chisel_subsystem/rvv_core) against abstract_shell.dcp,
# completely eliding DDR4 MIG, SmartConnect, ECC scrubber, ISP, Crossbar, and
# System SRAM synthesis & P&R while allowing arbitrary internal port/hierarchy
# changes inside the RP and guaranteeing full hold closure (WHS >= 0.0 ns).
#
# Reassembles static_locked.dcp + rp_routed.dcp, verifies PR compatibility via
# pr_verify, and writes a full SelectMAP-16 .bin matching the shell's .bin size.
#
# Usage:
#   vivado -mode batch -source fpga/dfx/build_dfx_rp_iter.tcl \
#     -tclargs <dfx_iter_config.tcl>
# ==============================================================================

if {$argc < 1} {
    puts "ERROR: Usage: vivado -mode batch -source build_dfx_rp_iter.tcl -tclargs <config.tcl>"
    exit 1
}

source [lindex $argv 0]

proc dfx_log {msg} {
    puts [format ">>> \[DFX-ITER %s\] %s" [clock format [clock seconds] -format "%H:%M:%S"] $msg]
}

proc glob_escape {str} {
    return [string map {* \\* ? \\?} $str]
}

set t_total_start [clock seconds]
catch {set_param general.maxThreads $::DFX_THREADS}

foreach req [list $::DFX_ABSTRACT_SHELL $::DFX_STATIC_LOCKED] {
    if {![file exists $req]} {
        puts "ERROR: Required DFX shell checkpoint not found: ${req}"
        exit 1
    }
}

file mkdir $::DFX_ITER_OUT_DIR

# ------------------------------------------------------------------------------
# 1. Obtain Reconfigurable Module (RM) OOC Checkpoint
# ------------------------------------------------------------------------------
set rm_ooc_dcp $::DFX_RP_OOC_DCP
if {$rm_ooc_dcp eq "" || ![file exists $rm_ooc_dcp]} {
    if {[llength $::DFX_RP_SV_FILES] == 0} {
        puts "ERROR: Provide either ::DFX_RP_OOC_DCP or ::DFX_RP_SV_FILES."
        exit 1
    }
    set rm_ooc_dcp [file join $::DFX_ITER_OUT_DIR "${::DFX_RP_MODULE}_rm_ooc.dcp"]
    set t0 [clock seconds]
    dfx_log "Synthesizing RM '${::DFX_RP_MODULE}' OOC..."
    create_project -in_memory -part $::DFX_PART
    set_param project.singleFileAddWarning.threshold 0
    if {[llength $::DFX_INCLUDE_DIRS] > 0} {
        set_property include_dirs $::DFX_INCLUDE_DIRS [current_fileset]
    }
    if {[llength $::DFX_DEFINES] > 0} {
        set_property verilog_define $::DFX_DEFINES [current_fileset]
    }
    read_verilog -sv $::DFX_RP_SV_FILES
    set synth_dir [expr {$::DFX_PROFILE eq "fast" ? "RuntimeOptimized" : "Default"}]
    synth_design -top $::DFX_RP_MODULE -part $::DFX_PART -mode out_of_context -directive $synth_dir -flatten_hierarchy rebuilt
    if {$::DFX_OOC_LINK_TCL ne "" && [file exists $::DFX_OOC_LINK_TCL]} {
        source $::DFX_OOC_LINK_TCL
    }
    write_checkpoint -force $rm_ooc_dcp
    close_project
    dfx_log "Completed RM OOC synthesis in [expr {[clock seconds] - $t0}]s -> ${rm_ooc_dcp}"
} else {
    dfx_log "Using pre-built RM OOC checkpoint: ${rm_ooc_dcp}"
}

# ------------------------------------------------------------------------------
# 2. Implement ONLY the RP Inside the Lightweight Abstract Shell
# ------------------------------------------------------------------------------
set t0 [clock seconds]
dfx_log "Opening Abstract Shell: ${::DFX_ABSTRACT_SHELL}"
open_checkpoint $::DFX_ABSTRACT_SHELL
set rp_cell [get_cells [glob_escape $::DFX_RP_CELL]]
read_checkpoint -cell $rp_cell $rm_ooc_dcp
dfx_log "Loaded Abstract Shell + RM in [expr {[clock seconds] - $t0}]s"

set t0 [clock seconds]
opt_design -directive RuntimeOptimized
dfx_log "Completed RP opt_design in [expr {[clock seconds] - $t0}]s"

set t0 [clock seconds]
if {$::DFX_INCR_RP_DCP ne "" && [file exists $::DFX_INCR_RP_DCP]} {
    dfx_log "Enabling incremental RP placement against ${::DFX_INCR_RP_DCP}"
    read_checkpoint -incremental $::DFX_INCR_RP_DCP
    place_design -directive RuntimeOptimized
} else {
    place_design -directive AltSpreadLogic_medium
}
dfx_log "Completed RP place_design in [expr {[clock seconds] - $t0}]s"

set wns_pl [get_property -quiet SLACK [lindex [get_timing_paths -quiet -max_paths 1 -setup] 0]]
if {[string is double -strict $wns_pl] && $wns_pl < 0.500} {
    set t0 [clock seconds]
    phys_opt_design -directive Default
    dfx_log "Completed RP phys_opt_design in [expr {[clock seconds] - $t0}]s"
}

set t0 [clock seconds]
route_design -directive RuntimeOptimized
dfx_log "Completed RP route_design in [expr {[clock seconds] - $t0}]s"

# Strict routing & hardware-safe hold closure check (WHS >= 0.0 ns)
set route_rpt [report_route_status -return_string]
puts $route_rpt
set route_errors 0
regexp -line {nets with routing errors[\.\s]+:\s*(\d+)} $route_rpt _ route_errors
if {$route_errors > 0} {
    puts "ERROR: RP route_design finished with ${route_errors} routing error(s)."
    exit 1
}

set hold_paths [get_timing_paths -quiet -max_paths 1 -hold]
set whs [expr {[llength $hold_paths] > 0 ? [get_property -quiet SLACK [lindex $hold_paths 0]] : 0.0}]
if {[string is double -strict $whs] && $whs < 0.0} {
    dfx_log "RP Hold WHS=${whs} ns < 0; running targeted phys_opt_design -hold_fix..."
    phys_opt_design -hold_fix
    set hold_paths [get_timing_paths -quiet -max_paths 1 -hold]
    set whs [expr {[llength $hold_paths] > 0 ? [get_property -quiet SLACK [lindex $hold_paths 0]] : 0.0}]
    if {[string is double -strict $whs] && $whs < 0.0} {
        puts "ERROR: RP hold violation persists after -hold_fix (WHS=${whs} ns)."
        exit 1
    }
}

set setup_paths [get_timing_paths -quiet -max_paths 1 -setup]
set wns [expr {[llength $setup_paths] > 0 ? [get_property -quiet SLACK [lindex $setup_paths 0]] : "N/A"}]

set rp_routed_dcp [file join $::DFX_ITER_OUT_DIR "rp_routed.dcp"]
set abs_routed_dcp [file join $::DFX_ITER_OUT_DIR "abs_routed.dcp"]
write_checkpoint -force $abs_routed_dcp
write_checkpoint -force -cell $rp_cell $rp_routed_dcp
report_timing_summary -delay_type min_max -max_paths 20 -file [file join $::DFX_ITER_OUT_DIR "timing_rp_routed.rpt"]
report_utilization -file [file join $::DFX_ITER_OUT_DIR "utilization_rp_routed.rpt"]
report_route_status -file [file join $::DFX_ITER_OUT_DIR "route_status_rp_routed.rpt"]

# Optional partial bitstream for hot DFX reload
set partial_bit [file join $::DFX_ITER_OUT_DIR "rp_partial.bit"]
catch {write_bitstream -force -cell $rp_cell $partial_bit}
close_design

# ------------------------------------------------------------------------------
# 3. Reassemble Full SelectMAP-16 .bin with Static Shell & Run pr_verify
# ------------------------------------------------------------------------------
set t0 [clock seconds]
open_checkpoint $::DFX_STATIC_LOCKED
read_checkpoint -cell [get_cells [glob_escape $::DFX_RP_CELL]] $rp_routed_dcp

set full_iter_dcp [file join $::DFX_ITER_OUT_DIR "full_iter_routed.dcp"]
write_checkpoint -force $full_iter_dcp

if {$::DFX_REF_FULL_DCP ne "" && [file exists $::DFX_REF_FULL_DCP]} {
    dfx_log "Running pr_verify against reference shell ${::DFX_REF_FULL_DCP}..."
    pr_verify -initial $::DFX_REF_FULL_DCP -additional [list $full_iter_dcp] -file [file join $::DFX_ITER_OUT_DIR "pr_verify.rpt"]
}

set out_bit [file rootname $::DFX_OUT_BIN].bit
write_bitstream -force $out_bit
write_cfgmem -format BIN -disablebitswap -loadbit "up 0x0 ${out_bit}" -file $::DFX_OUT_BIN -force
set out_bin_size [file size $::DFX_OUT_BIN]
close_design
dfx_log "Assembled full SelectMAP-16 .bin in [expr {[clock seconds] - $t0}]s -> ${::DFX_OUT_BIN} (${out_bin_size} bytes)"

if {$::DFX_REF_FULL_BIN ne "" && [file exists $::DFX_REF_FULL_BIN]} {
    set ref_size [file size $::DFX_REF_FULL_BIN]
    if {$out_bin_size != $ref_size} {
        puts "ERROR: SelectMAP .bin size mismatch: iter=${out_bin_size} bytes vs shell=${ref_size} bytes!"
        exit 1
    }
    dfx_log "Verified SelectMAP-16 .bin byte size matches shell (${out_bin_size} bytes)."
}

set t_total [expr {[clock seconds] - $t_total_start}]
dfx_log "=================================================================="
dfx_log "SUCCESS: Fast DFX RP-Only Iteration Complete (${t_total}s)!"
dfx_log "  FULL BIN    : ${::DFX_OUT_BIN} (${out_bin_size} bytes)"
dfx_log "  PARTIAL BIT : ${partial_bit}"
dfx_log "  RP DCP      : ${rp_routed_dcp}"
dfx_log "  TIMING      : Setup WNS=${wns} ns | Hold WHS=${whs} ns"
dfx_log "=================================================================="
exit 0
