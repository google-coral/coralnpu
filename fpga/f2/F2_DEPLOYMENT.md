# Deploying on AWS F2

How a design gets from this repo onto an AWS F2 FPGA: where each step runs, how to build and check the design checkpoint (DCP), how to turn it into an Amazon FPGA Image (AFI), and how to load and run it. It follows the course's F2 deployment notes (the TA's "Lab 4 update"), adapted to `cl_coralnpu`. The CL itself, its host registers and `f2_loader` are described in [`README.md`](README.md).

> [!IMPORTANT]
> AWS cannot create an AFI from Vitis output (`.xclbin`) on F2 (aws-fpga issues [#765](https://github.com/aws/aws-fpga/issues/765) and [#795](https://github.com/aws/aws-fpga/issues/795)). Every F2 design goes through the **HDK flow**: a Custom Logic (CL) design built with Vivado by `aws_build_dcp_from_cl.py`. `cl_coralnpu` is already an HDK CL. For Vitis HLS kernels, see [Vitis HLS kernels](#vitis-hls-kernels).

## Contents

1. [Where each step runs](#1-where-each-step-runs)
2. [Connecting to the instances](#2-connecting-to-the-instances)
3. [Build on LRC](#3-build-on-lrc)
4. [DCP on the build instance](#4-dcp-on-the-build-instance)
5. [AFI and S3](#5-afi-and-s3)
6. [Load and run on F2](#6-load-and-run-on-f2)
7. [Vitis HLS kernels](#vitis-hls-kernels)
8. [Known issues](#known-issues)

## 1. Where each step runs

Usage is monitored and the course budget is $150 per team, so each step runs on the cheapest machine that can do it.

| Step | Machine | Why |
| ---- | ------- | --- |
| Bazel: HDK package, programs, `f2_loader` | UT ECE LRC servers | Free. Their Vivado 2023.2 is enough for the package's elaboration |
| HDK simulation, DCP build, AFI creation | Team build instance (m7a.2xlarge, FPGA Developer AMI) | The HDK needs Vivado 2024.1 or newer; no FPGA needed |
| Load the AFI and run | F2 instance (f2.6xlarge) | The only machine with an FPGA. **Use it only for testing** |

- **Stop every instance** as soon as its job finishes (EC2 console, select the instance, Instance state, Stop). A stopped instance keeps its disks.
- Tell the team before starting a long build or leaving an instance running. The build instance is shared, and so is the budget.

## 2. Connecting to the instances

Both instances use the team's key pair (`mlxlo-team-5.pem`) and the login user `ubuntu`. Each person keeps the key in their own location. Never commit it.

1. Restrict the key's permissions once: `chmod 400 /path/to/mlxlo-team-5.pem`.
2. Before every session, copy the instance's **Public IPv4 DNS** from the EC2 console (Instances). It changes every time the instance is stopped and started.
3. Connect: `ssh -i /path/to/mlxlo-team-5.pem ubuntu@<public-dns>`.

Both instances can also be started, stopped and looked up with the AWS API, from any machine with the team's credentials (the build instance has them). Find an instance by its Name tag, for example one containing `F2` or `mlxlo`:

```bash
aws ec2 describe-instances --region us-east-1 \
    --query 'Reservations[].Instances[].[Tags[?Key==`Name`]|[0].Value,InstanceId,InstanceType,State.Name,PublicDnsName]' \
    --output table
aws ec2 start-instances --region us-east-1 --instance-ids <id>
aws ec2 wait instance-running --region us-east-1 --instance-ids <id>
aws ec2 describe-instances --region us-east-1 --instance-ids <id> \
    --query 'Reservations[0].Instances[0].PublicDnsName' --output text
aws ec2 stop-instances --region us-east-1 --instance-ids <id>
```

The F2 instance type is enabled for the team's AWS account by the TAs after the HW-EMU check-off. The account's AWS user (`mlxlo-team-5`) may create AFIs in `us-east-1`. Both instances have its credentials in `~/.aws`.

## 3. Build on LRC

```bash
bazel build //fpga:cl_coralnpu_hdk_vector //fpga:run_f2_mobilenet //fpga:f2_smoke_test.elf //sw/utils/f2_loader
```

- The package runs a Vivado elaboration, so Vivado 2023.2.2 must be on `--repo_env=PATH` in `.bazelrc.user` (on LRC, add `/usr/local/packages/xilinx_2023.2/Vivado/2023.2/bin`), and `XILINX_VIVADO` must be set when the `nonhermetic` repository is fetched. It records where Vivado is at that time. Without it the build fails with `vivado: command not found` (exit 127). After changing either one, refetch it:

  ```bash
  export XILINX_VIVADO=/usr/local/packages/xilinx_2023.2/Vivado/2023.2
  bazel fetch --force --repo=@@+coralnpu_deps_ext+nonhermetic
  ```

- `cl_coralnpu_vector.tar.gz` is the CL for the HDK (see [`README.md`](README.md#building-and-simulating-on-aws)). It holds the files themselves, not links, so it can be copied anywhere.
- The F2 instance has no Bazel. Copy the runner with its runfiles, links dereferenced. The runfiles include the Python interpreter and `pyelftools`, `f2_loader` and `f2_mobilenet.elf`:

  ```bash
  B=$(bazel info bazel-bin)
  SMOKE=$(bazel info execution_root)/$(bazel cquery //fpga:f2_smoke_test.elf --output=files)
  tar -chzf f2_run.tar.gz -C $B/fpga run_f2_mobilenet run_f2_mobilenet.runfiles \
      -C $(dirname $SMOKE) f2_smoke_test.elf
  ```

## 4. DCP on the build instance

The Shell is the fixed logic AWS places on every F2 FPGA (PCIe, BAR0 and BAR4, DDR). The CL sits next to it. `cl_coralnpu` runs from the Shell's 250 MHz `clk_main_a0` (clock recipe A0); the MMCM in `chip_f2` makes the 50 MHz core clock.

1. Set up the HDK and unpack the package as in [`README.md`](README.md#building-and-simulating-on-aws), steps 2 and 3 (simulate first).
2. Build. It takes hours, so run it in `tmux` with a log:

   ```bash
   cd $CL_DIR/build/scripts
   ./aws_build_dcp_from_cl.py -c cl_coralnpu
   ```

3. Check timing (below) before going further.
4. The checkpoint is `$CL_DIR/build/checkpoints/<timestamp>.Developer_CL.tar`.

The HDK flow does not lower the clock when timing fails, unlike Vitis. **Never turn a build that fails timing into an AFI.**

- In `$CL_DIR/build/reports/*.post_route_timing.rpt`, WNS, TNS, WHS and THS must all be ≥ 0.
- The routing status report must show no routing errors.
- Read the warnings, and treat resource warnings as errors.
- If timing fails, shorten the critical path (for example an `axi_register_slice` between `cl_coralnpu_core` and `sh_ddr`) or move logic to a slower clock.

## 5. AFI and S3

Put the DCP tarball and the AFI logs in the team folder of the course bucket, under a folder for the commit. The bucket name is in the course handout; keep it out of this public repo. Never overwrite a lab submission. Create the AFI in **`us-east-1`**.

```bash
DEST=s3://<course bucket>/work/mlxlo-team-5/afi/<commit>-vector
aws s3 cp $CL_DIR/build/checkpoints/<timestamp>.Developer_CL.tar $DEST/
aws ec2 create-fpga-image --region us-east-1 \
    --name cl_coralnpu-<commit>-vector \
    --input-storage-location Bucket=<course bucket>,Key=work/mlxlo-team-5/afi/<commit>-vector/<timestamp>.Developer_CL.tar \
    --logs-storage-location Bucket=<course bucket>,Key=work/mlxlo-team-5/afi/<commit>-vector/logs/
```

- The command prints an `FpgaImageId` (`afi-...`) and a `FpgaImageGlobalId` (`agfi-...`). Post both on the issue, with the commit and the timing numbers.
- Wait until the state is `available`, usually under an hour:

  ```bash
  aws ec2 describe-fpga-images --region us-east-1 --fpga-image-ids afi-...
  ```

- Each `create-fpga-image` makes a new AFI. Earlier AFIs, including lab ones, are not affected.

## 6. Load and run on F2

Copy the run bundle from LRC to the F2 instance (`scp -i <pem> f2_run.tar.gz ubuntu@<f2-dns>:`) and unpack it into a directory (`mkdir f2_run && tar -xzf f2_run.tar.gz -C f2_run`). `f2_loader` needs only libc, and the runner brings its own Python.

```bash
sudo fpga-describe-local-image -S 0 -H         # what is loaded now
sudo fpga-load-local-image -S 0 -I agfi-...     # replaces whatever is on slot 0
sudo fpga-describe-local-image -S 0 -H         # loaded, with the expected AGFI
```

```bash
cd f2_run && sudo ./run_f2_mobilenet --slot=0 --out_dir=results/<commit>-vector
```

- `f2_loader` maps BAR0 through sysfs, so it needs no AWS SDK (see [`README.md`](README.md#host-software-f2_loader)). Run the smoke test first: `sudo run_f2_mobilenet.runfiles/_main/sw/utils/f2_loader/f2_loader --slot=0 --load_elf=f2_smoke_test.elf --verify --start_core --poll_halt=10 --console`.
- Copy the results back (`scp -r`) and **stop the F2 instance**.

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
