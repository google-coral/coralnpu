// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Test harness pairing Sram with a ClockGate whose enable has a combinational
// dependency on Sram.rdata (mirroring core/fetch clock-gating). This exercises
// IEEE 1800 active-vs-NBA ordering so synchronous readers across both ungated
// and clock-gated domains observe 1-cycle SRAM latency without shoot-through.
module SramTestHarness (
    input  logic         clock,
    input  logic         cg_enable,
    input  logic         enable,
    input  logic         write,
    input  logic [  6:0] addr,
    input  logic [127:0] wdata,
    input  logic [ 15:0] wmask,
    output logic [127:0] sram_rdata,
    output logic         sram_rvalid,
    output logic [127:0] ungated_captured,
    output logic [127:0] gated_captured
);
  logic gated_clk;
  logic cg_en_eff;

  assign cg_en_eff = cg_enable | sram_rdata[127];

  ClockGate u_cg (
      .clk_i (clock),
      .enable(cg_en_eff),
      .te    (1'b0),
      .clk_o (gated_clk)
  );

  Sram #(
      .NUM_ENTRIES(128),
      .GLOBAL_BASE_ADDR(0)
  ) u_sram (
      .clock (clock),
      .enable(enable),
      .write (write),
      .addr  (addr),
      .wdata (wdata),
      .wmask (wmask),
      .rdata (sram_rdata),
      .rvalid(sram_rvalid)
  );

  always_ff @(posedge clock) begin
    ungated_captured <= sram_rdata;
  end

  always_ff @(posedge gated_clk) begin
    gated_captured <= sram_rdata;
  end
endmodule
