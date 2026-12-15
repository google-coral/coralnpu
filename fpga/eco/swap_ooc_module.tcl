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

# Vivado batch driver invoked by swap_ooc_module.py.
# Phase 1: Synthesize the updated module Out-of-Context (OOC), remap wide MUXF*
#          trees into LUTs, and export an EDIF netlist.
# Phase 2: Open the post-route (or pre-locked shell) checkpoint, black-box the
#          target instance if needed, clean boundary/antenna nets, lock static
#          placement, configure SLR Pblock confinement, and stitch the EDIF.
# Phase 3: Incrementally place, rebuild UltraScale+ clock gap trees, and route.
# Phase 4: Emit the updated .dcp and/or SelectMAP .bin image.

if {$argc < 1} {
    puts "ERROR: Usage: vivado -mode batch -source swap_ooc_module.tcl -tclargs <config.tcl>"
    exit 1
}

source [lindex $argv 0]

proc eco_log {msg} {
    puts [format ">>> \[ECO %s\] %s" [clock format [clock seconds] -format "%H:%M:%S"] $msg]
}

proc glob_escape {str} {
    # Vivado treats '[' and ']' literally in get_cells (for Verilog bus and
    # generate indices); only '*' and '?' act as wildcards.
    return [string map {* \\* ? \\?} $str]
}

proc count_design_resources {} {
    set leaf [llength [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE == 1}]]
    set lut [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ LUT* || REF_NAME =~ SRL* || REF_NAME =~ RAM32* || REF_NAME =~ RAM64* || REF_NAME =~ RAM128* || REF_NAME =~ RAM256*}]]
    set ff [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ FD* || REF_NAME =~ LD*}]]
    set dsp [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ DSP48*}]]
    set bram36 [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ RAMB36* || REF_NAME =~ FIFO36*}]]
    set bram18 [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ RAMB18* || REF_NAME =~ FIFO18*}]]
    set bram [expr {$bram36 + (($bram18 + 1) / 2)}]
    set uram [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ URAM288*}]]
    return [list $leaf $lut $ff $dsp $bram $uram]
}

proc configure_eco_pblock {ranges target_cell_glob} {
    set target_cell_obj [get_cells $target_cell_glob]
    foreach existing_pb [get_pblocks -quiet -of_objects $target_cell_obj] {
        set pb_name [get_property NAME $existing_pb]
        remove_cells_from_pblock -quiet $existing_pb $target_cell_obj
        if {$pb_name ne "pblock_eco_swap"} {
            eco_log "Detached '[get_property NAME $target_cell_obj]' from pre-existing Pblock '${pb_name}'"
        }
    }
    if {[llength [get_pblocks -quiet pblock_eco_swap]] > 0} {
        delete_pblocks [get_pblocks pblock_eco_swap]
    }
    if {[llength $ranges] == 0} {
        return
    }
    create_pblock pblock_eco_swap
    resize_pblock [get_pblocks pblock_eco_swap] -add $ranges
    set_property CONTAIN_ROUTING false [get_pblocks pblock_eco_swap]
    add_cells_to_pblock -quiet [get_pblocks pblock_eco_swap] $target_cell_obj
    eco_log "Configured pblock_eco_swap -> ${ranges}"
}

catch {set_param general.maxThreads 8}
set t_total_start [clock seconds]
set shell_only [expr {$::ECO_OUT_DCP eq "" && $::ECO_OUT_BIN eq ""}]

# ------------------------------------------------------------------------------
# Phase 1: Out-of-Context Synthesis + MUXF Remap + EDIF Export
# ------------------------------------------------------------------------------
set ooc_leaf_count 0
set ooc_lut_count 0
set ooc_ff_count 0
set ooc_dsp_count 0
set ooc_bram_count 0
set ooc_uram_count 0

if {!$shell_only} {
    set t0 [clock seconds]
    eco_log "Starting Out-of-Context synthesis for module '${::ECO_MODULE}'..."

    create_project -in_memory -part $::ECO_PART
    set_param project.singleFileAddWarning.threshold 0

    if {[llength $::ECO_INCLUDE_DIRS] > 0} {
        set_property include_dirs $::ECO_INCLUDE_DIRS [current_fileset]
    }
    if {[llength $::ECO_DEFINES] > 0} {
        set_property verilog_define $::ECO_DEFINES [current_fileset]
    }

    read_verilog -sv $::ECO_SV_FILES
    synth_design -top $::ECO_MODULE -part $::ECO_PART -mode out_of_context

    set muxf_cells [get_cells -quiet -hierarchical -filter {REF_NAME =~ MUXF*}]
    if {[llength $muxf_cells] > 0} {
        eco_log "Remapping [llength $muxf_cells] MUXF* wide-mux primitives to LUTs..."
        set_property MUXF_REMAP 1 $muxf_cells
        opt_design -muxf_remap
    }

    lassign [count_design_resources] ooc_leaf_count ooc_lut_count ooc_ff_count ooc_dsp_count ooc_bram_count ooc_uram_count

    write_checkpoint -force $::ECO_OOC_DCP
    write_edif -force $::ECO_OOC_EDF
    close_project

    set t_synth [expr {[clock seconds] - $t0}]
    eco_log "Completed OOC synthesis of '${::ECO_MODULE}' (${ooc_leaf_count} primitives, ${ooc_lut_count} LUTs, ${ooc_ff_count} FFs, ${ooc_dsp_count} DSPs, ${ooc_bram_count} BRAM36-eq) in ${t_synth}s -> ${::ECO_OOC_EDF}"
} else {
    eco_log "Shell-only mode (--save-shell without --out-dcp/--out-bin): skipping OOC synthesis."
}

# ------------------------------------------------------------------------------
# Phase 2: Open Baseline / Shell Checkpoint and Stitch EDIF
# ------------------------------------------------------------------------------
set t0 [clock seconds]
eco_log "Opening checkpoint ${::ECO_CHECKPOINT}..."
open_checkpoint $::ECO_CHECKPOINT
set t_open [expr {[clock seconds] - $t0}]
eco_log "Opened checkpoint in ${t_open}s"

if {$::ECO_CELL ne ""} {
    set candidates [get_cells -quiet [glob_escape $::ECO_CELL]]
} else {
    set candidates [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 0 && (REF_NAME == ${::ECO_MODULE} || ORIG_REF_NAME == ${::ECO_MODULE} || REF_NAME == ${::ECO_MODULE}_bb)"]
}

if {[llength $candidates] == 0} {
    puts "ERROR: Could not find cell for module '${::ECO_MODULE}' (cell='${::ECO_CELL}')."
    puts "       Ensure the baseline checkpoint was built with --//fpga:ooc_modules=${::ECO_MODULE}."
    exit 1
}
if {[llength $candidates] > 1} {
    puts "ERROR: Multiple instances match module '${::ECO_MODULE}': $candidates"
    puts "       Specify a unique instance path with --cell."
    exit 1
}

set target_cell_name [get_property NAME [lindex $candidates 0]]
set target_cell_glob [glob_escape $target_cell_name]
set is_bb [get_property IS_BLACKBOX [get_cells $target_cell_glob]]
eco_log "Target cell: ${target_cell_name} (IS_BLACKBOX=${is_bb})"

if {!$is_bb} {
    set t0 [clock seconds]

    # Measure original SLR occupancy (and baseline resources in shell-only mode)
    # using current_instance so generate-block brackets in cell paths are safe.
    set all_slrs [get_slrs -quiet]
    set kept_slrs [list]
    set dominant_slr ""
    set dom_slr_idx -1
    if {$::ECO_PBLOCK eq "" && [llength $all_slrs] > 1} {
        current_instance [get_cells $target_cell_glob]
        try {
            set orig_leaf_cells [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE == 1}]
            set total_leaf [llength $orig_leaf_cells]
            if {$shell_only} {
                lassign [count_design_resources] ooc_leaf_count ooc_lut_count ooc_ff_count ooc_dsp_count ooc_bram_count ooc_uram_count
            }
            set max_cnt -1
            if {$total_leaf > 0} {
                foreach slr $all_slrs {
                    set slr_name [get_property NAME $slr]
                    set sidx [get_property SLR_INDEX $slr]
                    set cnt [llength [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 1 && SLR_INDEX == ${sidx}"]]
                    if {$cnt > $max_cnt} {
                        set max_cnt $cnt
                        set dominant_slr $slr_name
                        set dom_slr_idx $sidx
                    }
                    if {[expr {double($cnt) / double($total_leaf)}] >= 0.10} {
                        lappend kept_slrs $slr_name
                    }
                }
                if {[llength $kept_slrs] == 0 && $dominant_slr ne ""} {
                    lappend kept_slrs $dominant_slr
                }
            }
        } finally {
            current_instance
        }
    }

    set_property DONT_TOUCH false [get_cells $target_cell_glob]
    update_design -cells [get_cells $target_cell_glob] -black_box

    # Unroute non-PG boundary nets (including clock/reset leaves) and any nets
    # left with partial/antenna stubs after black-boxing, while keeping static
    # POWER/GROUND nets routed across untouched SLRs.
    set bnd_nets [get_nets -quiet -of_objects [get_pins -quiet -of_objects [get_cells $target_cell_glob]] -filter {TYPE != POWER && TYPE != GROUND}]
    if {[llength $bnd_nets] > 0} {
        route_design -unroute -nets $bnd_nets
    }
    set damaged_nets [get_nets -quiet -hierarchical -filter {TYPE != POWER && TYPE != GROUND && (ROUTE_STATUS == PARTIAL || ROUTE_STATUS == ANTENNAS || ROUTE_STATUS == CONFLICTS || ROUTE_STATUS == ERROR)}]
    if {[llength $damaged_nets] > 0} {
        route_design -unroute -nets $damaged_nets
    }

    lock_design -level placement

    # Configure Pblock confinement for multi-SLR placement/SLL closure.
    if {[string tolower $::ECO_PBLOCK] eq "none"} {
        configure_eco_pblock [list] $target_cell_glob
    } elseif {$::ECO_PBLOCK ne ""} {
        configure_eco_pblock $::ECO_PBLOCK $target_cell_glob
    } elseif {[llength $kept_slrs] > 0} {
        if {[llength $kept_slrs] == 1 && $ooc_leaf_count >= 25000 && $dom_slr_idx >= 0} {
            set dom_slr_obj [get_slrs $dominant_slr]
            set dom_total_clb [llength [get_sites -quiet -of_objects $dom_slr_obj -filter {SITE_TYPE =~ SLICEL || SITE_TYPE =~ SLICEM}]]
            set dom_luts [llength [get_cells -quiet -hierarchical -filter "(REF_NAME =~ LUT* || REF_NAME =~ SRL* || REF_NAME =~ RAM32* || REF_NAME =~ RAM64* || REF_NAME =~ RAM128* || REF_NAME =~ RAM256*) && SLR_INDEX == ${dom_slr_idx}"]]
            set dom_lut_cap [expr {$dom_total_clb * 8}]
            set dom_free_luts [expr {$dom_lut_cap - $dom_luts}]
            set dom_post_util [expr {$dom_lut_cap > 0 ? double($dom_luts + $ooc_lut_count) / double($dom_lut_cap) : 1.0}]
            set need_relocate [expr {$dom_free_luts < $ooc_lut_count || $dom_post_util > 0.75}]
            if {$need_relocate} {
                set req_free_luts [expr {int(ceil($ooc_lut_count * 1.15))}]
                set best_adj_slr ""
                set best_adj_luts $dom_luts
                set best_adj_util $dom_post_util
                set best_any_slr ""
                set best_any_luts $dom_luts
                set best_any_util $dom_post_util
                foreach slr $all_slrs {
                    set sname [get_property NAME $slr]
                    set sidx [get_property SLR_INDEX $slr]
                    if {$sidx == $dom_slr_idx} {
                        continue
                    }
                    set total_clb [llength [get_sites -quiet -of_objects $slr -filter {SITE_TYPE =~ SLICEL || SITE_TYPE =~ SLICEM}]]
                    set cand_luts [llength [get_cells -quiet -hierarchical -filter "(REF_NAME =~ LUT* || REF_NAME =~ SRL* || REF_NAME =~ RAM32* || REF_NAME =~ RAM64* || REF_NAME =~ RAM128* || REF_NAME =~ RAM256*) && SLR_INDEX == ${sidx}"]]
                    set cand_ffs [llength [get_cells -quiet -hierarchical -filter "(REF_NAME =~ FD* || REF_NAME =~ LD*) && SLR_INDEX == ${sidx}"]]
                    set free_luts [expr {$total_clb * 8 - $cand_luts}]
                    set free_ffs [expr {$total_clb * 16 - $cand_ffs}]
                    set free_dsp [llength [get_sites -quiet -of_objects $slr -filter {SITE_TYPE =~ DSP48* && IS_USED == 0}]]
                    set free_bram [llength [get_sites -quiet -of_objects $slr -filter {(SITE_TYPE =~ RAMBFIFO36* || SITE_TYPE =~ RAMB36*) && IS_USED == 0}]]
                    set free_uram [llength [get_sites -quiet -of_objects $slr -filter {SITE_TYPE =~ URAM288* && IS_USED == 0}]]
                    if {$free_luts < $req_free_luts || $free_ffs < $ooc_ff_count || $free_dsp < $ooc_dsp_count || $free_bram < $ooc_bram_count || $free_uram < $ooc_uram_count} {
                        continue
                    }
                    set cand_util [expr {$total_clb > 0 ? double($cand_luts + $ooc_lut_count) / double($total_clb * 8) : 1.0}]
                    if {[expr {abs($sidx - $dom_slr_idx)}] == 1 && $cand_luts < $best_adj_luts} {
                        set best_adj_luts $cand_luts
                        set best_adj_util $cand_util
                        set best_adj_slr $sname
                    }
                    if {$dom_free_luts < $ooc_lut_count && $cand_luts < $best_any_luts} {
                        set best_any_luts $cand_luts
                        set best_any_util $cand_util
                        set best_any_slr $sname
                    }
                }
                set chosen_slr [expr {$best_adj_slr ne "" ? $best_adj_slr : $best_any_slr}]
                if {$chosen_slr ne ""} {
                    set chosen_luts [expr {$best_adj_slr ne "" ? $best_adj_luts : $best_any_luts}]
                    set chosen_util [expr {$best_adj_slr ne "" ? $best_adj_util : $best_any_util}]
                    eco_log [format "Relocating large module (%d primitives, %d LUTs) from congested %s (%d static LUTs, %.1f%% projected) to %s (%d static LUTs, %.1f%% projected)" $ooc_leaf_count $ooc_lut_count $dominant_slr $dom_luts [expr {$dom_post_util * 100.0}] $chosen_slr $chosen_luts [expr {$chosen_util * 100.0}]]
                    set kept_slrs [list $chosen_slr]
                }
            }
        }
        set pblock_cr_names [list]
        foreach cr [get_clock_regions -quiet -of_objects [get_slrs $kept_slrs]] {
            lappend pblock_cr_names "CLOCKREGION_[get_property NAME $cr]"
        }
        configure_eco_pblock $pblock_cr_names $target_cell_glob
    }

    set t_lock [expr {[clock seconds] - $t0}]
    eco_log "Carved black box and locked static placement in ${t_lock}s"

    if {$::ECO_SAVE_SHELL ne ""} {
        set t0 [clock seconds]
        file mkdir [file dirname $::ECO_SAVE_SHELL]
        write_checkpoint -force $::ECO_SAVE_SHELL
        eco_log "Saved reusable placement-locked shell checkpoint in [expr {[clock seconds] - $t0}]s -> ${::ECO_SAVE_SHELL}"
    }
} else {
    eco_log "Checkpoint already has '${target_cell_name}' black-boxed; reusing locked static placement."
    if {[string tolower $::ECO_PBLOCK] eq "none"} {
        configure_eco_pblock [list] $target_cell_glob
    } elseif {$::ECO_PBLOCK ne ""} {
        configure_eco_pblock $::ECO_PBLOCK $target_cell_glob
    }
    if {$shell_only && $::ECO_PBLOCK eq ""} {
        puts "ERROR: Checkpoint already has '${target_cell_name}' black-boxed and no --out-dcp, --out-bin, or --pblock update was requested."
        exit 1
    }
    if {$::ECO_SAVE_SHELL ne ""} {
        set t0 [clock seconds]
        file mkdir [file dirname $::ECO_SAVE_SHELL]
        write_checkpoint -force $::ECO_SAVE_SHELL
        eco_log "Saved updated shell checkpoint in [expr {[clock seconds] - $t0}]s -> ${::ECO_SAVE_SHELL}"
    }
}

if {$shell_only} {
    set t_total [expr {[clock seconds] - $t_total_start}]
    eco_log "DONE! Shell checkpoint prepared in ${t_total}s (skipping stitch/P&R)."
    exit 0
}

set t0 [clock seconds]
update_design -cells [get_cells $target_cell_glob] -from_file $::ECO_OOC_EDF
if {[llength [get_pblocks -quiet pblock_eco_swap]] > 0} {
    add_cells_to_pblock -quiet [get_pblocks pblock_eco_swap] [get_cells $target_cell_glob]
}
eco_log "Stitched OOC EDIF into '${target_cell_name}' in [expr {[clock seconds] - $t0}]s"

# ------------------------------------------------------------------------------
# Phase 3: Incremental Place, Clock Gap-Tree Update, and Route
# ------------------------------------------------------------------------------
set t0 [clock seconds]
place_design -directive $::ECO_PLACE_DIRECTIVE
set t_place [expr {[clock seconds] - $t0}]
eco_log "Completed incremental place_design (-directive ${::ECO_PLACE_DIRECTIVE}) in ${t_place}s"

if {[llength [info commands update_clock_routing]] > 0} {
    set t0 [clock seconds]
    if {[catch {update_clock_routing} clk_err] == 0} {
        eco_log "Updated global clock routing in [expr {[clock seconds] - $t0}]s"
    } else {
        eco_log "WARNING: update_clock_routing did not succeed (continuing to route_design): ${clk_err}"
    }
}

set t0 [clock seconds]
route_design -directive $::ECO_ROUTE_DIRECTIVE
set t_route [expr {[clock seconds] - $t0}]
eco_log "Completed incremental route_design (-directive ${::ECO_ROUTE_DIRECTIVE}) in ${t_route}s"

set route_rpt [report_route_status -return_string]
puts $route_rpt

set route_errors 0
set matched_route_errors [regexp -line {nets with routing errors[\.\s]+:\s*(\d+)} $route_rpt _ route_errors]
set unrouted 0
set conflicts 0
if {[regexp -line {unrouted nets[\.\s]+:\s*(\d+)} $route_rpt _ cnt]} {
    set unrouted $cnt
}
if {[regexp -line {resource conflicts[\.\s]+:\s*(\d+)} $route_rpt _ cnt]} {
    set conflicts $cnt
}
set bad_nets [llength [get_nets -quiet -hierarchical -filter {TYPE != POWER && TYPE != GROUND && (ROUTE_STATUS == UNROUTED || ROUTE_STATUS == PARTIAL || ROUTE_STATUS == CONFLICTS || ROUTE_STATUS == ANTENNAS || ROUTE_STATUS == ERROR)}]]
if {!$matched_route_errors} {
    puts "ERROR: Could not parse 'nets with routing errors' from report_route_status."
    exit 1
}
if {$route_errors > 0 || $unrouted > 0 || $conflicts > 0 || $bad_nets > 0} {
    puts "ERROR: ECO routing failed to converge (routing_errors=${route_errors}, unrouted=${unrouted}, conflicts=${conflicts}, bad_signal_nets=${bad_nets})."
    exit 1
}

set setup_paths [get_timing_paths -quiet -max_paths 1 -setup]
set wns [expr {[llength $setup_paths] > 0 ? [get_property -quiet SLACK [lindex $setup_paths 0]] : "N/A"}]
set hold_paths [get_timing_paths -quiet -max_paths 1 -hold]
set whs [expr {[llength $hold_paths] > 0 ? [get_property -quiet SLACK [lindex $hold_paths 0]] : "N/A"}]
eco_log "Post-ECO Timing: WNS=${wns} ns, WHS=${whs} ns"

if {$::ECO_OUT_DCP ne ""} {
    set t0 [clock seconds]
    file mkdir [file dirname $::ECO_OUT_DCP]
    write_checkpoint -force $::ECO_OUT_DCP
    eco_log "Wrote post-ECO checkpoint in [expr {[clock seconds] - $t0}]s -> ${::ECO_OUT_DCP}"
}

# ------------------------------------------------------------------------------
# Phase 4: Bitstream Generation and Optional DDR4 ELF Stitching
# ------------------------------------------------------------------------------
if {$::ECO_OUT_BIN ne ""} {
    file mkdir [file dirname $::ECO_OUT_BIN]
    set bit_file [file rootname $::ECO_OUT_BIN].bit
    if {$bit_file eq $::ECO_OUT_BIN} {
        puts "ERROR: --out-bin must not end in '.bit' (collides with sibling .bit file): ${::ECO_OUT_BIN}"
        exit 1
    }

    set t0 [clock seconds]
    write_bitstream -force $bit_file
    eco_log "Wrote bitstream in [expr {[clock seconds] - $t0}]s -> ${bit_file}"

    set is_managed_ddr4_bd [expr {[llength [get_cells -quiet -hierarchical -filter {NAME =~ *u_ddr4_subsys*/*microblaze_I*}]] > 0}]
    if {$::ECO_MMI ne "" && $::ECO_ELF ne ""} {
        if {$is_managed_ddr4_bd} {
            eco_log "Managed Vivado DDR4 BD (u_ddr4_subsys) detected; skipping redundant updatemem (calibration_ddr.elf is natively embedded by write_bitstream)."
        } else {
            set t0 [clock seconds]
            set cmd [list updatemem -meminfo $::ECO_MMI -data $::ECO_ELF -bit $bit_file -proc $::ECO_DDR_PROC -out $bit_file -force]
            if {[catch {exec {*}$cmd} res]} {
                puts "ERROR: updatemem failed: $res"
                exit 1
            }
            eco_log "Stitched DDR4 calibration ELF via updatemem in [expr {[clock seconds] - $t0}]s"
        }
    } elseif {$is_managed_ddr4_bd} {
        eco_log "Managed Vivado DDR4 BD (u_ddr4_subsys) detected; calibration_ddr.elf is already natively embedded (no --mmi/--elf required)."
    } elseif {[llength [get_cells -quiet [glob_escape $::ECO_DDR_PROC]]] > 0} {
        eco_log "WARNING: Checkpoint contains DDR4 MicroBlaze '${::ECO_DDR_PROC}', but --mmi/--elf were omitted; DDR4 will not calibrate on hardware."
    }

    set t0 [clock seconds]
    write_cfgmem -format BIN -disablebitswap -loadbit "up 0x0 ${bit_file}" -file $::ECO_OUT_BIN -force
    eco_log "Wrote SelectMAP BIN image in [expr {[clock seconds] - $t0}]s -> ${::ECO_OUT_BIN}"
}

set t_total [expr {[clock seconds] - $t_total_start}]
eco_log "DONE! Total OOC swap turnaround time: ${t_total}s"
