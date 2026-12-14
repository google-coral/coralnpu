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
# UG949 Post-Route Quality Assessment & Diagnostics Hook
# ==============================================================================

puts "======================================================================"
puts "INFO: \[UG949 PostRoute\] Running Post-Route Assessment & Diagnostics..."
puts "Time: [clock format [clock seconds] -format {%Y-%m-%d %H:%M:%S}]"
puts "======================================================================"

# 1. Generate full post-route diagnostic reports
catch { report_route_status -file "chip_nexus_routed_status.rpt" }
catch { report_timing_summary -max_paths 20 -file "chip_nexus_routed_timing.rpt" }
catch { report_design_analysis -congestion -file "chip_nexus_routed_congestion.rpt" }

# 2. Parse routing completion status
set route_rpt [report_route_status -return_string]
puts $route_rpt

set unrouted 0
set conflicts 0
if {[regexp -line {unrouted nets[\.\s]+:\s*(\d+)} $route_rpt match count]} {
    set unrouted $count
}
if {[regexp -line {resource conflicts[\.\s]+:\s*(\d+)} $route_rpt match count]} {
    set conflicts $count
}

# 3. Timing assessment
set timing_paths [get_timing_paths -quiet -max_paths 1 -setup]
set wns [expr {[llength $timing_paths] > 0 ? [get_property -quiet SLACK [lindex $timing_paths 0]] : "N/A"}]
set hold_paths [get_timing_paths -quiet -max_paths 1 -hold]
set whs [expr {[llength $hold_paths] > 0 ? [get_property -quiet SLACK [lindex $hold_paths 0]] : "N/A"}]

puts "INFO: \[UG949 PostRoute\] Final Route Status: Unrouted=$unrouted, Conflicts=$conflicts, WNS=$wns ns, WHS=$whs ns"

if {$unrouted > 0 || $conflicts > 0} {
    puts "======================================================================"
    puts "ERROR: \[UG949 PostRoute\] Routing failed to converge cleanly!"
    puts "ERROR: Residual unrouted nets: $unrouted, resource conflicts: $conflicts"
    puts "ERROR: See chip_nexus_routed_status.rpt and chip_nexus_routed_congestion.rpt."
    puts "======================================================================"
    return -code error "Routing failed to converge cleanly ($unrouted unrouted nets, $conflicts resource conflicts)."
} else {
    puts "======================================================================"
    puts "SUCCESS: \[UG949 PostRoute\] 100% of nets cleanly routed with 0 conflicts!"
    puts "======================================================================"
}

# 4. Hardware-safe hold closure check (critical for fast profile where
#    POST_ROUTE_PHYS_OPT_DESIGN is disabled). If hold is negative, run a
#    targeted -hold_fix pass and enforce WHS >= 0.0 ns before bitstream export.
set build_profile "signoff"
set workroot [file normalize "../.."]
if {[file exists "${workroot}/vivado_build_config.tcl"]} {
    catch {source "${workroot}/vivado_build_config.tcl"}
    if {[info exists ::CORALNPU_BUILD_PROFILE]} { set build_profile $::CORALNPU_BUILD_PROFILE }
}
if {[info exists ::env(CORALNPU_BUILD_PROFILE)] && $::env(CORALNPU_BUILD_PROFILE) ne ""} {
    set build_profile [string tolower $::env(CORALNPU_BUILD_PROFILE)]
}

if {$build_profile eq "fast" && [string is double -strict $whs] && $whs < 0.0} {
    puts "WARNING: \[UG949 PostRoute\] Fast profile routed with negative Hold WHS ($whs ns); running targeted phys_opt_design -hold_fix..."
    if {[catch {phys_opt_design -hold_fix} hold_err]} {
        return -code error "Targeted phys_opt_design -hold_fix failed: $hold_err"
    }
    catch { report_route_status -file "chip_nexus_routed_status.rpt" }
    catch { report_timing_summary -max_paths 20 -file "chip_nexus_routed_timing.rpt" }
    set hold_paths_post [get_timing_paths -quiet -max_paths 1 -hold]
    set whs_post [expr {[llength $hold_paths_post] > 0 ? [get_property -quiet SLACK [lindex $hold_paths_post 0]] : "N/A"}]
    puts "INFO: \[UG949 PostRoute\] Post-hold-fix Hold WHS: $whs_post ns"
    if {[string is double -strict $whs_post] && $whs_post < 0.0} {
        return -code error "Hold timing violation persists after targeted -hold_fix (WHS = ${whs_post} ns < 0.0 ns); refusing to emit unsafe bitstream."
    }
    catch { write_checkpoint -force "chip_nexus_routed.dcp" }
}
