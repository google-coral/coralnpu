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

#include <cstdint>
#include <deque>
#include <memory>
#include <vector>

#include "Vddr4_ecc_scrubber_tb.h"
#include "gtest/gtest.h"

namespace {

constexpr uint8_t kTlOpPutFull = 0;
constexpr uint8_t kTlOpGet     = 4;

constexpr uint32_t kAddrMagic         = 0x00;
constexpr uint32_t kAddrMainFreq      = 0x04;
constexpr uint32_t kAddrIspFreq       = 0x08;
constexpr uint32_t kAddrSpimFreq      = 0x0C;
constexpr uint32_t kAddrDdrStatus     = 0x10;
constexpr uint32_t kAddrDdrWindowCtrl = 0x14;

constexpr uint8_t kAxiRespOkay   = 0b00;
constexpr uint8_t kAxiRespSlverr = 0b10;

class Ddr4SubsystemTest : public ::testing::Test {
 protected:
  void SetUp() override {
    dut_               = std::make_unique<Vddr4_ecc_scrubber_tb>();
    dut_->clk_i        = 0;
    dut_->rst_ni       = 0;
    dut_->calib_done_i = 0;

    dut_->tl_a_valid_i   = 0;
    dut_->tl_a_opcode_i  = kTlOpGet;
    dut_->tl_a_address_i = 0;
    dut_->tl_a_mask_i    = 0xF;
    dut_->tl_a_data_i    = 0;
    dut_->tl_d_ready_i   = 1;

    dut_->scrub_awready_i = 0;
    dut_->scrub_wready_i  = 0;
    dut_->scrub_bvalid_i  = 0;
    dut_->scrub_bresp_i   = kAxiRespOkay;

    dut_->soc_awvalid_i = 0;
    dut_->soc_awid_i    = 0;
    dut_->soc_awaddr_i  = 0;
    dut_->soc_awlen_i   = 0;
    dut_->soc_wvalid_i  = 0;
    dut_->soc_wstrb_i   = ~uint64_t{0};
    dut_->soc_wlast_i   = 1;
    dut_->soc_bready_i  = 1;

    dut_->soc_arvalid_i = 0;
    dut_->soc_arid_i    = 0;
    dut_->soc_araddr_i  = 0;
    dut_->soc_arlen_i   = 0;
    dut_->soc_rready_i  = 1;

    dut_->mig_awready_i = 1;
    dut_->mig_wready_i  = 1;
    dut_->mig_bvalid_i  = 0;
    dut_->mig_bid_i     = 0;
    dut_->mig_bresp_i   = kAxiRespOkay;

    dut_->mig_arready_i = 1;
    dut_->mig_rvalid_i  = 0;
    dut_->mig_rid_i     = 0;
    dut_->mig_rresp_i   = kAxiRespOkay;
    dut_->mig_rlast_i   = 1;

    for (int i = 0; i < 4; ++i) {
      Tick();
    }
    dut_->rst_ni = 1;
    for (int i = 0; i < 4; ++i) {
      Tick();
    }
  }

  void Tick() {
    dut_->clk_i = 0;
    dut_->eval();
    dut_->clk_i = 1;
    dut_->eval();
    dut_->clk_i = 0;
    dut_->eval();
  }

  uint32_t CsrRead(uint32_t offset) {
    dut_->tl_a_valid_i   = 1;
    dut_->tl_a_opcode_i  = kTlOpGet;
    dut_->tl_a_address_i = 0x40001000u + offset;
    dut_->tl_a_mask_i    = 0xF;
    dut_->tl_d_ready_i   = 1;
    dut_->eval();
    EXPECT_EQ(dut_->tl_a_ready_o, 1);
    EXPECT_EQ(dut_->tl_d_valid_o, 1);
    uint32_t data = dut_->tl_d_data_o;
    Tick();
    dut_->tl_a_valid_i = 0;
    dut_->eval();
    return data;
  }

  void CsrWrite(uint32_t offset, uint32_t value, uint8_t mask = 0xF) {
    dut_->tl_a_valid_i   = 1;
    dut_->tl_a_opcode_i  = kTlOpPutFull;
    dut_->tl_a_address_i = 0x40001000u + offset;
    dut_->tl_a_mask_i    = mask;
    dut_->tl_a_data_i    = value;
    dut_->tl_d_ready_i   = 1;
    dut_->eval();
    EXPECT_EQ(dut_->tl_a_ready_o, 1);
    EXPECT_EQ(dut_->tl_d_valid_o, 1);
    Tick();
    dut_->tl_a_valid_i = 0;
    dut_->eval();
  }

  // Runs the scrubber to completion against a simulated MIG slave with
  // intermittent backpressure. Returns total bursts verified.
  int RunScrubberToCompletion(uint8_t inject_bresp_on_burst = kAxiRespOkay,
                              int inject_burst_idx          = -1) {
    constexpr int kExpectedBursts = 8;  // 16 KiB / 2 KiB
    constexpr int kExpectedBeats  = 32;
    int aw_count                  = 0;
    int w_burst_count             = 0;
    int w_beat_in_burst           = 0;
    int b_count                   = 0;
    std::deque<int> pending_b_bursts;

    dut_->calib_done_i = 1;

    for (int cyc = 0; cyc < 5000; ++cyc) {
      // Apply deterministic backpressure patterns
      bool aw_rdy           = (cyc % 3) != 0;
      bool w_rdy            = (cyc % 5) != 0;
      dut_->scrub_awready_i = aw_rdy ? 1 : 0;
      dut_->scrub_wready_i  = w_rdy ? 1 : 0;

      bool send_b          = !pending_b_bursts.empty() && ((cyc % 4) == 0);
      dut_->scrub_bvalid_i = send_b ? 1 : 0;
      if (send_b) {
        int burst_idx = pending_b_bursts.front();
        dut_->scrub_bresp_i =
            (burst_idx == inject_burst_idx) ? inject_bresp_on_burst : kAxiRespOkay;
      } else {
        dut_->scrub_bresp_i = kAxiRespOkay;
      }

      dut_->eval();

      if (dut_->scrub_awvalid_o && dut_->scrub_awready_i) {
        EXPECT_EQ(dut_->scrub_awaddr_o, static_cast<uint64_t>(aw_count) * 0x800ULL);
        EXPECT_EQ(dut_->scrub_awlen_o, kExpectedBeats - 1);
        EXPECT_EQ(dut_->scrub_awsize_o, 6);  // 64 bytes (512-bit)
        ++aw_count;
        EXPECT_LE(aw_count - b_count, 8);  // MAX_OUTST = 8
      }

      if (dut_->scrub_wvalid_o && dut_->scrub_wready_i) {
        // Data must be all zeros, strobe must be all 1s
        for (int w = 0; w < 16; ++w) {
          EXPECT_EQ(dut_->scrub_wdata_o[w], 0u);
        }
        EXPECT_EQ(dut_->scrub_wstrb_o, ~uint64_t{0});
        bool expect_last = (w_beat_in_burst == kExpectedBeats - 1);
        EXPECT_EQ(dut_->scrub_wlast_o, expect_last ? 1 : 0);
        if (expect_last) {
          pending_b_bursts.push_back(w_burst_count);
          ++w_burst_count;
          w_beat_in_burst = 0;
        } else {
          ++w_beat_in_burst;
        }
      }

      if (dut_->scrub_bvalid_i && dut_->scrub_bready_o) {
        pending_b_bursts.pop_front();
        ++b_count;
      }

      // scrub_done must NEVER rise before all B responses have returned
      if (b_count < kExpectedBursts) {
        EXPECT_EQ(dut_->scrub_done_o, 0);
      }

      Tick();

      if (dut_->scrub_done_o) {
        dut_->scrub_awready_i = 0;
        dut_->scrub_wready_i  = 0;
        dut_->scrub_bvalid_i  = 0;
        dut_->eval();
        EXPECT_EQ(aw_count, kExpectedBursts);
        EXPECT_EQ(w_burst_count, kExpectedBursts);
        EXPECT_EQ(b_count, kExpectedBursts);
        return b_count;
      }
    }
    ADD_FAILURE() << "Scrubber did not complete within 5000 cycles";
    return b_count;
  }

  std::unique_ptr<Vddr4_ecc_scrubber_tb> dut_;
};

TEST_F(Ddr4SubsystemTest, ClockTableAndCsrDefaults) {
  EXPECT_EQ(CsrRead(kAddrMagic), 0x434C4B54u);  // "CLKT"
  EXPECT_EQ(CsrRead(kAddrMainFreq), 50u);
  EXPECT_EQ(CsrRead(kAddrIspFreq), 10u);
  EXPECT_EQ(CsrRead(kAddrSpimFreq), 100u);

  // DDR_STATUS: calib=0, busy=0, done=0, err=0, width_bytes=64 (0x40), addr_bits=34 (0x22)
  EXPECT_EQ(CsrRead(kAddrDdrStatus), 0x00224000u);

  // DDR_WINDOW_CTRL resets to bank=1, gate_slverr=1 -> 0x0000_0101
  EXPECT_EQ(CsrRead(kAddrDdrWindowCtrl), 0x00000101u);
  EXPECT_EQ(dut_->ddr_bank_o, 1u);
  EXPECT_EQ(dut_->ddr_gate_slverr_o, 1u);

  // Sweep all 8 banks (16 GiB) and verify byte-masked updates
  for (uint32_t bank = 0; bank < 8; ++bank) {
    CsrWrite(kAddrDdrWindowCtrl, bank, /*mask=*/0x1);
    EXPECT_EQ(dut_->ddr_bank_o, bank);
    EXPECT_EQ(dut_->ddr_gate_slverr_o, 1u);  // Upper byte preserved
    EXPECT_EQ(CsrRead(kAddrDdrWindowCtrl), 0x00000100u | bank);
  }
}

TEST_F(Ddr4SubsystemTest, ReadyGateReturnsSlverrBeforeReady) {
  // 1. Write transaction before DDR ready -> immediate SLVERR, no MIG traffic
  dut_->soc_awvalid_i = 1;
  dut_->soc_awid_i    = 0x5;
  dut_->soc_awaddr_i  = 0x80001000u;
  dut_->soc_awlen_i   = 0;
  dut_->soc_wvalid_i  = 1;
  dut_->soc_wlast_i   = 1;
  dut_->eval();
  EXPECT_EQ(dut_->soc_awready_o, 1);
  EXPECT_EQ(dut_->mig_awvalid_o, 0);
  Tick();

  dut_->soc_awvalid_i = 0;
  dut_->eval();
  EXPECT_EQ(dut_->soc_wready_o, 1);
  EXPECT_EQ(dut_->mig_wvalid_o, 0);
  Tick();

  dut_->soc_wvalid_i = 0;
  dut_->eval();
  EXPECT_EQ(dut_->soc_bvalid_o, 1);
  EXPECT_EQ(dut_->soc_bid_o, 0x5);
  EXPECT_EQ(dut_->soc_bresp_o, kAxiRespSlverr);
  Tick();

  // 2. Multi-beat Read (3 beats, arlen=2) before DDR ready -> 3 SLVERR beats
  dut_->soc_arvalid_i = 1;
  dut_->soc_arid_i    = 0xA;
  dut_->soc_araddr_i  = 0x80002000u;
  dut_->soc_arlen_i   = 2;
  dut_->eval();
  EXPECT_EQ(dut_->soc_arready_o, 1);
  EXPECT_EQ(dut_->mig_arvalid_o, 0);
  Tick();

  dut_->soc_arvalid_i = 0;
  for (int beat = 0; beat < 3; ++beat) {
    dut_->eval();
    EXPECT_EQ(dut_->soc_rvalid_o, 1);
    EXPECT_EQ(dut_->soc_rid_o, 0xA);
    EXPECT_EQ(dut_->soc_rresp_o, kAxiRespSlverr);
    EXPECT_EQ(dut_->soc_rlast_o, beat == 2 ? 1 : 0);
    Tick();
  }
  EXPECT_EQ(dut_->soc_rvalid_o, 0);
}

TEST_F(Ddr4SubsystemTest, ReadyGateStallModeBlocksUntilReady) {
  // Disable SLVERR mode (gate_slverr_mode = 0)
  CsrWrite(kAddrDdrWindowCtrl, 0x00000001u);
  EXPECT_EQ(dut_->ddr_gate_slverr_o, 0u);

  dut_->soc_awvalid_i = 1;
  dut_->soc_arvalid_i = 1;
  dut_->eval();
  EXPECT_EQ(dut_->soc_awready_o, 0);
  EXPECT_EQ(dut_->soc_arready_o, 0);
  EXPECT_EQ(dut_->mig_awvalid_o, 0);
  EXPECT_EQ(dut_->mig_arvalid_o, 0);
  Tick();

  dut_->soc_awvalid_i = 0;
  dut_->soc_arvalid_i = 0;
  dut_->eval();
}

TEST_F(Ddr4SubsystemTest, ScrubberSweepAnd16GiBWindowedPassthrough) {
  // Run full scrubber sweep
  EXPECT_EQ(RunScrubberToCompletion(), 8);

  // Allow 2-FF CDC sync into clk_table to settle
  Tick();
  Tick();

  // DDR_STATUS must show calib=1, busy=0, done=1, err=0 -> 0x00224005
  EXPECT_EQ(CsrRead(kAddrDdrStatus), 0x00224005u);

  // Verify zero-cycle pass-through and full 34-bit bank addressing (banks 0..7)
  for (uint32_t bank = 0; bank < 8; ++bank) {
    CsrWrite(kAddrDdrWindowCtrl, 0x00000100u | bank);
    const uint32_t rv32_addr   = 0x80001240u;
    const uint64_t expected_pa = (static_cast<uint64_t>(bank) << 31) | (rv32_addr & 0x7FFFFFFFu);

    dut_->soc_awvalid_i  = 1;
    dut_->soc_awid_i     = bank & 0xF;
    dut_->soc_awaddr_i   = rv32_addr;
    dut_->soc_awlen_i    = 0;
    dut_->soc_wvalid_i   = 1;
    dut_->soc_wlast_i    = 1;
    dut_->soc_wdata_i[0] = 0xDEADBEEFu ^ bank;
    dut_->mig_awready_i  = 1;
    dut_->mig_wready_i   = 1;
    dut_->eval();

    EXPECT_EQ(dut_->mig_awvalid_o, 1);
    EXPECT_EQ(dut_->soc_awready_o, 1);
    EXPECT_EQ(dut_->mig_awaddr_o, expected_pa);
    EXPECT_EQ(dut_->mig_wvalid_o, 1);
    EXPECT_EQ(dut_->mig_wdata_o[0], 0xDEADBEEFu ^ bank);
    Tick();

    dut_->soc_awvalid_i = 0;
    dut_->soc_wvalid_i  = 0;
    dut_->mig_bvalid_i  = 1;
    dut_->mig_bid_i     = bank & 0xF;
    dut_->mig_bresp_i   = kAxiRespOkay;
    dut_->eval();
    EXPECT_EQ(dut_->soc_bvalid_o, 1);
    EXPECT_EQ(dut_->soc_bresp_o, kAxiRespOkay);
    Tick();
    dut_->mig_bvalid_i = 0;
  }
}

TEST_F(Ddr4SubsystemTest, ScrubberErrorCaptureAndRearm) {
  EXPECT_EQ(RunScrubberToCompletion(), 8);
  EXPECT_EQ(dut_->scrub_err_o, 0);

  // Drop calibration -> scrubber re-arms cleanly
  dut_->calib_done_i = 0;
  for (int i = 0; i < 4; ++i) {
    Tick();
  }
  EXPECT_EQ(dut_->scrub_done_o, 0);

  // Re-run with an injected SLVERR on burst 3
  EXPECT_EQ(RunScrubberToCompletion(kAxiRespSlverr, /*inject_burst_idx=*/3), 8);
  Tick();
  Tick();
  // DDR_STATUS must show calib=1, busy=0, done=1, err=1 -> 0x0022400D
  EXPECT_EQ(CsrRead(kAddrDdrStatus), 0x0022400Du);
}

}  // namespace

int main(int argc, char **argv) {
  ::testing::InitGoogleTest(&argc, argv);
  return RUN_ALL_TESTS();
}
