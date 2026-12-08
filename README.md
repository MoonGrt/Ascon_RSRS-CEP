# RSRS_CEP

## Contents

- `fpga/rtl/` and `asic/rtl/`: platform SpinalHDL and bare RSRS_CEP cores,
  shared components, complete SoC top and LBUS sources, updated for 16 KiB TCM.
  The tight SoC adapts its fixed 128-bit key, nonce, AD, and plaintext banks
  to the bare core's streamed input and output interface.
- `scripts/spinal/vexriscv/`: one shared VexRiscv source tree for both platforms.
- `firmware/ascon/` and `firmware/sdk/`: the unified CPU activity firmware
  and linker/startup files.
- `firmware/prebuilt/ascon{0,1,2,3}.mem`: four byte lanes for the 16 KiB TCM.
- `firmware/modes.json`: mode numbers and names for host-side selection.
- `fpga/config/clock.xdc`: FPGA clock constraint.
- `asic/configs/`: ASIC synthesis configurations and excluded-cell list.
- `build/`: generated RTL, object files, simulation logs, and tool caches.

The generated area source sets externalize the host link and TCM arrays. The
FPGA area top retains IBUF/BUFG clock primitives; the extracted ASIC area top
connects its clock port directly. Both platforms regenerate from their own `rtl/` tree and the
unified firmware.

The FPGA RSRS_CEP bare core uses `clk, hclk, rst, en, last, key, idata, ivalid,
iready, busy, done, ovalid, odata`. A start pulse on `en` while `busy=0`
supplies the 128-bit nonce on `idata`. AD and plaintext then use
`ivalid && iready` for each input beat. A beat with `last=0` holds 16 bytes;
the last beat uses `last=1` and `idata[3:0]` to specify 0–15 valid bytes.
A full 128-bit AD or plaintext segment sends its full beat followed by an
empty terminal beat with count zero. `ovalid` marks each ciphertext beat and
the final 128-bit tag; `done` is asserted with the tag. `busy` stays high for
the complete transaction, and `key` must remain stable until `done`. For a
short ciphertext beat, unused low bytes of `odata` are zero. Both variants
require a phase-locked 10× `hclk`; the ASIC SoC exposes it as an external input.
Existing LBUS
and firmware commands still use
16-byte AD and plaintext and read separate ciphertext and tag banks.

On FPGA, the core reads `en`, `ivalid`, `last`, and `idata` directly on a
fixed early core edge, one `hclk` tick before the following `clk` rising edge.
Keep these inputs stable before that edge and through the `clk` handshake.
The core reports `busy` until its clock phase is ready after reset. Ciphertext
and tag use a registered output mailbox. In split linear rounds, x4 takes
the real diffusion result on the final S-box beat; a four-bit mask schedules
the x0–x3 writes. The ASIC RSRS_CEP bare core uses the same `busy` port.

The FPGA area variant keeps the LFSR dummy input on 14 of 64 bits in each
uncommitted x0–x3 linear word. The other bits carry the real state into the
diffusion circuit; committed words still use all 64 real bits. S-box dummy
inputs and the random S-box/writeback schedules are unchanged. This reduces
random switching in unused linear work, so its side-channel effect needs
separate measurement before treating it as equivalent protection.

## Build firmware from source

The firmware build needs GNU make and an external `riscv64-unknown-elf` GCC
toolchain. From this directory, run:

```sh
python3 scripts/build_firmware.py \
  --toolchain-dir "$(realpath ../../tools/toolchain)" \
  --out build/firmware-from-source \
  --install-prebuilt
```

This compiles one tight RV32IM image containing the B3 experiment's 41 CPU
activity modes (0–40) and the older direct blocking mode (41). The command
installs its ELF, binary, and four byte lanes into `firmware/prebuilt/` after
checking that the image fits the 16 KiB TCM. The current image occupies
12,080 bytes including `.bss` and the 1 KiB stack. Use `--require-frozen-match` on
later builds to compare against the installed prebuilt. After moving the
package, pass an installed RISC-V toolchain or put it on `PATH`.

The 16-bit host link accepts these 32-bit words:

| Command | Follow-up word | Reply |
|---|---|---|
| `0xa5020000` INFO | none | `0x5a020000`, magic, version, current mode, current seed |
| `0xa5030000` SET_SEED | seed | `0x5a030000`, seed |
| `0xa5040000` SET_MODE | mode 0–41 | `0x5a040000`, mode |
| `0xa5010000` AEAD | key, nonce, AD, plaintext (16 bytes each) | `0x5a000000`, ciphertext, tag |

Mode 41 is the default after reset. Mode 0 retains B3's pre-START settling
instructions, while mode 41 places START next to the blocking result read.
Each mode selection recomputes the independently seeded CPU activity inputs.

## Regenerate the SoC from Spinal

Requirements: JDK 8, sbt 1.6.0, SpinalHDL 1.13.0 dependencies, and Python 3.
Set `JAVA_HOME` and `SBT_BIN` if they are not on the default tool path. In
this checkout the bundled tools are under the parent repository's `tools/`,
but the package does not read its source tree.

From this directory:

```sh
JAVA_HOME="$(realpath ../../tools/java)" \
SBT_BIN="$(realpath ../../tools/sbt/bin/sbt)" \
python3 scripts/regenerate_soc.py --work build/rsrs-cep-regenerated
```

To use freshly built firmware, append
`--firmware-prefix build/firmware-from-source/ascon`.

The command generates the complete SoC through Spinal, then makes both
host/TCM-externalized source sets in `<work>/fpga/` and `<work>/asic/`.
Its `summary.json` records source and firmware hashes. Choose a fresh
`--work` directory for each run. After moving the package elsewhere, use an
installed JDK/sbt and any writable build path.

`build_soc.py` regenerates the selected platform's source when `--source` is
omitted. To reuse existing extracted files, pass `--source /path/to/regenerated/fpga`
or `--source /path/to/regenerated/asic`.

To generate only one platform's full SoC, run
`./scripts/spinal/generate.sh <fpga|asic> [output-dir] [firmware-prefix]`.
It uses the selected platform's `rtl/` tree and the tight RV32IM
configuration, 16 KiB TCM, 24 MHz, FIFO host interface, four-bit iterative
multiply/divide, and the recorded RSRS_CEP seed. The default output is the
package's `build/<platform>/generated/`.

## Build the regenerated area source sets

FPGA requires Vivado 2025.2 on `PATH` or `VIVADO`:

```sh
python3 scripts/build_soc.py fpga --mode normal \
  --work build/rsrs-cep-fpga-normal
```

The FPGA mode `area` uses `scripts/fpga-compact-area-high.tcl` in `soc` mode with Vivado
`AreaOptimized_high` synthesis, `ExploreArea` logic optimization, and a
24-thread limit. The target is `xc7k160tfbg676-1` at 24 MHz; the script reports
post-route LUT and FF. It also accepts the extracted source and output
directories directly:

```sh
vivado -mode batch -nojournal -nolog \
  -source scripts/fpga-compact-area-high.tcl \
  -tclargs soc build/rsrs-cep-regenerated/fpga build/fpga-soc-area
```

For the FPGA RSRS_CEP bare core, use the same script's two-argument form from
this directory:

```sh
vivado -mode batch -nojournal -nolog \
  -source scripts/fpga-compact-area-high.tcl \
  -tclargs fpga/rtl/verilog/ascon build/fpga-bare-area
```

Both modes write synthesis, routed utilization, timing, and checkpoint files
under the selected `build/` output directory. The bare mode also writes a CDC
report; the SoC mode writes a DRC report.

ASIC requires LibreLane and SKY130A with the `sky130_fd_sc_hd` library:

```sh
python3 scripts/build_asic_area.py \
  --work build/asic-area-repro
```

This single command regenerates the ASIC SoC and measures both the RSRS_CEP bare
core and the RISC-V + RSRS_CEP SoC with `small-xor`. It discovers the bundled
tools and local PDK; use `--pdk-root`, `--launcher`, `--sbt-bin`, and
`--java-home` on another machine. Optional `--expect-bare-um2` and
`--expect-soc-um2` check a previously measured area. Results, source snapshots,
input hashes, configs, commands, and logs are saved below the fresh `--work`
directory. `scripts/build_soc.py asic` also defaults to `small-xor`; pass
`--mode stock` for the unfiltered library mapping. These are mapped standard
cell areas before placement and clock tree synthesis, with the 10× `hclk`
unconstrained.

Both tight SoCs use the same CTRL, KEY, and DATA instruction register map.
The bundled firmware passes all 42 NIST-backed modes in FPGA and ASIC SoC
simulation.
