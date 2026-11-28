# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Sourced by the HDK's build_all.tcl from build/scripts: copies the CL top files into
# src_post_encryption, where synth_cl_coralnpu.tcl reads them, and encrypts them unless the build
# runs with --no-encrypt. Same steps as encrypt.tcl in the HDK's cl_dram_hbm_dma example. The SoC
# sources are read from design/coralnpu_src as they are (cl_coralnpu_sources.tcl).

if {[llength [glob -nocomplain -dir $src_post_enc_dir *]] != 0} {
  eval file delete -force [glob $src_post_enc_dir/*]
}

file copy -force $CL_DIR/design/cl_coralnpu.sv   $src_post_enc_dir
file copy -force $CL_DIR/design/cl_id_defines.vh $src_post_enc_dir

exec chmod +w {*}[glob ${src_post_enc_dir}/*]

if {$ENCRYPT} {
  print "Encryption enabled. Encrypting HDL files and DCPs."
  encrypt -k ${HDK_SHELL_DIR}/build/scripts/vivado_keyfile.txt -lang verilog -quiet \
      [glob -nocomplain -- ${src_post_enc_dir}/*.{v,sv,vh,inc}]
} else {
  print "Encryption disabled."
}
