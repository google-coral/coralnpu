// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//      http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Drop-in stub matching the Vivado-generated ddr4_subsys_wrapper interface
// (512-bit S_AXI_MEM + 512-bit S_AXI_SCRUB + 32-bit S_AXI_CTRL) for public
// builds without internal/ or fast stub-only builds (--//fpga:ddr4_stub=true).
module ddr4_subsys_wrapper (
    output        C0_DDR4_act_n,
    output [16:0] C0_DDR4_adr,
    output [ 1:0] C0_DDR4_ba,
    output [ 1:0] C0_DDR4_bg,
    output [ 0:0] C0_DDR4_ck_c,
    output [ 0:0] C0_DDR4_ck_t,
    output [ 1:0] C0_DDR4_cke,
    output [ 1:0] C0_DDR4_cs_n,
    inout  [71:0] C0_DDR4_dq,
    inout  [17:0] C0_DDR4_dqs_c,
    inout  [17:0] C0_DDR4_dqs_t,
    output [ 1:0] C0_DDR4_odt,
    output        C0_DDR4_par,
    output        C0_DDR4_reset_n,
    input         C0_SYS_CLK_clk_n,
    input         C0_SYS_CLK_clk_p,

    input  [31:0] S_AXI_CTRL_araddr,
    output        S_AXI_CTRL_arready,
    input         S_AXI_CTRL_arvalid,
    input  [31:0] S_AXI_CTRL_awaddr,
    output        S_AXI_CTRL_awready,
    input         S_AXI_CTRL_awvalid,
    input         S_AXI_CTRL_bready,
    output [ 1:0] S_AXI_CTRL_bresp,
    output        S_AXI_CTRL_bvalid,
    output [31:0] S_AXI_CTRL_rdata,
    input         S_AXI_CTRL_rready,
    output [ 1:0] S_AXI_CTRL_rresp,
    output        S_AXI_CTRL_rvalid,
    input  [31:0] S_AXI_CTRL_wdata,
    output        S_AXI_CTRL_wready,
    input         S_AXI_CTRL_wvalid,

    input  [ 33:0] S_AXI_MEM_araddr,
    input  [  1:0] S_AXI_MEM_arburst,
    input  [  3:0] S_AXI_MEM_arcache,
    input  [  3:0] S_AXI_MEM_arid,
    input  [  7:0] S_AXI_MEM_arlen,
    input  [  0:0] S_AXI_MEM_arlock,
    input  [  2:0] S_AXI_MEM_arprot,
    input  [  3:0] S_AXI_MEM_arqos,
    output         S_AXI_MEM_arready,
    input  [  2:0] S_AXI_MEM_arsize,
    input          S_AXI_MEM_arvalid,
    input  [ 33:0] S_AXI_MEM_awaddr,
    input  [  1:0] S_AXI_MEM_awburst,
    input  [  3:0] S_AXI_MEM_awcache,
    input  [  3:0] S_AXI_MEM_awid,
    input  [  7:0] S_AXI_MEM_awlen,
    input  [  0:0] S_AXI_MEM_awlock,
    input  [  2:0] S_AXI_MEM_awprot,
    input  [  3:0] S_AXI_MEM_awqos,
    output         S_AXI_MEM_awready,
    input  [  2:0] S_AXI_MEM_awsize,
    input          S_AXI_MEM_awvalid,
    output [  3:0] S_AXI_MEM_bid,
    input          S_AXI_MEM_bready,
    output [  1:0] S_AXI_MEM_bresp,
    output         S_AXI_MEM_bvalid,
    output [511:0] S_AXI_MEM_rdata,
    output [  3:0] S_AXI_MEM_rid,
    output         S_AXI_MEM_rlast,
    input          S_AXI_MEM_rready,
    output [  1:0] S_AXI_MEM_rresp,
    output         S_AXI_MEM_rvalid,
    input  [511:0] S_AXI_MEM_wdata,
    input          S_AXI_MEM_wlast,
    output         S_AXI_MEM_wready,
    input  [ 63:0] S_AXI_MEM_wstrb,
    input          S_AXI_MEM_wvalid,

    input  [ 33:0] S_AXI_SCRUB_araddr,
    input  [  1:0] S_AXI_SCRUB_arburst,
    input  [  3:0] S_AXI_SCRUB_arcache,
    input  [  0:0] S_AXI_SCRUB_arid,
    input  [  7:0] S_AXI_SCRUB_arlen,
    input  [  0:0] S_AXI_SCRUB_arlock,
    input  [  2:0] S_AXI_SCRUB_arprot,
    input  [  3:0] S_AXI_SCRUB_arqos,
    output         S_AXI_SCRUB_arready,
    input  [  2:0] S_AXI_SCRUB_arsize,
    input          S_AXI_SCRUB_arvalid,
    input  [ 33:0] S_AXI_SCRUB_awaddr,
    input  [  1:0] S_AXI_SCRUB_awburst,
    input  [  3:0] S_AXI_SCRUB_awcache,
    input  [  0:0] S_AXI_SCRUB_awid,
    input  [  7:0] S_AXI_SCRUB_awlen,
    input  [  0:0] S_AXI_SCRUB_awlock,
    input  [  2:0] S_AXI_SCRUB_awprot,
    input  [  3:0] S_AXI_SCRUB_awqos,
    output         S_AXI_SCRUB_awready,
    input  [  2:0] S_AXI_SCRUB_awsize,
    input          S_AXI_SCRUB_awvalid,
    output [  0:0] S_AXI_SCRUB_bid,
    input          S_AXI_SCRUB_bready,
    output [  1:0] S_AXI_SCRUB_bresp,
    output         S_AXI_SCRUB_bvalid,
    output [511:0] S_AXI_SCRUB_rdata,
    output [  0:0] S_AXI_SCRUB_rid,
    output         S_AXI_SCRUB_rlast,
    input          S_AXI_SCRUB_rready,
    output [  1:0] S_AXI_SCRUB_rresp,
    output         S_AXI_SCRUB_rvalid,
    input  [511:0] S_AXI_SCRUB_wdata,
    input          S_AXI_SCRUB_wlast,
    output         S_AXI_SCRUB_wready,
    input  [ 63:0] S_AXI_SCRUB_wstrb,
    input          S_AXI_SCRUB_wvalid,

    output [0:0] c0_ddr4_aresetn,
    output       c0_ddr4_interrupt,
    output       c0_ddr4_ui_clk,
    output       c0_ddr4_ui_clk_sync_rst,
    output       c0_init_calib_complete,
    input        sys_rst
);
  assign C0_DDR4_act_n           = 1'b1;
  assign C0_DDR4_adr             = 17'b0;
  assign C0_DDR4_ba              = 2'b0;
  assign C0_DDR4_bg              = 2'b0;
  assign C0_DDR4_ck_c            = 1'b0;
  assign C0_DDR4_ck_t            = 1'b0;
  assign C0_DDR4_cke             = 2'b0;
  assign C0_DDR4_cs_n            = 2'b11;
  assign C0_DDR4_odt             = 2'b0;
  assign C0_DDR4_par             = 1'b0;
  assign C0_DDR4_reset_n         = 1'b0;

  assign c0_ddr4_aresetn         = ~sys_rst;
  assign c0_ddr4_interrupt       = 1'b0;
  assign c0_ddr4_ui_clk          = 1'b0;
  assign c0_ddr4_ui_clk_sync_rst = sys_rst;
  assign c0_init_calib_complete  = 1'b0;

  assign S_AXI_CTRL_awready      = 1'b0;
  assign S_AXI_CTRL_wready       = 1'b0;
  assign S_AXI_CTRL_bresp        = 2'b0;
  assign S_AXI_CTRL_bvalid       = 1'b0;
  assign S_AXI_CTRL_arready      = 1'b0;
  assign S_AXI_CTRL_rdata        = 32'b0;
  assign S_AXI_CTRL_rresp        = 2'b0;
  assign S_AXI_CTRL_rvalid       = 1'b0;

  assign S_AXI_MEM_awready       = 1'b0;
  assign S_AXI_MEM_wready        = 1'b0;
  assign S_AXI_MEM_bid           = 4'b0;
  assign S_AXI_MEM_bresp         = 2'b0;
  assign S_AXI_MEM_bvalid        = 1'b0;
  assign S_AXI_MEM_arready       = 1'b0;
  assign S_AXI_MEM_rid           = 4'b0;
  assign S_AXI_MEM_rdata         = 512'b0;
  assign S_AXI_MEM_rresp         = 2'b0;
  assign S_AXI_MEM_rlast         = 1'b0;
  assign S_AXI_MEM_rvalid        = 1'b0;

  assign S_AXI_SCRUB_awready     = 1'b0;
  assign S_AXI_SCRUB_wready      = 1'b0;
  assign S_AXI_SCRUB_bid         = 1'b0;
  assign S_AXI_SCRUB_bresp       = 2'b0;
  assign S_AXI_SCRUB_bvalid      = 1'b0;
  assign S_AXI_SCRUB_arready     = 1'b0;
  assign S_AXI_SCRUB_rid         = 1'b0;
  assign S_AXI_SCRUB_rdata       = 512'b0;
  assign S_AXI_SCRUB_rresp       = 2'b0;
  assign S_AXI_SCRUB_rlast       = 1'b0;
  assign S_AXI_SCRUB_rvalid      = 1'b0;
endmodule
