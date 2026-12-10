# Routed ASIC simulation power traces

This archives the local LibreLane → OpenROAD route → Icarus Verilog SDF gate
simulation → VCD → OpenROAD power estimation → H5 workflow for the five ASCON
cores in `../../rtl/verilog/ascon/`. It uses the same `ASCON_ASIC` and
`small-xor` synthesis profile as the archive's ASIC area run. Only the bare
`ascon` core is routed; no RISC-V SoC is included.

## One command for five variants

From the main repository root (or use absolute paths):

```sh
python3 tmp/ascon/scripts/asic_trace/run.py \
  --work build/ascon-asic-trace-five \
  --librelane-install /path/to/LibreLane3
```

The run freezes and routes `baseline`, `simple_noise`, `simple_stall`, `rsrs`,
and `rsrs_cep`, then simulates one reference checked vector for each. Use
`--stage route` and later `--stage trace` to separate the stages. The frozen
default vector uses the repository's known 128-bit test key. For more traces,
pass `--vectors-json` containing an array of objects with six 16-byte hex
fields: `key`, `nonce`, `ad`, `pt`, `ct`, `tag`. The ciphertext and tag must
come from an independent NIST Ascon-AEAD128 reference. This v1 adapter
supports exactly 16-byte AD and 16-byte plaintext, including their required
zero-length final beats. It checks both outputs before accepting a trace.

To generate more verified vectors when the NIST C source is available:

```sh
python3 tmp/ascon/scripts/asic_trace/generate_vectors.py \
  --reference-c source/ascon-c/crypto_aead/asconaead128/ref/aead.c \
  --count 10 --out build/ascon-vectors.json
```

`--nonce-mode tag-feedback` makes each tag the next nonce. The generated
vectors always use the repository's known test key.

The archived default vector was previously verified against NIST C reference.
The testbench runs a 24 MHz equivalent `clk` and a phase locked 10× `hclk`.
Icarus uses `-ginterconnect -gspecify -Ttyp` so both cell path and routed
interconnect SDF are enabled. The local Sky130 model adapter removes Icarus
unsupported timing check delayed-reference nets while retaining specify
paths. This is documented in `sky130_icarus_model.py`.

**RSRS_CEP exception:** Its ASIC implementation has scheduler registers with
RTL declaration initial values but no physical reset, and its 10× generated
clock does not pass this routed SDF test vector. The gate testbench explicitly
seeds those registers for simulation. The runner first attempts SDF and keeps
`sdf-failed.log`/VCD if it fails, then uses a **zero-delay gate VCD** for
RSRS_CEP only. Its H5 sets `sdf_applied=false`; it must not be compared as an
equivalent delayed trace to the other four. Use `--strict-sdf` to require all
five SDF simulations to pass instead of falling back. Fixing RSRS_CEP's ASIC
reset and timing is a separate RTL task; this archive does not alter the core.

For each design the output is `build/ascon-asic-trace-five/<design>/bare/traces.h5`.
When more than one design is selected, `all_designs.h5` contains a standalone
group for each design; it copies data and does not use external links.
For H5 files produced in different work directories, use `merge_h5.py` with
repeated `--input design=/path/to/traces.h5` arguments and `--output`.
`/traces` holds per-cycle OpenROAD **internal + switching dynamic power** in W.
`/switching_w` holds finer routed-load switching power in W, calculated from
OpenROAD/SPEF capacitances and binary VCD transitions at a default 1 ns bin.
Its physical model is `0.5 × Cload × 1.8²` joules per transition. It excludes
internal power, short-circuit current and analog board effects. `/lengths`
and `/dynamic_lengths` give each trace's valid sample count; unused H5 columns
are NaN. Never use padded samples in TVLA or CPA. `nonce`, `ad`, `pt`, `ct`,
and `tag` are stored alongside the traces.

Power estimation is slow because OpenROAD reads the routed database and VCD
for every active cycle. `--switching-only` skips that step and stores the
routed-load switching model in `/traces`; the H5 attribute names the model.
`--bin-ps` changes the fine switching interval. The output directory also
contains frozen source, config, route logs, SDF, netlist, VCD, same-name GTKW,
power reports, source hashes and `summary.json`. To inspect one captured VCD:

```sh
gtkwave build/ascon-asic-trace-five/baseline/bare/activity/trace-0000/ascon.gtkw &
```

This is a nominal TT 1.8 V / 25 °C cell-level estimate. It is not a
transistor-level current trace or a measured FPGA/board waveform. Its 1 ns
switching bins and per-cycle dynamic values have different definitions and
must not be treated as interchangeable.
