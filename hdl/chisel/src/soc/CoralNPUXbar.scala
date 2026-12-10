// Copyright 2025 Google LLC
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

package coralnpu.soc

import chisel3._
import chisel3.util.{log2Ceil, MuxCase}
import bus._
import bus.TlulWidthBridge
import coralnpu.MemoryMap
import coralnpu.MemorySize

/** A dynamically generated IO bundle for the CoralNPUXbar.
  *
  * This bundle's ports are derived from the CrossbarConfig object. It automatically creates clock
  * and reset ports for any asynchronous domains defined in the config.
  *
  * @param hostParams
  *   A sequence of TileLink parameters, one for each host.
  * @param deviceParams
  *   A sequence of TileLink parameters, one for each device.
  */
class CoralNPUXbarIO(
  val hostParams: Seq[bus.TLULParameters],
  val deviceParams: Seq[bus.TLULParameters],
  val enableTestHarness: Boolean,
  val itcmSize: MemorySize,
  val dtcmSize: MemorySize,
  val memoryMap: MemoryMap = MemoryMap.Default
) extends Bundle {
  val cfg = CrossbarConfig(itcmSize, dtcmSize, memoryMap)

  // --- Host (Master) Ports ---
  val hosts = Flipped(new TLBundleMap(cfg.hosts(enableTestHarness).map(_.name).zip(hostParams)))

  // --- Device (Slave) Ports ---
  val devices = new TLBundleMap(cfg.devices.map(_.name).zip(deviceParams))

  // --- Dynamic Asynchronous Clock/Reset Ports ---
  // Find all unique clock domains from the config, excluding the main one.
  val asyncDeviceDomains = cfg.devices.map(_.clockDomain).distinct.filter(_ != "main")
  val asyncHostDomains   =
    cfg.hosts(enableTestHarness).map(_.clockDomain).distinct.filter(_ != "main")

  // Create a DataRecord of ClockResetBundles for clock and reset inputs for each async domain.
  val async_ports_devices = new DataRecord(asyncDeviceDomains.map(d => d -> new ClockResetBundle))
  val async_ports_hosts   = new DataRecord(asyncHostDomains.map(d => d -> new ClockResetBundle))
}

/** A data-driven TileLink crossbar generator for the CoralNPU SoC.
  *
  * This RawModule constructs a crossbar by interpreting the CrossbarConfig object. This gives
  * explicit control over clock and reset signals, which is critical for a multi-domain design.
  *
  * @param p
  *   The TileLink UL parameters for the bus.
  */
class CoralNPUXbar(
  val hostParams: Seq[bus.TLULParameters],
  val deviceParams: Seq[bus.TLULParameters],
  val enableTestHarness: Boolean,
  val itcmSize: MemorySize,
  val dtcmSize: MemorySize,
  val memoryMap: MemoryMap = MemoryMap.Default
) extends Module {
  override val desiredName = if (enableTestHarness) "CoralNPUXbarTestHarness" else "CoralNPUXbar"
  // Load the single source of truth for the crossbar configuration.
  val cfg = CrossbarConfig(itcmSize, dtcmSize, memoryMap)

  // Create simple maps from name to index for easy port access.
  val hostMap   = cfg.hosts(enableTestHarness).map(_.name).zipWithIndex.toMap
  val deviceMap = cfg.devices.map(_.name).zipWithIndex.toMap

  // Instantiate the dynamically generated IO bundle.
  val io = IO(
    new CoralNPUXbarIO(hostParams, deviceParams, enableTestHarness, itcmSize, dtcmSize, memoryMap)
  )

  // Find all unique clock domains from the config, excluding the main one.
  val asyncDeviceDomains = cfg.devices.map(_.clockDomain).distinct.filter(_ != "main")
  val asyncHostDomains   =
    cfg.hosts(enableTestHarness).map(_.clockDomain).distinct.filter(_ != "main")

  // --- 1. Graph Analysis ---
  // Analyze the configuration to understand the connection topology. This will be
  // used to determine the size of sockets and how to wire them up.
  val hostConnections = cfg.connections(enableTestHarness)
  val deviceFanIn     = cfg.devices.map { device =>
    device.name -> cfg
      .hosts(enableTestHarness)
      .filter(h => hostConnections(h.name).contains(device.name))
  }.toMap

  // --- 2. Programmatic Instantiation (within the main clock domain) ---
  // We use withClockAndReset to provide the explicit clock and reset signals
  // required by the child modules, as CoralNPUXbar itself is a RawModule.
  // The top-level reset is active-low, so we invert it for the active-high
  // modules instantiated within this block.
  // Define common parameters for the unified internal bus.
  val commonWidth  = 128
  val commonParams = {
    val max_xlen    = hostParams.map(_.a).max
    val max_host_id = hostParams.map(_.o).max
    new bus.TLULParameters(
      dataBits = commonWidth,
      addrBits = max_xlen,
      idBits = max_host_id
    )
  }

  // --- 2. Programmatic Instantiation and Interface Standardization ---
  // All modules are instantiated and wired within their correct clock domains.
  // This process produces two maps of standardized TileLink interfaces, one for
  // hosts and one for devices, that are all in the main clock domain and use
  // the common bus width. This greatly simplifies the final wiring stage.
  val (hostInterfaces, deviceInterfaces, hostSockets, deviceSockets) =
    withClockAndReset(clock, reset) {

      // A. Standardize Host Interfaces
      val hostInterfaces = cfg
        .hosts(enableTestHarness)
        .map { host =>
          val hostId = hostMap(host.name)

          // Step 0: Integrity at the host port boundary (native width, host clock
          // domain). The xbar generates A-integrity on ingress and silently checks
          // D-integrity on egress, so hosts can produce/consume clean TL-UL.
          val wrappedHost = if (host.clockDomain != "main") {
            val domainPorts = io.async_ports_hosts(host.clockDomain).asInstanceOf[ClockResetBundle]
            withClockAndReset(domainPorts.clock, domainPorts.reset) {
              bus.PortIntegrity.wrapHost(host.name, io.hosts(host.name), hostParams(hostId))
            }
          } else {
            bus.PortIntegrity.wrapHost(host.name, io.hosts(host.name), hostParams(hostId))
          }
          var currentIface: bus.OpenTitanTileLink.Host2Device = wrappedHost

          // Step 1: Clock Domain Crossing (if necessary)
          // Host-side FIFOs are at the host's native width. The FIFO output is in the main clock domain.
          if (host.clockDomain != "main") {
            val domainPorts = io.async_ports_hosts(host.clockDomain).asInstanceOf[ClockResetBundle]
            val fifo        =
              Module(new TlulFifoAsync(hostParams(hostId))).suggestName(s"${host.name}_fifo")
            fifo.io.clk_h_i := domainPorts.clock
            fifo.io.rst_h_i := domainPorts.reset.asBool
            fifo.io.clk_d_i := clock
            fifo.io.rst_d_i := reset.asBool
            fifo.io.tl_h <> currentIface
            currentIface = fifo.io.tl_d
          }

          // Step 2: Width Conversion (if necessary)
          // All interfaces are brought up to the common bus width.
          if ((hostParams(hostId).w * 8) < commonWidth) {
            val bridge = Module(new TlulWidthBridge(hostParams(hostId), commonParams))
              .suggestName(s"${host.name}_bridge")
            bridge.io.tl_h <> currentIface
            currentIface = bridge.io.tl_d
          }
          host.name -> currentIface
        }
        .toMap

      // B. Standardize Device Interfaces
      // We create a set of standardized input interfaces (from the Xbar's perspective).
      // The conversion logic is wired up here, connecting these standardized interfaces
      // to the final output ports.
      val deviceInterfaces = cfg.devices.map { device =>
        val deviceId          = deviceMap(device.name)
        val fanIn             = deviceFanIn(device.name).length
        val stIdW             = if (fanIn > 1) log2Ceil(fanIn) else 0
        val devInternalParams = commonParams.augmentId(stIdW)
        val devWidth          = deviceParams(deviceId).w * 8
        val bridgeExtraIdBits =
          if (devWidth < commonWidth) log2Ceil(commonWidth / devWidth) else 0
        require(
          devInternalParams.o + bridgeExtraIdBits <= deviceParams(deviceId).o,
          s"Device '${device.name}' requires ${devInternalParams.o + bridgeExtraIdBits} source ID bits " +
            s"(host=${commonParams.o}, fanIn=$fanIn, bridge=+$bridgeExtraIdBits), " +
            s"but deviceParams provides ${deviceParams(deviceId).o}"
        )
        // This is the standardized interface, in the main clock domain at the common width.
        val standardizedIface = Wire(new bus.OpenTitanTileLink.Host2Device(devInternalParams))
        var currentIface: bus.OpenTitanTileLink.Host2Device = standardizedIface

        // Step 1: Clock Domain Crossing (if necessary)
        // The FIFO input is at the common width and in the main clock domain.
        if (device.clockDomain != "main") {
          val domainPorts =
            io.async_ports_devices(device.clockDomain).asInstanceOf[ClockResetBundle]
          val fifo =
            Module(new TlulFifoAsync(devInternalParams)).suggestName(s"${device.name}_fifo")
          fifo.io.clk_h_i := clock
          fifo.io.rst_h_i := reset.asBool
          fifo.io.clk_d_i := domainPorts.clock
          fifo.io.rst_d_i := domainPorts.reset.asBool
          fifo.io.tl_h <> currentIface
          currentIface = fifo.io.tl_d
        } else if (device.name == "clk_table") {
          val buf = Module(
            new TlulFifoSync(
              devInternalParams,
              reqDepth = 2,
              rspDepth = 2,
              reqPass = false,
              rspPass = false
            )
          ).suggestName(s"${device.name}_buf")
          buf.io.spare_req_i := 0.U
          buf.io.spare_rsp_i := 0.U
          buf.io.host <> currentIface
          currentIface = buf.io.device
        }

        // Step 2: Width Conversion (if necessary)
        // This bridge is in the device's clock domain.
        if (devWidth != commonWidth) {
          val bridge = if (device.clockDomain != "main") {
            val domainPorts =
              io.async_ports_devices(device.clockDomain).asInstanceOf[ClockResetBundle]
            withClockAndReset(domainPorts.clock, domainPorts.reset) {
              Module(new TlulWidthBridge(devInternalParams, deviceParams(deviceId)))
                .suggestName(s"${device.name}_bridge")
            }
          } else {
            Module(new TlulWidthBridge(devInternalParams, deviceParams(deviceId)))
              .suggestName(s"${device.name}_bridge")
          }
          bridge.io.tl_h <> currentIface
          currentIface = bridge.io.tl_d
        }

        // Step 3: Integrity at the device port boundary (native device width,
        // device clock domain). The xbar silently checks A-integrity on egress
        // and generates D-integrity on ingress, so devices can produce/consume
        // clean TL-UL.
        if (device.clockDomain != "main") {
          val domainPorts =
            io.async_ports_devices(device.clockDomain).asInstanceOf[ClockResetBundle]
          withClockAndReset(domainPorts.clock, domainPorts.reset) {
            bus.PortIntegrity.wrapDevice(
              device.name,
              currentIface,
              io.devices(device.name),
              deviceParams(deviceId)
            )
          }
        } else {
          bus.PortIntegrity.wrapDevice(
            device.name,
            currentIface,
            io.devices(device.name),
            deviceParams(deviceId)
          )
        }

        device.name -> standardizedIface
      }.toMap

      // C. Instantiate Sockets in canonical configuration order.
      // All sockets are now instantiated with the common parameters.
      val hostSockets = cfg
        .hosts(enableTestHarness)
        .map { host =>
          val devices = hostConnections(host.name)
          val socket  = Module(new TlulSocket1N(commonParams, N = devices.length))
          socket.suggestName(s"${host.name}_socket")
          host.name -> socket
        }
        .toMap

      val deviceSockets = cfg.devices.flatMap { device =>
        val hosts = deviceFanIn(device.name)
        if (hosts.length > 1) {
          val socket = Module(new TlulSocketM1(commonParams, M = hosts.length))
          socket.suggestName(s"${device.name}_socket")
          Some(device.name -> socket)
        } else {
          None
        }
      }.toMap

      (hostInterfaces, deviceInterfaces, hostSockets, deviceSockets)
    }

  // --- 3. Programmatic Address Decoding ---
  // Generate the dev_select logic for each host socket from the address map.
  cfg.hosts(enableTestHarness).foreach { host =>
    val hostName = host.name
    val socket   = hostSockets(hostName)
    // Get the address from the host socket's input channel.
    val address = socket.io.tl_h.a.bits.address
    // Find the list of devices this host is allowed to connect to.
    val connectedDevices = hostConnections(hostName)
    // The default selection is an index one beyond the number of connected
    // devices, which routes the request to the internal error responder.
    val errorIdx = connectedDevices.length.U

    // Make the logic purely combinational by removing the 'when' block.
    // This ensures the select signal is stable in the same cycle as a_valid.
    socket.io.dev_select_i := MuxCase(
      errorIdx,
      connectedDevices.zipWithIndex.map { case (devName, idx) =>
        val devConfig = cfg.devices.find(_.name == devName).get
        // Check if the address falls within any of the device's address ranges.
        val addrMatch = devConfig.addr.map(_.contains(address)).reduce(_ || _)
        addrMatch -> idx.U
      }
    )
  }

  // --- 4. Programmatic Wiring ---
  // With standardized interfaces, wiring is now straightforward.

  // A. Connect Hosts -> Host Sockets
  for (host <- cfg.hosts(enableTestHarness)) {
    val hostName   = host.name
    val hostSocket = hostSockets(hostName)
    hostSocket.io.tl_h <> hostInterfaces(hostName)
  }

  // B. Connect Host Sockets -> Device Sockets (or Devices)
  for (host <- cfg.hosts(enableTestHarness)) {
    val hostName    = host.name
    val hostSocket  = hostSockets(hostName)
    val connections = hostConnections(hostName)
    for ((deviceName, portIndex) <- connections.zipWithIndex) {
      val fanIn     = deviceFanIn(deviceName).length
      val socketOut = hostSocket.io.tl_d(portIndex)

      if (fanIn > 1) {
        val fanInIndex = deviceFanIn(deviceName).indexWhere(_.name == hostName)
        deviceSockets(deviceName).io.tl_h(fanInIndex) <> socketOut
      } else {
        // Direct connection for 1:1 cases
        deviceInterfaces(deviceName) <> socketOut
      }
    }
  }

  // C. Connect Device Sockets -> Devices
  for {
    device       <- cfg.devices
    deviceSocket <- deviceSockets.get(device.name)
  } {
    deviceInterfaces(device.name) <> deviceSocket.io.tl_d
  }
}

import common.ChiselEmitter
import coralnpu.Parameters
import coralnpu.MemorySize

/** A standalone main object to generate the SystemVerilog for the CoralNPUXbar.
  *
  * This can be run via Bazel to produce the final Verilog output.
  */
object CoralNPUXbarEmitter extends App {
  // Basic argument parsing for --enableTestHarness
  val enableTestHarness = args.contains("--enableTestHarness")
  val chiselArgs        = args.filterNot(_ == "--enableTestHarness")

  // Create a sequence of TLULParameters for hosts and devices based on the config.
  val hostParams = CrossbarConfig().hosts(enableTestHarness).map { host =>
    new bus.TLULParameters(dataBits = host.width, addrBits = 32, idBits = 6)
  }
  val deviceParams = CrossbarConfig().devices.map { device =>
    new bus.TLULParameters(dataBits = device.width, addrBits = 32, idBits = 10)
  }

  ChiselEmitter.emit(
    new CoralNPUXbar(
      hostParams,
      deviceParams,
      enableTestHarness,
      MemorySize.fromKBytes(Parameters.itcmSizeKBytesDefault),
      MemorySize.fromKBytes(Parameters.dtcmSizeKBytesDefault)
    ),
    chiselArgs
  )
}
