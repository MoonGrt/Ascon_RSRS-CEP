package levelhiding

import java.nio.file.{Files, Paths}
import scala.collection.JavaConverters._
import scala.collection.mutable.ArrayBuffer
import spinal.core._
import spinal.lib._
import spinal.lib.com.jtag.Jtag
import vexriscv._
import vexriscv.plugin._

object AsconConfig {
  def variant: String = {
    val value = sys.env.getOrElse("ASCON_VARIANT", "rsrs_cep")
    require(value == "rsrs_cep", "ASCON_VARIANT must be rsrs_cep")
    value
  }
  def coreModule: String = "ascon"
  def coreRtl: String = Platform.rtlPath(s"rtl/verilog/ascon/ascon_${variant}.sv")
  def randomSeed: BigInt = {
    val text = sys.env.getOrElse("ASCON_RANDOM_SEED", "6a09e667f3bcc909bb67ae8584caa73b").stripPrefix("0x")
    require(text.matches("[0-9a-fA-F]{1,32}"), "ASCON_RANDOM_SEED must be a 128-bit hexadecimal value")
    val value = BigInt(text, 16)
    require(value > 0, "ASCON_RANDOM_SEED must be nonzero")
    require((value & ((BigInt(1) << 31) - 1)) != 0,
      "ASCON_RANDOM_SEED low 31 bits must be nonzero")
    value
  }
  def design: String = {
    val value = sys.env.getOrElse("DESIGN", "tight")
    require(value == "tight", "DESIGN must be tight")
    value
  }
}

object CpuConfig {
  def plugins(): ArrayBuffer[Plugin[VexRiscv]] = {
    import Platform.flag
    val isa = sys.env.getOrElse("RISCV_ISA", "rv32im")
    require(Set("rv32i", "rv32im").contains(isa), "RISCV_ISA must be rv32i or rv32im")
    val pending = sys.env.getOrElse("VEX_DSE_IBUS_PENDING", "2").toInt
    require(pending == 1 || pending == 2, "IBus pending depth must be 1 or 2")
    val predictor = sys.env.getOrElse("VEX_DSE_PREDICTION", "STATIC").toUpperCase match {
      case "NONE" => NONE
      case "STATIC" => STATIC
      case "DYNAMIC" => DYNAMIC
      case "DYNAMIC_TARGET" => DYNAMIC_TARGET
      case other => throw new IllegalArgumentException(s"unknown VEX_DSE_PREDICTION=$other")
    }
    val shifter = sys.env.getOrElse("VEX_DSE_SHIFTER", "late")
    require(Set("late", "early", "light").contains(shifter),
      "VEX_DSE_SHIFTER must be late, early or light")
    val fullBypass = flag("VEX_DSE_FULL_BYPASS", true)
    val plugins = ArrayBuffer[Plugin[VexRiscv]](
      new IBusSimplePlugin(
        resetVector = Platform.RamBase,
        cmdForkOnSecondStage = true,
        cmdForkPersistence = false,
        catchAccessFault = false,
        prediction = predictor,
        historyRamSizeLog2 = 8,
        compressedGen = false,
        busLatencyMin = 1,
        pendingMax = pending,
        injectorStage = true
      ),
      new DBusSimplePlugin(
        catchAddressMisaligned = false,
        catchAccessFault = false,
        earlyInjection = flag("VEX_DSE_EARLY_DBUS", true)
      ),
      new DecoderSimplePlugin(catchIllegalInstruction = false),
      new RegFilePlugin(regFileReadyKind = plugin.ASYNC, zeroBoot = false),
      new IntAluPlugin,
      new SrcPlugin(separatedAddSub = false, executeInsertion = true)
    )
    if (shifter == "light") plugins += new LightShifterPlugin
    else plugins += new FullBarrelShifterPlugin(earlyInjection = shifter == "early")
    if (isa == "rv32im") plugins += new MulDivIterativePlugin(mulUnrollFactor = 4, divUnrollFactor = 4)
    plugins ++= Seq(
      new HazardSimplePlugin(
        bypassExecute = fullBypass,
        bypassMemory = fullBypass,
        bypassWriteBack = fullBypass,
        bypassWriteBackBuffer = fullBypass && !flag("VEX_DSE_NO_WBB", true),
        pessimisticUseSrc = false,
        pessimisticWriteRegFile = false,
        pessimisticAddressMatch = false
      ),
      new BranchPlugin(
        earlyBranch = flag("VEX_DSE_EARLY_BRANCH", true),
        catchAddressMisaligned = false
      )
    )
    plugins
  }
}

/** Hand-written algorithm core with its native port shape. */
class NativeAsconPrimitive extends BlackBox {
  setBlackBoxName(AsconConfig.coreModule)
  addRTLPath(AsconConfig.coreRtl)
  addRTLPath(Platform.rtlPath("rtl/verilog/ascon/component.sv"))
  addGeneric("RANDOM_SEED", B(AsconConfig.randomSeed, 128 bits))
  noIoPrefix()
  val io = new Bundle {
    val clk = in Bool()
    val hclk = in Bool()
    val rst = in Bool()
    val en = in Bool()
    val key = in Bits(128 bits)
    val idata = in Bits(128 bits)
    val last = in Bool()
    val ivalid = in Bool()
    val iready = out Bool()
    val odata = out Bits(128 bits)
    val ovalid = out Bool()
    val busy = out Bool()
    val done = out Bool()
  }
  mapCurrentClockDomain(io.clk, io.rst)
}

/** Preserve the fixed 16-byte host interface around a streamed core. */
class NativeAsconBlackBox extends Component {
  noIoPrefix()
  val io = new Bundle {
    val hclk = in Bool()
    val en = in Bool()
    val key = in Bits(128 bits)
    val ad_len = in UInt(14 bits)
    val pt_len = in UInt(14 bits)
    val trig = out Bool()
    val done = out Bool()
    val tag = out Bits(128 bits)
    val ct = out Bits(128 bits)
    val ct_valid = out Bool()
    val ct_data = out Bits(128 bits)
    val bank_data = in Bits(128 bits)
    val bank_sel = out UInt(2 bits)
  }
  val core = new NativeAsconPrimitive
  core.setName("u_core")
  core.io.en := io.en
  core.io.key := io.key
  val coreBusy = core.io.busy
  io.trig := coreBusy
  core.io.hclk := io.hclk
  val beat_q = Reg(UInt(3 bits)) init 0
  val stream_q = Reg(Bool()) init False
  val done_q = Reg(Bool()) init False
  val stream_valid = stream_q && beat_q < U(4, 3 bits)
  val ad_full = io.ad_len === U(16, 14 bits)
  val pt_full = io.pt_len === U(16, 14 bits)
  val ad_beat = beat_q === U(0, 3 bits)
  val pt_beat = beat_q === U(2, 3 bits)
  val last_beat = beat_q(0) || (ad_beat && !ad_full) || (pt_beat && !pt_full)
  core.io.ivalid := stream_valid
  core.io.last := last_beat
  io.bank_sel := U(2, 2 bits)
  when(io.en) { io.bank_sel := U(0, 2 bits) } elsewhen(ad_beat) {
    io.bank_sel := U(1, 2 bits)
  }
  val count = Mux(ad_beat, io.ad_len(3 downto 0), io.pt_len(3 downto 0))
  core.io.idata := Mux(io.en, io.bank_data,
    Mux(ad_beat || pt_beat,
      Mux(last_beat, io.bank_data(127 downto 4) ## count, io.bank_data),
      io.bank_data(127 downto 4) ## B(0, 4 bits)))
  when(io.en && !coreBusy) {
    stream_q := True
    beat_q := 0
  } elsewhen(stream_valid && core.io.iready) {
    when(ad_beat && !ad_full) {
      beat_q := 2
    } elsewhen(pt_beat && !pt_full) {
      beat_q := 4
    } otherwise {
      beat_q := beat_q + 1
    }
  }
  done_q := False
  io.ct_valid := core.io.ovalid && !core.io.done
  io.ct_data := core.io.odata
  when(core.io.ovalid && core.io.done) {
    done_q := True
    stream_q := False
  }
  io.done := done_q
  io.ct := io.bank_data
  io.tag := core.io.odata
}

/** SASEBO local bus + VexRiscv + dual-port TCM + RSRS_CEP core. */
class LevelHidingSoc(firmwarePrefix: String) extends Component {
  import Platform._
  AsconConfig.design
  require(flag("SASEBO_WORD_IO", true), "SASEBO_WORD_IO must be 1")
  val ramBytes = sys.env.getOrElse("TCM_BYTES", "16384").toInt
  require(ramBytes == 16384, "tight RSRS_CEP TCM_BYTES must be 16384")
  val ramAddressHigh = log2Up(ramBytes) - 1
  val ramWordAddressBits = log2Up(ramBytes / 4)
  setDefinitionName("VexRiscvAscon")
  val clockHz = sys.env.getOrElse("SASEBO_CLOCK_HZ", "24000000").toLong
  require(clockHz > 0, "SASEBO_CLOCK_HZ must be positive")
  val io = new Bundle {
    val rstn = in Bool()
    val clk = in Bool()
    val hclk = in Bool()
    // Retained as tied-off compatibility ports; no JTAG or UART is generated.
    val jtag = slave(Jtag())
    val tx = out Bool()
    val rx = in Bool()
    val trig = out Bool()
    val lbus_di_a = in Bits(16 bits)
    val lbus_do = out Bits(16 bits)
    val lbus_wrn = in Bool()
    val lbus_rdn = in Bool()
  }
  io.jtag.tdo := False
  io.tx := True
  val boardResetRequest = Bool()
  val resetCd = ClockDomain(io.clk, config = ClockDomainConfig(resetKind = BOOT))
  val resetCtrl = new ClockingArea(resetCd) {
    val externalReset = BufferCC(!io.rstn, init = True)
    val counter = Reg(UInt(6 bits)) init 0
    val asserted = False
    when(counter =/= U(counter.range -> true)) {
      counter := counter + 1
      asserted := True
    }
    when(externalReset) { counter := 0 }
    when(boardResetRequest) {
      counter := 0
      asserted := True
    }
    val systemReset = RegNext(asserted)
  }
  val systemCd = ClockDomain(io.clk, resetCtrl.systemReset,
    frequency = FixedFrequency(clockHz Hz))
  val system = new ClockingArea(systemCd) {
    val nativeRam = Mem(Bits(32 bits), ramBytes / 4)
    nativeRam.setName("native_ram")
    nativeRam.addAttribute("ram_style", "block")
    nativeRam.initBigInt(firmwareWords(firmwarePrefix, 0, ramBytes))

    val nativeHost = new NativeSaseboWordLink
    nativeHost.setName("lbus_word")
    nativeHost.io.clk_i := ClockDomain.current.clock
    // Mailboxes remain accessible while a host command resets the CPU.
    nativeHost.io.rst_ni := !resetCtrl.externalReset
    nativeHost.io.lbus_di_a := io.lbus_di_a
    nativeHost.io.lbus_wrn := io.lbus_wrn
    nativeHost.io.lbus_rdn := io.lbus_rdn
    io.lbus_do := nativeHost.io.lbus_do
    boardResetRequest := nativeHost.io.soft_reset_o

    val plugins = CpuConfig.plugins()
    val tightPlugin = new AsconTightPlugin
    plugins += tightPlugin
    val config = VexRiscvConfig(
      withMemoryStage = true,
      withWriteBackStage = !flag("VEX_DSE_NO_WB", true),
      plugins = plugins
    )
    val cpu = new VexRiscv(config)
    cpu.setDefinitionName("VexRiscvCore")
    val ascon = new AsconTight
    ascon.setName("direct_ascon")
    ascon.io.hclk := io.hclk
    ascon.io.load := tightPlugin.load
    ascon.io.loadFire := tightPlugin.loadFire
    ascon.io.store := tightPlugin.store && !boardResetRequest
    ascon.io.wordIndex := tightPlugin.wordIndex
    ascon.io.writeData := tightPlugin.writeData
    tightPlugin.readData := ascon.io.readData
    tightPlugin.readReady := ascon.io.readReady
    io.trig := ascon.io.trig

    for (p <- config.plugins) p match {
      case p: IBusSimplePlugin =>
        val fetch = p.iBus.cmd.fire
        p.iBus.cmd.ready := True
        p.iBus.rsp.valid := RegNext(fetch) init False
        p.iBus.rsp.inst := nativeRam.readSync(
          address = p.iBus.cmd.pc(ramAddressHigh downto 2), enable = fetch)
        p.iBus.rsp.error := False
      case p: DBusSimplePlugin =>
        val pipeMode = sys.env.getOrElse("VEX_DSE_DBUS_PIPE", "half")
        require(Set("off", "s2m", "half", "m2s").contains(pipeMode),
          "VEX_DSE_DBUS_PIPE must be off, s2m, half or m2s")
        val nativeBus = if (pipeMode == "off") p.dBus else {
          val stage = new NativeDbusPipeline(pipeMode)
          stage.setName("native_dbus_pipeline")
          stage.io.upstream <> p.dBus
          stage.io.downstream
        }
        val ordinaryRam = nativeBus.cmd.address(31 downto 16) === U(RamBase >> 16, 16 bits)
        val ramSelect = ordinaryRam &&
          nativeBus.cmd.address(15 downto 0) < U(ramBytes, 16 bits)
        val hostSelect = nativeBus.cmd.address(31 downto 12) === U(0xf0010, 20 bits)
        val invalidSelect = !ramSelect && !hostSelect

        val ramReady = True
        val ramAccess = nativeBus.cmd.valid && ramSelect && ramReady
        val ramReadFire = ramAccess && !nativeBus.cmd.wr
        val ramReadPending = RegNext(ramReadFire) init False
        val ramReadData = nativeRam.readWriteSync(
          address = nativeBus.cmd.address(ramAddressHigh downto 2), data = nativeBus.cmd.data,
          enable = ramAccess, write = nativeBus.cmd.wr, mask = nativeBus.cmd.mask)

        nativeHost.io.req := nativeBus.cmd.valid && hostSelect && !boardResetRequest
        nativeHost.io.we := nativeBus.cmd.wr
        nativeHost.io.addr := nativeBus.cmd.address(11 downto 0)
        nativeHost.io.wdata := nativeBus.cmd.data
        nativeHost.io.be := nativeBus.cmd.mask
        val hostReadFire = nativeBus.cmd.valid && hostSelect &&
          !nativeBus.cmd.wr && nativeHost.io.ready
        val hostReadPending = RegNext(hostReadFire) init False
        val hostReadData = nativeHost.io.rdata
        val hostReadError = RegNextWhen(nativeHost.io.error, hostReadFire) init False
        val invalidReadPending = RegNext(nativeBus.cmd.valid && invalidSelect &&
          !nativeBus.cmd.wr) init False
        nativeBus.cmd.ready := (ramSelect && ramReady) || invalidSelect ||
          (hostSelect && nativeHost.io.ready)

        nativeBus.rsp.ready := ramReadPending || hostReadPending || invalidReadPending
        nativeBus.rsp.data := Mux(hostReadPending, hostReadData, ramReadData)
        nativeBus.rsp.error := (hostReadPending && hostReadError) || invalidReadPending
      case _ =>
    }
  }
}

/** Usage: runMain levelhiding.GenerateSoc <output-directory> <firmware-prefix> */
object GenerateSoc extends App {
  require(args.length == 2,
    "usage: levelhiding.GenerateSoc <output-directory> <firmware-prefix>")
  SpinalConfig(targetDirectory = args(0), oneFilePerComponent = false)
    .generateVerilog(new LevelHidingSoc(args(1)))
}

// Shared platform support also serves the AES generators.
object Platform {
  private val root = Paths.get(sys.env.getOrElse("LEVEL_HIDING_ROOT", "."))
    .toAbsolutePath.normalize()
  def rtlPath(relative: String): String = {
    val path = root.resolve(relative)
    require(Files.isRegularFile(path), s"missing RTL source: $path")
    path.toString
  }
  val RamBase = BigInt("80000000", 16)
  val RamBytes = 64 * 1024


  def flag(name: String, default: Boolean): Boolean =
    sys.env.get(name).map { value =>
      require(value == "0" || value == "1", s"$name must be 0 or 1")
      value == "1"
    }.getOrElse(default)

  def firmwareWords(prefix: String, reservedBytes: Int = 0, ramBytes: Int = RamBytes): Seq[BigInt] = {
    val words = ramBytes / 4
    val lanes = (0 until 4).map { lane =>
      val path = Paths.get(s"$prefix$lane.mem")
      require(Files.isRegularFile(path), s"missing firmware byte lane: $path")
      Files.readAllLines(path).asScala.filter(_.trim.nonEmpty).map { line =>
        val value = Integer.parseInt(line.trim, 16)
        require(value >= 0 && value <= 255, s"invalid firmware byte in $path")
        value
      }.toVector
    }
    require(lanes.forall(_.nonEmpty), "firmware byte lanes must not be empty")
    require(lanes.map(_.size).distinct.size == 1, "firmware byte lanes differ in length")
    require(lanes.forall(_.size <= words - reservedBytes / 4),
      "firmware exceeds usable TCM after reserving the host window")
    (0 until words).map { index =>
      (0 until 4).foldLeft(BigInt(0)) { (word, lane) =>
        val byte = if (index < lanes(lane).size) lanes(lane)(index) else 0
        word | (BigInt(byte) << (8 * lane))
      }
    }
  }
}

class NativeDbusPipeline(mode: String) extends Component {
  val io = new Bundle {
    val upstream = slave(DBusSimpleBus())
    val downstream = master(DBusSimpleBus())
  }
  mode match {
    case "s2m" => io.downstream <> io.upstream.cmdS2mPipe()
    case "half" => io.downstream <> io.upstream.cmdHalfPipe()
    case "m2s" =>
      io.downstream.cmd << io.upstream.cmd.m2sPipe()
      io.upstream.rsp := io.downstream.rsp
  }
}

class NativePollingBus extends Bundle {
  val req = in Bool()
  val we = in Bool()
  val addr = in UInt(12 bits)
  val wdata = in Bits(32 bits)
  val be = in Bits(4 bits)
  val ready = out Bool()
  val rdata = out Bits(32 bits)
  val error = out Bool()
}

class NativeSaseboWordLink extends BlackBox {
  setBlackBoxName("SaseboWordLink")
  addRTLPath(Platform.rtlPath("rtl/verilog/lbus.sv"))
  noIoPrefix()
  val io = new NativePollingBus {
    val clk_i = in Bool()
    val rst_ni = in Bool()
    val lbus_di_a = in Bits(16 bits)
    val lbus_do = out Bits(16 bits)
    val lbus_wrn = in Bool()
    val lbus_rdn = in Bool()
    val soft_reset_o = out Bool()
  }
  io.req.setName("req_i")
  io.we.setName("we_i")
  io.addr.setName("addr_i")
  io.wdata.setName("wdata_i")
  io.be.setName("be_i")
  io.ready.setName("ready_o")
  io.rdata.setName("rdata_o")
  io.error.setName("error_o")
}
