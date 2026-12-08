package levelhiding

import spinal.core._
import vexriscv._
import vexriscv.plugin._

/** CTRL, four KEY words, and four reused DATA words. */
class AsconTight extends Component {
  noIoPrefix()
  val io = new Bundle {
    val hclk = in Bool()
    val load, loadFire, store = in Bool()
    val wordIndex = in UInt(7 bits)
    val writeData = in Bits(32 bits)
    val readData = out Bits(32 bits)
    val readReady, trig = out Bool()
  }

  val inputWords = (0 until 16).map(_ => Reg(Bits(32 bits)))
  val keyWritten = Reg(Bits(4 bits)) init 0
  val dataCount = Reg(UInt(4 bits)) init 0
  val adLen = Reg(UInt(14 bits)) init 0
  val ptLen = Reg(UInt(14 bits)) init 0
  val active = RegInit(False)
  val done = RegInit(False)
  val en = RegInit(False)
  val resultTag = RegInit(False)
  val resultReads = Reg(UInt(2 bits)) init 0

  def bank(base: Int): Bits =
    inputWords(base) ## inputWords(base + 1) ## inputWords(base + 2) ## inputWords(base + 3)

  val core = new NativeAsconBlackBox
  core.setName("u_stream_adapter")
  core.io.hclk := io.hclk
  core.io.ad_len := adLen
  core.io.pt_len := ptLen
  core.io.en := en
  core.io.key := bank(0)
  core.io.nonce := bank(4)
  core.io.ad := bank(8)
  core.io.pt := bank(12)
  io.trig := core.io.trig

  val busy = active || core.io.trig
  val store = io.store && !ClockDomain.current.isResetActive
  val keyAddress = io.wordIndex >= U(1, 7 bits) && io.wordIndex <= U(4, 7 bits)
  val dataAddress = io.wordIndex >= U(5, 7 bits) && io.wordIndex <= U(8, 7 bits)
  val dataIndex = io.wordIndex - U(5, 7 bits)
  val dataWrite = store && !busy && dataAddress && dataCount < U(12, 4 bits) &&
    dataIndex(1 downto 0) === dataCount(1 downto 0)

  en := False
  when(core.io.done && active) {
    active := False
    done := True
  }
  when(store && !busy) {
    when(keyAddress) {
      done := False
      for (word <- 0 until 4) {
        when(io.wordIndex === U(word + 1, 7 bits)) {
          inputWords(word) := io.writeData
          keyWritten(word) := True
        }
      }
    } elsewhen(dataWrite) {
      done := False
      for (word <- 0 until 12) {
        when(dataCount === U(word, 4 bits)) {
          inputWords(4 + word) := io.writeData
        }
      }
      dataCount := dataCount + 1
    } elsewhen(io.wordIndex === U(0, 7 bits) && io.writeData(0)) {
      val adBytes = io.writeData(17 downto 4).asUInt
      val ptBytes = io.writeData(31 downto 18).asUInt
      val lengthsValid = adBytes <= U(16, 14 bits) && ptBytes <= U(16, 14 bits)
      when(keyWritten.andR && dataCount === U(12, 4 bits) && lengthsValid) {
        adLen := adBytes
        ptLen := ptBytes
        active := True
        done := False
        en := True
        keyWritten := 0
        dataCount := 0
        resultTag := ptBytes === 0
        resultReads := 0
      }
    }
  }

  // Plaintext is no longer needed once the core produces ciphertext.
  for (word <- 0 until 4) {
    when(core.io.ct_valid) {
      inputWords(12 + word) := core.io.ct_data(127 - word * 32 downto 96 - word * 32)
    }
  }

  io.readReady := !dataAddress || done
  io.readData := 0
  when(io.load) {
    when(io.wordIndex === U(0, 7 bits)) {
      io.readData := ptLen.asBits ## adLen.asBits ## B(0, 1 bits) ##
        done.asBits ## busy.asBits ## B(0, 1 bits)
    }
    val readWord = (5 to 8).map(word => io.wordIndex === U(word, 7 bits) && done)
    def selectWord(data: Bits): Bits =
      Mux(readWord(0), data(127 downto 96),
        Mux(readWord(1), data(95 downto 64),
          Mux(readWord(2), data(63 downto 32), data(31 downto 0))))
    when(readWord.reduce(_ || _)) {
      io.readData := Mux(resultTag, selectWord(core.io.tag), selectWord(core.io.ct))
    }
    when(io.loadFire && dataAddress && done) {
      resultReads := resultReads + 1
      when(resultReads === U(3, 2 bits)) { resultTag := True }
    }
  }
}

class AsconTightPlugin extends Plugin[VexRiscv] {
  object ASCON_LOAD extends Stageable(Bool)
  object ASCON_STORE extends Stageable(Bool)

  var load: Bool = null
  var loadFire: Bool = null
  var store: Bool = null
  var wordIndex: UInt = null
  var writeData: Bits = null
  var readData: Bits = null
  var readReady: Bool = null

  override def setup(pipeline: VexRiscv): Unit = {
    import pipeline.config._
    val decoder = pipeline.service(classOf[DecoderService])
    decoder.addDefault(ASCON_LOAD, False)
    decoder.addDefault(ASCON_STORE, False)
    // R-type custom-1 with funct7 carrying the register's word offset.
    decoder.add(M"-------0000000000000-----0101011", List(
      ASCON_LOAD -> True,
      REGFILE_WRITE_VALID -> True,
      RS1_USE -> False,
      RS2_USE -> False,
      BYPASSABLE_EXECUTE_STAGE -> False,
      BYPASSABLE_MEMORY_STAGE -> False
    ))
    decoder.add(M"-------00000-----001000000101011", List(
      ASCON_STORE -> True,
      HAS_SIDE_EFFECT -> True,
      REGFILE_WRITE_VALID -> False,
      RS1_USE -> True,
      RS2_USE -> False
    ))
  }

  override def build(pipeline: VexRiscv): Unit = {
    import pipeline._
    import pipeline.config._
    pipeline plug new Area {
      load = out(Bool()).setName("asconLoad")
      loadFire = out(Bool()).setName("asconLoadFire")
      store = out(Bool()).setName("asconStore")
      wordIndex = out(UInt(7 bits)).setName("asconWordIndex")
      writeData = out(Bits(32 bits)).setName("asconWriteData")
      readData = in(Bits(32 bits)).setName("asconReadData")
      readReady = in(Bool()).setName("asconReadReady")
    }
    val commit = stages.last
    commit plug new Area {
      import commit._
      load := input(ASCON_LOAD) && arbitration.isValid && !arbitration.removeIt
      loadFire := input(ASCON_LOAD) && arbitration.isFiring
      store := input(ASCON_STORE) && arbitration.isFiring
      wordIndex := input(INSTRUCTION)(31 downto 25).asUInt
      writeData := input(RS1)
      when(load && !readReady) {
        arbitration.haltItself := True
      }
      when(input(ASCON_LOAD)) {
        output(REGFILE_WRITE_DATA) := readData
      }
    }
  }
}
