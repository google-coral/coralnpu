// Copyright 2024 Google LLC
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

// A module that assembles RVVInstructions into RVVCmd before storing into the
// RVVInstructionQueue. It's also responsible for handling architectural
// configuration state (ie. LMUL, SEW). Inputs to this module maybe unaligned
// (ie [invalid, valid, valid, invalid]) while outputs will always be aligned
// (ie [valid, valid, invalid, invalid]).
// Arguments from the scalar register file (for vx or configuration
// instructions) arrive one cycle after the Instruction is dispatched, so this
// module introduces one cycle of latency before putting the command into the
// queue.
module RvvFrontEnd#(parameter N = 4,
                    parameter CAPACITYBITS=$clog2(2*N + 1),
                    parameter REDUCE_LMUL = 1,
                    type RegDataT = logic [31:0],
                    type RegAddrT = logic [4:0])
(
  input clk,
  input rstn,

  input logic [`VSTART_WIDTH-1:0]     vstart_i,
  input logic                         vstart_valid_i,
  input logic [`VCSR_VXRM_WIDTH-1:0]  vxrm_i,
  input logic [`VCSR_VXSAT_WIDTH-1:0] vxsat_i,
  input logic [2:0]                   frm_i,
  input logic                         flush_i,
  input logic                         lsu_vl_update_valid_i,
  input logic [`VL_WIDTH-1:0]         lsu_vl_update_data_i,

  // Instruction input.
  input logic [N-1:0] inst_valid_i,
  input RVVInstruction [N-1:0] inst_data_i,
  output logic [N-1:0] inst_ready_o,
  // Vector arithmetic that is illegal under the current vtype, mtype or frm.
  output logic [N-1:0] inst_illegal_o,

  // Register file input
  input logic [(2*N)-1:0] reg_read_valid_i,
  input RegDataT [(2*N)-1:0] reg_read_data_i,

  // Floating point register file input (scalar rs1 for OPFVF instructions).
  input RegDataT [N-1:0] freg_read_data_i,

  // Scalar Regfile writeback for configuration functions.
  output logic [N-1:0] reg_write_valid_o,
  output RegAddrT [N-1:0] reg_write_addr_o,
  output RegDataT [N-1:0] reg_write_data_o,

  // Command output.
  output logic [N-1:0] cmd_valid_o,
  output RVVCmd [N-1:0] cmd_data_o,
  input logic [CAPACITYBITS-1:0] queue_capacity_i,  // Number of elements that can be enqueued
  output logic [CAPACITYBITS-1:0] queue_capacity_o,

  // Trap output.
  output logic trap_valid_o,
  output RVVInstruction trap_data_o,

  // Config state
  output config_state_valid,
  output RVVConfigState config_state,

  // VME configuration writeback per lane
  output logic [N-1:0] vme_mtype_valid_o,
  output RegDataT [N-1:0] vme_mtype_data_o,
  output logic [N-1:0][`ROB_TAG_WIDTH-1:0] vme_mtype_tag_o
);
  localparam COUNTBITS = $clog2(N + 1);
  typedef logic [COUNTBITS-1:0] count_t;
  typedef logic [CAPACITYBITS-1:0] capacity_t;

  // vtype architectural state
  logic vill;
  RVVConfigState config_state_q;

  // Instructions to assemble into commands
  logic [N-1:0] valid_inst_q;     // If the instruction in this slot is valid
  count_t valid_inst_count_q;     // The sum of valid_inst_q
  RVVInstruction inst_q [N-1:0];  // The instruction in the slot

  // State, for time being lets do not state forwarding for timing
  logic config_state_reduction;
  always_comb begin
    config_state_reduction = 1;
    for (int i = 0; i < N; i++) begin
      config_state_reduction = config_state_reduction & (!valid_inst_q[i]);
    end
  end
  assign config_state_valid = config_state_reduction;
  assign config_state = config_state_q;

  capacity_t queue_capacity;
  assign queue_capacity_o = queue_capacity;
  always_comb begin
    queue_capacity = queue_capacity_i - capacity_t'(valid_inst_count_q);
  end

  // Ready depends only on registered queue occupancy, never on inst_valid_i,
  // so the dispatch valid/ready handshake has no combinational cycle.
  for (genvar gi = 0; gi < N; gi++) begin : g_ready
    assign inst_ready_o[gi] = (capacity_t'(gi) < queue_capacity);
  end
  logic inst_accepted [N-1:0];
  count_t valid_inst_count_d;
  always_comb begin
    valid_inst_count_d = 0;
    for (int i = 0; i < N; i++) begin
      inst_accepted[i] = inst_ready_o[i] && inst_valid_i[i];
      valid_inst_count_d += count_t'(inst_accepted[i]);
    end
  end

  always_ff @(posedge clk or negedge rstn) begin
    if (!rstn) begin
      for (int i = 0; i < N; i++) begin
        valid_inst_q[i] <= 0;
      end
      valid_inst_count_q <= 0;
    end else if (flush_i) begin
      for (int i = 0; i < N; i++) begin
        valid_inst_q[i] <= 0;
      end
      valid_inst_count_q <= 0;
    end else begin
      for (int i = 0; i < N; i++) begin
        valid_inst_q[i] <= inst_accepted[i];
      end
      valid_inst_count_q <= valid_inst_count_d;
    end
  end

  always_ff @(posedge clk) begin
    for (int i = 0; i < N; i++) begin
      inst_q[i] <= inst_accepted[i] ? inst_data_i[i] : inst_q[i];
    end
  end

  // Update configuration architectural state
  RVVConfigState inst_config_state [N:0];
  RegDataT avl [N-1:0];
  RegDataT vlmax [N-1:0];
  logic vconfig_change [N-1:0];
  logic setvl_reserved_bits [N-1:0];
`ifdef ZVT_ON
  // tm = min(tm, LMUL*EVE, ETE) = min(tm, 16)
  localparam logic [13:0] TILE_EDGE_DIM = 14'd16;
  // VME (Zvt) msettm / msettk write rd with the new field value (and do not
  // set vl). msettn falls through the vconfig_change path which already writes
  // vl-to-rd.
  logic mset_writes_rd [N-1:0];
  logic [31:0] mset_rd_data [N-1:0];
  logic mset_illegal_trap [N-1:0];
  logic is_msettn [N-1:0];
  logic is_msettype [N-1:0];
`endif

  function automatic RVVLMUL compute_reduced_lmul(
      input RVVSEW sew,
      input logic [`VL_WIDTH-1:0] vl,
      input RVVLMUL default_lmul
  );
    logic [`VL_WIDTH-1:0] vl_m1;
    compute_reduced_lmul = default_lmul;
    vl_m1 = (vl == (`VL_WIDTH)'('b0)) ? (`VL_WIDTH)'('b0) : (vl - (`VL_WIDTH)'('b1));
    unique case (sew)
      SEW8: begin
        if (vl_m1[`VL_WIDTH-2+:2] != 'b00) begin
          // vl from VLEN/2+1 to VLEN
          compute_reduced_lmul = LMUL8;
        end else if (vl_m1[`VL_WIDTH-3] == 'b1) begin
          // vl from VLEN/4+1 to VLEN/2
          compute_reduced_lmul = LMUL4;
        end else if (vl_m1[`VL_WIDTH-4] == 'b1) begin
          // vl from VLEN/8+1 to VLEN/4
          compute_reduced_lmul = LMUL2;
        end else if (vl_m1[`VL_WIDTH-5] == 'b1) begin
          // vl from VLEN/16+1 to VLEN/8
          compute_reduced_lmul = LMUL1;
        end else if (vl_m1[`VL_WIDTH-6] == 'b1) begin
          // vl from VLEN/32+1 to VLEN/16
          compute_reduced_lmul = LMUL1_2;
        end else begin
          // vl from 0 to VLEN/32
          compute_reduced_lmul = LMUL1_4;
        end
      end
      SEW16: begin
        if (vl_m1[`VL_WIDTH-3+:2] != 'b00) begin
          // vl from VLEN/4+1 to VLEN/2
          compute_reduced_lmul = LMUL8;
        end else if (vl_m1[`VL_WIDTH-4] == 'b1) begin
          // vl from VLEN/8+1 to VLEN/4
          compute_reduced_lmul = LMUL4;
        end else if (vl_m1[`VL_WIDTH-5] == 'b1) begin
          // vl from VLEN/16+1 to VLEN/8
          compute_reduced_lmul = LMUL2;
        end else if (vl_m1[`VL_WIDTH-6] == 'b1) begin
          // vl from VLEN/32+1 to VLEN/16
          compute_reduced_lmul = LMUL1;
        end else if (vl_m1[`VL_WIDTH-7] == 'b1) begin
          // vl from VLEN/64+1 to VLEN/32
          compute_reduced_lmul = LMUL1_2;
        end else begin
          // vl from 0 to VLEN/64
          compute_reduced_lmul = LMUL1_4;
        end
      end
      SEW32: begin
        if (vl_m1[`VL_WIDTH-4+:2] != 'b00) begin
          // vl from VLEN/8+1 to VLEN/4
          compute_reduced_lmul = LMUL8;
        end else if (vl_m1[`VL_WIDTH-5] == 'b1) begin
          // vl from VLEN/16+1 to VLEN/8
          compute_reduced_lmul = LMUL4;
        end else if (vl_m1[`VL_WIDTH-6] == 'b1) begin
          // vl from VLEN/32+1 to VLEN/16
          compute_reduced_lmul = LMUL2;
        end else if (vl_m1[`VL_WIDTH-7] == 'b1) begin
          // vl from VLEN/64+1 to VLEN/32
          compute_reduced_lmul = LMUL1;
        end else if (vl_m1[`VL_WIDTH-8] == 'b1) begin
          // vl from VLEN/128+1 to VLEN/64
          compute_reduced_lmul = LMUL1_2;
        end else begin
          // vl from 0 to VLEN/128
          compute_reduced_lmul = LMUL1_4;
        end
      end
    endcase
  endfunction

  always_comb begin
    inst_config_state[0] = config_state_q;
    if (vstart_valid_i) begin
      inst_config_state[0].vstart = vstart_i;
    end
    inst_config_state[0].xrm = RVVXRM'(vxrm_i);
    inst_config_state[0].xsat = vxsat_i;
`ifdef ZVE32F_ON
    inst_config_state[0].frm = RVFRM'(frm_i);
`endif  // ZVE32F_ON
    for (int i = 0; i < N; i++) begin
      inst_config_state[i+1] = inst_config_state[i];
      if (valid_inst_q[i]) begin
        inst_config_state[i+1].vstart = 0;
      end
      avl[i] = 0;
      vlmax[i] = 0;
      vconfig_change[i] = 0;
      setvl_reserved_bits[i] = 0;
`ifdef ZVT_ON
      mset_writes_rd[i] = 0;
      mset_rd_data[i] = 0;
      mset_illegal_trap[i] = 0;
      is_msettn[i] = 0;
      is_msettype[i] = 0;
`endif

      if (valid_inst_q[i] &&
          (inst_q[i].opcode == RVV) &&
          (inst_q[i].bits[7:5] == 3'b111)) begin
        if (inst_q[i].bits[24] == 0) begin  // vsetvli
          // Set AVL based on encoding (see Section 6.2 of RVV spec)
          unique case (inst_q[i].bits[12:8])
            0: unique case (inst_q[i].bits[4:0])
              0:  avl[i] = inst_config_state[i].vl;  // rd = x0, rs1 = x0
              default: avl[i] = 32'hFFFFFFFF;        // rd != x0, rs1 = x0
            endcase
            default: avl[i] = reg_read_data_i[2*i];  // rs1 != x0
          endcase

          inst_config_state[i+1].lmul_orig = RVVLMUL'(inst_q[i].bits[15:13]);
          inst_config_state[i+1].sew = RVVSEW'(inst_q[i].bits[18:16]);
          inst_config_state[i+1].ta = inst_q[i].bits[19];
          inst_config_state[i+1].ma = inst_q[i].bits[20];
          setvl_reserved_bits[i] = |inst_q[i].bits[23:22];
`ifdef ZVT_ON
          // Zvt §12.1.1.4: vset[i]vl[i] instructions write zero to mtype CSR
          inst_config_state[i+1].mtwiden = 2'b00;
          inst_config_state[i+1].tk     = 3'b000;
          inst_config_state[i+1].tm     = 14'd0;
          inst_config_state[i+1].altfmt = inst_q[i].bits[21];
`endif
          vconfig_change[i] = 1;
        end else if (inst_q[i].bits[24:23] == 2'b11) begin  // vsetivli
          avl[i] =
              {{(`VL_WIDTH - 5){1'b0}}, inst_q[i].bits[12:8]};
          inst_config_state[i+1].lmul_orig = RVVLMUL'(inst_q[i].bits[15:13]);
          inst_config_state[i+1].sew = RVVSEW'(inst_q[i].bits[18:16]);
          inst_config_state[i+1].ta = inst_q[i].bits[19];
          inst_config_state[i+1].ma = inst_q[i].bits[20];
          setvl_reserved_bits[i] = inst_q[i].bits[22];
`ifdef ZVT_ON
          // Zvt §12.1.1.4: vset[i]vl[i] instructions write zero to mtype CSR
          inst_config_state[i+1].mtwiden = 2'b00;
          inst_config_state[i+1].tk     = 3'b000;
          inst_config_state[i+1].tm     = 14'd0;
          inst_config_state[i+1].altfmt = inst_q[i].bits[21];
`endif
          vconfig_change[i] = 1;
        end else if (inst_q[i].bits[24:18] == 7'b1000000) begin  // vsetvl
          // Tightened from "bits[24:23] == 2'b10" so we don't accidentally
          // catch VME mset* instructions which share the bit24=1,bit23=0
          // prefix. vsetvl proper has bits[30:25] = 000000.
          // Set AVL based on encoding (see Section 6.2 of RVV spec)
          unique case (inst_q[i].bits[12:8])
            0: unique case (inst_q[i].bits[4:0])
              0:  avl[i] = inst_config_state[i].vl;  // rd = x0, rs1 = x0
              default: avl[i] = 32'hFFFFFFFF;        // rd != x0, rs1 = x0
            endcase
            default: avl[i] = reg_read_data_i[2*i];  // rs1 != x0
          endcase
          inst_config_state[i+1].lmul_orig =
              RVVLMUL'(reg_read_data_i[(2*i) + 1][2:0]);
          inst_config_state[i+1].sew =
              RVVSEW'(reg_read_data_i[(2*i) + 1][5:3]);
          inst_config_state[i+1].ta = reg_read_data_i[(2*i) + 1][6];
          inst_config_state[i+1].ma = reg_read_data_i[(2*i) + 1][7];
          setvl_reserved_bits[i] = |reg_read_data_i[(2*i) + 1][31:9];
`ifdef ZVT_ON
          // Zvt §12.1.1.4: vset[i]vl[i] instructions write zero to mtype CSR
          inst_config_state[i+1].mtwiden = 2'b00;
          inst_config_state[i+1].tk     = 3'b000;
          inst_config_state[i+1].tm     = 14'd0;
          inst_config_state[i+1].altfmt = reg_read_data_i[(2*i) + 1][8];
`endif
          vconfig_change[i] = 1;
        end
`ifdef ZVT_ON
        // VME (Zvt §12.1.1.4) mset* family.
        // msetmtype: funct7 = 7'b1000010, rd = x0 (bits[4:0] == 5'b00000)
        else if (inst_q[i].bits[24:18] == 7'b1000010 && inst_q[i].bits[4:0] == 5'b00000) begin
          // mtype <- rs1, vtype <- rs2 (vsetvl semantics), vl <- 0.
          inst_config_state[i+1].mtwiden = reg_read_data_i[2*i][1:0];
          inst_config_state[i+1].sew =
              RVVSEW'(reg_read_data_i[(2*i) + 1][5:3]);
          inst_config_state[i+1].altfmt = reg_read_data_i[(2*i) + 1][8];
          setvl_reserved_bits[i] = |reg_read_data_i[(2*i) + 1][31:9];
          if (reg_read_data_i[2*i][1:0] != 2'b00) begin
            // Zvt §12.1.1.4: When mtwiden != 0, setting any reserved bit of rs1
            // ([31:24], [9:8], [4:2]) is an unsupported configuration (vill = 1).
            setvl_reserved_bits[i] |= |reg_read_data_i[2*i][31:24] ||
                                     |reg_read_data_i[2*i][9:8] ||
                                     |reg_read_data_i[2*i][4:2];
            // Zvt §12.1.1.4: When mtwiden != 0, vma and vta are set to 1,
            // and vlmul is derived:
            // LMUL = min(8/KMAX, 8/TWIDEN, ceil(ETE/EVE)).
            // For VLEN=128, TE=16:
            //   SEW8  -> LMUL1 (3'b000)
            //   SEW16 -> LMUL2 (3'b001)
            //   SEW32 -> LMUL4 (3'b010)
            inst_config_state[i+1].ta = 1'b1;
            inst_config_state[i+1].ma = 1'b1;
            unique case (inst_config_state[i+1].sew)
              SEW8: begin
                inst_config_state[i+1].lmul_orig = LMUL1;
                inst_config_state[i+1].tk = (reg_read_data_i[2*i][7:5] > 3'd4)
                                            ? 3'd4 : reg_read_data_i[2*i][7:5];
              end
              SEW16: begin
                inst_config_state[i+1].lmul_orig = LMUL2;
                inst_config_state[i+1].tk = (reg_read_data_i[2*i][7:5] > 3'd2)
                                            ? 3'd2 : reg_read_data_i[2*i][7:5];
              end
              SEW32: begin
                inst_config_state[i+1].lmul_orig = LMUL4;
                inst_config_state[i+1].tk = (reg_read_data_i[2*i][7:5] > 3'd1)
                                            ? 3'd1 : reg_read_data_i[2*i][7:5];
              end
              default: begin
                inst_config_state[i+1].lmul_orig = LMULRESERVED;
                inst_config_state[i+1].tk = 3'd0;
              end
            endcase
            // tm = min(tm, LMUL*EVE, ETE) = min(tm, 16)
            inst_config_state[i+1].tm = (reg_read_data_i[2*i][23:10] > TILE_EDGE_DIM)
                                        ? TILE_EDGE_DIM : reg_read_data_i[2*i][23:10];
          end else begin
            // Unconfigured (mtwiden == 0): mtype is 0, vtype takes rs2 as if by vsetvl.
            inst_config_state[i+1].tk        = 3'b000;
            inst_config_state[i+1].tm        = 14'd0;
            inst_config_state[i+1].lmul_orig =
                RVVLMUL'(reg_read_data_i[(2*i) + 1][2:0]);
            inst_config_state[i+1].ta        = reg_read_data_i[(2*i) + 1][6];
            inst_config_state[i+1].ma        = reg_read_data_i[(2*i) + 1][7];
          end
          // avl stays 0 -> vconfig_change post-processing will set vl=0 (when not vill).
          vconfig_change[i] = 1;
          is_msettype[i] = 1;
        end else if ((inst_q[i].bits[24:22] == 3'b100) &&
                     (inst_q[i].bits[20:18] == 3'b100) &&
                     (inst_q[i].bits[15:13] == 3'b100) &&
                     (inst_q[i].bits[12:10] == 3'b000) &&
                     (inst_q[i].bits[4:0] == 5'b00000)) begin  // msetmtypei
          inst_config_state[i+1].mtwiden = inst_q[i].bits[9:8];
          inst_config_state[i+1].tk     = 3'b000;
          inst_config_state[i+1].tm     = 14'd0;
          inst_config_state[i+1].sew     =
              RVVSEW'({1'b0, inst_q[i].bits[17:16]});
          inst_config_state[i+1].altfmt = inst_q[i].bits[21];
          if (inst_q[i].bits[9:8] != 2'b00) begin
            inst_config_state[i+1].ta = 1'b1;
            inst_config_state[i+1].ma = 1'b1;
            unique case (inst_config_state[i+1].sew)
              SEW8:    inst_config_state[i+1].lmul_orig = LMUL1;
              SEW16:   inst_config_state[i+1].lmul_orig = LMUL2;
              SEW32:   inst_config_state[i+1].lmul_orig = LMUL4;
              default: inst_config_state[i+1].lmul_orig = LMULRESERVED;
            endcase
          end else begin
            inst_config_state[i+1].lmul_orig = LMUL1;
            inst_config_state[i+1].ta = 1'b0;
            inst_config_state[i+1].ma = 1'b0;
          end
          vconfig_change[i] = 1;
          is_msettype[i] = 1;
        end else if ((inst_q[i].bits[24:18] == 7'b1000100) &&
                     (inst_q[i].bits[17:15] == 3'b000)) begin  // msettn / msettm / msettk
          unique case (inst_q[i].bits[14:13])
            2'b00: begin  // msettn rd, rs1
              // Zvt §12.1.1.4: msettn is not special-cased when rd and/or rs1
              // is x0; always read x[rs1] (x[x0] == 0). vconfig_change clamps
              // avl to VLMAX (which equals min(LMUL*EVE, ETE) = 16 when
              // mtwiden != 0).
              avl[i] = reg_read_data_i[2*i];
              vconfig_change[i] = 1;
              is_msettn[i] = 1;
            end
            2'b01: begin  // msettm rd, rs1 - mtype.tm <- min(rs1, TE)
              if (inst_config_state[i].mtwiden == 2'b00) begin
                mset_illegal_trap[i] = 1'b1;
                // TODO: Potentially remove if unreachable for coverage (tm/tk are already 0 when mtwiden == 0).
                inst_config_state[i+1].tm = 14'd0;
                inst_config_state[i+1].tk = 3'd0;
              end else begin
                logic [13:0] msettm_new_tm;
                msettm_new_tm = (reg_read_data_i[2*i] > {18'd0, TILE_EDGE_DIM}) ? TILE_EDGE_DIM
                                                                                : reg_read_data_i[2*i][13:0];
                inst_config_state[i+1].tm = msettm_new_tm;
                mset_writes_rd[i] = 1;
                mset_rd_data[i] = {18'd0, msettm_new_tm};
              end
            end
            2'b10: begin  // msettk rd, rs1 - mtype.tk <- min(rs1, KMAX).
              if (inst_config_state[i].mtwiden == 2'b00) begin
                mset_illegal_trap[i] = 1'b1;
                // TODO: Potentially remove if unreachable for coverage (tm/tk are already 0 when mtwiden == 0).
                inst_config_state[i+1].tm = 14'd0;
                inst_config_state[i+1].tk = 3'd0;
              end else begin
                logic [2:0] kmax;
                logic [2:0] msettk_new_tk;
                unique case (inst_config_state[i+1].sew)
                  SEW8:    kmax = 3'd4;
                  SEW16:   kmax = 3'd2;
                  SEW32:   kmax = 3'd1;
                  default: kmax = 3'd0;
                endcase
                msettk_new_tk = (reg_read_data_i[2*i] > {29'd0, kmax}) ? kmax
                                                                       : reg_read_data_i[2*i][2:0];
                inst_config_state[i+1].tk = msettk_new_tk;
                mset_writes_rd[i] = 1;
                mset_rd_data[i] = {29'd0, msettk_new_tk};
              end
            end
            default: ;
          endcase
        end
`endif  // ZVT_ON
      end

      if (vconfig_change[i]) begin
        inst_config_state[i+1].vstart = 0;
        // Compute legality of vtype.
        unique case (inst_config_state[i+1].sew)
          SEW8:
            unique case(inst_config_state[i+1].lmul_orig)
              LMULRESERVED: inst_config_state[i+1].vill = 1;
              LMUL1_8: inst_config_state[i+1].vill = 1;
              default: inst_config_state[i+1].vill = 0;
            endcase
          SEW16:
            unique case(inst_config_state[i+1].lmul_orig)
              LMULRESERVED: inst_config_state[i+1].vill = 1;
              LMUL1_8: inst_config_state[i+1].vill = 1;
              LMUL1_4: inst_config_state[i+1].vill = 1;
              default: inst_config_state[i+1].vill = 0;
            endcase
          SEW32:
            unique case(inst_config_state[i+1].lmul_orig)
              LMULRESERVED: inst_config_state[i+1].vill = 1;
              LMUL1_8: inst_config_state[i+1].vill = 1;
              LMUL1_4: inst_config_state[i+1].vill = 1;
              LMUL1_2: inst_config_state[i+1].vill = 1;
              default: inst_config_state[i+1].vill = 0;
            endcase
          default: inst_config_state[i+1].vill = 1;
        endcase
        if (setvl_reserved_bits[i]) begin
          inst_config_state[i+1].vill = 1'b1;
        end

`ifdef ZVT_ON
        if (is_msettn[i]) begin
          // Zvt §12.1.1.4: msettn only updates vl; it preserves the existing vtype (including vill).
          inst_config_state[i+1].vill = inst_config_state[i].vill;
        end else begin
          // Zvt §12.1.1.8: altfmt=1 is supported for SEW8 (Zvti8i32mm) and SEW16
          // (Zvtbf16fmm), and is illegal for SEW >= SEW32.
          if (inst_config_state[i+1].altfmt && (inst_config_state[i+1].sew >= SEW32)) begin
            inst_config_state[i+1].vill = 1'b1;
          end
          // Zvt §12.1.1.4: vill |= unsupported (SEW, TWIDEN) pair or
          // SEW * TWIDEN > ELEN. With ELEN=32 and CoralNPU Zvt extensions:
          // - SEW8  with mtwiden=2 (TWIDEN=2) -> no implemented extension
          // - SEW16 with mtwiden=3 (TWIDEN=4) -> TEW=64 > 32
          // - SEW32 with mtwiden>=2 (TWIDEN>=2) -> TEW>=64 > 32
          if (inst_config_state[i+1].mtwiden != 2'b00) begin
            if ((inst_config_state[i+1].sew == SEW8 && inst_config_state[i+1].mtwiden == 2'd2) ||
                (inst_config_state[i+1].sew == SEW16 && inst_config_state[i+1].mtwiden == 2'd3) ||
                (inst_config_state[i+1].sew == SEW32 && inst_config_state[i+1].mtwiden >= 2'd2) ||
                (inst_config_state[i+1].sew > SEW32)) begin
              inst_config_state[i+1].vill = 1'b1;
            end
          end
        end
`endif

        // Compute vl to set (saturating with necessary)
        unique case (inst_config_state[i+1].lmul_orig)
          LMUL1_8: vlmax[i] = ((`VLENB)/8) >> inst_config_state[i+1].sew;
          LMUL1_4: vlmax[i] = ((`VLENB)/4) >> inst_config_state[i+1].sew;
          LMUL1_2: vlmax[i] = ((`VLENB)/2) >> inst_config_state[i+1].sew;
          LMUL1: vlmax[i] = (`VLENB) >> inst_config_state[i+1].sew;
          LMUL2: vlmax[i] = (2*(`VLENB)) >> inst_config_state[i+1].sew;
          LMUL4: vlmax[i] = (4*(`VLENB)) >> inst_config_state[i+1].sew;
          LMUL8: vlmax[i] = (8*(`VLENB)) >> inst_config_state[i+1].sew;
          default: vlmax[i] = 0;
        endcase

        if (inst_config_state[i+1].vill) begin
          // If illegal, set to 0. See end of section 6.1 of RVV spec.
          inst_config_state[i+1].vl = 0;
          inst_config_state[i+1].sew = SEW8;
          inst_config_state[i+1].lmul = LMUL1;
          inst_config_state[i+1].lmul_orig = LMUL1;
          inst_config_state[i+1].ta = 0;
          inst_config_state[i+1].ma = 0;
`ifdef ZVT_ON
          // Zvt §12.1.1.4: if vtype.vill || mtype.mtwiden == 0: mtype = 0
          inst_config_state[i+1].mtwiden = 2'b00;
          inst_config_state[i+1].tk     = 3'b000;
          inst_config_state[i+1].tm     = 14'd0;
          inst_config_state[i+1].altfmt = 1'b0;
`endif
        end else if (avl[i] > vlmax[i]) begin
          // One possible valid impl according to 6.3 of RVV spec.
          inst_config_state[i+1].vl = vlmax[i][`VL_WIDTH-1:0];
          inst_config_state[i+1].lmul = inst_config_state[i+1].lmul_orig;
        end else begin
          inst_config_state[i+1].vl = avl[i][`VL_WIDTH-1:0];
          inst_config_state[i+1].lmul = inst_config_state[i+1].lmul_orig;
        end

        // TODO: filter out illegal lmul for widening ALU ops and non-indexed
        // LSU ops where eew>sew.
        if (REDUCE_LMUL && !inst_config_state[i+1].vill
`ifdef ZVT_ON
            && (inst_config_state[i+1].mtwiden == 2'b00)
`endif
        ) begin
          // We use vl here, it's guaranteed to be <= vlmax. This operation
          // should either reduce lmul or keep it untouched.
          // We don't need to worry about eew&emul here:
          // - the current sew&lmul is valid (does not lead to emul>8) and
          //   we don't increase it, so we cannot generate emul>8.
          // - we must keep lmul valid for the current sew, like lmul>=m1 for
          //   sew=e32. The resulting enul must also be valid.
          inst_config_state[i+1].lmul = compute_reduced_lmul(
              inst_config_state[i+1].sew,
              inst_config_state[i+1].vl,
              inst_config_state[i+1].lmul
          );
        end
      end
    end
  end

  // Propagate outputs
  logic [N-1:0] unaligned_cmd_valid;
  RVVCmd [N-1:0] unaligned_cmd_data;
  logic [N-1:0] unaligned_trap_valid;  // Should this instruction trap
  RVVInstruction [N-1:0] unaligned_trap_data;
  logic [N-1:0] is_whole_reg;
  RVVConfigState next_config_state;

  always_ff @(posedge clk or negedge rstn) begin
    if (!rstn) begin
      // Per Section 3.11 of RVV spec, the recommended state on reset is
      // vill is set, with the remain vtype bits and vl being set to 0.
      config_state_q.vill <= 1;
      config_state_q.vl <= 0;
      config_state_q.vstart <= 0;
      config_state_q.ma <= 0;
      config_state_q.ta <= 0;
      config_state_q.xrm <= RNU;
      config_state_q.xsat <= 0;
`ifdef ZVE32F_ON
      config_state_q.frm <= RVFRM'('0);
`endif  // ZVE32F_ON
      config_state_q.sew <= SEW8;
      config_state_q.lmul <= LMUL1;
      config_state_q.lmul_orig <= LMUL1;
`ifdef ZVT_ON
      // VME (Zvt) §12.1.1.2 says mtype is implicitly zero when mtwiden==0
      // ("matrix unit is not configured"). Reset to that state.
      config_state_q.altfmt  <= 1'b0;
      config_state_q.mtwiden <= 2'b00;
      config_state_q.tk     <= 3'b000;
      config_state_q.tm     <= 14'd0;
`endif
    end else begin
      // Update config state next cycle, stopping before the first trapping lane.
      config_state_q <= next_config_state;
      if (lsu_vl_update_valid_i && !flush_i) begin
        config_state_q.vl <= lsu_vl_update_data_i;
        config_state_q.lmul <= config_state_q.lmul_orig;
        if (REDUCE_LMUL && !config_state_q.vill
`ifdef ZVT_ON
            && (config_state_q.mtwiden == 2'b00)
`endif
        ) begin
          config_state_q.lmul <= compute_reduced_lmul(
              config_state_q.sew,
              lsu_vl_update_data_i,
              config_state_q.lmul_orig
          );
        end
      end
      if (flush_i || vstart_valid_i) begin
        config_state_q.vstart <= vstart_i;
      end
    end
  end

  function automatic logic [1:0] rvv_emul_shift(input logic signed [4:0] emul_log2);
    return (emul_log2 <= 5'sd0) ? 2'd0 : ((emul_log2 >= 5'sd3) ? 2'd3 : emul_log2[1:0]);
  endfunction

  function automatic logic [2:0] rvv_align_mask(input logic [1:0] shift);
    return (4'd1 << shift) - 4'd1;
  endfunction

  function automatic logic rvv_reg_aligned(input logic [4:0] reg_idx, input logic [1:0] shift);
    return (reg_idx[2:0] & rvv_align_mask(shift)) == 3'd0;
  endfunction

  function automatic logic rvv_same_group(
      input logic [4:0] reg_a, input logic [4:0] reg_b, input logic [1:0] shift);
    return ((reg_a ^ reg_b) & ~{2'b00, rvv_align_mask(shift)}) == 5'd0;
  endfunction

  function automatic logic rvv_no_group_overlap(
      input logic [4:0] reg_a, input logic [1:0] shift_a,
      input logic [4:0] reg_b, input logic [1:0] shift_b);
    return !rvv_same_group(reg_a, reg_b, (shift_a > shift_b) ? shift_a : shift_b);
  endfunction

  function automatic logic rvv_narrow_overlap_ok(
      input logic [4:0] vd, input logic [4:0] src, input logic [1:0] shift_src);
    return !rvv_same_group(vd, src, shift_src) || rvv_reg_aligned(vd, shift_src);
  endfunction

  function automatic logic rvv_widen_2to1_overlap_ok(
      input logic [4:0] vd, input logic [1:0] shift_vd,
      input logic [4:0] src, input logic signed [4:0] emul_src_log2);
    return !rvv_same_group(vd, src, shift_vd) ||
           ((emul_src_log2 >= 5'sd0) &&
            ((src[2:0] & rvv_align_mask(shift_vd)) == (3'd1 << (shift_vd - 2'd1))));
  endfunction

  function automatic logic rvv_widen_4to1_overlap_ok(
      input logic [4:0] vd, input logic [1:0] shift_vd, input logic [4:0] src);
    return !rvv_same_group(vd, src, shift_vd) ||
           ((shift_vd == 2'd2) && (src[1:0] == 2'd3)) ||
           ((shift_vd == 2'd3) && (src[2:0] == 3'd6));
  endfunction

  function automatic logic rvv_emul_valid(input logic signed [4:0] emul_log2);
    return (emul_log2 >= -5'sd2) && (emul_log2 <= 5'sd3);
  endfunction

  function automatic logic rvv_alu_is_legal_dynamic(
      input logic [24:0] bits,
      input RVVConfigState arch_state,
      input logic [`VSTART_WIDTH-1:0] vstart);
    logic [4:0] vd, vs1, vs2;
    logic [2:0] funct3;
    logic [5:0] funct6;
    logic vm;
    logic signed [4:0] lmul_log2, emul2_log2, emul_half_log2, emul_quart_log2, eew16_log2;
    logic [1:0] shift1, shift2, shift_half, shift_quart, shift_eew16;
    logic vd_align1, vs2_align1, vs1_align1, vd_align2, vs2_align2, vs1_align2;
    logic widen_supported;
    logic require_zero_vstart;
    logic is_vtxmm_op;

    vd = bits[4:0];
    funct3 = bits[7:5];
    vs1 = bits[12:8];
    vs2 = bits[17:13];
    vm = bits[18];
    funct6 = bits[24:19];

    case (arch_state.lmul_orig)
      LMUL1_4: lmul_log2 = -5'sd2;
      LMUL1_2: lmul_log2 = -5'sd1;
      LMUL1:   lmul_log2 = 5'sd0;
      LMUL2:   lmul_log2 = 5'sd1;
      LMUL4:   lmul_log2 = 5'sd2;
      LMUL8:   lmul_log2 = 5'sd3;
      default: return 1'b0;
    endcase

    emul2_log2 = lmul_log2 + 5'sd1;
    emul_half_log2 = lmul_log2 - 5'sd1;
    emul_quart_log2 = lmul_log2 - 5'sd2;
    eew16_log2 = lmul_log2 + 5'sd1 - $signed({3'b000, arch_state.sew[1:0]});

    shift1 = rvv_emul_shift(lmul_log2);
    shift2 = rvv_emul_shift(emul2_log2);
    shift_half = rvv_emul_shift(emul_half_log2);
    shift_quart = rvv_emul_shift(emul_quart_log2);
    shift_eew16 = rvv_emul_shift(eew16_log2);

    vd_align1 = rvv_reg_aligned(vd, shift1);
    vs2_align1 = rvv_reg_aligned(vs2, shift1);
    vs1_align1 = rvv_reg_aligned(vs1, shift1);
    vd_align2 = rvv_reg_aligned(vd, shift2);
    vs2_align2 = rvv_reg_aligned(vs2, shift2);
    vs1_align2 = rvv_reg_aligned(vs1, shift2);

    widen_supported = ((arch_state.sew == SEW8) || (arch_state.sew == SEW16)) &&
                      rvv_emul_valid(emul2_log2);

`ifdef ZVT_ON
    is_vtxmm_op = (funct6 == 6'b111100) && ((funct3 == 3'b000) || (funct3 == 3'b001));
`else
    is_vtxmm_op = 1'b0;
`endif

    require_zero_vstart =
        is_vtxmm_op ||
`ifdef ZVT_ON
        ((funct3 == OPMVX) && (funct6 == 6'b010000) && ((vs2 == 5'b11110) || (vs2 == 5'b11100))) ||
`endif
        ((funct3 == OPIVV) && (funct6[5:1] == 5'b11000)) ||
        ((funct3 == OPMVV) && (
            (funct6[5:3] == 3'b000) ||
            ((funct6 == 6'b010000) && (vs1[4:1] == 4'b1000)) ||
            ((funct6 == 6'b010100) && ((vs1 == 5'b00001) || (vs1 == 5'b00010) || (vs1 == 5'b00011) || (vs1 == 5'b10000))) ||
            (funct6 == 6'b010111)
        )) ||
        ((funct3 == OPFVV) && (funct6[5:3] == 3'b000) && funct6[0]);

    if (require_zero_vstart && (vstart != '0)) begin
      return 1'b0;
    end

    case (funct3)
      OPIVV: begin
        if (is_vtxmm_op) begin
`ifdef ZVT_ON
`ifdef ZVTI16I32MM_ON
          // INT16 operand bases: LMUL2-aligned (bit 2 is checked in isOpVeValid).
          if ((arch_state.sew == SEW16) && (arch_state.lmul_orig == LMUL2) &&
              (arch_state.mtwiden == 2'd2) && !vs1[0] && !vs2[0]) return 1'b1;
`endif
          // INT8 operand bases: in the first 2 registers of their group.
          if (vs1[1] || vs2[1]) return 1'b0;
          return (arch_state.sew == SEW8) && (arch_state.lmul_orig == LMUL1) &&
                 (arch_state.mtwiden == 2'd3);
`else
          return 1'b0;
`endif
        end
        case (funct6)
          6'b001100: return vd_align1 && vs2_align1 && vs1_align1 &&
                            rvv_no_group_overlap(vd, shift1, vs2, shift1) &&
                            rvv_no_group_overlap(vd, shift1, vs1, shift1);
          6'b001110: return rvv_emul_valid(eew16_log2) &&
                            vd_align1 && vs2_align1 && rvv_reg_aligned(vs1, shift_eew16) &&
                            rvv_no_group_overlap(vd, shift1, vs2, shift1) &&
                            rvv_no_group_overlap(vd, shift1, vs1, shift_eew16) &&
                            ((arch_state.sew == SEW16) || rvv_no_group_overlap(vs2, shift1, vs1, shift_eew16));
          6'b010000, 6'b010010: return vd_align1 && vs2_align1 && vs1_align1 && (vd != 5'd0) && (vs2 != 5'd0) && (vs1 != 5'd0);
          6'b010001, 6'b010011, 6'b011000, 6'b011001,
          6'b011010, 6'b011011, 6'b011100, 6'b011101: return vs2_align1 && vs1_align1 &&
                            rvv_narrow_overlap_ok(vd, vs2, shift1) &&
                            rvv_narrow_overlap_ok(vd, vs1, shift1);
          6'b010111: return vd_align1 && (vm ? vs1_align1 : (vs2_align1 && vs1_align1 && (vd != 5'd0)));
          6'b101100, 6'b101101, 6'b101110, 6'b101111: return widen_supported &&
                            vd_align1 && vs2_align2 && vs1_align1 &&
                            rvv_narrow_overlap_ok(vd, vs2, shift2) &&
                            rvv_no_group_overlap(vs2, shift2, vs1, shift1);
          6'b110000, 6'b110001: return ((arch_state.sew == SEW8) || (arch_state.sew == SEW16)) &&
                            vs2_align1 && rvv_no_group_overlap(vs2, shift1, vs1, 2'd0);
          default: return vd_align1 && vs2_align1 && vs1_align1;
        endcase
      end
      OPIVX, OPIVI: begin
        case (funct6)
          6'b001100, 6'b001110: return vd_align1 && vs2_align1 && rvv_no_group_overlap(vd, shift1, vs2, shift1);
          6'b001111: return vd_align1 && vs2_align1;
          6'b010000, 6'b010010: return vd_align1 && vs2_align1 && (vd != 5'd0) && (vs2 != 5'd0);
          6'b010001, 6'b010011, 6'b011000, 6'b011001,
          6'b011010, 6'b011011, 6'b011100, 6'b011101,
          6'b011110, 6'b011111: return vs2_align1 && rvv_narrow_overlap_ok(vd, vs2, shift1);
          6'b010111: return vd_align1 && (vm || (vs2_align1 && (vd != 5'd0)));
          6'b101100, 6'b101101, 6'b101110, 6'b101111: return widen_supported &&
                            vd_align1 && vs2_align2 &&
                            rvv_narrow_overlap_ok(vd, vs2, shift2);
          default: return vd_align1 && vs2_align1;
        endcase
      end
      OPMVV: begin
        case (funct6)
          6'b000000, 6'b000001, 6'b000010, 6'b000011,
          6'b000100, 6'b000101, 6'b000110, 6'b000111: return vs2_align1;
          6'b010000: return 1'b1;
          6'b010010: begin
            if (vs1[1]) begin
              return ((arch_state.sew == SEW16) || (arch_state.sew == SEW32)) &&
                     rvv_emul_valid(emul_half_log2) &&
                     vd_align1 && rvv_reg_aligned(vs2, shift_half) &&
                     rvv_widen_2to1_overlap_ok(vd, shift1, vs2, emul_half_log2);
            end else begin
              return (arch_state.sew == SEW32) &&
                     rvv_emul_valid(emul_quart_log2) &&
                     vd_align1 && rvv_reg_aligned(vs2, shift_quart) &&
                     rvv_widen_4to1_overlap_ok(vd, shift1, vs2);
            end
          end
          6'b010100: begin
            case (vs1)
              5'b00001, 5'b00010, 5'b00011: return (vd != vs2) && (vm || (vd != 5'd0));
              5'b10000: return vd_align1 && rvv_no_group_overlap(vd, shift1, vs2, 2'd0) && (vm || (vd != 5'd0));
              5'b10001: return vd_align1 && (vs2 == 5'd0) && (vm || (vd != 5'd0));
              default: return 1'b0;
            endcase
          end
          6'b010111: return vm && vd_align1 && vs2_align1 &&
                            rvv_no_group_overlap(vd, shift1, vs2, shift1) &&
                            rvv_no_group_overlap(vd, shift1, vs1, 2'd0) &&
                            rvv_no_group_overlap(vs2, shift1, vs1, 2'd0);
          6'b011000, 6'b011001, 6'b011010, 6'b011011,
          6'b011100, 6'b011101, 6'b011110, 6'b011111: return vm;
          6'b110000, 6'b110001, 6'b110010, 6'b110011, 6'b111000, 6'b111010, 6'b111011:
            return widen_supported && vd_align2 && vs2_align1 && vs1_align1 &&
                   rvv_widen_2to1_overlap_ok(vd, shift2, vs2, lmul_log2) &&
                   rvv_widen_2to1_overlap_ok(vd, shift2, vs1, lmul_log2);
          6'b110100, 6'b110101, 6'b110110, 6'b110111:
            return widen_supported && vd_align2 && vs2_align2 && vs1_align1 &&
                   rvv_widen_2to1_overlap_ok(vd, shift2, vs1, lmul_log2) &&
                   rvv_no_group_overlap(vs2, shift2, vs1, shift1);
          6'b111100, 6'b111101, 6'b111111:
            return widen_supported && vd_align2 && vs2_align1 && vs1_align1 &&
                   rvv_no_group_overlap(vd, shift2, vs2, shift1) &&
                   rvv_no_group_overlap(vd, shift2, vs1, shift1);
          default: return vd_align1 && vs2_align1 && vs1_align1;
        endcase
      end
      OPMVX: begin
        case (funct6)
          6'b001110: return vd_align1 && vs2_align1 && rvv_no_group_overlap(vd, shift1, vs2, shift1);
          6'b010000: begin
            case (vs2)
              5'b00000: return vm;
`ifdef ZVT_ON
              5'b11100: return vm && (vs1 == 5'd0) && (vd == 5'd0);
              5'b11110: begin
                logic eew_mt_16, eew_mt_32;
                eew_mt_16 = (arch_state.sew == SEW16) && (arch_state.mtwiden == 2'd1);
                eew_mt_32 = ((arch_state.sew == SEW8) && (arch_state.mtwiden == 2'd3)) ||
                            ((arch_state.sew == SEW16) && (arch_state.mtwiden == 2'd2)) ||
                            ((arch_state.sew == SEW32) && (arch_state.mtwiden == 2'd1));
                return vm && (vs1 == 5'd0) && (vd[0] == 1'b0) && (arch_state.mtwiden != 2'b00) &&
                       (!eew_mt_16 || (vd[1] == 1'b0)) && (!eew_mt_32 || (vd[2:1] == 2'b00));
              end
              5'b11111: return vm && (arch_state.mtwiden != 2'b00) && (
                       ((arch_state.sew == SEW8) && ((arch_state.lmul_orig == LMUL1_4) || (arch_state.lmul_orig == LMUL1_2) || (arch_state.lmul_orig == LMUL1))) ||
                       ((arch_state.sew == SEW16) && (arch_state.lmul_orig == LMUL2) && (vd[0] == 1'b0)) ||
                       ((arch_state.sew == SEW32) && (arch_state.lmul_orig == LMUL4) && (vd[1:0] == 2'b00)));
`endif
              default: return 1'b0;
            endcase
          end
`ifdef ZVT_ON
          6'b010111: return vm && (vd == 5'd0) && (arch_state.mtwiden != 2'b00) && (
                     ((arch_state.sew == SEW8) && ((arch_state.lmul_orig == LMUL1_4) || (arch_state.lmul_orig == LMUL1_2) || (arch_state.lmul_orig == LMUL1))) ||
                     ((arch_state.sew == SEW16) && (arch_state.lmul_orig == LMUL2) && (vs2[0] == 1'b0)) ||
                     ((arch_state.sew == SEW32) && (arch_state.lmul_orig == LMUL4) && (vs2[1:0] == 2'b00)));
`endif
          6'b110000, 6'b110001, 6'b110010, 6'b110011,
          6'b111000, 6'b111010, 6'b111011:
            return widen_supported && vd_align2 && vs2_align1 &&
                   rvv_widen_2to1_overlap_ok(vd, shift2, vs2, lmul_log2);
          6'b110100, 6'b110101, 6'b110110, 6'b110111:
            return widen_supported && vd_align2 && vs2_align2;
          6'b111100, 6'b111101, 6'b111110, 6'b111111:
            return widen_supported && vd_align2 && vs2_align1 &&
                   rvv_no_group_overlap(vd, shift2, vs2, shift1);
          default: return vd_align1 && vs2_align1;
        endcase
      end
      OPFVV: begin
`ifdef ZVE32F_ON
        if (arch_state.frm >= 3'd5) return 1'b0;
`endif
        if (is_vtxmm_op) begin
`ifdef ZVT_ON
          return ((arch_state.sew == SEW32) && (arch_state.lmul_orig == LMUL4) && (arch_state.mtwiden == 2'd1) && !arch_state.altfmt &&
                  (vs1[1:0] == 2'b00) && (vs2[1:0] == 2'b00)) ||
                 ((arch_state.sew == SEW16) && (arch_state.lmul_orig == LMUL2) && (arch_state.mtwiden == 2'd2) && arch_state.altfmt &&
                  (vs1[2] == 1'b0) && (vs1[0] == 1'b0) && (vs2[2] == 1'b0) && (vs2[0] == 1'b0));
`else
          return 1'b0;
`endif
        end
        case (funct6)
          6'b000001, 6'b000011, 6'b000101, 6'b000111: return (arch_state.sew == SEW32) && vs2_align1;
          6'b010000: return (arch_state.sew == SEW32);
          6'b010011: return (arch_state.sew == SEW32) && vd_align1 && vs2_align1;
          6'b010010: begin
            case (vs1)
              5'b01010, 5'b01011, 5'b01101:
                return (arch_state.sew == SEW16) && rvv_emul_valid(emul2_log2) &&
                       vd_align2 && vs2_align1 &&
                       rvv_widen_2to1_overlap_ok(vd, shift2, vs2, lmul_log2);
              5'b10000, 5'b10001, 5'b10110, 5'b10111, 5'b11101:
                return (arch_state.sew == SEW16) && rvv_emul_valid(emul2_log2) &&
                       vd_align1 && vs2_align2 &&
                       rvv_narrow_overlap_ok(vd, vs2, shift2);
              default: return (arch_state.sew == SEW32) && vd_align1 && vs2_align1;
            endcase
          end
          6'b011000, 6'b011001, 6'b011011, 6'b011100:
            return (arch_state.sew == SEW32) && vs2_align1 && vs1_align1 &&
                   rvv_narrow_overlap_ok(vd, vs2, shift1) &&
                   rvv_narrow_overlap_ok(vd, vs1, shift1);
          6'b111011:
            return (arch_state.sew == SEW16) && rvv_emul_valid(emul2_log2) &&
                   vd_align2 && vs2_align1 && vs1_align1 &&
                   rvv_no_group_overlap(vd, shift2, vs2, shift1) &&
                   rvv_no_group_overlap(vd, shift2, vs1, shift1);
          default: return (arch_state.sew == SEW32) && vd_align1 && vs2_align1 && vs1_align1;
        endcase
      end
      OPFVF: begin
`ifdef ZVE32F_ON
        if (arch_state.frm >= 3'd5) return 1'b0;
`endif
        case (funct6)
          6'b001110: return (arch_state.sew == SEW32) && vd_align1 && vs2_align1 &&
                            rvv_no_group_overlap(vd, shift1, vs2, shift1);
          6'b010000: return (arch_state.sew == SEW32);
          6'b010111: return (arch_state.sew == SEW32) && vd_align1 && (vm || (vs2_align1 && (vd != 5'd0)));
          6'b011000, 6'b011001, 6'b011011, 6'b011100, 6'b011101, 6'b011111:
            return (arch_state.sew == SEW32) && vs2_align1 &&
                   rvv_narrow_overlap_ok(vd, vs2, shift1);
          6'b111011:
            return (arch_state.sew == SEW16) && rvv_emul_valid(emul2_log2) &&
                   vd_align2 && vs2_align1 &&
                   rvv_no_group_overlap(vd, shift2, vs2, shift1);
          default: return (arch_state.sew == SEW32) && vd_align1 && vs2_align1;
        endcase
      end
      default: return 1'b1;
    endcase
  endfunction

  // Report illegal vector arithmetic before dispatch, so that Decode can trap it
  // at Slot 0. Decode checks vstart and waits for pending vtype, mtype and frm
  // updates.
  for (genvar gi = 0; gi < N; gi++) begin : g_illegal
    assign inst_illegal_o[gi] = (inst_data_i[gi].opcode == RVV) &&
        !rvv_alu_is_legal_dynamic(inst_data_i[gi].bits, inst_config_state[0], '0);
  end

  always_comb begin
    logic seen_trap;
    seen_trap = 1'b0;
    next_config_state = inst_config_state[0];
    for (int i = 0; i < N; i++) begin
      // Whole-register moves (vmv<nr>r.v: opcode=RVV, funct3=OPIVI, funct6=VSMUL_VMVNRR, vm=1, vs1[4:3]=00)
      // ignore vtype and execute even when vill is set (RVV 1.0 §16.6).
      is_whole_reg[i] = (inst_q[i].opcode == RVV) &&
                        (inst_q[i].bits[7:5] == OPIVI) &&
                        (inst_q[i].bits[24:19] == VSMUL_VMVNRR) &&
                        (inst_q[i].bits[18] == 1'b1) &&
                        (inst_q[i].bits[12:11] == 2'b00);

      // Dynamic legality is checked here for vector arithmetic/ALU instructions (opcode == RVV).
      // Defensive fallback: vill==1, mtwiden==0 and inst_illegal_o are trapped
      // upstream at Slot 0 in scalar Decode.scala before dispatch, and retained
      // here to guard the frontend/backend if RvvFrontEnd is driven directly.
      // Vector loads and stores (and whole-register moves) are excluded: loads/stores that
      // violate vill or dynamic legality are trapped in scalar decode to avoid hanging the scalar LSU.
      // Configuration instructions (vset*/msetmtype*/msettn) do not trap on vill.
      unaligned_trap_valid[i] = valid_inst_q[i] && (
          ((inst_q[i].opcode == RVV) && !vconfig_change[i] && !is_whole_reg[i] &&
           (inst_config_state[i+1].vill ||
            !rvv_alu_is_legal_dynamic(inst_q[i].bits, inst_config_state[i+1], inst_config_state[i].vstart)))
`ifdef ZVT_ON
          || mset_illegal_trap[i]
          || ((inst_q[i].opcode == RVV) && !vconfig_change[i] && (inst_config_state[i+1].mtwiden == 2'b00) && (
              ((inst_q[i].bits[7:5] == 3'b110) && (inst_q[i].bits[24:19] == 6'b010000) && (inst_q[i].bits[17:13] == 5'b11111)) || // vtmv.v.t
              ((inst_q[i].bits[7:5] == 3'b110) && (inst_q[i].bits[24:19] == 6'b010111)) || // vtmv.t.v
              ((inst_q[i].bits[7:5] == 3'b110) && (inst_q[i].bits[24:19] == 6'b010000) && (inst_q[i].bits[17:13] == 5'b11110)) || // vtzero
              ((inst_q[i].bits[24:18] == 7'b1111001) && (inst_q[i].bits[7:5] == 3'b000 || inst_q[i].bits[7:5] == 3'b001)) // matmul (VTXMMXTVV)
          ))
`endif
      );
      seen_trap = seen_trap || unaligned_trap_valid[i];
      if (!seen_trap) begin
        next_config_state = inst_config_state[i+1];
      end
      unaligned_trap_data[i] = inst_q[i];
      unaligned_cmd_valid[i] = valid_inst_q[i] && !vconfig_change[i]
`ifdef ZVT_ON
          && !mset_writes_rd[i]
`endif
          && !seen_trap;

      // Combine instruction + arch state into command
      unaligned_cmd_data[i].rob_tag = inst_q[i].rob_tag;
`ifdef TB_SUPPORT
      unaligned_cmd_data[i].inst_pc = inst_q[i].pc;
`endif
      unaligned_cmd_data[i].opcode = inst_q[i].opcode;
      unaligned_cmd_data[i].bits = inst_q[i].bits;
      unaligned_cmd_data[i].arch_state = inst_config_state[i+1];
      unaligned_cmd_data[i].arch_state.vstart = inst_config_state[i].vstart;
      // TODO: Handle rs propagation for loads/stores
      // funct3 == inst[14:12] == bits[7:5]; bits[7] == funct3[2] indicates
      // scalar rs1 is used (OPIVX, OPFVF, OPMVX, OPCFG). For OPFVF the scalar
      // comes from the floating-point regfile.
      unaligned_cmd_data[i].rs1 =
          inst_q[i].bits[7] ?
              ((inst_q[i].bits[7:5] == 3'b101) ? freg_read_data_i[i]  // OPFVF
`ifdef ZVT_ON
               : ((inst_q[i].opcode != RVV) && (inst_q[i].bits[21:19] == 3'b100)) ? reg_read_data_i[(2*i) + 1]  // VME tile ld/st (TSS in rs2)
`endif
                                                : reg_read_data_i[2*i])
            : 0;

      // Write new value of vl into rd for configuration function (excluding
      // msetmtype / msetmtypei which do not have an rd operand).
      // For VME msettm/msettk, write the new field value to rd instead.
      reg_write_valid_o[i] = (
`ifdef ZVT_ON
                             (vconfig_change[i] && !is_msettype[i]) || mset_writes_rd[i]
`else
                             vconfig_change[i]
`endif
                             ) && !seen_trap;
      reg_write_addr_o[i] = inst_q[i].bits[4:0];
      reg_write_data_o[i] =
`ifdef ZVT_ON
          mset_writes_rd[i] ? mset_rd_data[i] :
`endif
          {{(`XLEN-(`VL_WIDTH)){1'b0}}, inst_config_state[i+1].vl};

`ifdef ZVT_ON
      vme_mtype_valid_o[i] = ((vconfig_change[i] && !is_msettn[i]) || mset_writes_rd[i]) && !seen_trap;
      vme_mtype_data_o[i]  = {8'd0, inst_config_state[i+1].tm, 2'd0, inst_config_state[i+1].tk, 3'd0, inst_config_state[i+1].mtwiden};
      vme_mtype_tag_o[i]   = inst_q[i].rob_tag;
`else
      vme_mtype_valid_o[i] = 1'b0;
      vme_mtype_data_o[i]  = 32'd0;
      vme_mtype_tag_o[i]   = '0;
`endif
    end
  end

  // Align outputs
  Aligner#(.T(RVVCmd), .N(N)) cmd_aligner(
      .valid_in(unaligned_cmd_valid),
      .data_in(unaligned_cmd_data),
      .valid_out(cmd_valid_o),
      .data_out(cmd_data_o)
  );

  // Trap
  logic trap_occurred;
  RVVInstruction trap_data;
  assign trap_valid_o = trap_occurred;
  assign trap_data_o = trap_data;
  always_comb begin
    trap_occurred = (unaligned_trap_valid != 0);
    // Initialize all trap_data fields to some zero value
    trap_data.pc = '0;
    trap_data.bits = '0;
    trap_data.opcode = RVV;
    trap_data.rob_tag = '0;

    for (int i = 0; i < N; i++) begin
      if (unaligned_trap_valid[i]) begin
        trap_occurred = 1'b1;
        trap_data = unaligned_trap_data[i];
        break;
      end
    end
  end

  // Assertions
`ifndef SYNTHESIS
  logic [N-1:0] lsu_requires_rs1_read;
  logic [N-1:0] non_lsu_requires_rs1_read;
  logic [N-1:0] requires_rs1_read;
  logic [N-1:0] lsu_requires_rs2_read;
  logic [N-1:0] non_lsu_requires_rs2_read;
  logic [N-1:0] requires_rs2_read;
  always_comb begin
    for (int i = 0; i < N; i++) begin
      // All LSU instructions read from rs1
      lsu_requires_rs1_read[i] = (inst_q[i].opcode != RVV);
      // Non LSU rs1 check
      non_lsu_requires_rs1_read[i] = (inst_q[i].opcode == RVV) && (
        (inst_q[i].bits[7:5] == 'b100) ||  // OPIVX
        (inst_q[i].bits[7:5] == 'b110) ||  // OPMVX
        ((inst_q[i].bits[7:5] == 'b111) && (inst_q[i].bits[24:23] != 2'b11)  // vsetvl, vsetvli, msettn/m/k
`ifdef ZVT_ON
         // msetmtypei does NOT read rs1
         && !((inst_q[i].bits[24:22] == 3'b100) &&
              (inst_q[i].bits[20:18] == 3'b100) &&
              (inst_q[i].bits[15:13] == 3'b100) &&
              (inst_q[i].bits[12:10] == 3'b000) &&
              (inst_q[i].bits[4:0] == 5'b00000))
`endif
        )
`ifdef ZVT_ON
        // VME msetmtype (bits[24:18]=1000010, rd=0) reads rs1
        || ((inst_q[i].bits[7:5] == 'b111) && (inst_q[i].bits[24:18] == 7'b1000010) && (inst_q[i].bits[4:0] == 5'b00000))
`endif
      );
      requires_rs1_read[i] =
          lsu_requires_rs1_read[i] || non_lsu_requires_rs1_read[i];

      // Only strided loads/stores (mop=0b10) and VME tile loads/stores read rs2
      lsu_requires_rs2_read[i] = (inst_q[i].opcode != RVV) &&
          ((inst_q[i].bits[20:19] == 2'b10)
`ifdef ZVT_ON
           || ((inst_q[i].bits[21:19] == 3'b100) && (inst_q[i].bits[7:5] == 3'b111))
`endif
          );
      // vsetvl is only non LSU instruction that reads rs2
      non_lsu_requires_rs2_read[i] = (inst_q[i].opcode == RVV) &&
          (inst_q[i].bits[7:5] == 3'b111) &&
          ((inst_q[i].bits[24:18] == 7'b1000000)
`ifdef ZVT_ON
            // VME msetmtype reads rs2 for the new vtype value.
            || ((inst_q[i].bits[24:18] == 7'b1000010) && (inst_q[i].bits[4:0] == 5'b00000))
`endif
          );
      requires_rs2_read[i] =
          lsu_requires_rs2_read[i] || non_lsu_requires_rs2_read[i];
    end
  end
`endif  // not def SYNTHESIS
endmodule
