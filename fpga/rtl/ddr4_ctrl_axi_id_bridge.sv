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
// AXI4 -> AXI4-Lite ID-Preserving Bridge for MIG v2.2 S_AXI_CTRL
//
// CoralNPU's `ddr_ctrl` TileLink-to-AXI converter (`TLUL2Axi` + `TlulIdRemapper`)
// requires returned `RID` and `BID` to match the issued `ARID` and `AWID` so
// responses route back through `ddr_ctrl_bridge` (128b->32b) and `TlulSocketM1`
// to the originating host (`coralnpu_core`, `spi2tlul`, or `wide_spi2tlul`).
//
// Xilinx MIG v2.2 `C0_DDR4_S_AXI_CTRL` is an AXI4-Lite slave with no ID ports,
// single outstanding transaction semantics, and holds `awready`/`arready` low
// until `c0_init_calib_complete` asserts.
//
// This bridge:
//   1. Serializes to 1 in-flight read and 1 in-flight write, latching
//      `s_axi_arid` / `s_axi_awid` on handshake and echoing them back on
//      `s_axi_rid` / `s_axi_bid` with `s_axi_rlast = 1'b1`.
//   2. Enforces AW-before-W ordering toward MIG (`axi_ctrl_write` only asserts
//      `wready` after `awhandshake`), adding zero extra latency.
//   3. Guards pre-calibration accesses (`calib_done_i == 0`): when
//      `slverr_mode_i == 1`, cleanly terminates AW+W / AR with `SLVERR` (2'b10)
//      and the preserved ID instead of stalling the host bus indefinitely.
// =============================================================================

module ddr4_ctrl_axi_id_bridge #(
    parameter int ADDR_W = 32,
    parameter int DATA_W = 32,
    parameter int ID_W   = 6
) (
    input logic clk,
    input logic rst_n,

    input logic calib_done_i,
    input logic slverr_mode_i,

    // Slave AXI4 interface (from coralnpu_soc.io_ddr_ctrl_axi_*)
    input  logic              s_axi_awvalid,
    output logic              s_axi_awready,
    input  logic [  ID_W-1:0] s_axi_awid,
    input  logic [ADDR_W-1:0] s_axi_awaddr,

    input  logic              s_axi_wvalid,
    output logic              s_axi_wready,
    input  logic [DATA_W-1:0] s_axi_wdata,
    input  logic              s_axi_wlast,

    output logic            s_axi_bvalid,
    input  logic            s_axi_bready,
    output logic [ID_W-1:0] s_axi_bid,
    output logic [     1:0] s_axi_bresp,

    input  logic              s_axi_arvalid,
    output logic              s_axi_arready,
    input  logic [  ID_W-1:0] s_axi_arid,
    input  logic [ADDR_W-1:0] s_axi_araddr,

    output logic              s_axi_rvalid,
    input  logic              s_axi_rready,
    output logic [  ID_W-1:0] s_axi_rid,
    output logic [DATA_W-1:0] s_axi_rdata,
    output logic [       1:0] s_axi_rresp,
    output logic              s_axi_rlast,

    // Master AXI4-Lite interface (to ddr4_subsys_wrapper.S_AXI_CTRL_*)
    output logic              m_axil_awvalid,
    input  logic              m_axil_awready,
    output logic [ADDR_W-1:0] m_axil_awaddr,

    output logic              m_axil_wvalid,
    input  logic              m_axil_wready,
    output logic [DATA_W-1:0] m_axil_wdata,

    input  logic       m_axil_bvalid,
    output logic       m_axil_bready,
    input  logic [1:0] m_axil_bresp,

    output logic              m_axil_arvalid,
    input  logic              m_axil_arready,
    output logic [ADDR_W-1:0] m_axil_araddr,

    input  logic              m_axil_rvalid,
    output logic              m_axil_rready,
    input  logic [DATA_W-1:0] m_axil_rdata,
    input  logic [       1:0] m_axil_rresp
);

  localparam logic [1:0] AXI_RESP_SLVERR = 2'b10;

  // ---------------------------------------------------------------------------
  // Read Channel FSM (1 in-flight AXI4-Lite read + ID echo + pre-calib gate)
  // ---------------------------------------------------------------------------
  typedef enum logic [1:0] {
    RD_IDLE   = 2'd0,
    RD_WAIT_R = 2'd1,
    RD_ERR_R  = 2'd2
  } rd_state_e;

  rd_state_e            rd_state_q;
  logic      [ID_W-1:0] rd_id_q;

  assign m_axil_araddr = s_axi_araddr;
  assign s_axi_rlast   = 1'b1;

  always_comb begin
    m_axil_arvalid = 1'b0;
    s_axi_arready  = 1'b0;
    s_axi_rvalid   = 1'b0;
    m_axil_rready  = 1'b0;
    s_axi_rid      = rd_id_q;
    s_axi_rdata    = m_axil_rdata;
    s_axi_rresp    = m_axil_rresp;

    case (rd_state_q)
      RD_IDLE: begin
        if (calib_done_i) begin
          m_axil_arvalid = s_axi_arvalid;
          s_axi_arready  = m_axil_arready;
        end else if (slverr_mode_i) begin
          s_axi_arready = 1'b1;
        end
      end

      RD_WAIT_R: begin
        s_axi_rvalid  = m_axil_rvalid;
        m_axil_rready = s_axi_rready;
      end

      RD_ERR_R: begin
        s_axi_rvalid = 1'b1;
        s_axi_rdata  = '0;
        s_axi_rresp  = AXI_RESP_SLVERR;
      end

      default: begin
      end
    endcase
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      rd_state_q <= RD_IDLE;
      rd_id_q    <= '0;
    end else begin
      case (rd_state_q)
        RD_IDLE: begin
          if (calib_done_i) begin
            if (m_axil_arvalid && m_axil_arready) begin
              rd_id_q    <= s_axi_arid;
              rd_state_q <= RD_WAIT_R;
            end
          end else if (slverr_mode_i && s_axi_arvalid) begin
            rd_id_q    <= s_axi_arid;
            rd_state_q <= RD_ERR_R;
          end
        end

        RD_WAIT_R: begin
          if (m_axil_rvalid && s_axi_rready) begin
            rd_state_q <= RD_IDLE;
          end
        end

        RD_ERR_R: begin
          if (s_axi_rready) begin
            rd_state_q <= RD_IDLE;
          end
        end

        default: rd_state_q <= RD_IDLE;
      endcase
    end
  end

  // ---------------------------------------------------------------------------
  // Write Channel FSM (1 in-flight AXI4-Lite write + ID echo + pre-calib gate)
  // ---------------------------------------------------------------------------
  typedef enum logic [2:0] {
    WR_IDLE   = 3'd0,
    WR_WAIT_W = 3'd1,
    WR_WAIT_B = 3'd2,
    WR_ERR_W  = 3'd3,
    WR_ERR_B  = 3'd4
  } wr_state_e;

  wr_state_e            wr_state_q;
  logic      [ID_W-1:0] wr_id_q;

  assign m_axil_awaddr = s_axi_awaddr;
  assign m_axil_wdata  = s_axi_wdata;

  always_comb begin
    m_axil_awvalid = 1'b0;
    s_axi_awready  = 1'b0;
    m_axil_wvalid  = 1'b0;
    s_axi_wready   = 1'b0;
    s_axi_bvalid   = 1'b0;
    m_axil_bready  = 1'b0;
    s_axi_bid      = wr_id_q;
    s_axi_bresp    = m_axil_bresp;

    case (wr_state_q)
      WR_IDLE: begin
        if (calib_done_i) begin
          m_axil_awvalid = s_axi_awvalid;
          s_axi_awready  = m_axil_awready;
        end else if (slverr_mode_i) begin
          s_axi_awready = 1'b1;
        end
      end

      WR_WAIT_W: begin
        m_axil_wvalid = s_axi_wvalid;
        s_axi_wready  = m_axil_wready;
      end

      WR_WAIT_B: begin
        s_axi_bvalid  = m_axil_bvalid;
        m_axil_bready = s_axi_bready;
      end

      WR_ERR_W: begin
        s_axi_wready = 1'b1;
      end

      WR_ERR_B: begin
        s_axi_bvalid = 1'b1;
        s_axi_bresp  = AXI_RESP_SLVERR;
      end

      default: begin
      end
    endcase
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      wr_state_q <= WR_IDLE;
      wr_id_q    <= '0;
    end else begin
      case (wr_state_q)
        WR_IDLE: begin
          if (calib_done_i) begin
            if (m_axil_awvalid && m_axil_awready) begin
              wr_id_q    <= s_axi_awid;
              wr_state_q <= WR_WAIT_W;
            end
          end else if (slverr_mode_i && s_axi_awvalid) begin
            wr_id_q    <= s_axi_awid;
            wr_state_q <= WR_ERR_W;
          end
        end

        WR_WAIT_W: begin
          if (m_axil_wvalid && m_axil_wready) begin
            wr_state_q <= WR_WAIT_B;
          end
        end

        WR_WAIT_B: begin
          if (m_axil_bvalid && s_axi_bready) begin
            wr_state_q <= WR_IDLE;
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

endmodule
