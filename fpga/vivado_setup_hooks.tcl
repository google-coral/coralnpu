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

# Register optimization, placement quality gate, and post-route assessment hooks
set_property STEPS.OPT_DESIGN.TCL.PRE "${workroot}/vivado_pre_opt_hooks.tcl" [get_runs impl_1]
set_property STEPS.PLACE_DESIGN.TCL.POST "${workroot}/vivado_post_place_hooks.tcl" [get_runs impl_1]
set_property STEPS.ROUTE_DESIGN.TCL.POST "${workroot}/vivado_post_route_hooks.tcl" [get_runs impl_1]

# Implementation directives for placement, phys_opt, and route (UG949)
set_property -name {STEPS.OPT_DESIGN.ARGS.MORE OPTIONS} -value {-muxf_remap} -objects [get_runs impl_1]
set_property STEPS.PLACE_DESIGN.ARGS.DIRECTIVE SSI_SpreadSLLs [get_runs impl_1]
set_property STEPS.PHYS_OPT_DESIGN.ARGS.DIRECTIVE ExploreWithAggressiveHoldFix [get_runs impl_1]
set_property STEPS.ROUTE_DESIGN.ARGS.DIRECTIVE MoreGlobalIterations [get_runs impl_1]

# Enable post-route physical optimization to clean up any remaining hold slack
set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED true [get_runs impl_1]
set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.ARGS.DIRECTIVE Explore [get_runs impl_1]

set_param place.sliceLegEffortLimit 2000
set_param route.enableGlobalHoldIter 1

# Register the post-bitstream hook to stitch DDR4 calibration firmware when
# present, convert the bitstream to BIN format, and stage Bazel output groups.
set_property STEPS.WRITE_BITSTREAM.TCL.POST "${workroot}/vivado_hook_write_bitstream_post.tcl" [get_runs impl_1]
