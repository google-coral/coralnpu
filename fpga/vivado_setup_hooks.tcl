# Copyright 2025 Google LLC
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

## Elevate warning for not finding file for readmemh to ERROR.
set_msg_config -id {[Synth 8-4445]} -new_severity ERROR

set workroot [pwd]

# Fix up MemInitFile path if it's relative to the execroot but we are in a subdirectory
# This is common in Bazel builds where FuseSoC runs in a subdirectory of the sandbox.
set generics [get_property generic [get_filesets sources_1]]
set new_generics [list]
set changed 0
foreach g $generics {
    if {[regexp {MemInitFile=\"?([^\"]*)\"?} $g match val]} {
        if {$val != "" && ![file exists $val]} {
            # Search for the file in parent directories (up to 10 levels)
            set search_root $workroot
            set found 0
            for {set i 0} {$i < 10} {incr i} {
                set search_root [file dirname $search_root]
                if {[file exists [file join $search_root $val]]} {
                    set val [file normalize [file join $search_root $val]]
                    set found 1
                    break
                }
            }
            if {$found} {
                set changed 1
            }
        }
        # Re-quote the value for the generic property
        lappend new_generics "MemInitFile=\"$val\""
    } else {
        lappend new_generics $g
    }
}
if {$changed} {
    set_property generic $new_generics [get_filesets sources_1]
}

# Apply optional Out-of-Context (OOC) module boundary preservation when
# --//fpga:ooc_modules=<ModuleName> is specified. Canonical builds leave
# ::CORALNPU_OOC_MODULES empty so Vivado optimizes across all boundaries.
if {[file exists "${workroot}/vivado_ooc_modules.tcl"]} {
    source "${workroot}/vivado_ooc_modules.tcl"
}
if {[info exists ::CORALNPU_OOC_MODULES] && [llength $::CORALNPU_OOC_MODULES] > 0} {
    set norm_workroot_prefix "[string trimright [file normalize $workroot] /]/"
    array set found_ooc_mod {}
    foreach mod_name $::CORALNPU_OOC_MODULES {
        set found_ooc_mod($mod_name) 0
    }

    set rtl_files [get_files -quiet -of_objects [get_filesets sources_1] -filter {FILE_TYPE =~ *Verilog*}]
    foreach f_obj $rtl_files {
        set f_path [file normalize [get_property NAME $f_obj]]
        if {[string first $norm_workroot_prefix $f_path] != 0 || ![file isfile $f_path]} {
            continue
        }
        set fp [open $f_path r]
        set sv_text [read $fp]
        close $fp

        set file_modified 0
        foreach mod_name $::CORALNPU_OOC_MODULES {
            # Escape regex metacharacters (such as '$' in Verilog identifiers)
            # and enforce a Verilog-identifier boundary rather than \M so
            # trailing '$' characters match reliably. Also preserve any
            # existing same-line attributes or automatic/static qualifiers.
            set escaped_mod [regsub -all {([.\\^$*+?()\[\]{}|])} $mod_name {\\\1}]
            set attr_pat {(?:[(][*](?:[^*\n]|[*][^)\n])*[*][)][ \t]*)*}
            set pat "(^|\n)(\[ \t\]*)(${attr_pat}(?:module|macromodule)\[ \t\]+(?:(?:automatic|static)\[ \t\]+)?${escaped_mod}(?=\[^A-Za-z0-9_$\]|$))"
            if {[regsub -all $pat $sv_text {\1\2(* dont_touch = "yes" *) \3} sv_text] > 0} {
                set found_ooc_mod($mod_name) 1
                set file_modified 1
                puts "INFO: \[OOC\] Marked module '${mod_name}' dont_touch in ${f_path}"
            }
        }
        if {$file_modified} {
            # Unlink before writing so read-only or hardlinked sandbox inputs are never mutated in place.
            file delete -force $f_path
            set fp_out [open $f_path w]
            puts -nonewline $fp_out $sv_text
            close $fp_out
        }
    }

    foreach mod_name $::CORALNPU_OOC_MODULES {
        if {!$found_ooc_mod($mod_name)} {
            return -code error "Requested OOC module '${mod_name}' (--//fpga:ooc_modules) was not found in sources_1."
        }
    }
}

# Load generated build profile and incremental P&R settings (fast vs signoff)
set ::CORALNPU_BUILD_PROFILE "signoff"
set ::CORALNPU_INCREMENTAL_DCP ""
set ::CORALNPU_UNPLACE_PBLOCKS [list]
set ::CORALNPU_EXPECT_DDR4 0
if {[file exists "${workroot}/vivado_build_config.tcl"]} {
    source "${workroot}/vivado_build_config.tcl"
}
if {$::CORALNPU_EXPECT_DDR4 == 1} {
    set _stub_files [get_files -quiet -filter {NAME =~ *ddr4_stub.sv}]
    set _bd_files   [get_files -quiet -filter {NAME =~ *ddr4_subsys.bd}]
    if {[llength $_stub_files] > 0 || [llength $_bd_files] == 0} {
        return -code error "FAIL-FAST: Real DDR4 BD (ddr4_subsys.bd) was expected (--//fpga:ddr4_stub=false), but ddr4_subsys.bd is missing or ddr4_stub.sv was loaded! Aborting before synthesis."
    }
    puts "INFO: \[BuildProfile\] Verified real managed DDR4 BD (ddr4_subsys.bd) is loaded."
}
if {[info exists ::env(CORALNPU_BUILD_PROFILE)] && $::env(CORALNPU_BUILD_PROFILE) ne ""} {
    set ::CORALNPU_BUILD_PROFILE [string tolower $::env(CORALNPU_BUILD_PROFILE)]
}
if {[info exists ::env(CORALNPU_INCREMENTAL_DCP)] && $::env(CORALNPU_INCREMENTAL_DCP) ne ""} {
    set ::CORALNPU_INCREMENTAL_DCP $::env(CORALNPU_INCREMENTAL_DCP)
}
if {[info exists ::env(CORALNPU_UNPLACE_PBLOCKS)] && $::env(CORALNPU_UNPLACE_PBLOCKS) ne ""} {
    set ::CORALNPU_UNPLACE_PBLOCKS [split [string map {"," " "} $::env(CORALNPU_UNPLACE_PBLOCKS)]]
}

if {[info exists ::env(VIVADO_THREADS)] && [string is integer -strict $::env(VIVADO_THREADS)]} {
    catch {set_param general.maxThreads $::env(VIVADO_THREADS)}
} else {
    catch {set_param general.maxThreads 8}
}

# Configure native incremental P&R when --//fpga:incremental_dcp is supplied
set incr_active 0
if {$::CORALNPU_INCREMENTAL_DCP ne ""} {
    set incr_dcp [file normalize $::CORALNPU_INCREMENTAL_DCP]
    if {![file exists $incr_dcp]} {
        return -code error "Requested --//fpga:incremental_dcp checkpoint does not exist: ${incr_dcp}"
    }
    set incr_active 1
    set_property AUTO_INCREMENTAL_CHECKPOINT 0 [get_runs impl_1]
    set_property INCREMENTAL_CHECKPOINT $incr_dcp [get_runs impl_1]
    set_property INCREMENTAL_CHECKPOINT.DIRECTIVE [expr {$::CORALNPU_BUILD_PROFILE eq "fast" ? "RuntimeOptimized" : "TimingClosure"}] [get_runs impl_1]
    # In fast developer mode, pass -force_incr so Vivado 2024.2 still reuses the
    # reference checkpoint even when the baseline fast DCP has WNS < -1.0 ns.
    if {$::CORALNPU_BUILD_PROFILE eq "fast"} {
        set_property -name {INCREMENTAL_CHECKPOINT.MORE_OPTIONS} -value {-force_incr} -objects [get_runs impl_1]
    } else {
        set_property -name {INCREMENTAL_CHECKPOINT.MORE_OPTIONS} -value {} -objects [get_runs impl_1]
    }
    set_property STEPS.PLACE_DESIGN.TCL.PRE "${workroot}/vivado_pre_place_hooks.tcl" [get_runs impl_1]
    puts "INFO: \[BuildProfile\] Enabled incremental P&R against ${incr_dcp} (profile=${::CORALNPU_BUILD_PROFILE}, unplace_pblocks=[list $::CORALNPU_UNPLACE_PBLOCKS])"
} else {
    set_property INCREMENTAL_CHECKPOINT {} [get_runs impl_1]
    set_property -name {INCREMENTAL_CHECKPOINT.MORE_OPTIONS} -value {} -objects [get_runs impl_1]
    set_property STEPS.PLACE_DESIGN.TCL.PRE {} [get_runs impl_1]
}

# Register optimization, placement quality gate, post-route assessment, and telemetry hooks
set_property STEPS.OPT_DESIGN.TCL.PRE "${workroot}/vivado_pre_opt_hooks.tcl" [get_runs impl_1]
set_property STEPS.PLACE_DESIGN.TCL.POST "${workroot}/vivado_post_place_hooks.tcl" [get_runs impl_1]
set_property STEPS.ROUTE_DESIGN.TCL.POST "${workroot}/vivado_post_route_hooks.tcl" [get_runs impl_1]
set_property STEPS.WRITE_BITSTREAM.TCL.PRE "${workroot}/vivado_report_telemetry.tcl" [get_runs impl_1]

# Implementation directives selected by --//fpga:build_profile (fast | signoff)
# Note: Vivado rejects combining '-muxf_remap' (MORE OPTIONS) with a non-Default
# opt_design '-directive' ([Vivado_Tcl 4-167]). Both profiles keep synth_design
# and opt_design at Default so `-muxf_remap` runs cleanly and SCore/VME logic
# depth does not regress; `fast` cuts P&R runtime ~2x by using SSI_SpreadSLLs +
# AggressiveFanoutOpt + Default routing + no post-route phys_opt (proven to
# close Matrix 30 MHz timing at WNS=+0.108 ns / WHS=+0.010 ns in ~4h 25m P&R).
if {$::CORALNPU_BUILD_PROFILE eq "fast"} {
    puts "INFO: \[BuildProfile\] Applying FAST timing-closing developer build profile (incr=${incr_active})."
    set_property STEPS.SYNTH_DESIGN.ARGS.DIRECTIVE Default [get_runs synth_1]
    set_property STEPS.OPT_DESIGN.ARGS.DIRECTIVE Default [get_runs impl_1]
    set_property -name {STEPS.OPT_DESIGN.ARGS.MORE OPTIONS} -value {-muxf_remap} -objects [get_runs impl_1]
    set_property STEPS.PLACE_DESIGN.ARGS.DIRECTIVE [expr {$incr_active ? "RuntimeOptimized" : "SSI_SpreadSLLs"}] [get_runs impl_1]
    set_property STEPS.PHYS_OPT_DESIGN.IS_ENABLED true [get_runs impl_1]
    set_property STEPS.PHYS_OPT_DESIGN.ARGS.DIRECTIVE AggressiveFanoutOpt [get_runs impl_1]
    set_property STEPS.ROUTE_DESIGN.ARGS.DIRECTIVE Default [get_runs impl_1]
    set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED false [get_runs impl_1]
    set_param route.enableGlobalHoldIter 0
} elseif {$::CORALNPU_BUILD_PROFILE eq "signoff"} {
    puts "INFO: \[BuildProfile\] Applying SIGNOFF high-effort build profile (incr=${incr_active})."
    set_property STEPS.SYNTH_DESIGN.ARGS.DIRECTIVE Default [get_runs synth_1]
    set_property -name {STEPS.OPT_DESIGN.ARGS.MORE OPTIONS} -value {-muxf_remap} -objects [get_runs impl_1]
    set_property STEPS.PLACE_DESIGN.ARGS.DIRECTIVE [expr {$incr_active ? "Explore" : "SSI_SpreadSLLs"}] [get_runs impl_1]
    set_property STEPS.PHYS_OPT_DESIGN.IS_ENABLED true [get_runs impl_1]
    set_property STEPS.PHYS_OPT_DESIGN.ARGS.DIRECTIVE ExploreWithAggressiveHoldFix [get_runs impl_1]
    set_property STEPS.ROUTE_DESIGN.ARGS.DIRECTIVE MoreGlobalIterations [get_runs impl_1]
    set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED true [get_runs impl_1]
    set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.ARGS.DIRECTIVE Explore [get_runs impl_1]
    set_param place.sliceLegEffortLimit 2000
    set_param route.enableGlobalHoldIter 1
} else {
    return -code error "Unsupported build profile '${::CORALNPU_BUILD_PROFILE}'; expected 'fast' or 'signoff'."
}

# Register the post-bitstream hook to stitch DDR4 calibration firmware when
# needed (legacy flow), convert the bitstream to BIN format, and stage Bazel outputs.
set_property STEPS.WRITE_BITSTREAM.TCL.POST "${workroot}/vivado_hook_write_bitstream_post.tcl" [get_runs impl_1]
