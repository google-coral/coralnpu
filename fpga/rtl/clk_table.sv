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
// System Clock Table & DDR4 Control/Status Register Block (0x4000_1000)
//
// Register Map (32-bit words):
//   0x00 (RO): MAGIC           = 0x434C4B54 ("CLKT")
//   0x04 (RO): MAIN_FREQ_MHZ   = MainFreqMhz
//   0x08 (RO): ISP_FREQ_MHZ    = IspFreqMhz
//   0x0C (RO): SPIM_FREQ_MHZ   = SpimFreqMhz
//   0x10 (RO): DDR_STATUS
//              [0]     calib_complete (2-FF synced from DDR4 UI domain)
//              [1]     scrub_busy     (2-FF synced)
//              [2]     scrub_done     (2-FF synced)
//              [3]     scrub_err      (2-FF synced)
//              [15:8]  DdrDataWidthBytes (default 64 = 512-bit)
//              [23:16] DdrAddrBits       (default 34 = 16 GiB)
//   0x14 (RW): DDR_WINDOW_CTRL
//              [2:0]   ddr_bank         (reset 3'd1 -> maps RV32 0x8000_0000
//                                        window to physical 0x0_8000_0000;
//                                        values 0..7 address full 16 GiB)
//              [8]     gate_slverr_mode (reset 1'b1 -> return SLVERR while
//                                        !(calib_complete && scrub_done);
//                                        0 -> stall until ready)
// =============================================================================

module clk_table
  import tlul_pkg::*;
  import coralnpu_tlul_pkg_32::*;
#(
    parameter int MainFreqMhz       = 50,
    parameter int IspFreqMhz        = 10,
    parameter int SpimFreqMhz       = 100,
    parameter int DdrDataWidthBytes = 64,
    parameter int DdrAddrBits       = 34
) (
    input clk_i,
    input rst_ni,

    // TileLink-UL Interface
    input  coralnpu_tlul_pkg_32::tl_h2d_t tl_i,
    output coralnpu_tlul_pkg_32::tl_d2h_t tl_o,

    // Integrity Error Signal
    output logic intg_error_o,

    // DDR4 Status Inputs (asynchronous from c0_ddr4_ui_clk; 2-FF synced internally)
    input logic ddr_calib_done_i = 1'b0,
    input logic ddr_scrub_busy_i = 1'b0,
    input logic ddr_scrub_done_i = 1'b0,
    input logic ddr_scrub_err_i = 1'b0,

    // DDR4 Window & Ready-Gate Control Outputs (in clk_i domain)
    output logic [2:0] ddr_bank_o,
    output logic       ddr_gate_slverr_o
);

  typedef enum logic [2:0] {
    AddrMagic         = 3'h0,  // 0x00
    AddrMain          = 3'h1,  // 0x04
    AddrIsp           = 3'h2,  // 0x08
    AddrSpim          = 3'h3,  // 0x0C
    AddrDdrStatus     = 3'h4,  // 0x10
    AddrDdrWindowCtrl = 3'h5   // 0x14
  } addr_e;

  assign intg_error_o = 1'b0;

  // 2-FF CDC synchronizers for DDR4 status bits into clk_i domain
  (* ASYNC_REG = "TRUE" *)logic [3:0] ddr_stat_s0_q;
  (* ASYNC_REG = "TRUE" *)logic [3:0] ddr_stat_s1_q;

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) begin
      ddr_stat_s0_q <= 4'b0;
      ddr_stat_s1_q <= 4'b0;
    end else begin
      ddr_stat_s0_q <= {ddr_scrub_err_i, ddr_scrub_done_i, ddr_scrub_busy_i, ddr_calib_done_i};
      ddr_stat_s1_q <= ddr_stat_s0_q;
    end
  end

  // RW control registers
  logic [2:0] ddr_bank_q;
  logic ddr_gate_slverr_q;

  wire is_write = tl_i.a_valid && tl_o.a_ready &&
                  ((tl_i.a_opcode == PutFullData) || (tl_i.a_opcode == PutPartialData));

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) begin
      ddr_bank_q        <= 3'd1;  // Preserves legacy RV32 0x8000_0000 -> PA 0x0_8000_0000
      ddr_gate_slverr_q <= 1'b1;  // Fast SLVERR before DDR calib+scrub completes
    end else if (is_write && (tl_i.a_address[4:2] == AddrDdrWindowCtrl)) begin
      if (tl_i.a_mask[0]) begin
        ddr_bank_q <= tl_i.a_data[2:0];
      end
      if (tl_i.a_mask[1]) begin
        ddr_gate_slverr_q <= tl_i.a_data[8];
      end
    end
  end

  assign ddr_bank_o        = ddr_bank_q;
  assign ddr_gate_slverr_o = ddr_gate_slverr_q;

  logic [31:0] rdata;
  always_comb begin
    rdata = 32'h0;
    unique case (tl_i.a_address[4:2])
      AddrMagic: rdata = 32'h434C4B54;  // "CLKT"
      AddrMain:  rdata = 32'(MainFreqMhz);
      AddrIsp:   rdata = 32'(IspFreqMhz);
      AddrSpim:  rdata = 32'(SpimFreqMhz);
      AddrDdrStatus: begin
        rdata = {8'h00, 8'(DdrAddrBits), 8'(DdrDataWidthBytes), 4'h0, ddr_stat_s1_q};
      end
      AddrDdrWindowCtrl: begin
        rdata = {23'h0, ddr_gate_slverr_q, 5'h0, ddr_bank_q};
      end
      default:   rdata = 32'h0;
    endcase
  end

  tl_d_op_e d_opcode;
  assign d_opcode = (tl_i.a_opcode == Get) ? AccessAckData : AccessAck;

  // Simple combinational response (matches standard TLUL leaf pattern).
  // Xbar owns integrity gen on the device D channel, so leave user fields 0.
  assign tl_o.a_ready = tl_i.d_ready;
  assign tl_o.d_valid = tl_i.a_valid;
  assign tl_o.d_opcode = d_opcode;
  assign tl_o.d_param = 3'h0;
  assign tl_o.d_size = tl_i.a_size;
  assign tl_o.d_source = tl_i.a_source;
  assign tl_o.d_sink = 1'b0;
  assign tl_o.d_data = rdata;
  assign tl_o.d_user.rsp_intg = '0;
  assign tl_o.d_user.data_intg = '0;
  assign tl_o.d_error = 1'b0;
endmodule
