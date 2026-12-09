# ASCON area archive

This directory contains five ASCON core variants, the SpinalHDL source used to
generate their RISC-V SoC, the shared VexRiscv library, and scripts to
reproduce the 20 FPGA/ASIC results summarized below.
No RTL or Scala source is read from the parent repository.

## Source layout

| Path | Contents |
|---|---|
| `rtl/verilog/ascon/ascon_*.sv` | Five measured core variants |
| `rtl/verilog/ascon/component.sv` | Shared ASCON components |
| `rtl/spinal/AsconSoc.scala`, `AsconTight.scala` | Tight RV32IM SoC generator |
| `scripts/spinal/vexriscv/` | Shared VexRiscv Scala library |
| `scripts/build_soc.py` | Generates and extracts the SoC from Scala for every area run |
| `rtl/verilog/lbus.sv`, `top_fpga.sv`, `top_asic.sv` | Inputs for rebuilding the SoC |
| `rtl/clock/`, `rtl/config/` | Clocks, constraints, and ASIC cell exclusions |
| `prebuild/firmware/ascon{0,1,2,3}.mem` | Frozen 16 KiB TCM firmware image |
| `prebuild/fpga/{baseline,simple_noise,simple_stall,rsrs,rsrs_cep}.bit` | Five routed direct-LBUS SASEBO bitstreams |
| `scripts/fpga_trace/` | Measured trace capture from prebuilt bitstreams |
| `scripts/asic_trace/` | Routed ASIC Icarus/OpenROAD power-trace H5 workflow |
| `reference/` | Single NIST C reference used for capture verification |

The Spinal generator produces the SoC wrapper. Each area job then selects
one of the five `ascon_*.sv` files and gives it the black box's expected
`ascon_rsrs_cep.sv` filename. FPGA SoC area includes the top and clock wizard;
ASIC SoC area measures `VexRiscvAscon` with the ASIC register-file mapping.
Bare core and SoC results are separate.

## Direct-LBUS bitstreams and capture

The five ready-to-program bitstreams, source hashes, NIST checks and routed
timing values are in `prebuild/fpga/manifest.json`. They were built from the
five cores in this archive. The build freezes a two-stage 24 MHz reset release
in its LBUS adapter; it does not change the core RTL. See
`scripts/fpga_trace/README.md` for the capture command. The
archived campaign requests 500,000 random traces for baseline, simple_noise
and simple_stall, and 20,000,000 random traces for rsrs and rsrs_cep; each
also requests 10,000 fixed traces. It has not been launched from this archive.

## Rebuild the SoC from Scala

Requires JDK 8, sbt 1.6.0, SpinalHDL dependencies (declared in
`scripts/spinal/build.sbt`), and Python 3. From this directory:

```sh
export JAVA_HOME=/path/to/jdk8
export SBT_BIN=/path/to/sbt
python3 scripts/build_soc.py --work /path/to/fresh-build/soc --verify-expected
```

`--verify-expected` compares regenerated SoC hashes with `manifest.json`.
The script only strips Spinal's Git checkout comment; it does not change HDL
logic. `summary.json` records the
hashes. `--platform fpga` or `--platform asic` limits generation to one target.
The VexRiscv library stays in `scripts/spinal/vexriscv/` and is compiled with
the two files in `rtl/spinal/`.

## Reproduce the 20 area values

Requires Vivado 2025.2 and LibreLane with SKY130A/sky130_fd_sc_hd. Choose a
fresh output directory:

```sh
export JAVA_HOME=/path/to/jdk8
export SBT_BIN=/path/to/sbt
python3 scripts/reproduce.py \
  --work /path/to/fresh-build/full-area \
  --vivado /path/to/vivado \
  --librelane-install /path/to/LibreLane3
```

The command always rebuilds and checks the Spinal SoC, then measures five bare cores
and five SoCs on each technology. It writes `result.json` and fails if any
area differs from `manifest.json`. `--flow fpga` or `--flow asic` runs only one
technology. The area scripts receive the generated SoC files from this run;
no generated SoC netlist is stored in `rtl/`. External tools and the PDK are
required; source files are bundled here.

FPGA area is post-route LUT/FF on `xc7k160tfbg676-1` at 24 MHz. ASIC area is
mapped, pre-placement SKY130 HD cell area, expressed as µm² and kGE. Expected
results and input hashes are in `manifest.json`.

`scripts/build_soc.py` only generates the SoC source; `scripts/reproduce.py`
runs the FPGA/ASIC area measurements and checks all 20 results.

## Full area rerun

Current five ASCON variants were frozen and rerun as bare cores and RISC-V SoCs on both flows (20 results).
Vivado uses xc7k160tfbg676-1, 24 MHz, default branch, post-route utilization. LibreLane uses SKY130A/sky130_fd_sc_hd, 24 MHz, small-xor profile, `ASCON_ASIC` branch, mapped pre-placement area.
The FPGA SoC top is `top_riscv_ascon`; the ASIC SoC top is `VexRiscvAscon`. Both externalize TCM and host. Values across technologies are not directly comparable.

| Design | FPGA bare LUT / FF | FPGA bare equiv. | FPGA SoC LUT / FF | FPGA SoC equiv. | ASIC bare | ASIC SoC |
|---|---:|---:|---:|---:|---:|---:|
| baseline | 1,224 / 460 | 363.500 | 2,707 / 1,409 | 852.875 | 11.288 kGE | 47.116 kGE |
| simple_noise | 1,223 / 620 | 383.250 | 2,703 / 1,569 | 871.875 | 12.546 kGE | 48.493 kGE |
| simple_stall | 1,226 / 501 | 369.125 | 2,852 / 1,450 | 894.250 | 13.889 kGE | 48.518 kGE |
| rsrs | 1,548 / 521 | 452.125 | 3,232 / 1,470 | 991.750 | 15.093 kGE | 50.951 kGE |
| rsrs_cep | 1,569 / 556 | 461.750 | 3,241 / 1,506 | 998.500 | 15.399 kGE | 51.041 kGE |

FPGA equivalent area = LUT/4 + FF/8; it is a comparison index, not physical area. ASIC kGE uses SKY130 HD NAND2 area 3.7536 µm².
All 10 FPGA and 10 ASIC runs completed. For every variant and target, both flows froze the current core source with the same SHA-256; the shared component source also matched.
