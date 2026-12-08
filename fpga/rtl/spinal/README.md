# FPGA RSRS_CEP tight SoC

The `AsconSoc.scala` and `AsconTight.scala` files in this directory generate
`VexRiscvAscon`. The generation scripts use `DESIGN=tight`,
`ASCON_VARIANT=rsrs_cep`, RV32IM, a 16 KiB TCM, and a 16-bit LBUS FIFO.
The VexRiscv sources are in `scripts/spinal/vexriscv/`.

| File | Purpose |
|---|---|
| `rtl/verilog/ascon/ascon_rsrs_cep.sv` | Bare core with module name `ascon` |
| `rtl/verilog/ascon/component.sv` | Ascon round constants, S-box, and linear diffusion |
| `rtl/verilog/top.sv` | FPGA clock generation and SoC top |
| `rtl/verilog/lbus.sv` | Host LBUS logic |

## Bare-core interface

`ascon` uses `clk, hclk, rst, en, last, key, idata, ivalid, iready, busy,
done, ovalid, odata`. A start condition of `en && !busy` samples the 128-bit
nonce from `idata`. AD and plaintext then arrive one beat at a time through
`ivalid && iready`. A beat with `last=0` carries 16 bytes. A beat with
`last=1` terminates the segment, with `idata[3:0]` specifying 0–15 valid
bytes. A complete 16-byte segment needs an additional terminal beat with a
zero byte count.

`ovalid` marks each ciphertext block and the final tag; `done` accompanies
the tag. Keep `key` stable from the start through `done`.
`NativeAsconBlackBox` adapts fixed 16-byte host requests to this streamed
protocol. The clock wizard in `top.sv` generates FPGA `hclk` from the same
source as the 24 MHz `clk`, at ten times its frequency.

The first initialization P12 round, the last P8 round of the final AD
segment, and the last finalization P12 round use fine-grained S-box
scheduling. Other rounds use one or two S-box beats. One 32-bit LFSR drives
the schedule, dummy data, and clock-phase selection. Set its build-time
seed with `ASCON_RANDOM_SEED`.

## SoC and firmware

The `ASCONSD` and `ASCONLD` instructions on the tight interface use
`custom-1`. CTRL is at byte offset `0x00`, KEY spans `0x04–0x10`, and the
shared DATA window spans `0x14–0x20`. Firmware writes KEY, then nonce, AD,
and PT to DATA, and reads ciphertext and tag from DATA when complete. CTRL
bits 17:4 and 31:18 hold the AD and PT byte lengths, respectively; the
current range is 0–16. The host uses a 16-bit LBUS, while the CPU uses
32-bit MMIO. Firmware sources are in `firmware/ascon/`, and the prebuilt TCM
image is in `firmware/prebuilt/`.

Generate the FPGA SoC and area inputs from the repository root:

```sh
python3 scripts/regenerate_soc.py --platform fpga --work build/rsrs-cep-fpga-rtl
python3 scripts/build_soc.py fpga --source build/rsrs-cep-fpga-rtl/fpga \
  --work build/rsrs-cep-fpga-area --mode area
```

Both `--work` directories must not exist before running these commands.
Generation requires JDK 8, sbt, and SpinalHDL dependencies. Area analysis
requires Vivado.
