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
# Pre-Bitstream In-Memory Telemetry Export Hook (STEPS.WRITE_BITSTREAM.TCL.PRE)
# ==============================================================================
# Runs inside the already-open routed impl_1 session right before write_bitstream
# (zero slow post-run `open_run` reload!). Emits:
#   - chip_nexus_routed_utilization.rpt (with per-SLR breakdown)
#   - chip_nexus_clocks.rpt
#   - build_telemetry.json (staged to exported/build_telemetry.json)
# ==============================================================================

proc _json_escape {s} {
    set s [string map {\\ \\\\ \" \\\" \n \\n \r \\r \t \\t} $s]
    return "\"${s}\""
}

proc _json_num_or_null {val} {
    if {[string is double -strict $val] || [string is integer -strict $val]} {
        return $val
    }
    return "null"
}

proc _parse_hms_to_seconds {hms} {
    if {[regexp {^(\d+):(\d+):(\d+(?:\.\d+)?)$} $hms _ h m s]} {
        scan $h %d hi
        scan $m %d mi
        return [expr {$hi * 3600.0 + $mi * 60.0 + double($s)}]
    }
    return "null"
}

proc _parse_elapsed_from_log {log_path cmd_prefix} {
    if {![file exists $log_path]} {
        return "null"
    }
    set fp [open $log_path r]
    set lines [split [read $fp] "\n"]
    close $fp
    set result "null"
    set pat "^${cmd_prefix}: Time \\(s\\):.*elapsed = (\[0-9:.\]+)"
    foreach line $lines {
        if {[regexp $pat $line _ hms]} {
            set result [_parse_hms_to_seconds $hms]
        }
    }
    return $result
}

puts "======================================================================"
puts "INFO: \[Telemetry\] Collecting in-memory routed reports and telemetry..."
puts "======================================================================"

set workroot [file normalize "../.."]
set build_profile "signoff"
set incremental_dcp ""
if {[file exists "${workroot}/vivado_build_config.tcl"]} {
    catch {source "${workroot}/vivado_build_config.tcl"}
    if {[info exists ::CORALNPU_BUILD_PROFILE]} { set build_profile $::CORALNPU_BUILD_PROFILE }
    if {[info exists ::CORALNPU_INCREMENTAL_DCP]} { set incremental_dcp $::CORALNPU_INCREMENTAL_DCP }
}
if {[info exists ::env(CORALNPU_BUILD_PROFILE)] && $::env(CORALNPU_BUILD_PROFILE) ne ""} {
    set build_profile $::env(CORALNPU_BUILD_PROFILE)
}
if {[info exists ::env(CORALNPU_INCREMENTAL_DCP)] && $::env(CORALNPU_INCREMENTAL_DCP) ne ""} {
    set incremental_dcp $::env(CORALNPU_INCREMENTAL_DCP)
}

# 1. Generate in-memory utilization & clock reports
catch { report_utilization -slr -file "chip_nexus_routed_utilization.rpt" }
catch { report_clocks -file "chip_nexus_clocks.rpt" }

# 2. Parse final timing summary cleanly via line-split (immune to non-greedy regexp bugs)
set timing_rpt_str ""
catch { set timing_rpt_str [report_timing_summary -no_detailed_paths -return_string] }

set wns "null"
set tns "null"
set tns_fail "null"
set whs "null"
set ths "null"
set ths_fail "null"
set wpws "null"
set tpws "null"
set tpws_fail "null"

set tlines [split $timing_rpt_str "\n"]
for {set i 0} {$i < [llength $tlines] - 2} {incr i} {
    if {[string match "*WNS(ns)*WHS(ns)*" [lindex $tlines $i]]} {
        set toks [regexp -all -inline {\S+} [lindex $tlines [expr {$i + 2}]]]
        if {[llength $toks] >= 11} {
            set wns       [lindex $toks 0]
            set tns       [lindex $toks 1]
            set tns_fail  [lindex $toks 2]
            set whs       [lindex $toks 4]
            set ths       [lindex $toks 5]
            set ths_fail  [lindex $toks 6]
            set wpws      [lindex $toks 8]
            set tpws      [lindex $toks 9]
            set tpws_fail [lindex $toks 10]
        }
        break
    }
}

# 3. Collect per-SLR utilization directly from in-memory routed netlist
set slr_json_entries [list]
set total_lut 0
set total_ff 0
set total_dsp 0
set total_bram36 0
set total_bram18 0
set total_uram 0

foreach slr [get_slrs -quiet] {
    set sname [get_property NAME $slr]
    set sidx  [get_property SLR_INDEX $slr]
    set lut    [llength [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 1 && SLR_INDEX == ${sidx} && (REF_NAME =~ LUT* || REF_NAME =~ SRL* || REF_NAME =~ RAM32* || REF_NAME =~ RAM64* || REF_NAME =~ RAM128* || REF_NAME =~ RAM256*)"]]
    set ff     [llength [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 1 && SLR_INDEX == ${sidx} && (REF_NAME =~ FD* || REF_NAME =~ LD*)"]]
    set dsp    [llength [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 1 && SLR_INDEX == ${sidx} && REF_NAME =~ DSP48*"]]
    set bram36 [llength [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 1 && SLR_INDEX == ${sidx} && (REF_NAME =~ RAMB36* || REF_NAME =~ FIFO36*)"]]
    set bram18 [llength [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 1 && SLR_INDEX == ${sidx} && (REF_NAME =~ RAMB18* || REF_NAME =~ FIFO18*)"]]
    set uram   [llength [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE == 1 && SLR_INDEX == ${sidx} && REF_NAME =~ URAM288*"]]

    set total_lut    [expr {$total_lut + $lut}]
    set total_ff     [expr {$total_ff + $ff}]
    set total_dsp    [expr {$total_dsp + $dsp}]
    set total_bram36 [expr {$total_bram36 + $bram36}]
    set total_bram18 [expr {$total_bram18 + $bram18}]
    set total_uram   [expr {$total_uram + $uram}]

    lappend slr_json_entries [format "    %s: {\"lut\": %d, \"ff\": %d, \"dsp\": %d, \"bram36\": %d, \"bram18\": %d, \"uram288\": %d}" [_json_escape $sname] $lut $ff $dsp $bram36 $bram18 $uram]
}

# 4. Collect stage wall-clock durations from runme.log files
set impl_log  "./runme.log"
set synth_log "../synth_1/runme.log"

set t_synth     [_parse_elapsed_from_log $synth_log "synth_design"]
set t_opt       [_parse_elapsed_from_log $impl_log  "opt_design"]
set t_place     [_parse_elapsed_from_log $impl_log  "place_design"]
set t_physopt   [_parse_elapsed_from_log $impl_log  "phys_opt_design"]
set t_route     [_parse_elapsed_from_log $impl_log  "route_design"]

# 5. Detect DDR4 subsystem / scrubber / ready-gate / ctrl ID bridge & incremental reuse
set has_ddr4_bd         [expr {[llength [get_cells -quiet -hierarchical -filter {NAME =~ *u_ddr4_subsys*/*u_ddr4_mem_intfc*}]] > 0 ? "true" : "false"}]
set has_scrubber        [expr {[llength [get_cells -quiet -hierarchical -filter {NAME =~ *u_ddr_ecc_scrubber*}]] > 0 ? "true" : "false"}]
set has_ready_gate      [expr {[llength [get_cells -quiet -hierarchical -filter {NAME =~ *u_ddr_ready_gate*}]] > 0 ? "true" : "false"}]
set has_ddr_ctrl_bridge [expr {[llength [get_cells -quiet -hierarchical -filter {NAME =~ *u_ddr_ctrl_axi_id_bridge*}]] > 0 ? "true" : "false"}]
set has_dbg_hub         [expr {[llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ xsdbm* || NAME =~ *dbg_hub*}]] > 0 ? "true" : "false"}]

set cell_reuse_pct "null"
set net_reuse_pct  "null"
if {[file exists "./chip_nexus_incremental_reuse.rpt"]} {
    set rfp [open "./chip_nexus_incremental_reuse.rpt" r]
    set rdata [read $rfp]
    close $rfp
    # Vivado 2024.2 table format: "| Cells | 98.98 | 94.39 | 92.73 |" (final column = final reuse %)
    if {[regexp {\|\s*Cells\s*\|\s*[0-9.]+\s*\|\s*[0-9.]+\s*\|\s*([0-9.]+)\s*\|} $rdata _ cp]} {
        set cell_reuse_pct $cp
    } elseif {[regexp {Cell Reuse\s*\|\s*([0-9.]+)%} $rdata _ cp]} {
        set cell_reuse_pct $cp
    }
    if {[regexp {\|\s*Nets\s*\|\s*[0-9.]+\s*\|\s*[0-9.]+\s*\|\s*([0-9.]+)\s*\|} $rdata _ np]} {
        set net_reuse_pct $np
    } elseif {[regexp {Net Reuse\s*\|\s*([0-9.]+)%} $rdata _ np]} {
        set net_reuse_pct $np
    }
}

set ts_iso [clock format [clock seconds] -format {%Y-%m-%dT%H:%M:%SZ} -gmt 1]

# 6. Write build_telemetry.json
set out_path "./build_telemetry.json"
set fout [open $out_path "w"]
puts $fout "{"
puts $fout "  \"timestamp_utc\": [_json_escape $ts_iso],"
puts $fout "  \"part\": [_json_escape [get_property PART [current_design]]],"
puts $fout "  \"top\": [_json_escape [get_property TOP [current_design]]],"
puts $fout "  \"build_profile\": [_json_escape $build_profile],"
puts $fout "  \"incremental_dcp\": [_json_escape $incremental_dcp],"
puts $fout "  \"incremental_reuse\": {"
puts $fout "    \"cell_reuse_pct\": [_json_num_or_null $cell_reuse_pct],"
puts $fout "    \"net_reuse_pct\": [_json_num_or_null $net_reuse_pct]"
puts $fout "  },"
puts $fout "  \"ddr4_features\": {"
puts $fout "    \"managed_bd\": ${has_ddr4_bd},"
puts $fout "    \"ecc_scrubber\": ${has_scrubber},"
puts $fout "    \"ready_gate\": ${has_ready_gate},"
puts $fout "    \"ddr_ctrl_id_bridge\": ${has_ddr_ctrl_bridge},"
puts $fout "    \"dbg_hub_present\": ${has_dbg_hub}"
puts $fout "  },"
puts $fout "  \"timing_ns\": {"
puts $fout "    \"wns\": [_json_num_or_null $wns],"
puts $fout "    \"tns\": [_json_num_or_null $tns],"
puts $fout "    \"tns_failing_endpoints\": [_json_num_or_null $tns_fail],"
puts $fout "    \"whs\": [_json_num_or_null $whs],"
puts $fout "    \"ths\": [_json_num_or_null $ths],"
puts $fout "    \"ths_failing_endpoints\": [_json_num_or_null $ths_fail],"
puts $fout "    \"wpws\": [_json_num_or_null $wpws],"
puts $fout "    \"tpws\": [_json_num_or_null $tpws],"
puts $fout "    \"tpws_failing_endpoints\": [_json_num_or_null $tpws_fail]"
puts $fout "  },"
puts $fout "  \"stage_durations_sec\": {"
puts $fout "    \"synth_design\": [_json_num_or_null $t_synth],"
puts $fout "    \"opt_design\": [_json_num_or_null $t_opt],"
puts $fout "    \"place_design\": [_json_num_or_null $t_place],"
puts $fout "    \"phys_opt_design\": [_json_num_or_null $t_physopt],"
puts $fout "    \"route_design\": [_json_num_or_null $t_route]"
puts $fout "  },"
puts $fout "  \"total_utilization\": {"
puts $fout "    \"lut\": ${total_lut},"
puts $fout "    \"ff\": ${total_ff},"
puts $fout "    \"dsp\": ${total_dsp},"
puts $fout "    \"bram36\": ${total_bram36},"
puts $fout "    \"bram18\": ${total_bram18},"
puts $fout "    \"uram288\": ${total_uram}"
puts $fout "  },"
puts $fout "  \"slr_utilization\": {"
puts $fout [join $slr_json_entries ",\n"]
puts $fout "  }"
puts $fout "}"
close $fout

puts "INFO: \[Telemetry\] Wrote ${out_path} (profile=${build_profile}, WNS=${wns} ns, WHS=${whs} ns, LUT=${total_lut}, FF=${total_ff}, URAM=${total_uram}, DSP=${total_dsp})"
puts "======================================================================"
