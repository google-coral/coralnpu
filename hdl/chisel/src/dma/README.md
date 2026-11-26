# CoralNPU DMA

[TOC]

---

## 1. Overview

A standalone TL-UL DMA peripheral that moves a contiguous block of memory to a
destination, optionally **de-interleaving** it into several separate planes on
the way.

The motivating case is RGB de-interleave: an image stored as `R G B R G B …`
becomes three separate single-channel planes, which is the layout most
convolution kernels expect.

**`DLENB`**, the data bus width in bytes, is **16 throughout this document**.
Every DMA read and write is one `DLENB`-byte, `DLENB`-aligned beat. Formulas
hold for any power-of-two `DLENB`; concrete numbers do not.

---

## 2. Software interface

For anyone writing software that drives the DMA: drivers, runtimes, compilers.

> **This interface is subject to change.** Behaviour not described in this
> section is not supported and should not be relied on.

### 2.1 What the DMA does

Two modes, selected by `MODE` in `CFG`. In NumPy terms, with `src` and `dst`
as `np.uint8` arrays:

**COPY** (`MODE = 0`)

```python
for r in range(rows):
    dst[r * dst_stride : r * dst_stride + row_bytes] = \
        src[r * src_stride : r * src_stride + row_bytes]
```

**DE-INTERLEAVE** (`MODE = 1`, `N_CHANNELS` = 2 … 16)

```python
dtype = {0: np.uint8, 1: np.uint16, 2: np.uint32, 3: np.uint64}[xfer_width]
for r in range(rows):
    tile_row = src[r * src_stride : r * src_stride + n_channels * row_bytes]
    planes   = tile_row.view(dtype).reshape(-1, n_channels).T
    for j in range(n_channels):
        base = j * plane_stride + r * dst_stride
        dst[base : base + row_bytes] = planes[j].view(np.uint8)
```

### 2.2 Terminology

| term | meaning |
|---|---|
| **beat** | one `DLENB`-byte bus transaction; the smallest unit the DMA reads or writes |
| **row** | in COPY, one contiguous run of `ROW_BYTES` bytes; rows are `SRC_STRIDE` apart in the source and `DST_STRIDE` apart in the destination. In DE-INTERLEAVE, a source tile row is `N_CHANNELS × ROW_BYTES` bytes and splits into one `ROW_BYTES` row per plane |
| **area / plane** | one of the `N_CHANNELS` output streams the source is split into in DE-INTERLEAVE |
| **element** | the smallest interleaved unit in the source — one byte for `uint8` RGB, four bytes for interleaved `float32` |
| **`area_size`** | bytes of real data in one plane: `ROW_BYTES` in DE-INTERLEAVE |
| **`row_pitch`** | distance in bytes from the start of one plane to the start of the next: `PLANE_STRIDE` |

### 2.3 Register map

All registers are 32 bits and are accessed at `CORALNPU_DMA_BASE + offset`.

> `CORALNPU_DMA_BASE` is `0x0003_2000`.

| register | offset | access | purpose |
|---|---|---|---|
| `CTRL` | `0x00` | RW | `[0]` ENABLE, `[3]` CLEAR_ERROR. `[1]` and `[2]` reserved. Reads return ENABLE. |
| `STATUS` | `0x04` | R | `[0]` busy (a job running or waiting), `[1]` done (nothing running or waiting, no error, and a job completed since the last start), `[2]` error (OR of `[5:3]`), `[3]` align_error, `[4]` cfg_error, `[5]` xfer_error, `[6]` queue_full (no free slot), `[7]` queue_empty (no descriptor waiting to start). |
| `DONE_COUNT` | `0x08` | R | `[7:0]` transfers completed without a bus error. Wraps. Reset 0. Use it to track individual jobs. |
| `PASS_REM` | `0x0c` | R | Passes remaining in the current row of the job in the engines. Reads 0 in COPY. Debug only. |
| `SRC_ADDR_HI` | `0x10` | — | Reserved: reads 0, writes ignored. |
| `DST_ADDR_HI` | `0x14` | — | Reserved: reads 0, writes ignored. |
| `ROW_REM` | `0x18` | R | `[15:0]` rows remaining in the job in the engines, both modes. Debug only. |
| — | `0x1c` | — | Reserved: reads 0, writes ignored. |
| `SRC_ADDR` (W0) | `0x20` | W | Source base address. |
| `DST_ADDR` (W1) | `0x24` | W | Destination base address (plane 0 in DE-INTERLEAVE). |
| `SRC_STRIDE` (W2) | `0x28` | W | Bytes between source rows (tile rows in DE-INTERLEAVE). Unsigned. |
| `DST_STRIDE` (W3) | `0x2c` | W | Bytes between destination rows (rows of the same plane in DE-INTERLEAVE). Unsigned. |
| `ROW_BYTES` (W4) | `0x30` | W | `[23:0]` bytes per row in COPY; bytes per plane in DE-INTERLEAVE. |
| `ROWS` (W5) | `0x34` | W | `[15:0]` number of rows. |
| `PLANE_STRIDE` (W6) | `0x38` | W | Bytes between planes in DE-INTERLEAVE. Ignored in COPY. |
| `CFG` (W7) | `0x3c` | W | Mode and element layout; layout below. Writing it submits the descriptor. |

`0x20`–`0x3f` is the **descriptor window**. It is write-only: reads return 0.
`W0`–`W6` may be written in any order and keep their last written values; `CFG`
(`W7`) must be written last. Only the write of `CFG` can stall. Reserved bits
are not stored. Addresses `0x40` and above return a bus error.

`PASS_REM` and `ROW_REM` never count waiting descriptors. They follow the fill
engine, so both read 0 when idle and can read 0 while the last row is still
being written.

#### `CFG` bit layout

| bits | field | meaning |
|---|---|---|
| `[1:0]` | `MODE` | 0 COPY, 1 DE-INTERLEAVE, 2 TRANSPOSE (reserved), 3 reserved. |
| `[4:2]` | `XFER_WIDTH` | log2(element size in bytes), 0–4. DE-INTERLEAVE only. |
| `[9:5]` | `N_CHANNELS` | Number of planes, 2–16. DE-INTERLEAVE only. |
| `[31:10]` | reserved | Write 0. |

### 2.4 Programming sequence

```c
#define DMA_CTRL         0x00
#define DMA_STATUS       0x04
#define DMA_DONE_COUNT   0x08
#define DMA_SRC_ADDR     0x20
#define DMA_DST_ADDR     0x24
#define DMA_SRC_STRIDE   0x28
#define DMA_DST_STRIDE   0x2c
#define DMA_ROW_BYTES    0x30
#define DMA_ROWS         0x34
#define DMA_PLANE_STRIDE 0x38
#define DMA_CFG          0x3c

#define CTRL_ENABLE       (1u << 0)
#define CTRL_CLEAR_ERROR  (1u << 3)
#define STATUS_DONE       (1u << 1)
#define STATUS_ERROR      (1u << 2)
#define CFG_MODE_COPY     0u
#define CFG_MODE_DEINT    1u
#define CFG_XFER_WIDTH(w) ((w) << 2)
#define CFG_N_CHANNELS(n) ((n) << 5)

static inline void dma_wr(uint32_t off, uint32_t v) {
  *(volatile uint32_t *)(CORALNPU_DMA_BASE + off) = v;
}
static inline uint32_t dma_rd(uint32_t off) {
  return *(volatile uint32_t *)(CORALNPU_DMA_BASE + off);
}

static void dma_prepare(void) {
  // Check error
  if (dma_rd(DMA_STATUS) & STATUS_ERROR)
    dma_wr(DMA_CTRL, CTRL_CLEAR_ERROR);
  dma_wr(DMA_CTRL, CTRL_ENABLE);
}

static uint32_t dma_wait(void) {
  // Poll DMA status for completion
  uint32_t status;
  while (!((status = dma_rd(DMA_STATUS)) & (STATUS_DONE | STATUS_ERROR))) {}
  return status;
}

// Copies rows x row_bytes. Returns STATUS at completion.
uint32_t dma_copy(uint32_t src, uint32_t dst, uint32_t src_stride,
                  uint32_t dst_stride, uint32_t row_bytes, uint32_t rows) {
  dma_prepare();
  dma_wr(DMA_SRC_ADDR, src);
  dma_wr(DMA_DST_ADDR, dst);
  dma_wr(DMA_SRC_STRIDE, src_stride);
  dma_wr(DMA_DST_STRIDE, dst_stride);
  dma_wr(DMA_ROW_BYTES, row_bytes);
  dma_wr(DMA_ROWS, rows);
  dma_wr(DMA_PLANE_STRIDE, 0);     // unused in COPY, but every word is written
  dma_wr(DMA_CFG, CFG_MODE_COPY);  // submits
  return dma_wait();
}

// De-interleaves len bytes into n_channels planes. Returns STATUS at completion.
uint32_t dma_deinterleave(uint32_t src, uint32_t dst, uint32_t len,
                          uint32_t xfer_width, uint32_t n_channels) {
  uint32_t row_bytes = len / n_channels;
  dma_prepare();
  dma_wr(DMA_SRC_ADDR, src);
  dma_wr(DMA_DST_ADDR, dst);
  dma_wr(DMA_SRC_STRIDE, 0);
  dma_wr(DMA_DST_STRIDE, 0);
  dma_wr(DMA_ROW_BYTES, row_bytes);
  dma_wr(DMA_ROWS, 1);
  dma_wr(DMA_PLANE_STRIDE, (row_bytes + 15) & ~15u);
  dma_wr(DMA_CFG, CFG_MODE_DEINT | CFG_XFER_WIDTH(xfer_width) |
                      CFG_N_CHANNELS(n_channels));  // submits
  return dma_wait();
}
```

The descriptor window is two aligned 16-byte beats, so a vector store can push
it in two stores: `W0`–`W3` at `0x20`, then `W4`–`W7` at `0x30`, which submits.
A store writes every register whose four bytes are all enabled. A store that
enables only some bytes of a register returns a bus error and writes nothing.

#### Submit behaviour

The DMA holds up to 3 descriptors: 1 running in the engines and 2 waiting. A
submit to an idle DMA starts immediately, with no added latency; later ones
start in order.

| state when `CFG` is written | result |
|---|---|
| `CTRL.ENABLE` = 0 | dropped; `cfg_error` set |
| an error bit is set | dropped; `STATUS` unchanged |
| descriptor invalid | not queued; `align_error` or `cfg_error` set; a running transfer still completes |
| otherwise | queued; starts when the engines are free |

A `CFG` write stalls while no slot is free, and is accepted once a slot frees.
Stores while `CTRL.ENABLE` = 0 or an error bit is set never stall; they are
dropped. Any newly set error also drops every waiting descriptor.

### 2.5 Examples

#### RGB de-interleave

120 bytes of interleaved 1-byte `R G B R G B …` into three planes.

```c
// row_bytes = 120 / 3 = 40, PLANE_STRIDE = 48 (40 rounded up to 16)
static uint8_t src[144] __attribute__((aligned(16)));  // 120 + over-read, Requirement 6
static uint8_t dst[144] __attribute__((aligned(16)));  // 3 × PLANE_STRIDE, Requirement 7

uint32_t status = dma_deinterleave((uint32_t)src, (uint32_t)dst, 120, 0, 3);

uint8_t *r = dst + 0 * 48;
uint8_t *g = dst + 1 * 48;
uint8_t *b = dst + 2 * 48;
```

#### 16×16 tile copy

A 64×64 `int8` matrix at `0x1_0000`; copy the 16×16 tile at row-block 1,
column-block 2 into a dense buffer at `0x1_4000`.

```c
// SRC = 0x1_0000 + 16 * 64 + 2 * 16 = 0x1_0420
uint32_t status = dma_copy(0x10420, 0x14000, 64, 16, 16, 16);
```

| | addresses |
|---|---|
| `Get`s | `0x1_0420`, `0x1_0460`, `0x1_04a0`, … (+64 per row) |
| `Put`s | `0x1_4000`, `0x1_4010`, `0x1_4020`, … (+16 per row) |

With `ROW_BYTES = 40`, each row takes 3 beats and the last beat of every row is
a `PutPartialData` with mask `0x00ff`.

#### 2-D RGB tile de-interleave

An RGB image 100 pixels wide, rows padded to 304 bytes; de-interleave the tile
of 4 rows × 16 pixels starting at column 32 into three packed 4×16 planes.

```c
dma_prepare();
dma_wr(DMA_SRC_ADDR, img + 32 * 3);   // column 32, 3 bytes per pixel
dma_wr(DMA_DST_ADDR, dst);
dma_wr(DMA_SRC_STRIDE, 304);          // image row pitch
dma_wr(DMA_DST_STRIDE, 16);           // next row of the same plane
dma_wr(DMA_ROW_BYTES, 16);            // 16 one-byte pixels per plane row
dma_wr(DMA_ROWS, 4);
dma_wr(DMA_PLANE_STRIDE, 64);         // R at dst, G at dst + 64, B at dst + 128
dma_wr(DMA_CFG, CFG_MODE_DEINT | CFG_XFER_WIDTH(0) | CFG_N_CHANNELS(3));
uint32_t status = dma_wait();
```

Each row is one pass: 3 `Get`s of the tile row, then one `Put` per plane.

### 2.6 Requirements on software

#### Configuration

|   | software must | why | if not |
|---|---|---|---|
| *Requirement 1* | Align `SRC_ADDR` and `DST_ADDR` to 16 bytes. When `ROWS` > 1, also align `SRC_STRIDE` and `DST_STRIDE`; with `ROWS` = 1 they are ignored. In DE-INTERLEAVE, also align `PLANE_STRIDE`. | The DMA only reads and writes whole, aligned 16-byte beats. | `align_error` |
| *Requirement 2* | Set `ROWS` > 0 and `ROW_BYTES` > 0. In DE-INTERLEAVE, set `ROW_BYTES` = source bytes / `N_CHANNELS`. | Hardware has no divider (software already knows the value), so it can't compute or check `ROW_BYTES`. | `cfg_error` if `ROWS` or `ROW_BYTES` is 0. A wrong non-zero `ROW_BYTES` is **not detected**. |
| *Requirement 3* | Keep `ROW_BYTES` ≤ 16,777,215 (24 bits) and `ROWS` ≤ 65,535 (16 bits); split larger copies. | These are 24-bit and 16-bit fields. | **Not detected**: upper bits are dropped. |
| *Requirement 4* | Set `MODE` to 0 or 1. In DE-INTERLEAVE, set `XFER_WIDTH` 0–4, `N_CHANNELS` 2–16 and `ROW_BYTES` to a multiple of the element size; use COPY for a single channel. | Transpose is not implemented; an element must fit in one beat and must not be split across plane rows, and the buffer holds at most 16 planes. | `cfg_error` |
| *Requirement 5* | In DE-INTERLEAVE, set `PLANE_STRIDE` ≥ `ROW_BYTES` rounded up to 16. | Every write is a whole beat, so a smaller stride would overlap the planes. | `cfg_error` |

#### Memory allocation

|   | software must | why | if not |
|---|---|---|---|
| *Requirement 6* | COPY: make each source row readable up to `ROW_BYTES` rounded up to 16 (fewer than 16 extra bytes per row). DE-INTERLEAVE: make each source tile row readable up to `N_CHANNELS × ROW_BYTES` rounded up to a multiple of `N_CHANNELS × 16` (at most `15 × N_CHANNELS` extra bytes per row). Contents of the extra bytes don't matter. | Reads are always whole beats, even past the end of the data. | `xfer_error` if the extra range is unmapped, even though the data moved correctly. |
| *Requirement 7* | Keep destination writes from overlapping. COPY: `DST_STRIDE` ≥ `ROW_BYTES` when `ROWS` > 1. DE-INTERLEAVE: plane `j` row `r` is at `dst + j × PLANE_STRIDE + r × DST_STRIDE`; any combination of the two strides is allowed (for example row-interleaved planes, `PLANE_STRIDE` = 16 and `DST_STRIDE` = 48 for RGB). In both modes, bytes after the last byte of a row are left untouched. | Rows are written as independent beats in flight together; each plane row must start on a 16-byte boundary. | **Not detected**: overlapping writes give undefined results. |

#### Operation

|   | software must | why | if not |
|---|---|---|---|
| *Requirement 8* | Clear errors (`CTRL.CLEAR_ERROR`) before the next submit; error bits are sticky. | A failed transfer can't be silently overwritten by the next one. | The submit is dropped and `STATUS` keeps the old error. |
| *Requirement 9* | Set `CTRL.ENABLE` before writing `CFG`. | A disabled DMA must not start transfers. | The submit is dropped and `cfg_error` is set. |

### 2.7 Error reporting

| bit | set when | destination |
|---|---|---|
| `align_error` | *Requirement 1* is violated | untouched; the transfer never started |
| `cfg_error` | *Requirement 2*, *Requirement 4*, *Requirement 5* or *Requirement 9* is violated | untouched; the transfer never started |
| `xfer_error` | the bus returned an error during the transfer | partially written; untrustworthy |

### 2.8 Not implemented

- Interrupt on completion
- Abort (`CTRL[2]`)
- Descriptor chaining
- Transpose (`MODE = 2`)
- 64-bit addresses (`SRC_ADDR_HI`, `DST_ADDR_HI`)
- 3-D transfers (`ROWS[31:16]`)

---

## 3. Hardware internals

For anyone modifying, porting, or integrating the DMA. Not needed to use it.

### 3.1 Hardware interfaces

| port | role | connects to | carries |
|---|---|---|---|
| `tl_device` | TL-UL **device** (slave) | SoC crossbar, driven by the RISC-V scalar core | register reads and writes from software |
| `tl_host` | TL-UL **host** (master) | SoC crossbar | every source `Get` and every destination `PutFullData` / `PutPartialData` |

Plus clock and synchronous reset.

`tl_host` shares the crossbar with the core and competes with it for bandwidth.
Any TL-UL-addressable target is a legal source or destination: DDR, SRAM, or the
core's DTCM.

### 3.2 Internal structure

| module | role |
|---|---|
| `DmaCsr` | terminates `tl_device`; holds the control registers; validates a descriptor at submit and computes its transfer geometry when the job starts |
| `Queue` | 2-entry Chisel `Queue` of whole descriptors, filled from 7 staging registers |
| `DmaFillEngine` | issues source `Get`s and writes responses into the transpose buffer, or the bypass buffer in COPY |
| `TransposeBuffer` | performs the de-interleave gather for DE-INTERLEAVE transfers |
| `DmaBypassBuffer` | 16-beat buffer that COPY streams through instead of the transpose buffer |
| `DmaDrainEngine` | reads the active buffer and issues destination `Put`s |
| `TlulArbiter` | merges the fill and drain engines' requests onto the single `tl_host` port |
| `DmaDescriptors` | shared bundle definitions used by the engines |

The two engines run independent loops and do not hand off to each other. They
are synchronised only through the buffers' ready/valid handshakes, so those
handshakes are load-bearing rather than incidental.

#### Memcopy bypass

In COPY the transfer bypasses the transpose buffer and has no passes. It is one
stream of `ROWS × ceil(ROW_BYTES / 16)` beats through `DmaBypassBuffer`, 16
slots of one beat each:

- Both engines walk rows, then beats: the address advances 16 bytes per beat
  and, at the end of each row, the row base advances by `SRC_STRIDE` (fill) or
  `DST_STRIDE` (drain). The last beat of every row is masked by
  `ROW_BYTES mod 16`.
- Fill issues a `Get` whenever a slot is free and beats remain, tagged with
  that slot. Responses may return in any order; each lands in its own slot.
- Drain issues a `Put` whenever the oldest slot holds data, up to 16 `Put`s
  awaiting acks. A slot frees as soon as its `Put` is issued.
- `Get`s and `Put`s therefore overlap instead of alternating pass by pass.
- On a bus error both engines stop issuing, wait for everything in flight, and
  the buffer is cleared.

DE-INTERLEAVE transfers still use the transpose buffer. `PASS_REM` reads 0
during a COPY, which has no passes.

#### Additional terminology

| term | meaning |
|---|---|
| **pass** | one fill-then-drain cycle through the transpose buffer; moves 16 bytes into every plane |
| **`gMax`** | `log2(DLENB)`. Used for shifts and for the alignment check. |

### 3.3 The worked example, continued

The §2.5 RGB example (`ROW_BYTES = 40`, `N_CHANNELS = 3`, `PLANE_STRIDE = 48`,
1-byte elements), with `src` at `0x8000_0000` and `dst` at `0x2000`.

| quantity | value |
|---|---|
| `area_size` (`ROW_BYTES`) | 40 |
| `passes` | 3 |
| `tail_bytes` | 8 |
| beats per pass | 3 |
| `row_pitch` (`PLANE_STRIDE`) | 48 |

#### Reads issued — 9 `Get`s of 16 bytes each

| pass | addresses |
|---|---|
| 0 | `…0000`, `…0010`, `…0020` |
| 1 | `…0030`, `…0040`, `…0050` |
| 2 | `…0060`, `…0070`, `…0080` |

Real source data ends at `…0077` (byte 119). The last 24 bytes read lie past the
end of the source buffer; this is what *Requirement 6* covers.

#### Writes issued — 9 `Put`s

| pass | beat 0 (R) | beat 1 (G) | beat 2 (B) |
|---|---|---|---|
| 0 | `0x2000` | `0x2030` | `0x2060` |
| 1 | `0x2010` | `0x2040` | `0x2070` |
| 2 | `0x2020` | `0x2050` | `0x2080` |

Masking in DE-INTERLEAVE applies to **every** beat of the final pass, not just
the last one, and the mask is derived from `ROW_BYTES mod 16`, not from the
total source length. In COPY the mask is also derived from `ROW_BYTES mod 16`,
but applies to the last beat of every row.

### 3.4 Geometry derivation

`DmaCsr` computes the whole transfer geometry once, when the job starts, and hands each
engine a single job descriptor. Neither engine recomputes anything.

| parameter | COPY | DE-INTERLEAVE |
|---|---|---|
| `area_size` | — | `ROW_BYTES` |
| beats per row / pass | `ceil(ROW_BYTES / DLENB)` per row | `N_CHANNELS` per pass |
| rows / `passes` | `ROWS` rows, no passes | `ROWS` rows of `ceil(ROW_BYTES / DLENB)` passes |
| destination step | `DLENB` per beat, `DST_STRIDE` per row | `PLANE_STRIDE` between planes, `DLENB` per pass, `DST_STRIDE` per row |
| tail mask | from `ROW_BYTES mod DLENB` | from `ROW_BYTES mod DLENB` |
| masked beats | last beat of every row | every beat of the last pass of every row |

There is no runtime division or multiplication: `ROW_BYTES` and `PLANE_STRIDE`
come from software, and row addresses accumulate the strides. Everything else
is a shift, because `DLENB` is a power of two fixed at elaboration time.

### 3.5 Parameterization

`DLENB` comes from `TLULParameters` as `p.w`. The RTL refers to it
symbolically — the `N_CHANNELS` bound is `nChannels > N`, not a literal 16, and
address arithmetic shifts by `gMax` rather than by a constant 4.

Changing `DLENB` therefore requires no RTL change, but it does change every byte
count in section 2:

| quantity | expression |
|---|---|
| alignment requirement | `DLENB` bytes |
| maximum `N_CHANNELS` | `DLENB` |
| maximum `XFER_WIDTH` | `gMax` |
| source over-allocation granularity | `N_CHANNELS × DLENB` per tile row (DE-INTERLEAVE), `DLENB` per row (COPY) |
| `PLANE_STRIDE` minimum | `ceil(ROW_BYTES / DLENB) × DLENB` |
| worst-case over-read | `(DLENB − 1) × N_CHANNELS` bytes per tile row (DE-INTERLEAVE), `DLENB − 1` bytes per row (COPY) |
