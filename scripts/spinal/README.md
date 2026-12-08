# Standalone RSRS_CEP SoC generation

This bundle contains matching platform Spinal sources in `fpga/rtl/` and
`asic/rtl/`, plus one shared VexRiscv tree in `scripts/spinal/vexriscv/`.
It includes the tight ASCON instruction coupling, a bare RSRS_CEP core for each
platform, and the unified CPU activity firmware for the 16 KiB TCM. The
instruction interface stores all 16 input words before starting the core.
It requires JDK 8 and sbt 1.6.0; SpinalHDL 1.13.0 dependencies are declared in
`build.sbt`. The project does not read RTL or Scala sources from the parent
repository.

From the bundle root, run:

```sh
./scripts/spinal/generate.sh fpga
# Or: ./scripts/spinal/generate.sh asic
```

The generator writes the SoC to the package's `build/<platform>/generated/`
and keeps build caches under the same `build/` directory.
Set `JAVA_HOME` to a JDK 8 installation and `SBT_BIN` if sbt is not on `PATH`.
The required first argument selects `fpga` or `asic`; the optional second
argument changes the generated directory, and the third changes the firmware
prefix (four files ending `0.mem`–`3.mem`).

The generation configuration is fixed to tight RV32IM, RSRS_CEP, 16 KiB TCM,
24 MHz, FIFO host link, four-bit iterative multiply/divide, and the recorded
RSRS_CEP seed. The generated pre-extraction design contains its LBUS and TCM.
Use `scripts/regenerate_soc.py` to write the I/O-extracted FPGA and ASIC source
sets under a fresh build directory. Platform constraints are in
`fpga/config/` and `asic/configs/`.
