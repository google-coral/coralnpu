// Copyright 2025 Google LLC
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

module chip_nexus #(
    parameter MemInitFile = "",
    parameter int ClockFrequencyMhz = 50,
    parameter int IspClockFrequencyMhz = 10,
    parameter int SpimClockFrequencyMhz = 100,
    parameter int EnableAutoboot = 0,
    parameter int ItcmSizeKBytes = 8,
    parameter int DtcmSizeKBytes = 32,
    parameter int AddrWidth = 32,
    parameter logic [AddrWidth-1:0] BootAddr = 0
) (
    input clk_p_i,
    input clk_n_i,
    input rst_ni,
    input spi_clk_i,
    input spi_csb_i,
    input spi_mosi_i,
    output logic spi_miso_o,
    input wide_spi_clk_i,
    input wide_spi_csb_i,
    input [15:0] wide_spi_mosi_i,
    output logic [15:0] wide_spi_miso_o,
    output logic spim_sclk_o,
    output logic spim_csb_o,
    output logic spim_mosi_o,
    input spim_miso_i,
    output logic spim_flash_sclk_o,
    output logic spim_flash_csb_o,
    output logic spim_flash_mosi_o,
    input spim_flash_miso_i,
    output logic spim_flash_rst_no,
    inout wire [3:0] gpio,
    output [1 : 0] uart_tx_o,
    input [1 : 0] uart_rx_i,
    inout wire i2c_scl,
    inout wire i2c_sda,
    output logic io_halted,
    output logic io_fault,
    output logic io_ddr_mem_axi_aw_ready,
    output logic io_ddr_mem_axi_ar_ready,
    input ISP_DVP_D0,
    input ISP_DVP_D1,
    input ISP_DVP_D2,
    input ISP_DVP_D3,
    input ISP_DVP_D4,
    input ISP_DVP_D5,
    input ISP_DVP_D6,
    input ISP_DVP_D7,
    input ISP_DVP_PCLK,
    input ISP_DVP_HSYNC,
    input ISP_DVP_VSYNC,
    input CAM_INT,  // Unused
    output logic CAM_TRIG,  // Tied low, route to GPIO or logic to use as alternative to I2C trigger
    output logic c0_ddr4_act_n,
    output logic [16:0] c0_ddr4_adr,
    output logic [1:0] c0_ddr4_ba,
    output logic [1:0] c0_ddr4_bg,
    output logic [1:0] c0_ddr4_cke,
    output logic [1:0] c0_ddr4_odt,
    output logic [1:0] c0_ddr4_cs_n,
    output logic [0:0] c0_ddr4_ck_t,
    output logic [0:0] c0_ddr4_ck_c,
    output logic c0_ddr4_reset_n,
    output logic c0_ddr4_parity,
    inout wire [71:0] c0_ddr4_dq,
    inout wire [17:0] c0_ddr4_dqs_c,
    inout wire [17:0] c0_ddr4_dqs_t,
    input logic c0_sys_clk_p,
    input logic c0_sys_clk_n,
    output logic ddr_cal_complete_o,
    output ddr_ui_clk,
    output ddr_ui_clk_sync_rst,
    input tck_i,
    input tms_i,
    input trst_ni,
    input td_i,
    output td_o
);

  logic clk;
  logic rst_n;
  logic clk_isp;
  logic clk_spim;
  logic locked;
  logic eos;
  logic mig_sys_rst;
  logic c0_init_calib_complete;
  logic c0_ddr4_ui_clk;
  logic c0_ddr4_ui_clk_sync_rst;
  logic c0_ddr4_aresetn;
  logic c0_ddr4_interrupt;

  assign ddr_ui_clk = c0_ddr4_ui_clk;
  assign ddr_ui_clk_sync_rst = c0_ddr4_ui_clk_sync_rst;
  assign ddr_cal_complete_o = c0_init_calib_complete;

  //================================================================
  //== STARTUPE3 Primitive for reliable FPGA startup
  //================================================================
  STARTUPE3 i_startupe3 (
      .EOS(eos),
      // --- Unused ports, connect to dummy wires or tie off ---
      .CFGCLK(),
      .CFGMCLK(),
      .PREQ(),
      // --- Tie off unused inputs ---
      .GSR(1'b0),
      .GTS(1'b0),
      .KEYCLEARB(1'b0),
      .PACK(1'b0),
      .USRCCLKO(1'b0),
      .USRCCLKTS(1'b0),
      .USRDONEO(1'b0),
      .USRDONETS(1'b0)
  );

  //================================================================
  //== Combined Reset Logic for DDR4 MIG
  //================================================================
  assign mig_sys_rst = (~locked) | (~eos) | (~rst_ni);

  top_pkg::uart_sideband_i_t [1 : 0] uart_sideband_i;
  top_pkg::uart_sideband_o_t [1 : 0] uart_sideband_o;

  assign uart_sideband_i[0].cio_rx = uart_rx_i[0];
  assign uart_sideband_i[1].cio_rx = uart_rx_i[1];
  assign uart_tx_o[0] = uart_sideband_o[0].cio_tx;
  assign uart_tx_o[1] = uart_sideband_o[1].cio_tx;

  wire [7:0] gpio_out;
  wire [7:0] gpio_en;
  wire [7:0] gpio_in;

  genvar i;
  generate
    for (i = 0; i < 4; i = i + 1) begin : gen_gpio_iobuf
      IOBUF i_iobuf (
          .O (gpio_in[i]),
          .IO(gpio[i]),
          .I (gpio_out[i]),
          .T (~gpio_en[i])   // T is active low enable (Tristate)
      );
    end
  endgenerate
  assign gpio_in[7:4] = 4'b0;

  logic scl_in, scl_out, scl_en;
  logic sda_in, sda_out, sda_en;

  IOBUF i_scl_iobuf (
      .O (scl_in),
      .IO(i2c_scl),
      .I (scl_out),
      .T (~scl_en)
  );
  IOBUF i_sda_iobuf (
      .O (sda_in),
      .IO(i2c_sda),
      .I (sda_out),
      .T (~sda_en)
  );

  //================================================================
  //== DDR4 Control (32-bit AXI4 -> AXI4-Lite) and Memory (512-bit AXI4) Signals
  //================================================================
  // SoC-side 32-bit AXI4 signals for DDR4 ECC control (6-bit IDs preserved
  // across the AXI4-Lite MIG boundary by u_ddr_ctrl_axi_id_bridge).
  logic                 soc_ddr_ctrl_axi_awvalid;
  logic                 soc_ddr_ctrl_axi_awready;
  logic [          5:0] soc_ddr_ctrl_axi_awid;
  logic [AddrWidth-1:0] soc_ddr_ctrl_axi_awaddr;
  logic                 soc_ddr_ctrl_axi_wvalid;
  logic                 soc_ddr_ctrl_axi_wready;
  logic [         31:0] soc_ddr_ctrl_axi_wdata;
  logic                 soc_ddr_ctrl_axi_wlast;
  logic                 soc_ddr_ctrl_axi_bvalid;
  logic                 soc_ddr_ctrl_axi_bready;
  logic [          5:0] soc_ddr_ctrl_axi_bid;
  logic [          1:0] soc_ddr_ctrl_axi_bresp;
  logic                 soc_ddr_ctrl_axi_arvalid;
  logic                 soc_ddr_ctrl_axi_arready;
  logic [          5:0] soc_ddr_ctrl_axi_arid;
  logic [AddrWidth-1:0] soc_ddr_ctrl_axi_araddr;
  logic                 soc_ddr_ctrl_axi_rvalid;
  logic                 soc_ddr_ctrl_axi_rready;
  logic [          5:0] soc_ddr_ctrl_axi_rid;
  logic [         31:0] soc_ddr_ctrl_axi_rdata;
  logic [          1:0] soc_ddr_ctrl_axi_rresp;
  logic                 soc_ddr_ctrl_axi_rlast;

  // MIG-side 32-bit AXI4-Lite signals (no ID ports on MIG C0_DDR4_S_AXI_CTRL)
  logic                 c0_ddr4_s_axi_ctrl_awvalid;
  logic                 c0_ddr4_s_axi_ctrl_awready;
  logic [         31:0] c0_ddr4_s_axi_ctrl_awaddr;
  logic                 c0_ddr4_s_axi_ctrl_wvalid;
  logic                 c0_ddr4_s_axi_ctrl_wready;
  logic [         31:0] c0_ddr4_s_axi_ctrl_wdata;
  logic                 c0_ddr4_s_axi_ctrl_bvalid;
  logic                 c0_ddr4_s_axi_ctrl_bready;
  logic [          1:0] c0_ddr4_s_axi_ctrl_bresp;
  logic                 c0_ddr4_s_axi_ctrl_arvalid;
  logic                 c0_ddr4_s_axi_ctrl_arready;
  logic [         31:0] c0_ddr4_s_axi_ctrl_araddr;
  logic                 c0_ddr4_s_axi_ctrl_rvalid;
  logic                 c0_ddr4_s_axi_ctrl_rready;
  logic [         31:0] c0_ddr4_s_axi_ctrl_rdata;
  logic [          1:0] c0_ddr4_s_axi_ctrl_rresp;

  // SoC-side native 512-bit DDR4 AXI4 signals (declared before i_coralnpu_soc
  // to avoid implicit single-bit wire declarations).
  logic [AddrWidth-1:0] soc_ddr_mem_axi_aw_bits_addr;
  logic [AddrWidth-1:0] soc_ddr_mem_axi_ar_bits_addr;
  logic [          0:0] soc_ddr_mem_axi_aw_bits_id;
  logic [          0:0] soc_ddr_mem_axi_b_bits_id;
  logic [          0:0] soc_ddr_mem_axi_ar_bits_id;
  logic [          0:0] soc_ddr_mem_axi_r_bits_id;

  logic [         33:0] soc_axi_awaddr;
  logic [          3:0] soc_axi_awid;
  logic [          7:0] soc_axi_awlen;
  logic [          2:0] soc_axi_awsize;
  logic [          1:0] soc_axi_awburst;
  logic [          0:0] soc_axi_awlock;
  logic [          3:0] soc_axi_awcache;
  logic [          2:0] soc_axi_awprot;
  logic [          3:0] soc_axi_awqos;
  logic                 soc_axi_awvalid;
  logic                 soc_axi_awready;

  logic [        511:0] soc_axi_wdata;
  logic [         63:0] soc_axi_wstrb;
  logic                 soc_axi_wlast;
  logic                 soc_axi_wvalid;
  logic                 soc_axi_wready;

  logic [          3:0] soc_axi_bid;
  logic [          1:0] soc_axi_bresp;
  logic                 soc_axi_bvalid;
  logic                 soc_axi_bready;

  logic [         33:0] soc_axi_araddr;
  logic [          3:0] soc_axi_arid;
  logic [          7:0] soc_axi_arlen;
  logic [          2:0] soc_axi_arsize;
  logic [          1:0] soc_axi_arburst;
  logic [          0:0] soc_axi_arlock;
  logic [          3:0] soc_axi_arcache;
  logic [          2:0] soc_axi_arprot;
  logic [          3:0] soc_axi_arqos;
  logic                 soc_axi_arvalid;
  logic                 soc_axi_arready;

  logic [          3:0] soc_axi_rid;
  logic [        511:0] soc_axi_rdata;
  logic [          1:0] soc_axi_rresp;
  logic                 soc_axi_rlast;
  logic                 soc_axi_rvalid;
  logic                 soc_axi_rready;

  // Hardware 16 GiB ECC scrubber & ready-gate sideband signals
  logic                 ddr_scrub_busy;
  logic                 ddr_scrub_done;
  logic                 ddr_scrub_err;
  logic                 ddr_ready;
  logic [          2:0] ddr_bank_main;
  logic                 ddr_gate_slverr_main;

  // 2-FF synchronizers for static DDR window/gate controls (clk -> c0_ddr4_ui_clk)
  (* ASYNC_REG = "TRUE" *)logic [          2:0] ddr_bank_s0_q;
  (* ASYNC_REG = "TRUE" *)logic [          2:0] ddr_bank_s1_q;
  (* ASYNC_REG = "TRUE" *)logic                 ddr_gate_slverr_s0_q;
  (* ASYNC_REG = "TRUE" *)logic                 ddr_gate_slverr_s1_q;

  always_ff @(posedge c0_ddr4_ui_clk or negedge c0_ddr4_aresetn) begin
    if (!c0_ddr4_aresetn) begin
      ddr_bank_s0_q        <= 3'd1;
      ddr_bank_s1_q        <= 3'd1;
      ddr_gate_slverr_s0_q <= 1'b1;
      ddr_gate_slverr_s1_q <= 1'b1;
    end else begin
      ddr_bank_s0_q        <= ddr_bank_main;
      ddr_bank_s1_q        <= ddr_bank_s0_q;
      ddr_gate_slverr_s0_q <= ddr_gate_slverr_main;
      ddr_gate_slverr_s1_q <= ddr_gate_slverr_s0_q;
    end
  end

  assign ddr_ready = c0_init_calib_complete && ddr_scrub_done;

  // Scrubber AXI4 wires (512-bit, 34-bit addr, 1-bit ID -> u_ddr4_subsys/S_AXI_SCRUB)
  logic         scrub_axi_awvalid;
  logic         scrub_axi_awready;
  logic [  0:0] scrub_axi_awid;
  logic [ 33:0] scrub_axi_awaddr;
  logic [  7:0] scrub_axi_awlen;
  logic [  2:0] scrub_axi_awsize;
  logic [  1:0] scrub_axi_awburst;
  logic [  0:0] scrub_axi_awlock;
  logic [  3:0] scrub_axi_awcache;
  logic [  2:0] scrub_axi_awprot;
  logic [  3:0] scrub_axi_awqos;
  logic         scrub_axi_wvalid;
  logic         scrub_axi_wready;
  logic [511:0] scrub_axi_wdata;
  logic [ 63:0] scrub_axi_wstrb;
  logic         scrub_axi_wlast;
  logic         scrub_axi_bvalid;
  logic         scrub_axi_bready;
  logic [  0:0] scrub_axi_bid;
  logic [  1:0] scrub_axi_bresp;
  logic         scrub_axi_arvalid;
  logic         scrub_axi_arready;
  logic [  0:0] scrub_axi_arid;
  logic [ 33:0] scrub_axi_araddr;
  logic [  7:0] scrub_axi_arlen;
  logic [  2:0] scrub_axi_arsize;
  logic [  1:0] scrub_axi_arburst;
  logic [  0:0] scrub_axi_arlock;
  logic [  3:0] scrub_axi_arcache;
  logic [  2:0] scrub_axi_arprot;
  logic [  3:0] scrub_axi_arqos;
  logic         scrub_axi_rvalid;
  logic         scrub_axi_rready;
  logic [  0:0] scrub_axi_rid;
  logic [511:0] scrub_axi_rdata;
  logic [  1:0] scrub_axi_rresp;
  logic         scrub_axi_rlast;

  // Reg-slice -> ready-gate intermediate AXI4 signals (512-bit, 34-bit addr, 4-bit ID)
  logic [  3:0] slice_axi_awid;
  logic [ 33:0] slice_axi_awaddr;
  logic [  7:0] slice_axi_awlen;
  logic [  2:0] slice_axi_awsize;
  logic [  1:0] slice_axi_awburst;
  logic [  0:0] slice_axi_awlock;
  logic [  3:0] slice_axi_awcache;
  logic [  2:0] slice_axi_awprot;
  logic [  3:0] slice_axi_awqos;
  logic         slice_axi_awvalid;
  logic         slice_axi_awready;
  logic [511:0] slice_axi_wdata;
  logic [ 63:0] slice_axi_wstrb;
  logic         slice_axi_wlast;
  logic         slice_axi_wvalid;
  logic         slice_axi_wready;
  logic         slice_axi_bready;
  logic [  3:0] slice_axi_bid;
  logic [  1:0] slice_axi_bresp;
  logic         slice_axi_bvalid;
  logic [  3:0] slice_axi_arid;
  logic [ 33:0] slice_axi_araddr;
  logic [  7:0] slice_axi_arlen;
  logic [  2:0] slice_axi_arsize;
  logic [  1:0] slice_axi_arburst;
  logic [  0:0] slice_axi_arlock;
  logic [  3:0] slice_axi_arcache;
  logic [  2:0] slice_axi_arprot;
  logic [  3:0] slice_axi_arqos;
  logic         slice_axi_arvalid;
  logic         slice_axi_arready;
  logic         slice_axi_rready;
  logic [  3:0] slice_axi_rid;
  logic [511:0] slice_axi_rdata;
  logic [  1:0] slice_axi_rresp;
  logic         slice_axi_rlast;
  logic         slice_axi_rvalid;

  // DDR4 subsystem S_AXI_MEM (512-bit, 34-bit addr, 4-bit ID)
  logic [  3:0] ddr4_s_axi_awid;
  logic [ 33:0] ddr4_s_axi_awaddr;
  logic [  7:0] ddr4_s_axi_awlen;
  logic [  2:0] ddr4_s_axi_awsize;
  logic [  1:0] ddr4_s_axi_awburst;
  logic [  0:0] ddr4_s_axi_awlock;
  logic [  3:0] ddr4_s_axi_awcache;
  logic [  2:0] ddr4_s_axi_awprot;
  logic [  3:0] ddr4_s_axi_awqos;
  logic         ddr4_s_axi_awvalid;
  logic         ddr4_s_axi_awready;
  logic [511:0] ddr4_s_axi_wdata;
  logic [ 63:0] ddr4_s_axi_wstrb;
  logic         ddr4_s_axi_wlast;
  logic         ddr4_s_axi_wvalid;
  logic         ddr4_s_axi_wready;
  logic         ddr4_s_axi_bready;
  logic [  3:0] ddr4_s_axi_bid;
  logic [  1:0] ddr4_s_axi_bresp;
  logic         ddr4_s_axi_bvalid;
  logic [  3:0] ddr4_s_axi_arid;
  logic [ 33:0] ddr4_s_axi_araddr;
  logic [  7:0] ddr4_s_axi_arlen;
  logic [  2:0] ddr4_s_axi_arsize;
  logic [  1:0] ddr4_s_axi_arburst;
  logic [  0:0] ddr4_s_axi_arlock;
  logic [  3:0] ddr4_s_axi_arcache;
  logic [  2:0] ddr4_s_axi_arprot;
  logic [  3:0] ddr4_s_axi_arqos;
  logic         ddr4_s_axi_arvalid;
  logic         ddr4_s_axi_arready;
  logic         ddr4_s_axi_rready;
  logic [  3:0] ddr4_s_axi_rid;
  logic [511:0] ddr4_s_axi_rdata;
  logic [  1:0] ddr4_s_axi_rresp;
  logic         ddr4_s_axi_rlast;
  logic         ddr4_s_axi_rvalid;

  assign io_ddr_mem_axi_aw_ready = ddr4_s_axi_awready;
  assign io_ddr_mem_axi_ar_ready = ddr4_s_axi_arready;

  // Adapt 1-bit SoC AXI ID to 4-bit S_AXI_MEM ID cleanly.
  assign soc_axi_awid = {3'b0, soc_ddr_mem_axi_aw_bits_id};
  assign soc_axi_arid = {3'b0, soc_ddr_mem_axi_ar_bits_id};
  assign soc_ddr_mem_axi_b_bits_id = soc_axi_bid[0];
  assign soc_ddr_mem_axi_r_bits_id = soc_axi_rid[0];

  // Open full 16 GiB (34-bit) DDR4 physical address space:
  //   - RV64 (AddrWidth >= 34): linear 34-bit pass-through (zero banking)
  //   - RV32 (AddrWidth < 34): 8 x 2 GiB banks selected via DDR_WINDOW_CTRL[2:0]
  //     (resets to bank 1 so 0x8000_0000..0xFFFF_FFFF maps to 0x0_8000_0000..0x0_FFFF_FFFF)
  generate
    if (AddrWidth >= 34) begin : gen_linear_16gb_addr
      assign soc_axi_awaddr = soc_ddr_mem_axi_aw_bits_addr[33:0];
      assign soc_axi_araddr = soc_ddr_mem_axi_ar_bits_addr[33:0];
    end else begin : gen_windowed_16gb_addr
      assign soc_axi_awaddr = {ddr_bank_s1_q[2:0], soc_ddr_mem_axi_aw_bits_addr[30:0]};
      assign soc_axi_araddr = {ddr_bank_s1_q[2:0], soc_ddr_mem_axi_ar_bits_addr[30:0]};
    end
  endgenerate

  //================================================================
  //== Full 16 GiB Hardware DDR4 ECC Zeroing Scrubber (~2s @ 195.3 MHz)
  //================================================================
  ddr4_ecc_scrubber #(
      .ADDR_W     (34),
      .DATA_W     (512),
      .ID_W       (1),
      .BASE_ADDR  (64'h0000_0000_0000_0000),
      .SCRUB_BYTES(64'h0000_0004_0000_0000),
      .BURST_BEATS(32),
      .MAX_OUTST  (8)
  ) u_ddr_ecc_scrubber (
      .clk          (c0_ddr4_ui_clk),
      .rst_n        (c0_ddr4_aresetn),
      .calib_done_i (c0_init_calib_complete),
      .scrub_busy_o (ddr_scrub_busy),
      .scrub_done_o (ddr_scrub_done),
      .scrub_err_o  (ddr_scrub_err),
      .m_axi_awvalid(scrub_axi_awvalid),
      .m_axi_awready(scrub_axi_awready),
      .m_axi_awid   (scrub_axi_awid),
      .m_axi_awaddr (scrub_axi_awaddr),
      .m_axi_awlen  (scrub_axi_awlen),
      .m_axi_awsize (scrub_axi_awsize),
      .m_axi_awburst(scrub_axi_awburst),
      .m_axi_awlock (scrub_axi_awlock),
      .m_axi_awcache(scrub_axi_awcache),
      .m_axi_awprot (scrub_axi_awprot),
      .m_axi_awqos  (scrub_axi_awqos),
      .m_axi_wvalid (scrub_axi_wvalid),
      .m_axi_wready (scrub_axi_wready),
      .m_axi_wdata  (scrub_axi_wdata),
      .m_axi_wstrb  (scrub_axi_wstrb),
      .m_axi_wlast  (scrub_axi_wlast),
      .m_axi_bvalid (scrub_axi_bvalid),
      .m_axi_bready (scrub_axi_bready),
      .m_axi_bid    (scrub_axi_bid),
      .m_axi_bresp  (scrub_axi_bresp),
      .m_axi_arvalid(scrub_axi_arvalid),
      .m_axi_arready(scrub_axi_arready),
      .m_axi_arid   (scrub_axi_arid),
      .m_axi_araddr (scrub_axi_araddr),
      .m_axi_arlen  (scrub_axi_arlen),
      .m_axi_arsize (scrub_axi_arsize),
      .m_axi_arburst(scrub_axi_arburst),
      .m_axi_arlock (scrub_axi_arlock),
      .m_axi_arcache(scrub_axi_arcache),
      .m_axi_arprot (scrub_axi_arprot),
      .m_axi_arqos  (scrub_axi_arqos),
      .m_axi_rvalid (scrub_axi_rvalid),
      .m_axi_rready (scrub_axi_rready),
      .m_axi_rid    (scrub_axi_rid),
      .m_axi_rdata  (scrub_axi_rdata),
      .m_axi_rresp  (scrub_axi_rresp),
      .m_axi_rlast  (scrub_axi_rlast)
  );

  //================================================================
  //== Native 512-bit / 16 GiB ECC DDR4 Subsystem (Vivado BD or Stub)
  //================================================================
  ddr4_subsys_wrapper u_ddr4_subsys (
      .sys_rst                (mig_sys_rst),
      .C0_SYS_CLK_clk_p       (c0_sys_clk_p),
      .C0_SYS_CLK_clk_n       (c0_sys_clk_n),
      .C0_DDR4_act_n          (c0_ddr4_act_n),
      .C0_DDR4_adr            (c0_ddr4_adr),
      .C0_DDR4_ba             (c0_ddr4_ba),
      .C0_DDR4_bg             (c0_ddr4_bg),
      .C0_DDR4_cke            (c0_ddr4_cke),
      .C0_DDR4_odt            (c0_ddr4_odt),
      .C0_DDR4_cs_n           (c0_ddr4_cs_n),
      .C0_DDR4_ck_t           (c0_ddr4_ck_t),
      .C0_DDR4_ck_c           (c0_ddr4_ck_c),
      .C0_DDR4_reset_n        (c0_ddr4_reset_n),
      .C0_DDR4_par            (c0_ddr4_parity),
      .C0_DDR4_dq             (c0_ddr4_dq),
      .C0_DDR4_dqs_c          (c0_ddr4_dqs_c),
      .C0_DDR4_dqs_t          (c0_ddr4_dqs_t),
      .c0_init_calib_complete (c0_init_calib_complete),
      .c0_ddr4_ui_clk         (c0_ddr4_ui_clk),
      .c0_ddr4_ui_clk_sync_rst(c0_ddr4_ui_clk_sync_rst),
      .c0_ddr4_aresetn        (c0_ddr4_aresetn),
      .c0_ddr4_interrupt      (c0_ddr4_interrupt),

      // Direct 32-bit AXI4-Lite ECC control CSR interface
      .S_AXI_CTRL_awvalid(c0_ddr4_s_axi_ctrl_awvalid),
      .S_AXI_CTRL_awready(c0_ddr4_s_axi_ctrl_awready),
      .S_AXI_CTRL_awaddr (c0_ddr4_s_axi_ctrl_awaddr[31:0]),
      .S_AXI_CTRL_wvalid (c0_ddr4_s_axi_ctrl_wvalid),
      .S_AXI_CTRL_wready (c0_ddr4_s_axi_ctrl_wready),
      .S_AXI_CTRL_wdata  (c0_ddr4_s_axi_ctrl_wdata),
      .S_AXI_CTRL_bvalid (c0_ddr4_s_axi_ctrl_bvalid),
      .S_AXI_CTRL_bready (c0_ddr4_s_axi_ctrl_bready),
      .S_AXI_CTRL_bresp  (c0_ddr4_s_axi_ctrl_bresp),
      .S_AXI_CTRL_arvalid(c0_ddr4_s_axi_ctrl_arvalid),
      .S_AXI_CTRL_arready(c0_ddr4_s_axi_ctrl_arready),
      .S_AXI_CTRL_araddr (c0_ddr4_s_axi_ctrl_araddr[31:0]),
      .S_AXI_CTRL_rvalid (c0_ddr4_s_axi_ctrl_rvalid),
      .S_AXI_CTRL_rready (c0_ddr4_s_axi_ctrl_rready),
      .S_AXI_CTRL_rdata  (c0_ddr4_s_axi_ctrl_rdata),
      .S_AXI_CTRL_rresp  (c0_ddr4_s_axi_ctrl_rresp),

      // S_AXI_MEM: 512-bit AXI4 SoC DDR memory port
      .S_AXI_MEM_awid   (ddr4_s_axi_awid),
      .S_AXI_MEM_awaddr (ddr4_s_axi_awaddr),
      .S_AXI_MEM_awlen  (ddr4_s_axi_awlen),
      .S_AXI_MEM_awsize (ddr4_s_axi_awsize),
      .S_AXI_MEM_awburst(ddr4_s_axi_awburst),
      .S_AXI_MEM_awlock (ddr4_s_axi_awlock),
      .S_AXI_MEM_awcache(ddr4_s_axi_awcache),
      .S_AXI_MEM_awprot (ddr4_s_axi_awprot),
      .S_AXI_MEM_awqos  (ddr4_s_axi_awqos),
      .S_AXI_MEM_awvalid(ddr4_s_axi_awvalid),
      .S_AXI_MEM_awready(ddr4_s_axi_awready),
      .S_AXI_MEM_wdata  (ddr4_s_axi_wdata),
      .S_AXI_MEM_wstrb  (ddr4_s_axi_wstrb),
      .S_AXI_MEM_wlast  (ddr4_s_axi_wlast),
      .S_AXI_MEM_wvalid (ddr4_s_axi_wvalid),
      .S_AXI_MEM_wready (ddr4_s_axi_wready),
      .S_AXI_MEM_bready (ddr4_s_axi_bready),
      .S_AXI_MEM_bid    (ddr4_s_axi_bid),
      .S_AXI_MEM_bresp  (ddr4_s_axi_bresp),
      .S_AXI_MEM_bvalid (ddr4_s_axi_bvalid),
      .S_AXI_MEM_arid   (ddr4_s_axi_arid),
      .S_AXI_MEM_araddr (ddr4_s_axi_araddr),
      .S_AXI_MEM_arlen  (ddr4_s_axi_arlen),
      .S_AXI_MEM_arsize (ddr4_s_axi_arsize),
      .S_AXI_MEM_arburst(ddr4_s_axi_arburst),
      .S_AXI_MEM_arlock (ddr4_s_axi_arlock),
      .S_AXI_MEM_arcache(ddr4_s_axi_arcache),
      .S_AXI_MEM_arprot (ddr4_s_axi_arprot),
      .S_AXI_MEM_arqos  (ddr4_s_axi_arqos),
      .S_AXI_MEM_arvalid(ddr4_s_axi_arvalid),
      .S_AXI_MEM_arready(ddr4_s_axi_arready),
      .S_AXI_MEM_rready (ddr4_s_axi_rready),
      .S_AXI_MEM_rid    (ddr4_s_axi_rid),
      .S_AXI_MEM_rdata  (ddr4_s_axi_rdata),
      .S_AXI_MEM_rresp  (ddr4_s_axi_rresp),
      .S_AXI_MEM_rlast  (ddr4_s_axi_rlast),
      .S_AXI_MEM_rvalid (ddr4_s_axi_rvalid),

      // S_AXI_SCRUB: 512-bit AXI4 full 16 GiB ECC scrubber port
      .S_AXI_SCRUB_awid   (scrub_axi_awid),
      .S_AXI_SCRUB_awaddr (scrub_axi_awaddr),
      .S_AXI_SCRUB_awlen  (scrub_axi_awlen),
      .S_AXI_SCRUB_awsize (scrub_axi_awsize),
      .S_AXI_SCRUB_awburst(scrub_axi_awburst),
      .S_AXI_SCRUB_awlock (scrub_axi_awlock),
      .S_AXI_SCRUB_awcache(scrub_axi_awcache),
      .S_AXI_SCRUB_awprot (scrub_axi_awprot),
      .S_AXI_SCRUB_awqos  (scrub_axi_awqos),
      .S_AXI_SCRUB_awvalid(scrub_axi_awvalid),
      .S_AXI_SCRUB_awready(scrub_axi_awready),
      .S_AXI_SCRUB_wdata  (scrub_axi_wdata),
      .S_AXI_SCRUB_wstrb  (scrub_axi_wstrb),
      .S_AXI_SCRUB_wlast  (scrub_axi_wlast),
      .S_AXI_SCRUB_wvalid (scrub_axi_wvalid),
      .S_AXI_SCRUB_wready (scrub_axi_wready),
      .S_AXI_SCRUB_bready (scrub_axi_bready),
      .S_AXI_SCRUB_bid    (scrub_axi_bid),
      .S_AXI_SCRUB_bresp  (scrub_axi_bresp),
      .S_AXI_SCRUB_bvalid (scrub_axi_bvalid),
      .S_AXI_SCRUB_arid   (scrub_axi_arid),
      .S_AXI_SCRUB_araddr (scrub_axi_araddr),
      .S_AXI_SCRUB_arlen  (scrub_axi_arlen),
      .S_AXI_SCRUB_arsize (scrub_axi_arsize),
      .S_AXI_SCRUB_arburst(scrub_axi_arburst),
      .S_AXI_SCRUB_arlock (scrub_axi_arlock),
      .S_AXI_SCRUB_arcache(scrub_axi_arcache),
      .S_AXI_SCRUB_arprot (scrub_axi_arprot),
      .S_AXI_SCRUB_arqos  (scrub_axi_arqos),
      .S_AXI_SCRUB_arvalid(scrub_axi_arvalid),
      .S_AXI_SCRUB_arready(scrub_axi_arready),
      .S_AXI_SCRUB_rready (scrub_axi_rready),
      .S_AXI_SCRUB_rid    (scrub_axi_rid),
      .S_AXI_SCRUB_rdata  (scrub_axi_rdata),
      .S_AXI_SCRUB_rresp  (scrub_axi_rresp),
      .S_AXI_SCRUB_rlast  (scrub_axi_rlast),
      .S_AXI_SCRUB_rvalid (scrub_axi_rvalid)
  );

  clkgen_wrapper #(
      .ClockFrequencyMhz(ClockFrequencyMhz)
  ) i_clkgen (
      .clk_p_i(clk_p_i),
      .clk_n_i(clk_n_i),
      .rst_ni(rst_ni),
      .srst_ni(rst_ni),
      .clk_main_o(clk),
      .clk_isp_o(clk_isp),
      .clk_spim_o(clk_spim),
      .rst_no(rst_n),
      .locked_o(locked)
  );

  logic dm_req_valid, dm_req_ready;
  dm::dmi_req_t dm_req;
  logic dm_rsp_valid, dm_rsp_ready;
  dm::dmi_resp_t dm_rsp;
  logic dmi_rst_n;

  dmi_jtag #(
      .IdcodeValue(32'h04f5484d)
  ) i_jtag (
      .clk_i(clk),
      .rst_ni(rst_n),
      .testmode_i(1'b0),
      .test_rst_ni(1'b1),
      .dmi_rst_no(dmi_rst_n),
      .dmi_req_o(dm_req),
      .dmi_req_valid_o(dm_req_valid),
      .dmi_req_ready_i(dm_req_ready),
      .dmi_resp_i(dm_rsp),
      .dmi_resp_ready_o(dm_rsp_ready),
      .dmi_resp_valid_i(dm_rsp_valid),
      .tck_i(tck_i),
      .tms_i(tms_i),
      .trst_ni(trst_ni),
      .td_i(td_i),
      .td_o(td_o),
      .tdo_oe_o(  /*tdo_oe_o*/)
  );

  coralnpu_soc #(
      .MemInitFile(MemInitFile),
      .ClockFrequencyMhz(ClockFrequencyMhz),
      .IspClockFrequencyMhz(IspClockFrequencyMhz),
      .SpimClockFrequencyMhz(SpimClockFrequencyMhz),
      .EnableAutoboot(EnableAutoboot),
      .ItcmSizeKBytes(ItcmSizeKBytes),
      .DtcmSizeKBytes(DtcmSizeKBytes),
      .AddrWidth(AddrWidth)
  ) i_coralnpu_soc (
      .clk_i(clk),
      .clk_isp_i(clk_isp),
      .rst_ni(rst_n),
      .spi_clk_i(spi_clk_i),
      .spi_csb_i(spi_csb_i),
      .spi_mosi_i(spi_mosi_i),
      .spi_miso_o(spi_miso_o),
      .wide_spi_clk_i(wide_spi_clk_i),
      .wide_spi_csb_i(wide_spi_csb_i),
      .wide_spi_mosi_i(wide_spi_mosi_i),
      .wide_spi_miso_o(wide_spi_miso_o),
      .spim_sclk_o(spim_sclk_o),
      .spim_csb_o(spim_csb_o),
      .spim_mosi_o(spim_mosi_o),
      .spim_miso_i(spim_miso_i),
      .spim_clk_i(clk_spim),
      .boot_addr_i(BootAddr),
      .spim_flash_sclk_o(spim_flash_sclk_o),
      .spim_flash_csb_o(spim_flash_csb_o),
      .spim_flash_mosi_o(spim_flash_mosi_o),
      .spim_flash_miso_i(spim_flash_miso_i),
      .spim_flash_clk_i(clk_spim),
      .spim_flash_rst_no(spim_flash_rst_no),
      .gpio_o(gpio_out),
      .gpio_en_o(gpio_en),
      .gpio_i(gpio_in),
      .ISP_DVP_D0(ISP_DVP_D0),
      .ISP_DVP_D1(ISP_DVP_D1),
      .ISP_DVP_D2(ISP_DVP_D2),
      .ISP_DVP_D3(ISP_DVP_D3),
      .ISP_DVP_D4(ISP_DVP_D4),
      .ISP_DVP_D5(ISP_DVP_D5),
      .ISP_DVP_D6(ISP_DVP_D6),
      .ISP_DVP_D7(ISP_DVP_D7),
      .ISP_DVP_PCLK(ISP_DVP_PCLK),
      .ISP_DVP_HSYNC(ISP_DVP_HSYNC),
      .ISP_DVP_VSYNC(ISP_DVP_VSYNC),
      .CAM_INT(CAM_INT),
      .CAM_TRIG(CAM_TRIG),
      .scanmode_i('0),
      .uart_sideband_i(uart_sideband_i),
      .uart_sideband_o(uart_sideband_o),
      .scl_i(scl_in),
      .scl_o(scl_out),
      .scl_en_o(scl_en),
      .sda_i(sda_in),
      .sda_o(sda_out),
      .sda_en_o(sda_en),
      .io_halted(io_halted),
      .io_fault(io_fault),
      .ddr_clk_i(c0_ddr4_ui_clk),
      .ddr_rst(c0_ddr4_ui_clk_sync_rst),
      .ddr_calib_done_i(c0_init_calib_complete),
      .ddr_scrub_busy_i(ddr_scrub_busy),
      .ddr_scrub_done_i(ddr_scrub_done),
      .ddr_scrub_err_i(ddr_scrub_err),
      .ddr_bank_o(ddr_bank_main),
      .ddr_gate_slverr_o(ddr_gate_slverr_main),
      // Preserve 6-bit AXI4 IDs across MIG's ID-less AXI4-Lite S_AXI_CTRL port
      .io_ddr_ctrl_axi_aw_valid(soc_ddr_ctrl_axi_awvalid),
      .io_ddr_ctrl_axi_aw_ready(soc_ddr_ctrl_axi_awready),
      .io_ddr_ctrl_axi_aw_bits_addr(soc_ddr_ctrl_axi_awaddr),
      .io_ddr_ctrl_axi_aw_bits_prot(),
      .io_ddr_ctrl_axi_aw_bits_id(soc_ddr_ctrl_axi_awid),
      .io_ddr_ctrl_axi_aw_bits_len(),
      .io_ddr_ctrl_axi_aw_bits_size(),
      .io_ddr_ctrl_axi_aw_bits_burst(),
      .io_ddr_ctrl_axi_aw_bits_lock(),
      .io_ddr_ctrl_axi_aw_bits_cache(),
      .io_ddr_ctrl_axi_aw_bits_qos(),
      .io_ddr_ctrl_axi_aw_bits_region(),
      .io_ddr_ctrl_axi_w_valid(soc_ddr_ctrl_axi_wvalid),
      .io_ddr_ctrl_axi_w_ready(soc_ddr_ctrl_axi_wready),
      .io_ddr_ctrl_axi_w_bits_data(soc_ddr_ctrl_axi_wdata),
      .io_ddr_ctrl_axi_w_bits_last(soc_ddr_ctrl_axi_wlast),
      .io_ddr_ctrl_axi_w_bits_strb(),
      .io_ddr_ctrl_axi_b_valid(soc_ddr_ctrl_axi_bvalid),
      .io_ddr_ctrl_axi_b_ready(soc_ddr_ctrl_axi_bready),
      .io_ddr_ctrl_axi_b_bits_id(soc_ddr_ctrl_axi_bid),
      .io_ddr_ctrl_axi_b_bits_resp(soc_ddr_ctrl_axi_bresp),
      .io_ddr_ctrl_axi_ar_valid(soc_ddr_ctrl_axi_arvalid),
      .io_ddr_ctrl_axi_ar_ready(soc_ddr_ctrl_axi_arready),
      .io_ddr_ctrl_axi_ar_bits_addr(soc_ddr_ctrl_axi_araddr),
      .io_ddr_ctrl_axi_ar_bits_prot(),
      .io_ddr_ctrl_axi_ar_bits_id(soc_ddr_ctrl_axi_arid),
      .io_ddr_ctrl_axi_ar_bits_len(),
      .io_ddr_ctrl_axi_ar_bits_size(),
      .io_ddr_ctrl_axi_ar_bits_burst(),
      .io_ddr_ctrl_axi_ar_bits_lock(),
      .io_ddr_ctrl_axi_ar_bits_cache(),
      .io_ddr_ctrl_axi_ar_bits_qos(),
      .io_ddr_ctrl_axi_ar_bits_region(),
      .io_ddr_ctrl_axi_r_valid(soc_ddr_ctrl_axi_rvalid),
      .io_ddr_ctrl_axi_r_ready(soc_ddr_ctrl_axi_rready),
      .io_ddr_ctrl_axi_r_bits_data(soc_ddr_ctrl_axi_rdata),
      .io_ddr_ctrl_axi_r_bits_id(soc_ddr_ctrl_axi_rid),
      .io_ddr_ctrl_axi_r_bits_resp(soc_ddr_ctrl_axi_rresp),
      .io_ddr_ctrl_axi_r_bits_last(soc_ddr_ctrl_axi_rlast),
      .io_ddr_mem_axi_aw_valid(soc_axi_awvalid),
      .io_ddr_mem_axi_aw_ready(soc_axi_awready),
      .io_ddr_mem_axi_aw_bits_addr(soc_ddr_mem_axi_aw_bits_addr),
      .io_ddr_mem_axi_aw_bits_prot(soc_axi_awprot),
      .io_ddr_mem_axi_aw_bits_id(soc_ddr_mem_axi_aw_bits_id),
      .io_ddr_mem_axi_aw_bits_len(soc_axi_awlen),
      .io_ddr_mem_axi_aw_bits_size(soc_axi_awsize),
      .io_ddr_mem_axi_aw_bits_burst(soc_axi_awburst),
      .io_ddr_mem_axi_aw_bits_lock(soc_axi_awlock),
      .io_ddr_mem_axi_aw_bits_cache(soc_axi_awcache),
      .io_ddr_mem_axi_aw_bits_qos(soc_axi_awqos),
      .io_ddr_mem_axi_aw_bits_region(),
      .io_ddr_mem_axi_w_valid(soc_axi_wvalid),
      .io_ddr_mem_axi_w_ready(soc_axi_wready),
      .io_ddr_mem_axi_w_bits_data(soc_axi_wdata),
      .io_ddr_mem_axi_w_bits_last(soc_axi_wlast),
      .io_ddr_mem_axi_w_bits_strb(soc_axi_wstrb),
      .io_ddr_mem_axi_b_valid(soc_axi_bvalid),
      .io_ddr_mem_axi_b_ready(soc_axi_bready),
      .io_ddr_mem_axi_b_bits_id(soc_ddr_mem_axi_b_bits_id),
      .io_ddr_mem_axi_b_bits_resp(soc_axi_bresp),
      .io_ddr_mem_axi_ar_valid(soc_axi_arvalid),
      .io_ddr_mem_axi_ar_ready(soc_axi_arready),
      .io_ddr_mem_axi_ar_bits_addr(soc_ddr_mem_axi_ar_bits_addr),
      .io_ddr_mem_axi_ar_bits_prot(soc_axi_arprot),
      .io_ddr_mem_axi_ar_bits_id(soc_ddr_mem_axi_ar_bits_id),
      .io_ddr_mem_axi_ar_bits_len(soc_axi_arlen),
      .io_ddr_mem_axi_ar_bits_size(soc_axi_arsize),
      .io_ddr_mem_axi_ar_bits_burst(soc_axi_arburst),
      .io_ddr_mem_axi_ar_bits_lock(soc_axi_arlock),
      .io_ddr_mem_axi_ar_bits_cache(soc_axi_arcache),
      .io_ddr_mem_axi_ar_bits_qos(soc_axi_arqos),
      .io_ddr_mem_axi_ar_bits_region(),
      .io_ddr_mem_axi_r_valid(soc_axi_rvalid),
      .io_ddr_mem_axi_r_ready(soc_axi_rready),
      .io_ddr_mem_axi_r_bits_data(soc_axi_rdata),
      .io_ddr_mem_axi_r_bits_id(soc_ddr_mem_axi_r_bits_id),
      .io_ddr_mem_axi_r_bits_resp(soc_axi_rresp),
      .io_ddr_mem_axi_r_bits_last(soc_axi_rlast),
      .io_dm_req_valid(dm_req_valid),
      .io_dm_req_ready(dm_req_ready),
      .io_dm_req_bits_address(dm_req.addr),
      .io_dm_req_bits_data(dm_req.data),
      .io_dm_req_bits_op(dm_req.op),
      .io_dm_rsp_ready(dm_rsp_ready),
      .io_dm_rsp_valid(dm_rsp_valid),
      .io_dm_rsp_bits_data(dm_rsp.data),
      .io_dm_rsp_bits_op(dm_rsp.resp)
  );

  //================================================================
  //== DDR4 ECC Control AXI4 -> AXI4-Lite ID-Preserving Bridge
  //================================================================
  ddr4_ctrl_axi_id_bridge #(
      .ADDR_W(32),
      .DATA_W(32),
      .ID_W  (6)
  ) u_ddr_ctrl_axi_id_bridge (
      .clk          (c0_ddr4_ui_clk),
      .rst_n        (c0_ddr4_aresetn),
      .calib_done_i (c0_init_calib_complete),
      .slverr_mode_i(ddr_gate_slverr_s1_q),

      .s_axi_awvalid(soc_ddr_ctrl_axi_awvalid),
      .s_axi_awready(soc_ddr_ctrl_axi_awready),
      .s_axi_awid   (soc_ddr_ctrl_axi_awid),
      .s_axi_awaddr (soc_ddr_ctrl_axi_awaddr[31:0]),
      .s_axi_wvalid (soc_ddr_ctrl_axi_wvalid),
      .s_axi_wready (soc_ddr_ctrl_axi_wready),
      .s_axi_wdata  (soc_ddr_ctrl_axi_wdata),
      .s_axi_wlast  (soc_ddr_ctrl_axi_wlast),
      .s_axi_bvalid (soc_ddr_ctrl_axi_bvalid),
      .s_axi_bready (soc_ddr_ctrl_axi_bready),
      .s_axi_bid    (soc_ddr_ctrl_axi_bid),
      .s_axi_bresp  (soc_ddr_ctrl_axi_bresp),
      .s_axi_arvalid(soc_ddr_ctrl_axi_arvalid),
      .s_axi_arready(soc_ddr_ctrl_axi_arready),
      .s_axi_arid   (soc_ddr_ctrl_axi_arid),
      .s_axi_araddr (soc_ddr_ctrl_axi_araddr[31:0]),
      .s_axi_rvalid (soc_ddr_ctrl_axi_rvalid),
      .s_axi_rready (soc_ddr_ctrl_axi_rready),
      .s_axi_rid    (soc_ddr_ctrl_axi_rid),
      .s_axi_rdata  (soc_ddr_ctrl_axi_rdata),
      .s_axi_rresp  (soc_ddr_ctrl_axi_rresp),
      .s_axi_rlast  (soc_ddr_ctrl_axi_rlast),

      .m_axil_awvalid(c0_ddr4_s_axi_ctrl_awvalid),
      .m_axil_awready(c0_ddr4_s_axi_ctrl_awready),
      .m_axil_awaddr (c0_ddr4_s_axi_ctrl_awaddr),
      .m_axil_wvalid (c0_ddr4_s_axi_ctrl_wvalid),
      .m_axil_wready (c0_ddr4_s_axi_ctrl_wready),
      .m_axil_wdata  (c0_ddr4_s_axi_ctrl_wdata),
      .m_axil_bvalid (c0_ddr4_s_axi_ctrl_bvalid),
      .m_axil_bready (c0_ddr4_s_axi_ctrl_bready),
      .m_axil_bresp  (c0_ddr4_s_axi_ctrl_bresp),
      .m_axil_arvalid(c0_ddr4_s_axi_ctrl_arvalid),
      .m_axil_arready(c0_ddr4_s_axi_ctrl_arready),
      .m_axil_araddr (c0_ddr4_s_axi_ctrl_araddr),
      .m_axil_rvalid (c0_ddr4_s_axi_ctrl_rvalid),
      .m_axil_rready (c0_ddr4_s_axi_ctrl_rready),
      .m_axil_rdata  (c0_ddr4_s_axi_ctrl_rdata),
      .m_axil_rresp  (c0_ddr4_s_axi_ctrl_rresp)
  );

`ifdef FPGA_XILINX
  fpga_axi_reg_slice #(
      .ADDR_WIDTH(34),
      .DATA_WIDTH(512),
      .ID_WIDTH  (4)
  ) u_ddr_axi_reg_slice (
      .clk  (c0_ddr4_ui_clk),
      .rst_n(c0_ddr4_aresetn),

      .s_axi_awvalid(soc_axi_awvalid),
      .s_axi_awready(soc_axi_awready),
      .s_axi_awaddr (soc_axi_awaddr),
      .s_axi_awid   (soc_axi_awid),
      .s_axi_awlen  (soc_axi_awlen),
      .s_axi_awsize (soc_axi_awsize),
      .s_axi_awburst(soc_axi_awburst),
      .s_axi_awlock (soc_axi_awlock),
      .s_axi_awcache(soc_axi_awcache),
      .s_axi_awprot (soc_axi_awprot),
      .s_axi_awqos  (soc_axi_awqos),

      .s_axi_wvalid(soc_axi_wvalid),
      .s_axi_wready(soc_axi_wready),
      .s_axi_wdata (soc_axi_wdata),
      .s_axi_wstrb (soc_axi_wstrb),
      .s_axi_wlast (soc_axi_wlast),

      .s_axi_bvalid(soc_axi_bvalid),
      .s_axi_bready(soc_axi_bready),
      .s_axi_bid   (soc_axi_bid),
      .s_axi_bresp (soc_axi_bresp),

      .s_axi_arvalid(soc_axi_arvalid),
      .s_axi_arready(soc_axi_arready),
      .s_axi_araddr (soc_axi_araddr),
      .s_axi_arid   (soc_axi_arid),
      .s_axi_arlen  (soc_axi_arlen),
      .s_axi_arsize (soc_axi_arsize),
      .s_axi_arburst(soc_axi_arburst),
      .s_axi_arlock (soc_axi_arlock),
      .s_axi_arcache(soc_axi_arcache),
      .s_axi_arprot (soc_axi_arprot),
      .s_axi_arqos  (soc_axi_arqos),

      .s_axi_rvalid(soc_axi_rvalid),
      .s_axi_rready(soc_axi_rready),
      .s_axi_rid   (soc_axi_rid),
      .s_axi_rdata (soc_axi_rdata),
      .s_axi_rresp (soc_axi_rresp),
      .s_axi_rlast (soc_axi_rlast),

      .m_axi_awvalid(slice_axi_awvalid),
      .m_axi_awready(slice_axi_awready),
      .m_axi_awaddr (slice_axi_awaddr),
      .m_axi_awid   (slice_axi_awid),
      .m_axi_awlen  (slice_axi_awlen),
      .m_axi_awsize (slice_axi_awsize),
      .m_axi_awburst(slice_axi_awburst),
      .m_axi_awlock (slice_axi_awlock),
      .m_axi_awcache(slice_axi_awcache),
      .m_axi_awprot (slice_axi_awprot),
      .m_axi_awqos  (slice_axi_awqos),

      .m_axi_wvalid(slice_axi_wvalid),
      .m_axi_wready(slice_axi_wready),
      .m_axi_wdata (slice_axi_wdata),
      .m_axi_wstrb (slice_axi_wstrb),
      .m_axi_wlast (slice_axi_wlast),

      .m_axi_bvalid(slice_axi_bvalid),
      .m_axi_bready(slice_axi_bready),
      .m_axi_bid   (slice_axi_bid),
      .m_axi_bresp (slice_axi_bresp),

      .m_axi_arvalid(slice_axi_arvalid),
      .m_axi_arready(slice_axi_arready),
      .m_axi_araddr (slice_axi_araddr),
      .m_axi_arid   (slice_axi_arid),
      .m_axi_arlen  (slice_axi_arlen),
      .m_axi_arsize (slice_axi_arsize),
      .m_axi_arburst(slice_axi_arburst),
      .m_axi_arlock (slice_axi_arlock),
      .m_axi_arcache(slice_axi_arcache),
      .m_axi_arprot (slice_axi_arprot),
      .m_axi_arqos  (slice_axi_arqos),

      .m_axi_rvalid(slice_axi_rvalid),
      .m_axi_rready(slice_axi_rready),
      .m_axi_rid   (slice_axi_rid),
      .m_axi_rdata (slice_axi_rdata),
      .m_axi_rresp (slice_axi_rresp),
      .m_axi_rlast (slice_axi_rlast)
  );
`else
  assign slice_axi_awvalid = soc_axi_awvalid;
  assign soc_axi_awready   = slice_axi_awready;
  assign slice_axi_awaddr  = soc_axi_awaddr;
  assign slice_axi_awid    = soc_axi_awid;
  assign slice_axi_awlen   = soc_axi_awlen;
  assign slice_axi_awsize  = soc_axi_awsize;
  assign slice_axi_awburst = soc_axi_awburst;
  assign slice_axi_awlock  = soc_axi_awlock;
  assign slice_axi_awcache = soc_axi_awcache;
  assign slice_axi_awprot  = soc_axi_awprot;
  assign slice_axi_awqos   = soc_axi_awqos;

  assign slice_axi_wvalid  = soc_axi_wvalid;
  assign soc_axi_wready    = slice_axi_wready;
  assign slice_axi_wdata   = soc_axi_wdata;
  assign slice_axi_wstrb   = soc_axi_wstrb;
  assign slice_axi_wlast   = soc_axi_wlast;

  assign soc_axi_bvalid    = slice_axi_bvalid;
  assign slice_axi_bready  = soc_axi_bready;
  assign soc_axi_bid       = slice_axi_bid;
  assign soc_axi_bresp     = slice_axi_bresp;

  assign slice_axi_arvalid = soc_axi_arvalid;
  assign soc_axi_arready   = slice_axi_arready;
  assign slice_axi_araddr  = soc_axi_araddr;
  assign slice_axi_arid    = soc_axi_arid;
  assign slice_axi_arlen   = soc_axi_arlen;
  assign slice_axi_arsize  = soc_axi_arsize;
  assign slice_axi_arburst = soc_axi_arburst;
  assign slice_axi_arlock  = soc_axi_arlock;
  assign slice_axi_arcache = soc_axi_arcache;
  assign slice_axi_arprot  = soc_axi_arprot;
  assign slice_axi_arqos   = soc_axi_arqos;

  assign soc_axi_rvalid    = slice_axi_rvalid;
  assign slice_axi_rready  = soc_axi_rready;
  assign soc_axi_rid       = slice_axi_rid;
  assign soc_axi_rdata     = slice_axi_rdata;
  assign soc_axi_rresp     = slice_axi_rresp;
  assign soc_axi_rlast     = slice_axi_rlast;
`endif

  //================================================================
  //== DDR4 Readiness Gate (SLVERR or stall until calib + 16 GiB scrub done)
  //================================================================
  ddr4_ready_gate #(
      .ADDR_W(34),
      .DATA_W(512),
      .ID_W  (4)
  ) u_ddr_ready_gate (
      .clk          (c0_ddr4_ui_clk),
      .rst_n        (c0_ddr4_aresetn),
      .ddr_ready_i  (ddr_ready),
      .slverr_mode_i(ddr_gate_slverr_s1_q),

      .s_axi_awvalid(slice_axi_awvalid),
      .s_axi_awready(slice_axi_awready),
      .s_axi_awid   (slice_axi_awid),
      .s_axi_awaddr (slice_axi_awaddr),
      .s_axi_awlen  (slice_axi_awlen),
      .s_axi_awsize (slice_axi_awsize),
      .s_axi_awburst(slice_axi_awburst),
      .s_axi_awlock (slice_axi_awlock),
      .s_axi_awcache(slice_axi_awcache),
      .s_axi_awprot (slice_axi_awprot),
      .s_axi_awqos  (slice_axi_awqos),
      .s_axi_wvalid (slice_axi_wvalid),
      .s_axi_wready (slice_axi_wready),
      .s_axi_wdata  (slice_axi_wdata),
      .s_axi_wstrb  (slice_axi_wstrb),
      .s_axi_wlast  (slice_axi_wlast),
      .s_axi_bvalid (slice_axi_bvalid),
      .s_axi_bready (slice_axi_bready),
      .s_axi_bid    (slice_axi_bid),
      .s_axi_bresp  (slice_axi_bresp),
      .s_axi_arvalid(slice_axi_arvalid),
      .s_axi_arready(slice_axi_arready),
      .s_axi_arid   (slice_axi_arid),
      .s_axi_araddr (slice_axi_araddr),
      .s_axi_arlen  (slice_axi_arlen),
      .s_axi_arsize (slice_axi_arsize),
      .s_axi_arburst(slice_axi_arburst),
      .s_axi_arlock (slice_axi_arlock),
      .s_axi_arcache(slice_axi_arcache),
      .s_axi_arprot (slice_axi_arprot),
      .s_axi_arqos  (slice_axi_arqos),
      .s_axi_rvalid (slice_axi_rvalid),
      .s_axi_rready (slice_axi_rready),
      .s_axi_rid    (slice_axi_rid),
      .s_axi_rdata  (slice_axi_rdata),
      .s_axi_rresp  (slice_axi_rresp),
      .s_axi_rlast  (slice_axi_rlast),

      .m_axi_awvalid(ddr4_s_axi_awvalid),
      .m_axi_awready(ddr4_s_axi_awready),
      .m_axi_awid   (ddr4_s_axi_awid),
      .m_axi_awaddr (ddr4_s_axi_awaddr),
      .m_axi_awlen  (ddr4_s_axi_awlen),
      .m_axi_awsize (ddr4_s_axi_awsize),
      .m_axi_awburst(ddr4_s_axi_awburst),
      .m_axi_awlock (ddr4_s_axi_awlock),
      .m_axi_awcache(ddr4_s_axi_awcache),
      .m_axi_awprot (ddr4_s_axi_awprot),
      .m_axi_awqos  (ddr4_s_axi_awqos),
      .m_axi_wvalid (ddr4_s_axi_wvalid),
      .m_axi_wready (ddr4_s_axi_wready),
      .m_axi_wdata  (ddr4_s_axi_wdata),
      .m_axi_wstrb  (ddr4_s_axi_wstrb),
      .m_axi_wlast  (ddr4_s_axi_wlast),
      .m_axi_bvalid (ddr4_s_axi_bvalid),
      .m_axi_bready (ddr4_s_axi_bready),
      .m_axi_bid    (ddr4_s_axi_bid),
      .m_axi_bresp  (ddr4_s_axi_bresp),
      .m_axi_arvalid(ddr4_s_axi_arvalid),
      .m_axi_arready(ddr4_s_axi_arready),
      .m_axi_arid   (ddr4_s_axi_arid),
      .m_axi_araddr (ddr4_s_axi_araddr),
      .m_axi_arlen  (ddr4_s_axi_arlen),
      .m_axi_arsize (ddr4_s_axi_arsize),
      .m_axi_arburst(ddr4_s_axi_arburst),
      .m_axi_arlock (ddr4_s_axi_arlock),
      .m_axi_arcache(ddr4_s_axi_arcache),
      .m_axi_arprot (ddr4_s_axi_arprot),
      .m_axi_arqos  (ddr4_s_axi_arqos),
      .m_axi_rvalid (ddr4_s_axi_rvalid),
      .m_axi_rready (ddr4_s_axi_rready),
      .m_axi_rid    (ddr4_s_axi_rid),
      .m_axi_rdata  (ddr4_s_axi_rdata),
      .m_axi_rresp  (ddr4_s_axi_rresp),
      .m_axi_rlast  (ddr4_s_axi_rlast)
  );

endmodule
