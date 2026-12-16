`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif
`ifdef ASSERT_ON
`include "rvv_backend_sva.svh"
`endif 

module zvt (
  clk,
  rst_n,
  uopVld,
  uop,
  uopRdy,
  res_vme2rvv_vld,
  res_vme2rvv,
  res_vme2rvv_rdy,
  uop_vme2lsu_vld,
  uop_vme2lsu,
  uop_vme2lsu_rdy,
  uop_lsu2vme_vld,
  uop_lsu2vme,
  uop_lsu2vme_rdy,
  fpexpVld,
  fpexp,
  fpexpRdy,
  vmeRtVld,
  vmeRt,
  vmeRtRdy,
  flush,
  zvtBusy
);

// interface signals
  input  logic                    clk;
  input  logic                    rst_n;
  // uops
  input  logic    [`ZVT_LMUL-1:0] uopVld;
  input  ZVT_RS_t [`ZVT_LMUL-1:0] uop;
  output logic    [`ZVT_LMUL-1:0] uopRdy;
  // VME2RVV
  output logic                    res_vme2rvv_vld;
  output PU2ROB_t                 res_vme2rvv;
  input  logic                    res_vme2rvv_rdy;
  // VME2LSU
  output logic                    uop_vme2lsu_vld;
  output UOP_VME2LSU_t            uop_vme2lsu;
  input  logic                    uop_vme2lsu_rdy;
  // LSU2VME
  input  logic                    uop_lsu2vme_vld;
  input  UOP_LSU2VME_t            uop_lsu2vme;
  output logic                    uop_lsu2vme_rdy;
  // VME retire information
  output logic                    vmeRtVld;
  output VMERT_t                  vmeRt;
  input  logic                    vmeRtRdy;
  // floating-point status
  output logic                    fpexpVld;
  output RVFEXP_t                 fpexp;
  input  logic                    fpexpRdy;
  // control&status  
  input  logic                    flush;
  output logic                    zvtBusy;

// -------------- code start --------------------
  // VME2LSU
  logic                 vmelsuVld;
  UOP_VME2LSU_t         vmelsu;
  logic                 vmelsuRdy;
  logic                 vmelsuAfull;
  logic                 vmelsuAempty;
  // LSU2VME
  logic                 vmelsuresVld;
  UOP_LSU2VME_t         vmelsures;
  logic                 vmelsuresRdy;
  logic                 vmelsuresAfull;
  logic                 vmelsuresAempty;
  // PE array
  logic [`ZVT_LMUL-1:0] peCmdVld;
  logic [`ZVT_LMUL-1:0] peCmdRdy;
  logic                 peBusy;  
`ifdef TB_SUPPORT
  logic [`NUM_BLK-1:0][`PC_WIDTH-1:0]                               peReadPc;
  logic [`NUM_BLK-1:0][`PC_WIDTH-1:0]                               peWritePc;
`endif
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       peReadMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  peReadSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]         peWriteEn;  
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       peWriteMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  peWriteSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]       peWriteData;  
  // MT
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       readMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  readSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]       readData;  
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]         writeEn;  
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       writeMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  writeSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]       writeData;  
  // Retire Info
  logic                 rtCmdVld;
  VME_RTCMD_t           rtCmd;
  logic                 rtCmdRdy;
  logic                 miscRtVld;
  logic [`NUM_BLK-1:0]  peRtVld;
  logic                 miscRtVldD1;
  logic [`NUM_BLK-1:0]  blkRtVld;
`ifdef RVVI_ON
  MISC_RTINFO_t              miscRtInfo;
  PE_RTINFO_t [`NUM_BLK-1:0] peRtInfo;
`endif

  // Controller
  zvt_ctrl zvtCtrl (
    .clk              (clk),
    .rst_n            (rst_n),
    .uopVld           (flush ? '0 : uopVld),
    .uop              (uop),
    .uopRdy           (uopRdy),
    .resVme2rvvVld    (res_vme2rvv_vld),
    .resVme2rvv       (res_vme2rvv),
    .resVme2rvvRdy    (res_vme2rvv_rdy),
    .vmelsuVld        (vmelsuVld),
    .vmelsu           (vmelsu),
    .vmelsuRdy        (vmelsuRdy),
    .vmelsuresVld     (vmelsuresVld),
    .vmelsures        (vmelsures),
    .vmelsuresRdy     (vmelsuresRdy),
    .peCmdVld         (peCmdVld),
    .peCmdRdy         (peCmdRdy),
    .peBusy           (peBusy || (|blkRtVld)),
    .peReadMtIdx      (peReadMtIdx),
    .peReadSubIdx     (peReadSubIdx),
  `ifdef TB_SUPPORT
    .peReadPc         (peReadPc),
    .peWritePc        (peWritePc),
  `endif
    .peWriteEn        (peWriteEn),  
    .peWriteMtIdx     (peWriteMtIdx),
    .peWriteSubIdx    (peWriteSubIdx),
    .peWriteData      (peWriteData),  
    .readMtIdx        (readMtIdx),
    .readSubIdx       (readSubIdx),
    .readData         (readData),
    .writeEn          (writeEn), 
    .writeMtIdx       (writeMtIdx),
    .writeSubIdx      (writeSubIdx),
    .writeData        (writeData),
    .rtCmdVld         (rtCmdVld),
    .rtCmd            (rtCmd),
    .rtCmdRdy         (rtCmdRdy),
    .miscRtVld        (miscRtVld)
  `ifdef RVVI_ON
    ,.miscRtInfo      (miscRtInfo)
  `endif
  );

  // LSU
  assign vmelsuRdy       = ~vmelsuAfull;
  assign uop_vme2lsu_vld = ~vmelsuAempty;
  assign uop_lsu2vme_rdy = ~vmelsuresAfull;
  assign vmelsuresVld    = ~vmelsuresAempty;

  multi_fifo #(
    .T            (UOP_VME2LSU_t),
    .M            (1),
    .N            (1),
    .DEPTH        (2),
    .ASYNC_RSTN   (1'b1)
  ) u_vmelsu_rs (
    .clk          (clk),
    .rst_n        (rst_n),
    .push         (vmelsuVld & vmelsuRdy),
    .pushRdy      (),
    .datain       (vmelsu),
    .pop          (uop_vme2lsu_vld & uop_vme2lsu_rdy),
    .dataout      (uop_vme2lsu),
    .full         (),
    .almost_full  (vmelsuAfull),
    .empty        (),
    .almost_empty (vmelsuAempty),
    .fifo_data    (),
    .wptr         (),
    .rptr         (),
    .entry_count  (),
    .clear        (flush)
  );

  multi_fifo #(
    .T            (UOP_LSU2VME_t),
    .M            (1),
    .N            (1),
    .DEPTH        (2),
    .ASYNC_RSTN   (1'b1)
  ) u_vmelsures_rs (
    .clk          (clk),
    .rst_n        (rst_n),
    .push         (uop_lsu2vme_vld & uop_lsu2vme_rdy),
    .pushRdy      (),
    .datain       (uop_lsu2vme),
    .pop          (vmelsuresVld & vmelsuresRdy),
    .dataout      (vmelsures),
    .full         (),
    .almost_full  (vmelsuresAfull),
    .empty        (),
    .almost_empty (vmelsuresAempty),
    .fifo_data    (),
    .wptr         (),
    .rptr         (),
    .entry_count  (),
    .clear        (flush)
  );

  // pe array
  zvt_pe_array zvtPeArray (
    .clk          (clk),
    .rst_n        (rst_n),
    .peCmdVld     (peCmdVld),
    .peCmd        (uop),
    .peCmdRdy     (peCmdRdy),
    .readMtIdx    (peReadMtIdx),
    .readSubIdx   (peReadSubIdx),
    .readData     (readData),
  `ifdef TB_SUPPORT
    .readPc       (peReadPc),
    .writePc      (peWritePc),
  `endif
    .writeEn      (peWriteEn),  
    .writeMtIdx   (peWriteMtIdx),
    .writeSubIdx  (peWriteSubIdx),
    .writeData    (peWriteData),
    .fpexpVld     (fpexpVld),
    .fpexp        (fpexp),
    .fpexpRdy     (fpexpRdy),
    .peRtVld      (peRtVld),
  `ifdef RVVI_ON
    .peRtInfo     (peRtInfo),
  `endif
    .flush        (flush),
    .busy         (peBusy)
  );

// Retire Cmd
  logic         vmeRtCmdVld;
  logic         vmeRtCmdVldD1;
  VME_RTCMD_t   vmeRtCmd;
  VME_RTCMD_t   vmeRtCmdD1;
  logic         vmeRtCmdPop;
  logic         rtCmdAempty;

  // cmd queue
  multi_fifo #(
    .T            (VME_RTCMD_t),
    .M            (1),
    .N            (1),
    .DEPTH        (8),       
    .ASYNC_RSTN   (1'b1)
  ) rtCmdRs (
    .clk          (clk),
    .rst_n        (rst_n),
    .push         (rtCmdVld),
    .datain       (rtCmd),
    .pushRdy      (rtCmdRdy),
    .pop          (vmeRtCmdPop),   
    .dataout      (vmeRtCmd),
    .full         (),
    .almost_full  (),
    .empty        (),
    .almost_empty (rtCmdAempty),
    .fifo_data    (),
    .wptr         (),
    .rptr         (),
    .entry_count  (),
    .clear        (flush)
  );

  assign vmeRtCmdVld = ~rtCmdAempty;

  always_comb begin
    if(vmeRtCmdVld) 
      vmeRtCmdPop = vmeRtCmd.isPe ? blkRtVld[3] : miscRtVldD1;
    else 
      vmeRtCmdPop = 'b0;
  end
  
  // delay 1 cycle for retiring.
  dff                     regVmeRtCmdVldD1 (.q(vmeRtCmdVldD1), .d(vmeRtCmdPop & ~flush), .clk(clk), .rst_n(rst_n));
  edff #(.T(VME_RTCMD_t)) regVmeRtCmdD1    (.q(vmeRtCmdD1), .d(vmeRtCmd), .e(vmeRtCmdPop & ~flush), .clk(clk), .rst_n(rst_n));

  // register rt valid
  dff regMiscRtVld (.q(miscRtVldD1), .clk(clk), .rst_n(rst_n), .d(miscRtVld & ~flush));
  dff regBlk0RtVld (.q(blkRtVld[0]), .clk(clk), .rst_n(rst_n), .d(peRtVld[0] & ~flush));
  dff regBlk1RtVld (.q(blkRtVld[1]), .clk(clk), .rst_n(rst_n), .d(blkRtVld[0] & ~flush));
  dff regBlk3RtVld (.q(blkRtVld[3]), .clk(clk), .rst_n(rst_n), .d(blkRtVld[1] & ~flush));

  assign blkRtVld[2] = blkRtVld[1];

`ifdef RVVI_ON
  // Block pc
  logic [`PC_WIDTH-1:0]               miscRtInfoPcD1;
  logic [`NUM_BLK-1:0][`PC_WIDTH-1:0] pcBlkD1;

  dff #(.WIDTH(`PC_WIDTH)) regMiscRtInfoPc (.q(miscRtInfoPcD1), .clk(clk), .rst_n(rst_n), .d(miscRtInfo.uop_pc));

  for(genvar i=0; i<`NUM_BLK; i++) begin
      dff #(.WIDTH(`PC_WIDTH)) regBlk0Pc (.q(pcBlkD1[i]), .clk(clk), .rst_n(rst_n), .d(peRtInfo[i].uop_pc));
  end

  // Block fp exception
  fpnew_pkg::status_t [`NUM_BLK-1:0] statusBlk;
  fpnew_pkg::status_t [`NUM_BLK-1:0] statusBlkD1;
  always_comb begin
      for(int i=0; i<`NUM_BLK; i++) begin
          statusBlk[i]    = '0;
          if(blkRtVld[i]) begin
              statusBlk[i].OF = peRtInfo[i].status.OF;
              statusBlk[i].NV = peRtInfo[i].status.NV;
          end else begin
              statusBlk[i].OF = statusBlkD1[i].OF | peRtInfo[i].status.OF;
              statusBlk[i].NV = statusBlkD1[i].NV | peRtInfo[i].status.NV;
          end
      end
  end

  for(genvar i=0; i<`NUM_BLK; i++) begin
      dff #(.WIDTH(5)) regBlk0Status (.q(statusBlkD1[i]), .clk(clk), .rst_n(rst_n), .d(statusBlk[i]));
  end

  // Mt idx info
  logic [$clog2(`NUM_MT)-1:0] miscRtMtIdxD1;
  logic [$clog2(`NUM_MT)-1:0] blk0RtMtIdx, blk1RtMtIdx, blk2RtMtIdx, blk3RtMtIdx;

  dff #(.WIDTH($clog2(`NUM_MT))) regMiscRtMtIdx (.q(miscRtMtIdxD1 ), .clk(clk), .rst_n(rst_n), .d(miscRtInfo.mtIdx));
  dff #(.WIDTH($clog2(`NUM_MT))) regBlk0RtMtIdx (.q(blk0RtMtIdx   ), .clk(clk), .rst_n(rst_n), .d(peRtInfo[0].mtIdx));
  dff #(.WIDTH($clog2(`NUM_MT))) regBlk1RtMtIdx (.q(blk1RtMtIdx   ), .clk(clk), .rst_n(rst_n), .d(blk0RtMtIdx));
  dff #(.WIDTH($clog2(`NUM_MT))) regBlk3RtMtIdx (.q(blk3RtMtIdx   ), .clk(clk), .rst_n(rst_n), .d(blk1RtMtIdx));

  assign blk2RtMtIdx = blk1RtMtIdx;

  // MT accessing
  logic [`NUM_BLK-1:0][3:0][$clog2(`NUM_MT)-1:0]                          rvviMtIdx;
  logic [`NUM_BLK-1:0][3:0][`NUM_SUBTILE/2-1:0]                           rvviSubVld;
  logic [`NUM_BLK-1:0][3:0][`NUM_SUBTILE/2-1:0][$clog2(`NUM_SUBTILE)-1:0] rvviSubIdx;
  logic [`NUM_BLK-1:0][3:0][`NUM_SUBTILE/2-1:0][`SUBTILE_SIZE*8-1:0]      rvviMtData;
  
  localparam BLKID0 = 0;
  localparam BLKID1 = 1;
  localparam BLKID2 = 2;
  localparam BLKID3 = 3;

  always_comb begin
    rvviMtIdx  = 'x;
    rvviSubVld = 'b0;
    rvviSubIdx = 'x;

    if(miscRtVldD1) begin
      case(vmeRtCmd.eew_mt)
        EEW8: begin
          rvviMtIdx[BLKID0][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID1][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID2][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID3][0] = miscRtMtIdxD1; 

          for(int i=0;i<`TE/8;i++) begin
            for(int j=0;j<`TE/8;j++) begin
              rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][0][i*`TE/8+j] = 1'b1;

              rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID2][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + j;
              rvviSubIdx[BLKID3][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + `TE/8 + j;
            end
          end 
        end
        EEW16: begin
          rvviMtIdx[BLKID0][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID0][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID1][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID1][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID2][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID2][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID3][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID3][1] = miscRtMtIdxD1 + 'd1; 

          for(int i=0;i<`TE/8;i++) begin
            for(int j=0;j<`TE/8;j++) begin
              rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID0][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][1][i*`TE/8+j] = 1'b1;

              rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID0][1][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID1][1][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID2][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + j;
              rvviSubIdx[BLKID2][1][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + j;
              rvviSubIdx[BLKID3][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + `TE/8 + j;
              rvviSubIdx[BLKID3][1][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + `TE/8 + j;
            end
          end        
        end
        default: begin // EEW32
          rvviMtIdx[BLKID0][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID0][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID0][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID0][3] = miscRtMtIdxD1 + 'd3; 
          rvviMtIdx[BLKID1][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID1][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID1][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID1][3] = miscRtMtIdxD1 + 'd3; 
          rvviMtIdx[BLKID2][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID2][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID2][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID2][3] = miscRtMtIdxD1 + 'd3; 
          rvviMtIdx[BLKID3][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID3][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID3][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID3][3] = miscRtMtIdxD1 + 'd3; 

          for(int i=0;i<`TE/4;i++) begin
            for(int j=0;j<`TE/8;j++) begin
              rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID0][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][2][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][3][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][2][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][3][i*`TE/8+j] = 1'b1;

              rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID0][1][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID1][1][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID2][2][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID2][3][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID3][2][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID3][3][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            end
          end
        end
      endcase
    end
    else begin
      if(blkRtVld[0]) begin
        // default: EEW32
        rvviMtIdx[BLKID0][0] = blk0RtMtIdx; 
        rvviMtIdx[BLKID0][1] = blk0RtMtIdx + 'd1; 
        rvviMtIdx[BLKID0][2] = blk0RtMtIdx + 'd2; 
        rvviMtIdx[BLKID0][3] = blk0RtMtIdx + 'd3; 

        for(int i=0;i<`TE/4;i++) begin
          for(int j=0;j<`TE/8;j++) begin
            rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID0][1][i*`TE/8+j] = 1'b1;

            rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
            rvviSubIdx[BLKID0][1][i*`TE/8+j] = i*`TE/4 + j;
          end
        end
      end

      if(blkRtVld[1] || blkRtVld[2]) begin
        // default: EEW32
        rvviMtIdx[BLKID1][0] = blk1RtMtIdx; 
        rvviMtIdx[BLKID1][1] = blk1RtMtIdx + 'd1; 
        rvviMtIdx[BLKID1][2] = blk1RtMtIdx + 'd2; 
        rvviMtIdx[BLKID1][3] = blk1RtMtIdx + 'd3; 
        rvviMtIdx[BLKID2][0] = blk1RtMtIdx; 
        rvviMtIdx[BLKID2][1] = blk1RtMtIdx + 'd1; 
        rvviMtIdx[BLKID2][2] = blk1RtMtIdx + 'd2; 
        rvviMtIdx[BLKID2][3] = blk1RtMtIdx + 'd3; 

        for(int i=0;i<`TE/4;i++) begin
          for(int j=0;j<`TE/8;j++) begin
            rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID1][1][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID2][2][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID2][3][i*`TE/8+j] = 1'b1;

            rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            rvviSubIdx[BLKID1][1][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            rvviSubIdx[BLKID2][2][i*`TE/8+j] = i*`TE/4 + j;
            rvviSubIdx[BLKID2][3][i*`TE/8+j] = i*`TE/4 + j;
          end
        end
      end

      if(blkRtVld[3]) begin
        // default: EEW32
        rvviMtIdx[BLKID3][0] = blk3RtMtIdx; 
        rvviMtIdx[BLKID3][1] = blk3RtMtIdx + 'd1; 
        rvviMtIdx[BLKID3][2] = blk3RtMtIdx + 'd2; 
        rvviMtIdx[BLKID3][3] = blk3RtMtIdx + 'd3; 

        for(int i=0;i<`TE/4;i++) begin
          for(int j=0;j<`TE/8;j++) begin
            rvviSubVld[BLKID3][2][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID3][3][i*`TE/8+j] = 1'b1;

            rvviSubIdx[BLKID3][2][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            rvviSubIdx[BLKID3][3][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
          end
        end
      end
    end
  end
`endif

  zvt_mt zvtMt(
    .clk            (clk),
    .rst_n          (rst_n),
    .readMtIdx      (readMtIdx),
    .readSubIdx     (readSubIdx),
    .readData       (readData),
  `ifdef RVVI_ON
    .rvviMtIdx      (rvviMtIdx),
    .rvviSubIdx     (rvviSubIdx),
    .rvviReadData   (rvviMtData),
  `endif 
    .writeEn        (writeEn), 
    .writeMtIdx     (writeMtIdx),
    .writeSubIdx    (writeSubIdx),
    .writeData      (writeData) 
  );
  
  // res info queue of each block
  MT_INFO_t [`NUM_BLK-1:0] mtInfo;
  logic     [`NUM_BLK-1:0] mtInfoRdy;
  logic     [`NUM_BLK-1:0] mtRtInfoVld;  
  MT_INFO_t [`NUM_BLK-1:0] mtRtInfo;
  logic     [`NUM_BLK-1:0] mtInfoAempty;

  for (genvar i=0; i<`NUM_BLK; i++) begin
    assign mtInfo[i].Vld        = blkRtVld[i] || miscRtVldD1;

  `ifdef RVVI_ON
    assign mtInfo[i].inst_pc    = miscRtVldD1 ? miscRtInfoPcD1 : pcBlkD1[i];
    assign mtInfo[i].status     = statusBlkD1[i];
    assign mtInfo[i].rvviMtIdx  = rvviMtIdx[i];
    assign mtInfo[i].rvviSubVld = rvviSubVld[i];
    assign mtInfo[i].rvviSubIdx = rvviSubIdx[i];
    assign mtInfo[i].rvviData   = rvviMtData[i];
  `endif
  end

  for (genvar i=0; i<`NUM_BLK; i++) begin: store_mt_info
    multi_fifo #(
      .T            (MT_INFO_t),
      .M            (1),
      .N            (1),
      .DEPTH        (8),
      .ASYNC_RSTN   (1'b1)
    ) mtInfoRs (
      .clk          (clk),
      .rst_n        (rst_n),
      .push         (mtInfo[i].Vld),
      .datain       (mtInfo[i]),
      .pushRdy      (mtInfoRdy[i]),      
      .pop          (vmeRtVld&vmeRtRdy),  
      .dataout      (mtRtInfo[i]),
      .full         (),
      .almost_full  (),
      .empty        (),
      .almost_empty (mtInfoAempty[i]),
      .fifo_data    (),
      .wptr         (),
      .rptr         (),
      .entry_count  (),
      .clear        (flush)
    );

    assign mtRtInfoVld[i] = ~mtInfoAempty[i];
  `ifdef ASSERT_ON
    `rvv_forbid(mtInfo[i].Vld && !mtInfoRdy[i])
    else $error("Push mtInfoRs[%d] when it is full.\n", i);
  `endif
  end

  // all info is ready
  assign vmeRtVld = vmeRtCmdVldD1 && (&mtRtInfoVld);

`ifdef TB_SUPPORT
  assign vmeRt.inst_pc = vmeRtCmdD1.inst_pc;
`endif
  assign vmeRt.rob_tag = vmeRtCmdD1.rob_tag;
  assign vmeRt.isStore = vmeRtCmdD1.isStore;
  // mt_index
  always_comb begin
    case(vmeRtCmdD1.eew_mt)
      EEW8: begin   
        vmeRt.mtIdxVld = vmeRtCmdD1.isStore ? 'b0 : 4'b0001;
      end
      EEW16: begin  
        if(vmeRtCmdD1.isStore)
          vmeRt.mtIdxVld = 'b0;
        else if(vmeRtCmdD1.isMv2Vme && !vmeRtCmdD1.tssPattern)
          vmeRt.mtIdxVld = vmeRtCmdD1.tssIndex[$clog2(`TE/2)] ? 4'b0010 : 4'b0001;
        else 
          vmeRt.mtIdxVld = 4'b0011;
      end
      default: begin
        if(vmeRtCmdD1.isStore)
          vmeRt.mtIdxVld = 'b0;
        else if(vmeRtCmdD1.isMv2Vme && !vmeRtCmdD1.tssPattern)
          vmeRt.mtIdxVld = vmeRtCmdD1.tssIndex[$clog2(`TE/2)] ? 4'b1100 : 4'b0011;
        else if(vmeRtCmdD1.isMv2Vme && vmeRtCmdD1.tssPattern)
          vmeRt.mtIdxVld = vmeRtCmdD1.tssIndex[1] ? 4'b1010 : 4'b0101;
        else
          vmeRt.mtIdxVld = 4'b1111;
      end
    endcase
  end

  assign vmeRt.mtIdx = vmeRtCmdD1.mtIdx;

`ifdef RVVI_ON
  // status
  always_comb begin
    vmeRt.status = 'b0;
    for(int i=0;i<`NUM_BLK;i++) begin
      vmeRt.status = vmeRt.status | mtRtInfo[i].status;
    end
  end

  // data remap
  always_comb begin
    vmeRt.mtData = 'x;
    
    for (int i=0;i<4;i++) begin: retire_each_mt
      for (int j=0;j<`NUM_BLK;j++) begin: retire_each_block
        for (int h=0;h<`NUM_SUBTILE/2;h++) begin: retire_block_each_port
          if(vmeRtVld && mtRtInfo[j].rvviSubVld[i][h]) begin
            vmeRt.mtData[i][mtRtInfo[j].rvviSubIdx[i][h]] = mtRtInfo[j].rvviData[i][h];
          end
        end
      end
    end
  end

  `ifdef ASSERT_ON
  for(genvar i=0;i<4;i++) begin
    for(genvar j=0;j<`NUM_SUBTILE;j++) begin
      `rvv_forbid(vmeRtVld && vmeRt.mtIdxVld[i] && ($isunknown(vmeRt.mtData[i][j])))
      else $error("Pc(0x%0h) retiring Mt[%0d][%0d] is undriven.\n", vmeRt.inst_pc, i, j);
    end
  end
  `endif
`endif // RVVI_ON

  // busy
  assign zvtBusy = peBusy || !vmelsuAempty || !vmelsuresAempty || !rtCmdAempty;

endmodule
