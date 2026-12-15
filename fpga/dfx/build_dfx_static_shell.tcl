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
# CoralNPU Nexus VU13P DFX Static Shell + Abstract Shell Builder
# ==============================================================================
# Consumes a FuseSoC-staged synth-vivado/ directory (from `bazel build
# //fpga:build_chip_nexus_elab_only_vector` or `build_chip_nexus_bitstream_*`),
# builds a PR_FLOW=1 Vivado project (which automatically enables
# CONFIG.PARTIAL_RECONFIG_FLOW_MIG {true} in generate_ddr4_bd.tcl), locks the
# static shell (DDR4 BD + 16 GiB ECC scrubber + ready gate + u_isp + clkgen +
# STARTUPE3 + WideSPI/FTDI SPI + Crossbar + 4 MB System SRAM), and exports:
#   - <out_dir>/full_routed.dcp          (initial full routed DFX checkpoint)
#   - <out_dir>/static_locked.dcp        (routed & locked static shell)
#   - <out_dir>/abstract_shell.dcp       (lightweight Abstract Shell for RP iter)
#   - <out_dir>/chip_nexus_dfx_full.bin  (full SelectMAP-16 bitstream)
#
# Usage:
#   vivado -mode batch -source fpga/dfx/build_dfx_static_shell.tcl \
#     -tclargs <dfx_shell_config.tcl>
# ==============================================================================

if {$argc < 1} {
    puts "ERROR: Usage: vivado -mode batch -source build_dfx_static_shell.tcl -tclargs <config.tcl>"
    exit 1
}

source [lindex $argv 0]

proc dfx_log {msg} {
    puts [format ">>> \[DFX-SHELL %s\] %s" [clock format [clock seconds] -format "%H:%M:%S"] $msg]
}

proc glob_escape {str} {
    return [string map {* \\* ? \\?} $str]
}

set t_total_start [clock seconds]
catch {set_param general.maxThreads $::DFX_THREADS}

if {![file isdirectory $::DFX_FUSESOC_DIR]} {
    puts "ERROR: FuseSoC synth-vivado directory not found: ${::DFX_FUSESOC_DIR}"
    exit 1
}

set fusesoc_tcl [file join $::DFX_FUSESOC_DIR "com.google.coralnpu_fpga_chip_nexus_0.1.tcl"]
if {![file exists $fusesoc_tcl]} {
    puts "ERROR: Expected FuseSoC project Tcl not found: ${fusesoc_tcl}"
    exit 1
}

file mkdir $::DFX_OUT_DIR
set proj_dir [file join $::DFX_OUT_DIR "vivado_proj"]
set saved_pwd [pwd]

dfx_log "=================================================================="
dfx_log "Building CoralNPU Nexus DFX Static Shell & Abstract Shell"
dfx_log "  FUSESOC_DIR : ${::DFX_FUSESOC_DIR}"
dfx_log "  OUT_DIR     : ${::DFX_OUT_DIR}"
dfx_log "  RP_CELL     : ${::DFX_RP_CELL}"
dfx_log "  PART        : ${::DFX_PART}"
dfx_log "  PROFILE     : ${::DFX_PROFILE}"
dfx_log "  THREADS     : ${::DFX_THREADS}"
dfx_log "=================================================================="

# ------------------------------------------------------------------------------
# 1. Create PR_FLOW=1 project and replay FuseSoC sources/BD/constraints
# ------------------------------------------------------------------------------
# Change into a staging copy of FuseSoC's src/ or work directly from FUSESOC_DIR
# so relative `src/...` paths in the FuseSoC project Tcl resolve cleanly without
# mutating Bazel's read-only output tree.
set stage_dir [file join $::DFX_OUT_DIR "fusesoc_stage"]
file delete -force $stage_dir
file mkdir $stage_dir
set src_link [file join $stage_dir "src"]
file link -symbolic $src_link [file normalize [file join $::DFX_FUSESOC_DIR "src"]]

# Copy small top-level helper Tcl files (e.g. vivado_build_config.tcl,
# vivado_ooc_modules.tcl, pblock_*.tcl, vivado_*_hooks.tcl) into stage_dir.
foreach helper [glob -nocomplain [file join $::DFX_FUSESOC_DIR "*.tcl"]] {
    set bname [file tail $helper]
    if {$bname eq "run_elab.tcl" || [string match "*chip_nexus_0.1*.tcl" $bname]} {
        continue
    }
    file copy -force $helper [file join $stage_dir $bname]
}

cd $stage_dir
create_project -force coralnpu_nexus_dfx $proj_dir -part $::DFX_PART
set_property PR_FLOW 1 [current_project]
dfx_log "Enabled PR_FLOW=1 on project coralnpu_nexus_dfx (MIG will auto-set PARTIAL_RECONFIG_FLOW_MIG=true)."

# Replay FuseSoC Tcl statements, skipping create_project / part / setup_hooks
# (we control synth/impl directly in this DFX flow).
set fp [open $fusesoc_tcl r]
set fusesoc_lines [split [read $fp] "\n"]
close $fp

foreach raw_line $fusesoc_lines {
    set line [string trim $raw_line]
    if {$line eq "" || [string index $line 0] eq "#"} {
        continue
    }
    if {[string match "create_project *" $line] ||
        [string match "set_property part *" $line] ||
        [string match "source *vivado_setup_hooks.tcl*" $line]} {
        continue
    }
    eval $line
}

# Preserve the exact RTL port boundary of ::DFX_RP_MODULE through synthesis so
# subsequent OOC RM checkpoints match static_locked.dcp / abstract_shell.dcp
# pin-for-pin (without mutating read-only symlinked Bazel inputs).
if {[info exists ::DFX_RP_MODULE] && $::DFX_RP_MODULE ne ""} {
    set patched_dir [file join $stage_dir "patched_sv"]
    file mkdir $patched_dir
    set escaped_mod [regsub -all {([.\\^$*+?()\[\]{}|])} $::DFX_RP_MODULE {\\\1}]
    set attr_pat {(?:[(][*](?:[^*\n]|[*][^)\n])*[*][)][ \t]*)*}
    set mod_pat "(^|\n)(\[ \t\]*)(${attr_pat}(?:module|macromodule)\[ \t\]+(?:(?:automatic|static)\[ \t\]+)?${escaped_mod}(?=\[^A-Za-z0-9_$\]|$))"
    set marked_rp 0
    foreach f_obj [get_files -quiet -of_objects [get_filesets sources_1] -filter {FILE_TYPE =~ *Verilog*}] {
        set f_path [file normalize [get_property NAME $f_obj]]
        if {![file isfile $f_path]} { continue }
        set f_in [open $f_path r]
        set sv_text [read $f_in]
        close $f_in
        if {[regsub -all $mod_pat $sv_text {\1\2(* dont_touch = "yes" *) \3} sv_text] > 0} {
            set dst_sv [file join $patched_dir [file tail $f_path]]
            set f_out [open $dst_sv w]
            puts -nonewline $f_out $sv_text
            close $f_out
            remove_files -fileset sources_1 $f_obj
            read_verilog -sv $dst_sv
            set marked_rp 1
            dfx_log "Preserved exact RTL boundary for RP module '${::DFX_RP_MODULE}' in ${dst_sv}"
            break
        }
    }
    if {!$marked_rp} {
        puts "WARNING: \[DFX-SHELL\] RP module '${::DFX_RP_MODULE}' declaration not found in sources_1; relying on -flatten_hierarchy rebuilt."
    }
}

# Re-assert PR_FLOW=1 and ensure RP cell hierarchy is preserved through synthesis
set_property PR_FLOW 1 [current_project]
set synth_directive [expr {$::DFX_PROFILE eq "fast" ? "RuntimeOptimized" : "Default"}]
set_property STEPS.SYNTH_DESIGN.ARGS.DIRECTIVE $synth_directive [get_runs synth_1]
set_property STEPS.SYNTH_DESIGN.ARGS.FLATTEN_HIERARCHY rebuilt [get_runs synth_1]

# ------------------------------------------------------------------------------
# 2. Synthesize Static Shell + DDR4 Managed BD OOC IPs
# ------------------------------------------------------------------------------
set t0 [clock seconds]
dfx_log "Launching synth_1 (directive=${synth_directive}, jobs=${::DFX_THREADS})..."
launch_runs synth_1 -jobs $::DFX_THREADS
wait_on_run synth_1
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} {
    puts "ERROR: DFX synth_1 failed (status=[get_property STATUS [get_runs synth_1]])!"
    exit 1
}
dfx_log "Completed synth_1 in [expr {[clock seconds] - $t0}]s"

# ------------------------------------------------------------------------------
# 3. Open Synthesized Netlist, Apply Static Floorplan & Configure RP Pblock
# ------------------------------------------------------------------------------
open_run synth_1

# Optional: bind pre-built OOC block DCPs if provided via ::DFX_OOC_LINK_TCL
if {$::DFX_OOC_LINK_TCL ne "" && [file exists $::DFX_OOC_LINK_TCL]} {
    dfx_log "Sourcing OOC link script: ${::DFX_OOC_LINK_TCL}"
    source $::DFX_OOC_LINK_TCL
}

# Early pin check & static peripheral floorplans (SLR2 DDR4, SLR3 ISP, SLR1 SRAM)
if {[file exists "${stage_dir}/check_pin_assignments.tcl"]} {
    source "${stage_dir}/check_pin_assignments.tcl"
}
if {[file exists "${stage_dir}/pblock_u_isp.tcl"]} {
    source "${stage_dir}/pblock_u_isp.tcl"
}
if {[file exists "${stage_dir}/pblock_u_ddr.tcl"]} {
    source "${stage_dir}/pblock_u_ddr.tcl"
}

# Locate target Reconfigurable Partition (RP) cell
set rp_cells [get_cells -quiet [glob_escape $::DFX_RP_CELL]]
if {[llength $rp_cells] != 1} {
    puts "ERROR: Expected exactly 1 RP cell matching '${::DFX_RP_CELL}', found [llength $rp_cells]."
    exit 1
}
set rp_cell [lindex $rp_cells 0]
set rp_ref  [get_property REF_NAME $rp_cell]
dfx_log "Configuring DFX Reconfigurable Partition: ${::DFX_RP_CELL} (REF_NAME=${rp_ref})"

# Assign static System SRAM to SLR1 (outside RP) while keeping any TCMs inside
# the RP unconstrained by USER_SLR_ASSIGNMENT so they stay cleanly inside the RP.
set sram_cells [get_cells -quiet -hierarchical -filter {NAME =~ *i_chisel_subsystem/*srami* && REF_NAME =~ URAM288*}]
if {[llength $sram_cells] == 0} {
    set sram_cells [get_cells -quiet -hierarchical -filter {NAME =~ *i_chisel_subsystem/*sram* && NAME !~ *rvv_core* && REF_NAME =~ URAM288*}]
}
if {[llength $sram_cells] > 0} {
    set_property USER_SLR_ASSIGNMENT SLR1 $sram_cells
    dfx_log "Assigned USER_SLR_ASSIGNMENT SLR1 to [llength $sram_cells] static System SRAM URAM cells."
}

# Clear synthesis-time DONT_TOUCH on RP cell and mark it HD.RECONFIGURABLE
set_property DONT_TOUCH false $rp_cell
set_property HD.RECONFIGURABLE true $rp_cell

# Build clean RP pblock in SLR0 + left half of SLR1 (CLOCKREGION_X0Y0:X7Y3 + X0Y4:X3Y7),
# dynamically carving out EVERY clock region occupied by static IOBs, MMCM/PLLs,
# or CONFIG_SITE_X0Y1 (i_startupe3 / BSCANE2 dbg_hub) so static routing corridors
# are guaranteed unobstructed on Nexus VU13P.
if {[llength [get_pblocks -quiet pblock_coralnpu_rp]] > 0} {
    delete_pblocks [get_pblocks pblock_coralnpu_rp]
}
create_pblock pblock_coralnpu_rp
add_cells_to_pblock [get_pblocks pblock_coralnpu_rp] $rp_cell

if {[llength $::DFX_RP_RANGES] > 0} {
    resize_pblock [get_pblocks pblock_coralnpu_rp] -add $::DFX_RP_RANGES
} else {
    resize_pblock [get_pblocks pblock_coralnpu_rp] -add {CLOCKREGION_X0Y0:CLOCKREGION_X7Y3 CLOCKREGION_X0Y4:CLOCKREGION_X3Y7}
}

# Dynamically carve out any clock region containing static top-level I/O ports
set carved_crs [list]
foreach port_obj [get_ports -quiet] {
    set site [get_sites -quiet -of_objects $port_obj]
    if {[llength $site] == 0} { continue }
    set cr [get_clock_regions -quiet -of_objects $site]
    if {[llength $cr] == 0} { continue }
    set cr_name "CLOCKREGION_[get_property NAME [lindex $cr 0]]"
    if {[lsearch -exact $carved_crs $cr_name] < 0} {
        lappend carved_crs $cr_name
    }
}

# Carve out vertical static corridor around CONFIG_SITE_X0Y1 (STARTUPE3 / BSCANE2)
set cfg_site [get_sites -quiet CONFIG_SITE_X0Y1]
if {[llength $cfg_site] > 0} {
    set cfg_cr [get_clock_regions -quiet -of_objects $cfg_site]
    if {[llength $cfg_cr] > 0} {
        set cr_str [get_property NAME [lindex $cfg_cr 0]]
        if {[regexp {X([0-9]+)Y([0-9]+)} $cr_str -> cx cy]} {
            set slr_row_lo [expr {($cy / 4) * 4}]
            set slr_row_hi [expr {$slr_row_lo + 3}]
            for {set ry $slr_row_lo} {$ry <= $slr_row_hi} {incr ry} {
                set cname "CLOCKREGION_X${cx}Y${ry}"
                if {[lsearch -exact $carved_crs $cname] < 0} {
                    lappend carved_crs $cname
                }
            }
            dfx_log "Carving CONFIG_SITE_X0Y1 (i_startupe3) static corridor: CLOCKREGION_X${cx}Y${slr_row_lo}:CLOCKREGION_X${cx}Y${slr_row_hi}"
        }
    }
}

if {[llength $carved_crs] > 0} {
    catch {resize_pblock [get_pblocks pblock_coralnpu_rp] -remove $carved_crs}
    dfx_log "Carved [llength $carved_crs] static IOB/CONFIG clock region(s) from pblock_coralnpu_rp."
}

set_property RESET_AFTER_RECONFIG true [get_pblocks pblock_coralnpu_rp]
set_property SNAPPING_MODE ON          [get_pblocks pblock_coralnpu_rp]
set_property CONTAIN_ROUTING true      [get_pblocks pblock_coralnpu_rp]

dfx_log "Final pblock_coralnpu_rp GRID_RANGES: [get_property GRID_RANGES [get_pblocks pblock_coralnpu_rp]]"
dfx_log "Associated MIG MicroBlaze ELF files: [get_files -quiet -filter {FILE_TYPE == ELF}]"

# ------------------------------------------------------------------------------
# 4. Implement Static Shell + Initial RM and Check HDPR* DRCs & Hold Closure
# ------------------------------------------------------------------------------
set t0 [clock seconds]
opt_design -directive RuntimeOptimized
dfx_log "Completed opt_design in [expr {[clock seconds] - $t0}]s"

set drc_rpt [file join $::DFX_OUT_DIR "drc_dfx_post_opt.rpt"]
report_drc -checks [get_drc_checks HDPR*] -file $drc_rpt
set hdpr_errs [llength [get_drc_violations -quiet -filter {SEVERITY == Error}]]
if {$hdpr_errs > 0} {
    puts "ERROR: Found ${hdpr_errs} HDPR* DRC error(s) after opt_design; see ${drc_rpt}."
    exit 1
}

set t0 [clock seconds]
place_design -directive AltSpreadLogic_medium
dfx_log "Completed place_design in [expr {[clock seconds] - $t0}]s"

set t0 [clock seconds]
phys_opt_design -directive Default
dfx_log "Completed phys_opt_design in [expr {[clock seconds] - $t0}]s"

set t0 [clock seconds]
route_design -directive RuntimeOptimized
dfx_log "Completed route_design in [expr {[clock seconds] - $t0}]s"

# Verify 0 route errors and hardware-safe hold closure (WHS >= 0.0 ns)
set route_rpt [report_route_status -return_string]
puts $route_rpt
set route_errors 0
regexp -line {nets with routing errors[\.\s]+:\s*(\d+)} $route_rpt _ route_errors
if {$route_errors > 0} {
    puts "ERROR: DFX static shell route_design finished with ${route_errors} routing error(s)."
    exit 1
}

set hold_paths [get_timing_paths -quiet -max_paths 1 -hold]
set whs [expr {[llength $hold_paths] > 0 ? [get_property -quiet SLACK [lindex $hold_paths 0]] : 0.0}]
if {[string is double -strict $whs] && $whs < 0.0} {
    dfx_log "Hold WHS=${whs} ns < 0; running targeted phys_opt_design -hold_fix..."
    phys_opt_design -hold_fix
    set hold_paths [get_timing_paths -quiet -max_paths 1 -hold]
    set whs [expr {[llength $hold_paths] > 0 ? [get_property -quiet SLACK [lindex $hold_paths 0]] : 0.0}]
    if {[string is double -strict $whs] && $whs < 0.0} {
        puts "ERROR: Hold violation persists after -hold_fix (WHS=${whs} ns)."
        exit 1
    }
}

set setup_paths [get_timing_paths -quiet -max_paths 1 -setup]
set wns [expr {[llength $setup_paths] > 0 ? [get_property -quiet SLACK [lindex $setup_paths 0]] : "N/A"}]
dfx_log "Static Shell + Initial RM Timing: WNS=${wns} ns | WHS=${whs} ns"

# Save full routed checkpoint & reports
write_checkpoint -force [file join $::DFX_OUT_DIR "full_routed.dcp"]
report_timing_summary -delay_type min_max -max_paths 20 -file [file join $::DFX_OUT_DIR "timing_full_routed.rpt"]
report_utilization -slr -file [file join $::DFX_OUT_DIR "utilization_full_routed.rpt"]
report_route_status -file [file join $::DFX_OUT_DIR "route_status_full_routed.rpt"]

# Emit full SelectMAP-16 bitstream
set out_bit [file join $::DFX_OUT_DIR "chip_nexus_dfx_full.bit"]
set out_bin [file join $::DFX_OUT_DIR "chip_nexus_dfx_full.bin"]
write_bitstream -force $out_bit
write_cfgmem -format BIN -disablebitswap -loadbit "up 0x0 ${out_bit}" -file $out_bin -force

# ------------------------------------------------------------------------------
# 5. Carve RP, Lock Static Shell Routing, and Export Abstract Shell DCP
# ------------------------------------------------------------------------------
set t0 [clock seconds]
update_design -cell $rp_cell -black_box
lock_design -level routing
write_checkpoint -force [file join $::DFX_OUT_DIR "static_locked.dcp"]
write_abstract_shell -force -cell $rp_cell [file join $::DFX_OUT_DIR "abstract_shell.dcp"]
dfx_log "Exported static_locked.dcp and abstract_shell.dcp in [expr {[clock seconds] - $t0}]s"

cd $saved_pwd
set t_total [expr {[clock seconds] - $t_total_start}]
dfx_log "=================================================================="
dfx_log "SUCCESS: CoralNPU Nexus DFX Static & Abstract Shell Ready (${t_total}s)!"
dfx_log "  FULL_ROUTED    : [file join $::DFX_OUT_DIR full_routed.dcp]"
dfx_log "  STATIC_LOCKED  : [file join $::DFX_OUT_DIR static_locked.dcp]"
dfx_log "  ABSTRACT_SHELL : [file join $::DFX_OUT_DIR abstract_shell.dcp]"
dfx_log "  FULL BIN       : ${out_bin} ([file size $out_bin] bytes)"
dfx_log "  TIMING         : Setup WNS=${wns} ns | Hold WHS=${whs} ns"
dfx_log "=================================================================="
exit 0
