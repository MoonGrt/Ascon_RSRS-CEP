# SASEBO measured trace capture

`launch.py` collects traces from the five prebuilt images in
`tmp/ascon/prebuild/fpga/`. It verifies image and RTL hashes, checks that the
board and scope are idle before programming, freezes the runtime, and captures
100 traces per oscilloscope sequence. Each batch is checked against the single
NIST C reference in `tmp/ascon/reference/`. The final scope settings remain in
place. Output and status go to a new `build/ascon-package-five-capture-*/`
directory.

```bash
python3 tmp/ascon/scripts/fpga_trace/launch.py
```

Counts: baseline, simple_noise, and simple_stall each collect 500,000
tag-feedback random plus 10,000 fixed traces. rsrs and rsrs_cep each collect
20,000,000 random plus 10,000 fixed traces. The script checks available disk
space before starting. This archived configuration has **not** been launched;
the 2026-12-09 collection uses a separate frozen script and retains its
original counts.
