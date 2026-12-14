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
// AXI4 DDR4 Readiness Gate (ddr4_ready_gate)
//
// Guards the SoC's 512-bit AXI4 memory port until DDR4 calibration AND full
// 16 GiB ECC scrubbing have completed (`ddr_ready_i == 1`).
//   - When `ddr_ready_i == 1` and idle: zero-cycle combinational pass-through.
//   - When `ddr_ready_i == 0` and `slverr_mode_i == 1` (default): cleanly
//     consumes incoming AW+W or AR bursts and responds with AXI4 SLVERR (2'b10)
//     so an early DDR access never wedges the TileLink crossbar or SPI loader.
//   - When `ddr_ready_i == 0` and `slverr_mode_i == 0`: cleanly deasserts
//     s_axi_awready/s_axi_arready to stall requests until DDR becomes ready.
// =============================================================================

module ddr4_ready_gate #(
    parameter int ADDR_W = 34,
    parameter int DATA_W = 512,
    parameter int ID_W   = 4
) (
    input logic clk,
    input logic rst_n,

    input logic ddr_ready_i,
    input logic slverr_mode_i,

    // Slave AXI4 interface (from SoC / reg slice)
    input  logic              s_axi_awvalid,
    output logic              s_axi_awready,
    input  logic [  ID_W-1:0] s_axi_awid,
    input  logic [ADDR_W-1:0] s_axi_awaddr,
    input  logic [       7:0] s_axi_awlen,
    input  logic [       2:0] s_axi_awsize,
    input  logic [       1:0] s_axi_awburst,
    input  logic              s_axi_awlock,
    input  logic [       3:0] s_axi_awcache,
    input  logic [       2:0] s_axi_awprot,
    input  logic [       3:0] s_axi_awqos,

    input  logic                s_axi_wvalid,
    output logic                s_axi_wready,
    input  logic [  DATA_W-1:0] s_axi_wdata,
    input  logic [DATA_W/8-1:0] s_axi_wstrb,
    input  logic                s_axi_wlast,

    output logic            s_axi_bvalid,
    input  logic            s_axi_bready,
    output logic [ID_W-1:0] s_axi_bid,
    output logic [     1:0] s_axi_bresp,

    input  logic              s_axi_arvalid,
    output logic              s_axi_arready,
    input  logic [  ID_W-1:0] s_axi_arid,
    input  logic [ADDR_W-1:0] s_axi_araddr,
    input  logic [       7:0] s_axi_arlen,
    input  logic [       2:0] s_axi_arsize,
    input  logic [       1:0] s_axi_arburst,
    input  logic              s_axi_arlock,
    input  logic [       3:0] s_axi_arcache,
    input  logic [       2:0] s_axi_arprot,
    input  logic [       3:0] s_axi_arqos,

    output logic              s_axi_rvalid,
    input  logic              s_axi_rready,
    output logic [  ID_W-1:0] s_axi_rid,
    output logic [DATA_W-1:0] s_axi_rdata,
    output logic [       1:0] s_axi_rresp,
    output logic              s_axi_rlast,

    // Master AXI4 interface (to ddr4_subsys S_AXI_MEM)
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

  localparam logic [1:0] AXI_RESP_SLVERR = 2'b10;

  // ---------------------------------------------------------------------------
  // Write Channel Gate FSM & Downstream In-Flight Tracking
  // ---------------------------------------------------------------------------
  typedef enum logic [1:0] {
    WR_IDLE  = 2'd0,
    WR_ERR_W = 2'd1,
    WR_ERR_B = 2'd2
  } wr_state_e;

  wr_state_e wr_state_q;
  logic [ID_W-1:0] wr_err_id_q;
  logic [7:0] wr_aw_inflight_q;
  logic [7:0] wr_w_inflight_q;

  wire wr_passthru = ddr_ready_i && (wr_state_q == WR_IDLE);
  wire wr_can_err  = (!ddr_ready_i) && slverr_mode_i && (wr_state_q == WR_IDLE) &&
                     (wr_aw_inflight_q == 8'd0) && (wr_w_inflight_q == 8'd0);

  // Downstream AW/W/B assignments
  assign m_axi_awid    = s_axi_awid;
  assign m_axi_awaddr  = s_axi_awaddr;
  assign m_axi_awlen   = s_axi_awlen;
  assign m_axi_awsize  = s_axi_awsize;
  assign m_axi_awburst = s_axi_awburst;
  assign m_axi_awlock  = s_axi_awlock;
  assign m_axi_awcache = s_axi_awcache;
  assign m_axi_awprot  = s_axi_awprot;
  assign m_axi_awqos   = s_axi_awqos;

  assign m_axi_wdata   = s_axi_wdata;
  assign m_axi_wstrb   = s_axi_wstrb;
  assign m_axi_wlast   = s_axi_wlast;

  always_comb begin
    m_axi_awvalid = 1'b0;
    s_axi_awready = 1'b0;
    m_axi_wvalid  = 1'b0;
    s_axi_wready  = 1'b0;
    s_axi_bvalid  = 1'b0;
    m_axi_bready  = 1'b0;
    s_axi_bid     = m_axi_bid;
    s_axi_bresp   = m_axi_bresp;

    case (wr_state_q)
      WR_IDLE: begin
        // Forward any in-flight downstream B responses cleanly.
        s_axi_bvalid = m_axi_bvalid;
        m_axi_bready = s_axi_bready;
        if (wr_passthru) begin
          m_axi_awvalid = s_axi_awvalid;
          s_axi_awready = m_axi_awready;
          m_axi_wvalid  = s_axi_wvalid;
          s_axi_wready  = m_axi_wready;
        end else if (wr_w_inflight_q != 8'd0) begin
          // Drain remaining W beats for an AW already accepted downstream.
          m_axi_wvalid = s_axi_wvalid;
          s_axi_wready = m_axi_wready;
        end else if (wr_can_err) begin
          s_axi_awready = 1'b1;
        end
      end

      WR_ERR_W: begin
        s_axi_wready = 1'b1;
      end

      WR_ERR_B: begin
        s_axi_bvalid = 1'b1;
        s_axi_bid    = wr_err_id_q;
        s_axi_bresp  = AXI_RESP_SLVERR;
      end

      default: begin
      end
    endcase
  end

  wire m_aw_fire = m_axi_awvalid && m_axi_awready;
  wire m_wlast_fire = m_axi_wvalid && m_axi_wready && m_axi_wlast;
  wire m_b_fire = m_axi_bvalid && m_axi_bready;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      wr_state_q       <= WR_IDLE;
      wr_err_id_q      <= '0;
      wr_aw_inflight_q <= 8'd0;
      wr_w_inflight_q  <= 8'd0;
    end else begin
      wr_aw_inflight_q <= wr_aw_inflight_q + (m_aw_fire ? 8'd1 : 8'd0) - (m_b_fire ? 8'd1 : 8'd0);
      wr_w_inflight_q <= wr_w_inflight_q + (m_aw_fire ? 8'd1 : 8'd0) - (m_wlast_fire ? 8'd1 : 8'd0);

      case (wr_state_q)
        WR_IDLE: begin
          if (wr_can_err && s_axi_awvalid) begin
            wr_err_id_q <= s_axi_awid;
            wr_state_q  <= WR_ERR_W;
          end
        end

        WR_ERR_W: begin
          if (s_axi_wvalid && s_axi_wlast) begin
            wr_state_q <= WR_ERR_B;
          end
        end

        WR_ERR_B: begin
          if (s_axi_bready) begin
            wr_state_q <= WR_IDLE;
          end
        end

        default: wr_state_q <= WR_IDLE;
      endcase
    end
  end

  // ---------------------------------------------------------------------------
  // Read Channel Gate FSM & Downstream In-Flight Tracking
  // ---------------------------------------------------------------------------
  typedef enum logic [0:0] {
    RD_IDLE  = 1'b0,
    RD_ERR_R = 1'b1
  } rd_state_e;

  rd_state_e rd_state_q;
  logic [ID_W-1:0] rd_err_id_q;
  logic [7:0] rd_err_rem_q;
  logic [7:0] rd_inflight_q;

  wire rd_passthru = ddr_ready_i && (rd_state_q == RD_IDLE);
  wire rd_can_err  = (!ddr_ready_i) && slverr_mode_i && (rd_state_q == RD_IDLE) &&
                     (rd_inflight_q == 8'd0);

  assign m_axi_arid    = s_axi_arid;
  assign m_axi_araddr  = s_axi_araddr;
  assign m_axi_arlen   = s_axi_arlen;
  assign m_axi_arsize  = s_axi_arsize;
  assign m_axi_arburst = s_axi_arburst;
  assign m_axi_arlock  = s_axi_arlock;
  assign m_axi_arcache = s_axi_arcache;
  assign m_axi_arprot  = s_axi_arprot;
  assign m_axi_arqos   = s_axi_arqos;

  always_comb begin
    m_axi_arvalid = 1'b0;
    s_axi_arready = 1'b0;
    s_axi_rvalid  = 1'b0;
    m_axi_rready  = 1'b0;
    s_axi_rid     = m_axi_rid;
    s_axi_rdata   = m_axi_rdata;
    s_axi_rresp   = m_axi_rresp;
    s_axi_rlast   = m_axi_rlast;

    case (rd_state_q)
      RD_IDLE: begin
        // Forward any in-flight downstream R responses cleanly.
        s_axi_rvalid = m_axi_rvalid;
        m_axi_rready = s_axi_rready;
        if (rd_passthru) begin
          m_axi_arvalid = s_axi_arvalid;
          s_axi_arready = m_axi_arready;
        end else if (rd_can_err) begin
          s_axi_arready = 1'b1;
        end
      end

      RD_ERR_R: begin
        s_axi_rvalid = 1'b1;
        s_axi_rid    = rd_err_id_q;
        s_axi_rdata  = '0;
        s_axi_rresp  = AXI_RESP_SLVERR;
        s_axi_rlast  = (rd_err_rem_q == 8'd0);
      end

      default: begin
      end
    endcase
  end

  wire m_ar_fire = m_axi_arvalid && m_axi_arready;
  wire m_rlast_fire = m_axi_rvalid && m_axi_rready && m_axi_rlast;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      rd_state_q    <= RD_IDLE;
      rd_err_id_q   <= '0;
      rd_err_rem_q  <= 8'd0;
      rd_inflight_q <= 8'd0;
    end else begin
      rd_inflight_q <= rd_inflight_q + (m_ar_fire ? 8'd1 : 8'd0) - (m_rlast_fire ? 8'd1 : 8'd0);

      case (rd_state_q)
        RD_IDLE: begin
          if (rd_can_err && s_axi_arvalid) begin
            rd_err_id_q  <= s_axi_arid;
            rd_err_rem_q <= s_axi_arlen;
            rd_state_q   <= RD_ERR_R;
          end
        end

        RD_ERR_R: begin
          if (s_axi_rready) begin
            if (rd_err_rem_q == 8'd0) begin
              rd_state_q <= RD_IDLE;
            end else begin
              rd_err_rem_q <= rd_err_rem_q - 8'd1;
            end
          end
        end

        default: rd_state_q <= RD_IDLE;
      endcase
    end
  end

endmodule
