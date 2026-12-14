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

// Unit testbench harness exercising ddr4_ecc_scrubber, ddr4_ready_gate,
// clk_table (DDR_STATUS / DDR_WINDOW_CTRL), and RV32 16 GiB bank address mux.
module ddr4_ecc_scrubber_tb (
    input logic clk_i,
    input logic rst_ni,

    // MIG calibration status stimulus
    input logic calib_done_i,

    // Simplified TL-UL interface to clk_table
    input  logic        tl_a_valid_i,
    output logic        tl_a_ready_o,
    input  logic [ 2:0] tl_a_opcode_i,
    input  logic [31:0] tl_a_address_i,
    input  logic [ 3:0] tl_a_mask_i,
    input  logic [31:0] tl_a_data_i,
    output logic        tl_d_valid_o,
    input  logic        tl_d_ready_i,
    output logic [31:0] tl_d_data_o,

    // Scrubber status observation
    output logic       scrub_busy_o,
    output logic       scrub_done_o,
    output logic       scrub_err_o,
    output logic [2:0] ddr_bank_o,
    output logic       ddr_gate_slverr_o,

    // Scrubber AXI4 Master (observed by C++ slave model)
    output logic         scrub_awvalid_o,
    input  logic         scrub_awready_i,
    output logic [ 33:0] scrub_awaddr_o,
    output logic [  7:0] scrub_awlen_o,
    output logic [  2:0] scrub_awsize_o,
    output logic         scrub_wvalid_o,
    input  logic         scrub_wready_i,
    output logic [511:0] scrub_wdata_o,
    output logic [ 63:0] scrub_wstrb_o,
    output logic         scrub_wlast_o,
    input  logic         scrub_bvalid_i,
    output logic         scrub_bready_o,
    input  logic [  1:0] scrub_bresp_i,

    // SoC-side AXI4 Slave into ddr4_ready_gate (32-bit RV32 address + 512-bit data)
    input  logic         soc_awvalid_i,
    output logic         soc_awready_o,
    input  logic [  3:0] soc_awid_i,
    input  logic [ 31:0] soc_awaddr_i,
    input  logic [  7:0] soc_awlen_i,
    input  logic         soc_wvalid_i,
    output logic         soc_wready_o,
    input  logic [511:0] soc_wdata_i,
    input  logic [ 63:0] soc_wstrb_i,
    input  logic         soc_wlast_i,
    output logic         soc_bvalid_o,
    input  logic         soc_bready_i,
    output logic [  3:0] soc_bid_o,
    output logic [  1:0] soc_bresp_o,

    input  logic         soc_arvalid_i,
    output logic         soc_arready_o,
    input  logic [  3:0] soc_arid_i,
    input  logic [ 31:0] soc_araddr_i,
    input  logic [  7:0] soc_arlen_i,
    output logic         soc_rvalid_o,
    input  logic         soc_rready_i,
    output logic [  3:0] soc_rid_o,
    output logic [511:0] soc_rdata_o,
    output logic [  1:0] soc_rresp_o,
    output logic         soc_rlast_o,

    // Downstream MIG-side AXI4 Master out of ddr4_ready_gate (34-bit PA + 512-bit data)
    output logic         mig_awvalid_o,
    input  logic         mig_awready_i,
    output logic [  3:0] mig_awid_o,
    output logic [ 33:0] mig_awaddr_o,
    output logic [  7:0] mig_awlen_o,
    output logic         mig_wvalid_o,
    input  logic         mig_wready_i,
    output logic [511:0] mig_wdata_o,
    output logic [ 63:0] mig_wstrb_o,
    output logic         mig_wlast_o,
    input  logic         mig_bvalid_i,
    output logic         mig_bready_o,
    input  logic [  3:0] mig_bid_i,
    input  logic [  1:0] mig_bresp_i,

    output logic         mig_arvalid_o,
    input  logic         mig_arready_i,
    output logic [  3:0] mig_arid_o,
    output logic [ 33:0] mig_araddr_o,
    output logic [  7:0] mig_arlen_o,
    input  logic         mig_rvalid_i,
    output logic         mig_rready_o,
    input  logic [  3:0] mig_rid_i,
    input  logic [511:0] mig_rdata_i,
    input  logic [  1:0] mig_rresp_i,
    input  logic         mig_rlast_i
);

  import tlul_pkg::*;
  import coralnpu_tlul_pkg_32::*;

  coralnpu_tlul_pkg_32::tl_h2d_t tl_h2d;
  coralnpu_tlul_pkg_32::tl_d2h_t tl_d2h;

  always_comb begin
    tl_h2d           = '0;
    tl_h2d.a_valid   = tl_a_valid_i;
    tl_h2d.a_opcode  = tl_a_op_e'(tl_a_opcode_i);
    tl_h2d.a_size    = 2'd2;
    tl_h2d.a_address = tl_a_address_i;
    tl_h2d.a_mask    = tl_a_mask_i;
    tl_h2d.a_data    = tl_a_data_i;
    tl_h2d.d_ready   = tl_d_ready_i;
  end

  assign tl_a_ready_o = tl_d2h.a_ready;
  assign tl_d_valid_o = tl_d2h.d_valid;
  assign tl_d_data_o  = tl_d2h.d_data;

  clk_table #(
      .MainFreqMhz      (50),
      .IspFreqMhz       (10),
      .SpimFreqMhz      (100),
      .DdrDataWidthBytes(64),
      .DdrAddrBits      (34)
  ) u_clk_table (
      .clk_i            (clk_i),
      .rst_ni           (rst_ni),
      .tl_i             (tl_h2d),
      .tl_o             (tl_d2h),
      .intg_error_o     (),
      .ddr_calib_done_i (calib_done_i),
      .ddr_scrub_busy_i (scrub_busy_o),
      .ddr_scrub_done_i (scrub_done_o),
      .ddr_scrub_err_i  (scrub_err_o),
      .ddr_bank_o       (ddr_bank_o),
      .ddr_gate_slverr_o(ddr_gate_slverr_o)
  );

  // Small 16 KiB (8 x 2 KiB bursts) sweep for fast unit simulation
  ddr4_ecc_scrubber #(
      .ADDR_W     (34),
      .DATA_W     (512),
      .ID_W       (1),
      .BASE_ADDR  (64'h0000_0000_0000_0000),
      .SCRUB_BYTES(64'h0000_0000_0000_4000),
      .BURST_BEATS(32),
      .MAX_OUTST  (8)
  ) u_scrubber (
      .clk          (clk_i),
      .rst_n        (rst_ni),
      .calib_done_i (calib_done_i),
      .scrub_busy_o (scrub_busy_o),
      .scrub_done_o (scrub_done_o),
      .scrub_err_o  (scrub_err_o),
      .m_axi_awvalid(scrub_awvalid_o),
      .m_axi_awready(scrub_awready_i),
      .m_axi_awid   (),
      .m_axi_awaddr (scrub_awaddr_o),
      .m_axi_awlen  (scrub_awlen_o),
      .m_axi_awsize (scrub_awsize_o),
      .m_axi_awburst(),
      .m_axi_awlock (),
      .m_axi_awcache(),
      .m_axi_awprot (),
      .m_axi_awqos  (),
      .m_axi_wvalid (scrub_wvalid_o),
      .m_axi_wready (scrub_wready_i),
      .m_axi_wdata  (scrub_wdata_o),
      .m_axi_wstrb  (scrub_wstrb_o),
      .m_axi_wlast  (scrub_wlast_o),
      .m_axi_bvalid (scrub_bvalid_i),
      .m_axi_bready (scrub_bready_o),
      .m_axi_bid    (1'b0),
      .m_axi_bresp  (scrub_bresp_i),
      .m_axi_arvalid(),
      .m_axi_arready(1'b0),
      .m_axi_arid   (),
      .m_axi_araddr (),
      .m_axi_arlen  (),
      .m_axi_arsize (),
      .m_axi_arburst(),
      .m_axi_arlock (),
      .m_axi_arcache(),
      .m_axi_arprot (),
      .m_axi_arqos  (),
      .m_axi_rvalid (1'b0),
      .m_axi_rready (),
      .m_axi_rid    (1'b0),
      .m_axi_rdata  (512'b0),
      .m_axi_rresp  (2'b0),
      .m_axi_rlast  (1'b0)
  );

  // RV32 windowed 16 GiB physical address formation
  wire [33:0] soc_awaddr_pa = {ddr_bank_o, soc_awaddr_i[30:0]};
  wire [33:0] soc_araddr_pa = {ddr_bank_o, soc_araddr_i[30:0]};
  wire        ddr_ready = calib_done_i && scrub_done_o;

  ddr4_ready_gate #(
      .ADDR_W(34),
      .DATA_W(512),
      .ID_W  (4)
  ) u_ready_gate (
      .clk          (clk_i),
      .rst_n        (rst_ni),
      .ddr_ready_i  (ddr_ready),
      .slverr_mode_i(ddr_gate_slverr_o),

      .s_axi_awvalid(soc_awvalid_i),
      .s_axi_awready(soc_awready_o),
      .s_axi_awid   (soc_awid_i),
      .s_axi_awaddr (soc_awaddr_pa),
      .s_axi_awlen  (soc_awlen_i),
      .s_axi_awsize (3'd6),
      .s_axi_awburst(2'b01),
      .s_axi_awlock (1'b0),
      .s_axi_awcache(4'b0),
      .s_axi_awprot (3'b0),
      .s_axi_awqos  (4'b0),
      .s_axi_wvalid (soc_wvalid_i),
      .s_axi_wready (soc_wready_o),
      .s_axi_wdata  (soc_wdata_i),
      .s_axi_wstrb  (soc_wstrb_i),
      .s_axi_wlast  (soc_wlast_i),
      .s_axi_bvalid (soc_bvalid_o),
      .s_axi_bready (soc_bready_i),
      .s_axi_bid    (soc_bid_o),
      .s_axi_bresp  (soc_bresp_o),
      .s_axi_arvalid(soc_arvalid_i),
      .s_axi_arready(soc_arready_o),
      .s_axi_arid   (soc_arid_i),
      .s_axi_araddr (soc_araddr_pa),
      .s_axi_arlen  (soc_arlen_i),
      .s_axi_arsize (3'd6),
      .s_axi_arburst(2'b01),
      .s_axi_arlock (1'b0),
      .s_axi_arcache(4'b0),
      .s_axi_arprot (3'b0),
      .s_axi_arqos  (4'b0),
      .s_axi_rvalid (soc_rvalid_o),
      .s_axi_rready (soc_rready_i),
      .s_axi_rid    (soc_rid_o),
      .s_axi_rdata  (soc_rdata_o),
      .s_axi_rresp  (soc_rresp_o),
      .s_axi_rlast  (soc_rlast_o),

      .m_axi_awvalid(mig_awvalid_o),
      .m_axi_awready(mig_awready_i),
      .m_axi_awid   (mig_awid_o),
      .m_axi_awaddr (mig_awaddr_o),
      .m_axi_awlen  (mig_awlen_o),
      .m_axi_awsize (),
      .m_axi_awburst(),
      .m_axi_awlock (),
      .m_axi_awcache(),
      .m_axi_awprot (),
      .m_axi_awqos  (),
      .m_axi_wvalid (mig_wvalid_o),
      .m_axi_wready (mig_wready_i),
      .m_axi_wdata  (mig_wdata_o),
      .m_axi_wstrb  (mig_wstrb_o),
      .m_axi_wlast  (mig_wlast_o),
      .m_axi_bvalid (mig_bvalid_i),
      .m_axi_bready (mig_bready_o),
      .m_axi_bid    (mig_bid_i),
      .m_axi_bresp  (mig_bresp_i),
      .m_axi_arvalid(mig_arvalid_o),
      .m_axi_arready(mig_arready_i),
      .m_axi_arid   (mig_arid_o),
      .m_axi_araddr (mig_araddr_o),
      .m_axi_arlen  (mig_arlen_o),
      .m_axi_arsize (),
      .m_axi_arburst(),
      .m_axi_arlock (),
      .m_axi_arcache(),
      .m_axi_arprot (),
      .m_axi_arqos  (),
      .m_axi_rvalid (mig_rvalid_i),
      .m_axi_rready (mig_rready_o),
      .m_axi_rid    (mig_rid_i),
      .m_axi_rdata  (mig_rdata_i),
      .m_axi_rresp  (mig_rresp_i),
      .m_axi_rlast  (mig_rlast_i)
  );
endmodule
