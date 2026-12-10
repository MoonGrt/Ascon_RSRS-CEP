# Five-core routed power trace chain: validation, 2026-12-09

The archived runner generated and checked the following local test traces.
All five gate simulations returned the ciphertext and tag of their supplied
NIST Ascon-AEAD128 reference vector. The baseline was also run with a second,
independently generated vector to check H5 row merging. For each run OpenROAD
annotated every reported standard-cell pin from VCD activity.

| Core | Route (s) | Trace stage (s) | Busy cycles | VCD pins | SDF used |
|---|---:|---:|---:|---:|---|
| baseline | 206.4 | 41.4 for 2 | 53, 53 | 18,133/18,133 | yes |
| simple_noise | 179.3 | 69.5 | 53 | 19,974/19,974 | yes |
| simple_stall | 305.4 | 46.2 | 91 | 21,916/21,916 | yes |
| rsrs | 402.4 | 52.9 | 96 | 23,403/23,403 | yes |
| rsrs_cep | 362.1 | 44.7 | 95 | 23,042/23,042 | **no** |

The five self-contained H5 groups are in
`build/ascon-asic-trace-five-20261209/all_designs.h5` (70,566 bytes). Their
source hashes, waveform lengths, vectors, H5 units and SDF flags are recorded
in the per-design H5 files and `trace-result.json`/`manifest.json` beside each
run. `simple_noise` uses
`build/ascon-asic-trace-noise-retry-20261209/simple_noise/bare/`; the other
four use `build/ascon-asic-trace-five-20261209/<core>/bare/`.

The first `simple_noise` route failed from global-routing congestion at the
LibreLane default 40% core utilization; its retry at 20% succeeded. The
runner now defaults to 20% for all five designs on a fresh work directory.

`rsrs_cep` has no physical ASIC reset for its declaration-initialized random
scheduler. The testbench seeds that state only for gate simulation. With
nominal SDF enabled, the routed 10× generated clock produced an incorrect
ciphertext even at a slower test clock. The failed SDF log and VCD remain in
its activity directory. Its reference-checked H5 was produced from the routed
**zero-delay gate netlist** and is marked `sdf_applied=false`. This is a
functional trace-chain result, not a valid delayed-power comparison with the
other four. Resolving the ASIC reset and timing requires a separate core RTL
change and new area measurement.

No FPGA or oscilloscope was accessed. These H5 values are OpenROAD estimates
from the SKY130 routed netlist, not measured power. The demonstration vectors
are too few to estimate TVLA or CPA performance.
