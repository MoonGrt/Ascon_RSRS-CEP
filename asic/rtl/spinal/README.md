# ASIC RSRS_CEP tight SoC

`AsconSoc.scala` and `AsconTight.scala` generate `VexRiscvAscon`. The generation
scripts use `DESIGN=tight`, `ASCON_VARIANT=rsrs_cep`, RV32IM, 16 KiB TCM, and a
16-bit LBUS FIFO. VexRiscv sources are in `scripts/spinal/vexriscv/`.

| File | Purpose |
|---|---|
| `rtl/verilog/ascon/ascon_rsrs_cep.sv` | Bare core, with module name `ascon` |
| `rtl/verilog/ascon/component.sv` | Ascon round constants, S-box, and linear diffusion components |
| `rtl/verilog/top.sv` | SoC top level and external clock port |
| `rtl/verilog/lbus.sv` | Host LBUS logic |

## Bare-core interface

`ascon` uses `clk, hclk, rst, en, last, key, idata, ivalid, iready, busy, done,
ovalid, odata`. Assert `en && !busy` to start and sample the 128-bit nonce from
`idata`. Send AD and plaintext beats with `ivalid && iready`. A beat with
`last=0` contains 16 bytes. On a beat with `last=1`, `idata[3:0]` specifies
0–15 valid bytes. A complete 16-byte segment needs a full data beat followed
by an empty terminal beat with a zero byte count.

`ovalid` marks each ciphertext block and the final tag; `done` is asserted with
the tag. Keep `key` stable from start through `done`. `NativeAsconBlackBox`
adapts the SoC's fixed 16-byte inputs to the streaming protocol. The
`top_riscv_ascon` SoC exposes an external `hclk` that must be phase locked to
the 24 MHz `clk` and run at 10 times its frequency.

RSRS_CEP uses a 128-bit `RANDOM_SEED` set at build time through
`ASCON_RANDOM_SEED`. The seed is not a runtime writable register.

## SoC and firmware

`ASCONSD` and `ASCONLD` use the `custom-1` instruction space. CTRL is at byte
offset `0x00`, KEY spans `0x04–0x10`, and the shared DATA window spans
`0x14–0x20`. Write four KEY words, then four words each of nonce, AD, and
plaintext to DATA. After writing START to CTRL, read four ciphertext words and
four tag words from DATA. CTRL fields bits 17:4 and 31:18 give the AD and
plaintext lengths, respectively, supporting 0–16 bytes. The bundled firmware
uses 16-byte AD and plaintext. All 42 ASIC SoC firmware modes have been checked
against the NIST reference.

## Build

From the repository root, generate the ASIC SoC and area input:

```sh
python3 scripts/regenerate_soc.py --platform asic --work build/rsrs-cep-asic-rtl
python3 scripts/build_soc.py asic --source build/rsrs-cep-asic-rtl/asic \
  --work build/rsrs-cep-asic-area --mode small-xor --pdk-root "$PDK_ROOT"
```

Both `--work` directories must not exist before running these commands. The
generator requires JDK 8, sbt, and SpinalHDL dependencies. The area script
requires LibreLane and the SKY130 PDK. `asic/configs/stock.json` and
`small-xor.json` use the same RSRS_CEP bare-core RTL.
