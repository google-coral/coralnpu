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

#include <array>
#include <cstdint>
#include <memory>
#include <unordered_map>

#include "Vddr4_ctrl_axi_id_bridge.h"
#include "gtest/gtest.h"

namespace {

constexpr uint8_t kAxiRespOkay   = 0b00;
constexpr uint8_t kAxiRespSlverr = 0b10;

// Cycle-accurate model of Xilinx MIG v2.2 ddr4_v2_2_24_axi_ctrl_top:
//   - arready/awready stay 0 while !init_complete
//   - strictly 1 read OR 1 write pending at a time (aw has priority over ar)
//   - wready rises 1 cycle after awhandshake; bvalid rises 1 cycle after whandshake
//   - rvalid rises 1 cycle after arhandshake; decodes addr[9:2] only
class MigAxiCtrlModel {
 public:
  MigAxiCtrlModel() {
    regs_[0x000] = 0x00000000u;  // ECC_STATUS
    regs_[0x004] = 0x00000000u;  // ECC_EN_IRQ
    regs_[0x008] = 0x00000001u;  // ECC_ON_OFF (reset 1)
    regs_[0x00C] = 0x00000000u;  // CE_CNT
  }

  void DriveOutputs(Vddr4_ctrl_axi_id_bridge *dut) const {
    dut->m_axil_awready = awready_r_ ? 1 : 0;
    dut->m_axil_wready  = wready_r_ ? 1 : 0;
    dut->m_axil_bvalid  = bvalid_r_ ? 1 : 0;
    dut->m_axil_bresp   = kAxiRespOkay;

    dut->m_axil_arready = arready_r_ ? 1 : 0;
    dut->m_axil_rvalid  = rd_pending_ ? 1 : 0;
    dut->m_axil_rresp   = kAxiRespOkay;
    uint32_t key        = latched_addr_ & 0x3FCu;
    auto it             = regs_.find(key);
    dut->m_axil_rdata   = (it != regs_.end()) ? it->second : 0xDEADDEADu;
  }

  void Step(const Vddr4_ctrl_axi_id_bridge *dut, bool init_complete) {
    bool aw_hs = dut->m_axil_awvalid && awready_r_;
    bool w_hs  = dut->m_axil_wvalid && wready_r_;
    bool b_hs  = bvalid_r_ && dut->m_axil_bready;
    bool ar_hs = dut->m_axil_arvalid && arready_r_;
    bool r_hs  = rd_pending_ && dut->m_axil_rready;

    bool next_wr_pending = (aw_hs || wr_pending_) && !b_hs;
    bool next_rd_pending = (ar_hs || rd_pending_) && !r_hs;
    bool next_awready =
        init_complete && (dut->m_axil_awvalid && !rd_pending_ && !wr_pending_ && !awready_r_);
    bool next_arready = init_complete && (dut->m_axil_arvalid && !rd_pending_ && !wr_pending_ &&
                                          !dut->m_axil_awvalid && !arready_r_);
    bool next_wready  = (aw_hs || wready_r_) && !w_hs;
    bool next_bvalid  = (w_hs || bvalid_r_) && !b_hs;

    if (aw_hs) {
      latched_addr_ = dut->m_axil_awaddr;
    } else if (ar_hs) {
      latched_addr_ = dut->m_axil_araddr;
    }
    if (w_hs) {
      regs_[latched_addr_ & 0x3FCu] = dut->m_axil_wdata;
    }

    wr_pending_ = next_wr_pending;
    rd_pending_ = next_rd_pending;
    awready_r_  = next_awready;
    arready_r_  = next_arready;
    wready_r_   = next_wready;
    bvalid_r_   = next_bvalid;
  }

  std::unordered_map<uint32_t, uint32_t> regs_;

 private:
  bool wr_pending_       = false;
  bool rd_pending_       = false;
  bool awready_r_        = false;
  bool arready_r_        = false;
  bool wready_r_         = false;
  bool bvalid_r_         = false;
  uint32_t latched_addr_ = 0;
};

class Ddr4CtrlAxiIdBridgeTest : public ::testing::Test {
 protected:
  void SetUp() override {
    dut_                = std::make_unique<Vddr4_ctrl_axi_id_bridge>();
    dut_->clk           = 0;
    dut_->rst_n         = 0;
    dut_->calib_done_i  = 0;
    dut_->slverr_mode_i = 1;

    dut_->s_axi_awvalid = 0;
    dut_->s_axi_awid    = 0;
    dut_->s_axi_awaddr  = 0;
    dut_->s_axi_wvalid  = 0;
    dut_->s_axi_wdata   = 0;
    dut_->s_axi_wlast   = 1;
    dut_->s_axi_bready  = 1;

    dut_->s_axi_arvalid = 0;
    dut_->s_axi_arid    = 0;
    dut_->s_axi_araddr  = 0;
    dut_->s_axi_rready  = 1;

    mig_.DriveOutputs(dut_.get());

    for (int i = 0; i < 4; ++i) {
      Tick(false);
    }
    dut_->rst_n = 1;
    for (int i = 0; i < 2; ++i) {
      Tick(false);
    }
  }

  void Tick(bool init_complete) {
    mig_.DriveOutputs(dut_.get());
    dut_->clk = 0;
    dut_->eval();
    mig_.Step(dut_.get(), init_complete);
    dut_->clk = 1;
    dut_->eval();
    dut_->clk = 0;
    mig_.DriveOutputs(dut_.get());
    dut_->eval();
  }

  struct ReadResult {
    uint32_t data = 0;
    uint8_t rid   = 0;
    uint8_t rresp = 0;
    bool rlast    = false;
  };

  ReadResult DoRead(uint32_t addr, uint8_t arid, bool init_complete, int rready_delay = 0) {
    dut_->s_axi_arvalid = 1;
    dut_->s_axi_arid    = arid;
    dut_->s_axi_araddr  = addr;
    dut_->s_axi_rready  = 0;
    dut_->eval();

    bool ar_done = false;
    for (int cyc = 0; cyc < 20 && !ar_done; ++cyc) {
      if (dut_->s_axi_arready) {
        ar_done = true;
      }
      Tick(init_complete);
    }
    EXPECT_TRUE(ar_done) << "Timed out waiting for s_axi_arready";
    dut_->s_axi_arvalid = 0;
    dut_->s_axi_arid    = 0x3Fu;  // Mutate input ID to prove latching
    dut_->eval();

    // Verify backpressure holds arready low while response is outstanding.
    for (int d = 0; d < rready_delay; ++d) {
      EXPECT_EQ(dut_->s_axi_arready, 0);
      Tick(init_complete);
    }

    dut_->s_axi_rready = 1;
    dut_->eval();
    ReadResult res{};
    bool r_done = false;
    for (int cyc = 0; cyc < 20 && !r_done; ++cyc) {
      if (dut_->s_axi_rvalid) {
        res.data  = dut_->s_axi_rdata;
        res.rid   = dut_->s_axi_rid;
        res.rresp = dut_->s_axi_rresp;
        res.rlast = dut_->s_axi_rlast != 0;
        r_done    = true;
      }
      Tick(init_complete);
    }
    EXPECT_TRUE(r_done) << "Timed out waiting for s_axi_rvalid";
    return res;
  }

  struct WriteResult {
    uint8_t bid   = 0;
    uint8_t bresp = 0;
  };

  WriteResult DoWrite(uint32_t addr, uint32_t data, uint8_t awid, bool init_complete,
                      int bready_delay = 0) {
    // Present AW and W simultaneously (exactly as CoralNPU TLUL2Axi does).
    dut_->s_axi_awvalid = 1;
    dut_->s_axi_awid    = awid;
    dut_->s_axi_awaddr  = addr;
    dut_->s_axi_wvalid  = 1;
    dut_->s_axi_wdata   = data;
    dut_->s_axi_wlast   = 1;
    dut_->s_axi_bready  = 0;
    dut_->eval();

    bool aw_done = false;
    bool w_done  = false;
    for (int cyc = 0; cyc < 20 && !(aw_done && w_done); ++cyc) {
      bool aw_now = !aw_done && dut_->s_axi_awready;
      bool w_now  = !w_done && dut_->s_axi_wready;
      Tick(init_complete);
      if (aw_now) {
        aw_done             = true;
        dut_->s_axi_awvalid = 0;
        dut_->s_axi_awid    = 0x3Fu;  // Mutate input ID to prove latching
      }
      if (w_now) {
        w_done             = true;
        dut_->s_axi_wvalid = 0;
      }
      dut_->eval();
    }
    EXPECT_TRUE(aw_done) << "Timed out waiting for s_axi_awready";
    EXPECT_TRUE(w_done) << "Timed out waiting for s_axi_wready";

    for (int d = 0; d < bready_delay; ++d) {
      EXPECT_EQ(dut_->s_axi_awready, 0);
      Tick(init_complete);
    }

    dut_->s_axi_bready = 1;
    dut_->eval();
    WriteResult res{};
    bool b_done = false;
    for (int cyc = 0; cyc < 20 && !b_done; ++cyc) {
      if (dut_->s_axi_bvalid) {
        res.bid   = dut_->s_axi_bid;
        res.bresp = dut_->s_axi_bresp;
        b_done    = true;
      }
      Tick(init_complete);
    }
    EXPECT_TRUE(b_done) << "Timed out waiting for s_axi_bvalid";
    return res;
  }

  std::unique_ptr<Vddr4_ctrl_axi_id_bridge> dut_;
  MigAxiCtrlModel mig_;
};

// Reproduces the exact nexus09 FTDI (ARID=0x04, 0x06) and Wide-SPI (ARID=0x08)
// MIG ECC control register reads at 0x7000_0000 and 0x7000_0008.
TEST_F(Ddr4CtrlAxiIdBridgeTest, PreservesNonZeroReadIdsFromFtdiAndWideSpi) {
  dut_->calib_done_i = 1;
  Tick(true);

  // FTDI (host=1, beat=0) -> 0x7000_0000 ECC_STATUS
  auto r0 = DoRead(0x70000000u, 0x04, true);
  EXPECT_EQ(r0.rid, 0x04);
  EXPECT_EQ(r0.rresp, kAxiRespOkay);
  EXPECT_EQ(r0.data, 0x00000000u);
  EXPECT_TRUE(r0.rlast);

  // FTDI (host=1, beat=2) -> 0x7000_0008 ECC_ON_OFF (reset 1)
  auto r1 = DoRead(0x70000008u, 0x06, true, /*rready_delay=*/3);
  EXPECT_EQ(r1.rid, 0x06);
  EXPECT_EQ(r1.rresp, kAxiRespOkay);
  EXPECT_EQ(r1.data, 0x00000001u);
  EXPECT_TRUE(r1.rlast);

  // Wide SPI (host=2, beat=0) -> 0x7000_0000 ECC_STATUS
  auto r2 = DoRead(0x70000000u, 0x08, true);
  EXPECT_EQ(r2.rid, 0x08);
  EXPECT_EQ(r2.rresp, kAxiRespOkay);
  EXPECT_EQ(r2.data, 0x00000000u);
  EXPECT_TRUE(r2.rlast);

  // Wide SPI (host=2, beat=2) -> 0x7000_0008 ECC_ON_OFF
  auto r3 = DoRead(0x70000008u, 0x0A, true);
  EXPECT_EQ(r3.rid, 0x0A);
  EXPECT_EQ(r3.rresp, kAxiRespOkay);
  EXPECT_EQ(r3.data, 0x00000001u);
  EXPECT_TRUE(r3.rlast);
}

// Verifies 4-beat narrow split sequence (128b -> 4x32b from ddr_ctrl_bridge)
// and write+read round-trip with distinct non-zero 6-bit IDs.
TEST_F(Ddr4CtrlAxiIdBridgeTest, PreservesWriteIdsAndFourBeatSequence) {
  dut_->calib_done_i = 1;
  Tick(true);

  auto w0 = DoWrite(0x70000004u, 0x00000003u, 0x15, true, /*bready_delay=*/2);
  EXPECT_EQ(w0.bid, 0x15);
  EXPECT_EQ(w0.bresp, kAxiRespOkay);

  auto r_check = DoRead(0x70000004u, 0x29, true);
  EXPECT_EQ(r_check.rid, 0x29);
  EXPECT_EQ(r_check.rresp, kAxiRespOkay);
  EXPECT_EQ(r_check.data, 0x00000003u);

  const std::array<uint32_t, 4> expected = {0x00000000u, 0x00000003u, 0x00000001u, 0x00000000u};
  for (uint32_t beat = 0; beat < 4; ++beat) {
    uint8_t id = static_cast<uint8_t>(0x04 + beat);
    auto r     = DoRead(0x70000000u + beat * 4u, id, true);
    EXPECT_EQ(r.rid, id);
    EXPECT_EQ(r.rresp, kAxiRespOkay);
    EXPECT_EQ(r.data, expected[beat]);
  }
}

// Verifies pre-calibration SLVERR mode returns clean SLVERR with exact ID
// instead of hanging when MIG holds arready/awready low before calibration.
TEST_F(Ddr4CtrlAxiIdBridgeTest, PreCalibSlverrPreservesIdWithoutHang) {
  dut_->calib_done_i  = 0;
  dut_->slverr_mode_i = 1;
  Tick(false);

  auto r = DoRead(0x70000000u, 0x04, false);
  EXPECT_EQ(r.rid, 0x04);
  EXPECT_EQ(r.rresp, kAxiRespSlverr);
  EXPECT_EQ(r.data, 0u);
  EXPECT_TRUE(r.rlast);

  auto w = DoWrite(0x70000008u, 0x00000000u, 0x0A, false);
  EXPECT_EQ(w.bid, 0x0A);
  EXPECT_EQ(w.bresp, kAxiRespSlverr);
  // Pre-calib write must NOT reach MIG register bank
  EXPECT_EQ(mig_.regs_[0x008], 0x00000001u);

  // Once calibration finishes, normal MIG reads resume seamlessly.
  dut_->calib_done_i = 1;
  Tick(true);
  auto r_post = DoRead(0x70000008u, 0x06, true);
  EXPECT_EQ(r_post.rid, 0x06);
  EXPECT_EQ(r_post.rresp, kAxiRespOkay);
  EXPECT_EQ(r_post.data, 0x00000001u);
}

// Verifies pre-calibration stall mode (slverr_mode_i == 0) holds off requests
// until calibration completes, then completes with OKAY and preserved ID.
TEST_F(Ddr4CtrlAxiIdBridgeTest, PreCalibStallModeWaitsThenCompletes) {
  dut_->calib_done_i  = 0;
  dut_->slverr_mode_i = 0;
  Tick(false);

  dut_->s_axi_arvalid = 1;
  dut_->s_axi_arid    = 0x08;
  dut_->s_axi_araddr  = 0x70000008u;
  dut_->s_axi_rready  = 1;
  dut_->eval();

  for (int i = 0; i < 4; ++i) {
    EXPECT_EQ(dut_->s_axi_arready, 0);
    EXPECT_EQ(dut_->m_axil_arvalid, 0);
    EXPECT_EQ(dut_->s_axi_rvalid, 0);
    Tick(false);
  }

  dut_->calib_done_i = 1;
  bool r_done        = false;
  for (int cyc = 0; cyc < 20 && !r_done; ++cyc) {
    if (dut_->s_axi_arvalid && dut_->s_axi_arready) {
      Tick(true);
      dut_->s_axi_arvalid = 0;
      dut_->s_axi_arid    = 0x3Fu;
      dut_->eval();
      continue;
    }
    if (dut_->s_axi_rvalid) {
      EXPECT_EQ(dut_->s_axi_rid, 0x08);
      EXPECT_EQ(dut_->s_axi_rresp, kAxiRespOkay);
      EXPECT_EQ(dut_->s_axi_rdata, 0x00000001u);
      EXPECT_EQ(dut_->s_axi_rlast, 1);
      r_done = true;
    }
    Tick(true);
  }
  EXPECT_TRUE(r_done);
}

}  // namespace

int main(int argc, char **argv) {
  ::testing::InitGoogleTest(&argc, argv);
  return RUN_ALL_TESTS();
}
