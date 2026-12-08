# Deploying on AWS F2

How a design gets from this repo onto an AWS F2 FPGA: where each step runs, how to build and check the design checkpoint (DCP), how to turn it into an Amazon FPGA Image (AFI), and how to load and run it. It follows the course's F2 deployment notes (the TA's "Lab 4 update"), adapted to `cl_coralnpu`. The CL itself, its host registers and `f2_loader` are described in [`README.md`](README.md).

> [!IMPORTANT]
> AWS cannot create an AFI from Vitis output (`.xclbin`) on F2 (aws-fpga issues [#765](https://github.com/aws/aws-fpga/issues/765) and [#795](https://github.com/aws/aws-fpga/issues/795)). Every F2 design goes through the **HDK flow**: a Custom Logic (CL) design built with Vivado by `aws_build_dcp_from_cl.py`. `cl_coralnpu` is already an HDK CL. For Vitis HLS kernels, see [Vitis HLS kernels](#vitis-hls-kernels).

## Contents

1. [Where each step runs](#1-where-each-step-runs)
2. [Connecting to the instance](#2-connecting-to-the-instance)
3. [Build on LRC](#3-build-on-lrc)
4. [DCP on the build instance](#4-dcp-on-the-build-instance)
5. [AFI and S3](#5-afi-and-s3)
6. [Load and run on F2](#6-load-and-run-on-f2)
7. [Vitis HLS kernels](#vitis-hls-kernels)
8. [Known issues](#known-issues)

## 1. Where each step runs

Usage is monitored and the course budget is $150 per team, so each step runs on the cheapest machine that can do it. Every step has a script in [`scripts/`](scripts/); run any of them without arguments for its usage.

| Step | Machine | Script |
| ---- | ------- | ------ |
| 3. HDK package, programs, run bundle | UT ECE LRC servers (free; their Vivado 2023.2 is enough for the package's elaboration) | `build_f2_artifacts.sh` |
| HDK setup and simulation | Team instance as **m7a.2xlarge** (FPGA Developer AMI; the HDK needs Vivado 2024.1 or newer) | `aws_setup_hdk.sh`, `aws_hdk_sim.sh` |
| 4. DCP | Team instance as m7a.2xlarge | `aws_build_dcp.sh` |
| 5. AFI | Any machine with the team's AWS credentials | `aws_create_afi.sh` |
| 6. Load and run | Team instance as **f2.6xlarge**, the only type with an FPGA. **Use it only for testing** | `f2_run.sh`, `f2_run_all.sh` |
| Start, stop, change type | Any machine with the team's AWS credentials | `aws_instance.sh` |

- The team has **one instance** (Name tag `mlxlo-team-5`). It is the build machine as m7a.2xlarge and the FPGA machine as f2.6xlarge: stop it and change its type, and its ID, disks and setup stay. Only the public DNS changes on each start.
- **Stop the instance** as soon as its job finishes. A stopped instance keeps its disks.
- Tell the team before starting a long build or leaving the instance running. The budget is shared.
- The AWS account is shared by every team in the course, so `describe-instances` lists them all. Act only on our instance.

## 2. Connecting to the instance

The instance uses the team's key pair (`mlxlo-team-5.pem`) and the login user `ubuntu`. Each person keeps the key in their own location. Never commit it.

1. Restrict the key's permissions once: `chmod 400 /path/to/mlxlo-team-5.pem`.
2. Before every session, get the instance's public DNS: `aws_instance.sh status`, or **Public IPv4 DNS** in the EC2 console (Instances). It changes every time the instance is started. The private DNS name does not change, but it only works from inside AWS.
3. Connect: `ssh -i /path/to/mlxlo-team-5.pem ubuntu@<public-dns>`.

`aws_instance.sh` controls the instance through the AWS API:

```bash
fpga/f2/scripts/aws_instance.sh status             # type, state, public DNS
fpga/f2/scripts/aws_instance.sh type f2.6xlarge    # only while stopped
fpga/f2/scripts/aws_instance.sh start              # waits until running, prints the DNS
fpga/f2/scripts/aws_instance.sh stop
```

- It needs the AWS CLI v2. Installing it needs no root: `./aws/install -i <dir> -b <bin dir>` from the [installer zip](https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip).
- It also needs the team's credentials. The instance has them in `~/.aws`. To use them elsewhere, copy `~/.aws/credentials` and `~/.aws/config` into a directory only you can read (`chmod 700`, files `chmod 600`) and set `AWS_SHARED_CREDENTIALS_FILE` and `AWS_CONFIG_FILE`. Never commit them.
- The team's AWS user (`mlxlo-team-5`) may start, stop and change the type of the instance and create AFIs in `us-east-1`.
- Switching back to F2 can fail with `InsufficientInstanceCapacity` if AWS has no spare F2 in the zone at that moment. Retry later.
- The TAs enable the F2 type for the account after the HW-EMU check-off.

## 3. Build on LRC

```bash
fpga/f2/scripts/build_f2_artifacts.sh <out dir>
```

It builds `//fpga:cl_coralnpu_hdk_vector`, the smoke test, `run_f2_mobilenet` and `f2_loader`, and writes the files the instance needs into `<out dir>`:

- `cl_coralnpu_vector_<commit>.tar.gz` is the CL for the HDK (see [`README.md`](README.md#building-and-simulating-on-aws)). It holds the files themselves, so it can be copied anywhere. Its only links point to the HDK's build scripts and resolve once it is unpacked into `$HDK_DIR/cl/developer_designs/`.
- `f2_run_<commit>.tar.gz` is the run bundle for F2, which has no Bazel. It holds `run_f2_mobilenet` with its runfiles, links dereferenced: the Python interpreter, `pyelftools`, `f2_loader` and `f2_mobilenet.elf`. It also holds `f2_smoke_test.elf`. `f2_loader` needs only libc.
- `manifest.txt` records the commit, a hash of each file, and a hash of the package's contents.

The package runs a Vivado elaboration, so Vivado 2023.2.2 must be on `--repo_env=PATH` in `.bazelrc.user` (on LRC, add `/usr/local/packages/xilinx_2023.2/Vivado/2023.2/bin`), and `XILINX_VIVADO` must be set when the `nonhermetic` repository is fetched. It records where Vivado is at that time. Without it the build fails with `vivado: command not found` (exit 127). After changing either one, refetch it:

```bash
export XILINX_VIVADO=/usr/local/packages/xilinx_2023.2/Vivado/2023.2
bazel fetch --force --repo=@@+coralnpu_deps_ext+nonhermetic
```

## 4. DCP on the build instance

The Shell is the fixed logic AWS places on every F2 FPGA (PCIe, BAR0 and BAR4, DDR). The CL sits next to it. `cl_coralnpu` runs from the Shell's 250 MHz `clk_main_a0` (clock recipe A0); the MMCM in `chip_f2` makes the 50 MHz core clock.

Copy `fpga/f2/scripts/` and the package to the instance, set up the HDK once, simulate, then build. Keep everything on the persistent project volume (`~/src/project_data`); the root disk is nearly full.

```bash
scripts/aws_setup_hdk.sh                                    # once: aws-fpga (f2 branch) in ~/coralnpu-f2
scripts/aws_hdk_sim.sh <package> <f2_smoke_test.f2img>      # about 20 minutes
tmux new -s dcp 'scripts/aws_build_dcp.sh <package> <commit>_vector'
```

The DCP build takes hours. Its log is `~/coralnpu-f2/logs/dcp_<tag>.log`, and Vivado's is `dcp_<tag>_vivado.log`. When it ends, the script prints the checkpoint (`$CL_DIR/build/checkpoints/<tag>.Developer_CL.tar`), the timing summary and the warning counts. To synthesize only, with readable messages, set `F2_DCP_ARGS="--flow SynthCL --no-encrypt"`: errors in encrypted sources are reported only as "Error generated from encrypted envelope".

The HDK flow does not lower the clock when timing fails, unlike Vitis. **Never turn a build that fails timing into an AFI.**

- In `$CL_DIR/build/reports/*.post_route_timing.rpt`, WNS, TNS, WHS and THS must all be ≥ 0.
- The routing status report must show no routing errors.
- Read the warnings, and treat resource warnings as errors.
- If timing fails, shorten the critical path (for example an `axi_register_slice` between `cl_coralnpu_core` and `sh_ddr`) or move logic to a slower clock.

## 5. AFI and S3

```bash
scripts/aws_create_afi.sh <tag>.Developer_CL.tar cl_coralnpu-<commit>-vector
```

- It uploads the DCP to the team folder of the course bucket, under `afi/<name>/`. The bucket name is in the course handout; keep it out of this public repo. Set `F2_S3_BUCKET` and `F2_S3_PREFIX` (`work/mlxlo-team-5`) in `~/.f2_flow.env`.
- It creates the AFI in **`us-east-1`**, with its logs next to the DCP.
- It waits until the AFI is `available`, usually under an hour.
- It writes the `afi-...` and `agfi-...` IDs to `<name>_afi_ids.txt`. Post both on the issue, with the commit and the timing numbers.
- Never overwrite a lab submission. Each `create-fpga-image` makes a new AFI, and earlier AFIs, including lab ones, are not affected.

## 6. Load and run on F2

Stop the instance, change its type to f2.6xlarge and start it (`aws_instance.sh`). Copy the run bundle and `scripts/f2_run.sh` to it, then:

```bash
scripts/f2_run.sh agfi-... f2_run_<commit>.tar.gz results/<commit>-vector
```

- It loads the AFI on slot 0 and checks that it is loaded. Loading replaces whatever was on the slot.
- It runs the smoke test with `f2_loader`. `f2_loader` maps BAR0 through sysfs, so it needs no AWS SDK (see [`README.md`](README.md#host-software-f2_loader)).
- It then runs MobileNet with `run_f2_mobilenet`, which saves `run.log`, `f2_mnet.bin` and `report.txt`.
- It saves the Shell's metrics before and after MobileNet (`fpga-describe-local-image -C`, then `-M`) as `power_idle.txt` and `power_mobilenet.txt`. They include the FPGA's Vccint power from the card's microcontroller: last, average and max, in whole watts. That covers the whole FPGA, Shell included, so it is a check on the chip, not a way to compare ideas, which differ by tens of milliwatts in the out-of-context estimates.
- It stops at the first failure.

### Several configurations in one session

A new AFI is needed only when the hardware changes. Each hardware configuration gets its own AFI: B, ideas 1, 2 and 3, 1+2, All, and idea 5, which uses the matrix build `cl_coralnpu_hdk_matrix`. Software-only configurations, such as DMA tiling (idea 4) or kernel flags, reuse the AFI of the hardware they run on with their own run bundle. If the package content hash in `manifest.txt` matches an existing AFI's, reuse that AFI.

The hardware configurations are `//fpga:cl_coralnpu_hdk_<config>` (#17). `<config>` is `vector` or `matrix` with an optional idea suffix, `_dot4` (idea 1, `DOT4_ON`), `_requant` (idea 2, `REQUANT_ON`) or `_dot4_requant`. Give `build_f2_artifacts.sh` the config and, after it, the kernel flags for the run bundle. The flags must match the hardware: an ELF built with `dot4` or `fused_requant` fails on hardware without the switch. Use one out dir per configuration, since each run writes its own `manifest.txt`.

Every F2 configuration is built with the memory stall counters (#59): `cl_coralnpu_hdk_*` uses the highmem subsystem with `enablePerfCounters`. Add `--//sw/utils:read_perf_counters` to the kernel flags, and the MobileNet report then prints the stall counters for the whole model and for each layer. The counters don't change cycles, and they add about 150 LUTs and 510 registers. The baseline AFI from #16 (`b459f3be`) predates them, so a run bundle built with the flag fails on it. For #17, B is rebuilt from `cl_coralnpu_hdk_vector` with the counters, so every configuration runs on the same hardware apart from its ideas. The old AFI's cycles stay on #16 for reference.

| Configuration | `<config>` | Kernel flags (`--//sw/opt/litert-micro:` …) |
| --- | --- | --- |
| B | `vector` | none |
| 1 | `vector_dot4` | `rvv_conv`, `dot4` |
| 2 | `vector_requant` | `rvv_conv`, `fused_requant` |
| 1+2 | `vector_dot4_requant` | `rvv_conv`, `dot4`, `fused_requant` |
| 4 | `vector` | `rvv_conv`, `tiling_dma` |
| 5 | `matrix` | `rvv_conv`, `conv_engine_select` |

```bash
F2_RUN_NAME=dot4 fpga/f2/scripts/build_f2_artifacts.sh ~/f2/dot4 vector_dot4 \
  --//sw/opt/litert-micro:rvv_conv --//sw/opt/litert-micro:dot4 --//sw/utils:read_perf_counters
```

Build the DCPs one at a time on the m7a: synthesis alone uses about 15 GB of its 30 GB of memory. `aws_build_dcps.sh` builds them in a row, about 2 h 15 min each, keeps each checkpoint and its reports in `~/coralnpu-f2/dcps/<commit>_<config>/`, and then shuts the instance down, which stops it. It first checks that the instance stops rather than terminates on shutdown. Check each build's timing before making its AFI:

```bash
tmux new -s dcps 'scripts/aws_build_dcps.sh cl_coralnpu_vector_<commit>.tar.gz cl_coralnpu_vector_dot4_<commit>.tar.gz ...'
```

Then run every configuration in one F2 session. The f2.6xlarge has one FPGA, so they run one after another on slot 0:

```bash
cat > runs.txt <<'LIST'
# name      agfi            run bundle
B           agfi-...        f2_run_<commit>.tar.gz
B-tiling    agfi-...        f2_run_<commit>-tiling.tar.gz
1           agfi-...        f2_run_<commit>.tar.gz
LIST
F2_REPEAT_FIRST=1 scripts/f2_run_all.sh runs.txt results/
```

- `f2_run_all.sh` runs `f2_run.sh` for each line into `results/<name>/`. A failed configuration does not stop the others.
- It prints a summary of pass or fail, run time, the maximum Vccint power during MobileNet and the MobileNet cycles and instructions, and writes it to `results/summary.txt`.
- With `F2_REPEAT_FIRST=1` it runs the first configuration again at the end, to check that nothing drifted during the session.
- A fourth column `soak=<seconds>` adds a power soak to that line: after MobileNet passes, `f2_run.sh` runs the optimized model again for about that long (`run_f2_mobilenet --soak=N`, which repeats the timed pass instead of the checked one, each run checked against the first run's checksum) and reads the Vccint power every 2 s meanwhile (`power_soak.txt`, `power_soak_samples.txt`). It shows the FPGA's power with the core busy rather than mostly loading or idle. The readings are whole watts, so use it to compare the vector and matrix images, not ideas on the same image.

Copy the results back (`scp -r`), then **stop the instance**. Switch it back to m7a.2xlarge before the next build.

## Vitis HLS kernels

For designs written in Vitis HLS rather than RTL (the labs), the flow is the same from step 4 on, with two differences.

- **Wrapping the kernel.** Generate RTL with Vitis HLS, then wrap it into an HDK CL with [`aws-fpga-f2-vitis-to-afi-poc`](https://github.com/BoonHong317/aws-fpga-f2-vitis-to-afi-poc) (commit `de0f9e0`, follow its README). It supports only one `m_axi` bundle and only a 512-bit memory path (add a width converter for narrower ones), and it does not copy HLS `*.dat` RAM-initialization files. On Vitis 2025.2 there is no `vitis_hls`; `vitis-run --mode hls --tcl <script>` runs the same Tcl. The kernel runs on the 250 MHz `clk_main_a0`.
- **Host code.** XRT cannot drive an HDK design. Use `fpga_pci` from the aws-fpga SDK (`f2` branch, `sdk/userspace/include/fpga_pci.h`). Call `fpga_mgmt_init()`, then `fpga_pci_attach()` once for BAR0 (kernel registers) and once with `BURST_CAPABLE` for BAR4 (FPGA DDR). Build with `g++ -I<aws-fpga>/sdk/userspace/include ... -lfpga_mgmt` and run with `sudo`. The table maps each OpenCL call to its replacement.

| OpenCL / XRT | `fpga_pci` |
| ------------ | ---------- |
| `cl::Program` with the xclbin | `fpga-load-local-image` once, then `fpga_mgmt_init()` and `fpga_pci_attach()` |
| `cl::Buffer` | No allocator: choose a DDR address per buffer. The BAR4 offset, the DDR address and the kernel's pointer argument are the same number |
| `setArg()` | `fpga_pci_poke()` to the argument's BAR0 offset, from `x<kernel>_hw.h` in the HLS driver directory. A 64-bit pointer is two writes: low word at the offset, high word at offset + 4 |
| migrate to device | `fpga_pci_write_burst()` on BAR4 |
| `enqueueTask()` | Write `0x1` (`ap_start`) to `0x00` |
| `q.finish()` | Poll `0x00` until bit 1 (`ap_done`), then write `0x10` (`ap_continue`); without it only the first run completes |
| migrate to host | `fpga_pci_peek()` on BAR4 |

## Known issues

- `make` in the HDK's simulation flow exits 0 even when xsim crashes. Check the simulator log for `TEST PASSED` and for `FATAL_ERROR`.
- An AFI must be `available` before `fpga-load-local-image` accepts it.
- Changing the configuration (clock, memory interface, data width) is allowed. Record every change in the report.
