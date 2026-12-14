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

// =============================================================================
// Nexus DDR4 Hardware AXI4 ECC Zeroing Scrubber (ddr4_ecc_scrubber)
//
// Immediately after Xilinx DDR4 MIG asserts `calib_done_i` (in c0_ddr4_ui_clk),
// this lightweight 512-bit AXI4 write master sweeps [BASE_ADDR, BASE_ADDR +
// SCRUB_BYTES) with full-width 32-beat (2 KiB, AXI4 4KB-safe) INCR bursts of
// all-zero data and full byte strobes (WSTRB = all 1s), initializing valid ECC
// syndromes across the entire 16 GiB RDIMM before asserting `scrub_done_o`.
//
// At 195.3125 MHz x 512-bit (~12.5 GB/s peak), scrubbing all 16 GiB completes
// in ~1.8-2.3 seconds.
// =============================================================================

module ddr4_ecc_scrubber #(
    parameter int ADDR_W = 34,
    parameter int DATA_W = 512,
    parameter int ID_W = 1,
    parameter logic [63:0] BASE_ADDR = 64'h0000_0000_0000_0000,
    parameter logic [63:0] SCRUB_BYTES = 64'h0000_0004_0000_0000,  // Default: full 16 GiB
    parameter int BURST_BEATS = 32,  // 32 x 64B = 2 KiB (AXI4 4KB-safe)
    parameter int MAX_OUTST = 8
) (
    input logic clk,
    input logic rst_n,

    input  logic calib_done_i,
    output logic scrub_busy_o,
    output logic scrub_done_o,
    output logic scrub_err_o,

    // AXI4 Master Interface (Write-active, Read tie-off)
    output logic              m_axi_awvalid,
    input  logic              m_axi_awready,
    output logic [  ID_W-1:0] m_axi_awid,
    output logic [ADDR_W-1:0] m_axi_awaddr,
    output logic [       7:0] m_axi_awlen,
    output logic [       2:0] m_axi_awsize,
    output logic [       1:0] m_axi_awburst,
    output logic              m_axi_awlock,
    output logic [       3:0] m_axi_awcache,
    output logic [       2:0] m_axi_awprot,
    output logic [       3:0] m_axi_awqos,

    output logic                m_axi_wvalid,
    input  logic                m_axi_wready,
    output logic [  DATA_W-1:0] m_axi_wdata,
    output logic [DATA_W/8-1:0] m_axi_wstrb,
    output logic                m_axi_wlast,

    input  logic            m_axi_bvalid,
    output logic            m_axi_bready,
    input  logic [ID_W-1:0] m_axi_bid,
    input  logic [     1:0] m_axi_bresp,

    output logic              m_axi_arvalid,
    input  logic              m_axi_arready,
    output logic [  ID_W-1:0] m_axi_arid,
    output logic [ADDR_W-1:0] m_axi_araddr,
    output logic [       7:0] m_axi_arlen,
    output logic [       2:0] m_axi_arsize,
    output logic [       1:0] m_axi_arburst,
    output logic              m_axi_arlock,
    output logic [       3:0] m_axi_arcache,
    output logic [       2:0] m_axi_arprot,
    output logic [       3:0] m_axi_arqos,

    input  logic              m_axi_rvalid,
    output logic              m_axi_rready,
    input  logic [  ID_W-1:0] m_axi_rid,
    input  logic [DATA_W-1:0] m_axi_rdata,
    input  logic [       1:0] m_axi_rresp,
    input  logic              m_axi_rlast
);

  localparam int STRB_W = DATA_W / 8;
  localparam int BEAT_SHIFT = $clog2(STRB_W);
  localparam logic [63:0] BURST_BYTES = 64'(BURST_BEATS) * 64'(STRB_W);
  localparam logic [63:0] NUM_BURSTS = (SCRUB_BYTES + BURST_BYTES - 64'd1) / BURST_BYTES;
  localparam int CNT_W = (NUM_BURSTS > 64'd1) ? ($clog2(NUM_BURSTS) + 1) : 2;
  localparam int BEAT_W = (BURST_BEATS > 1) ? $clog2(BURST_BEATS) : 1;

  typedef enum logic [1:0] {
    ST_WAIT_CALIB = 2'd0,
    ST_SCRUB      = 2'd1,
    ST_DRAIN      = 2'd2,
    ST_DONE       = 2'd3
  } state_e;

  state_e              state_q;
  logic   [ADDR_W-1:0] aw_addr_q;
  logic   [ CNT_W-1:0] aw_cnt_q;
  logic   [ CNT_W-1:0] w_burst_cnt_q;
  logic   [ CNT_W-1:0] b_cnt_q;
  logic   [BEAT_W-1:0] w_beat_q;
  logic                aw_valid_q;
  logic                w_valid_q;
  logic                err_q;

  // 2-FF synchronizer for calib_done_i (safe across reset/clock islands)
  (* ASYNC_REG = "TRUE" *)logic                calib_s0_q;
  (* ASYNC_REG = "TRUE" *)logic                calib_s1_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      calib_s0_q <= 1'b0;
      calib_s1_q <= 1'b0;
    end else begin
      calib_s0_q <= calib_done_i;
      calib_s1_q <= calib_s0_q;
    end
  end

  wire aw_fire = aw_valid_q && m_axi_awready;
  wire w_fire = w_valid_q && m_axi_wready;
  wire w_last_fire = w_fire && (w_beat_q == BEAT_W'(BURST_BEATS - 1));
  wire b_fire = m_axi_bvalid && m_axi_bready;

  wire [CNT_W-1:0] aw_outst_b = aw_cnt_q - b_cnt_q;
  wire can_issue_aw = (aw_cnt_q < CNT_W'(NUM_BURSTS)) && (aw_outst_b < CNT_W'(MAX_OUTST));
  wire w_has_aw = (w_burst_cnt_q < aw_cnt_q);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q       <= ST_WAIT_CALIB;
      aw_addr_q     <= BASE_ADDR[ADDR_W-1:0];
      aw_cnt_q      <= '0;
      w_burst_cnt_q <= '0;
      b_cnt_q       <= '0;
      w_beat_q      <= '0;
      aw_valid_q    <= 1'b0;
      w_valid_q     <= 1'b0;
      err_q         <= 1'b0;
    end else begin
      if (b_fire) begin
        b_cnt_q <= b_cnt_q + CNT_W'(1);
        if (m_axi_bresp != 2'b00) begin
          err_q <= 1'b1;
        end
      end

      case (state_q)
        ST_WAIT_CALIB: begin
          aw_addr_q     <= BASE_ADDR[ADDR_W-1:0];
          aw_cnt_q      <= '0;
          w_burst_cnt_q <= '0;
          b_cnt_q       <= '0;
          w_beat_q      <= '0;
          aw_valid_q    <= 1'b0;
          w_valid_q     <= 1'b0;
          err_q         <= 1'b0;
          if (calib_s1_q) begin
            if (NUM_BURSTS == 64'd0) begin
              state_q <= ST_DONE;
            end else begin
              aw_valid_q <= 1'b1;
              state_q    <= ST_SCRUB;
            end
          end
        end

        ST_SCRUB: begin
          // AW channel
          if (aw_fire) begin
            aw_addr_q <= aw_addr_q + BURST_BYTES[ADDR_W-1:0];
            aw_cnt_q <= aw_cnt_q + CNT_W'(1);
            aw_valid_q <= ((aw_cnt_q + CNT_W'(1)) < CNT_W'(NUM_BURSTS)) &&
                          (((aw_cnt_q + CNT_W'(1)) - (b_cnt_q + (b_fire ? CNT_W'(1) : CNT_W'(0)))) < CNT_W'(MAX_OUTST));
          end else if (!aw_valid_q && can_issue_aw) begin
            aw_valid_q <= 1'b1;
          end

          // W channel (strictly follows accepted AWs, one burst per accepted AW)
          if (w_valid_q) begin
            if (w_fire) begin
              if (w_beat_q == BEAT_W'(BURST_BEATS - 1)) begin
                w_beat_q <= '0;
                w_burst_cnt_q <= w_burst_cnt_q + CNT_W'(1);
                w_valid_q     <= ((w_burst_cnt_q + CNT_W'(1)) < (aw_cnt_q + (aw_fire ? CNT_W'(1) : CNT_W'(0))));
              end else begin
                w_beat_q <= w_beat_q + BEAT_W'(1);
              end
            end
          end else if (w_has_aw || aw_fire) begin
            w_valid_q <= 1'b1;
            w_beat_q  <= '0;
          end

          // Transition to drain once all AWs and W bursts have been sent
          if (((aw_cnt_q + (aw_fire ? CNT_W'(1) : CNT_W'(0))) == CNT_W'(NUM_BURSTS)) &&
              ((w_burst_cnt_q + (w_last_fire ? CNT_W'(1) : CNT_W'(0))) == CNT_W'(NUM_BURSTS))) begin
            aw_valid_q <= 1'b0;
            w_valid_q  <= 1'b0;
            state_q    <= ST_DRAIN;
          end
        end

        ST_DRAIN: begin
          aw_valid_q <= 1'b0;
          w_valid_q  <= 1'b0;
          if ((b_cnt_q + (b_fire ? CNT_W'(1) : CNT_W'(0))) == CNT_W'(NUM_BURSTS)) begin
            state_q <= ST_DONE;
          end
        end

        ST_DONE: begin
          aw_valid_q <= 1'b0;
          w_valid_q  <= 1'b0;
          // If calibration ever drops (e.g., MIG reset), re-arm scrubber
          if (!calib_s1_q) begin
            state_q <= ST_WAIT_CALIB;
          end
        end

        default: state_q <= ST_WAIT_CALIB;
      endcase
    end
  end

  // Status outputs
  assign scrub_busy_o = (state_q == ST_SCRUB) || (state_q == ST_DRAIN);
  assign scrub_done_o = (state_q == ST_DONE) && calib_s1_q;
  assign scrub_err_o  = err_q;

  // AXI4 Write Address channel
  assign m_axi_awvalid = aw_valid_q;
  assign m_axi_awid    = '0;
  assign m_axi_awaddr  = aw_addr_q;
  assign m_axi_awlen   = 8'(BURST_BEATS - 1);
  assign m_axi_awsize  = 3'(BEAT_SHIFT);
  assign m_axi_awburst = 2'b01;  // INCR
  assign m_axi_awlock  = 1'b0;
  assign m_axi_awcache = 4'b0011;  // Normal Non-cacheable Bufferable
  assign m_axi_awprot  = 3'b000;
  assign m_axi_awqos   = 4'b0000;

  // AXI4 Write Data channel (all zeros, full byte strobe)
  assign m_axi_wvalid  = w_valid_q;
  assign m_axi_wdata   = '0;
  assign m_axi_wstrb   = {STRB_W{1'b1}};
  assign m_axi_wlast   = (w_beat_q == BEAT_W'(BURST_BEATS - 1));

  // AXI4 Write Response channel
  assign m_axi_bready  = 1'b1;

  // AXI4 Read channels (permanently idle)
  assign m_axi_arvalid = 1'b0;
  assign m_axi_arid    = '0;
  assign m_axi_araddr  = '0;
  assign m_axi_arlen   = 8'd0;
  assign m_axi_arsize  = 3'(BEAT_SHIFT);
  assign m_axi_arburst = 2'b01;
  assign m_axi_arlock  = 1'b0;
  assign m_axi_arcache = 4'b0000;
  assign m_axi_arprot  = 3'b000;
  assign m_axi_arqos   = 4'b0000;
  assign m_axi_rready  = 1'b1;

  wire _unused_ok = &{
    1'b0, m_axi_bid, m_axi_arready, m_axi_rvalid, m_axi_rid, m_axi_rdata, m_axi_rresp, m_axi_rlast
  };

endmodule
