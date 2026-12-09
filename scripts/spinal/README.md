# SpinalHDL SoC generation

`rtl/spinal/AsconSoc.scala` and `AsconTight.scala` define the tight RV32IM SoC.
The VexRiscv library is in `scripts/spinal/vexriscv/`. `build.sbt` compiles
both source locations from this bundle, using SpinalHDL 1.13.0 and Scala
2.12.18. The generator does not read the parent repository.

Run `python3 scripts/build_soc.py --work <fresh-dir> --verify-expected` from
the bundle root. For a single platform, call
`scripts/spinal/generate.sh fpga <output-dir> <firmware-prefix>` or use `asic`
instead of `fpga`. Set `JAVA_HOME` to JDK 8 and `SBT_BIN` to sbt 1.6.0 if they
are not on `PATH`.

The generator uses tight RV32IM, 16 KiB TCM, 24 MHz host clock, the recorded
RSRS_CEP seed, and the four firmware byte lanes in `prebuild/firmware/`.
`build_soc.py` extracts host and TCM ports for area measurement.
