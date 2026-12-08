#!/usr/bin/env python3
"""Regenerate extracted RSRS_CEP SoC RTL from each platform's Spinal source."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # Keep generated files out of scripts/.
from extract_soc import extract

PACKAGE = Path(__file__).resolve().parents[1]
BASE_NAMES = ("VexRiscvAscon.v", "top_riscv_ascon.sv",
              "component.sv", "ascon_rsrs_cep.sv")
FPGA_CLOCK_NAMES = ("clk_wiz_24_to_240.v", "clk_wiz_24_to_240_clk_wiz.v")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True,
                        help="fresh output directory, preferably under the package's build/")
    parser.add_argument("--firmware-prefix", type=Path,
                        help="prefix for four ascon0.mem through ascon3.mem files")
    parser.add_argument("--platform", choices=("fpga", "asic", "both"), default="both",
                        help="platform to generate (default: both)")
    args = parser.parse_args()
    work = args.work.resolve()
    if work.exists():
        parser.error(f"choose a fresh output directory: {work}")
    work.mkdir(parents=True)

    firmware_prefix = (args.firmware_prefix.expanduser().resolve()
                       if args.firmware_prefix else PACKAGE / "firmware/prebuilt/ascon")
    summary = {"firmware_prefix": str(firmware_prefix),
               "firmware_sha256": {f"ascon{lane}.mem": sha256(Path(f"{firmware_prefix}{lane}.mem"))
                                   for lane in range(4)}}
    platforms = ("fpga", "asic") if args.platform == "both" else (args.platform,)
    for platform in platforms:
        rtl = PACKAGE / platform / "rtl/verilog"
        generated = work / f"generated-{platform}"
        command = [str(PACKAGE / "scripts/spinal/generate.sh"), platform,
                   str(generated), str(firmware_prefix)]
        (work / f"command-{platform}.json").write_text(json.dumps(command, indent=2) + "\n")
        log_path = work / f"spinal-{platform}.log"
        with log_path.open("w") as log:
            result = subprocess.run(command, cwd=PACKAGE, stdout=log,
                                    stderr=subprocess.STDOUT)
        if result.returncode:
            raise RuntimeError(f"Spinal generation failed; see {log_path}")

        full = work / f"full-source-{platform}"
        full.mkdir()
        shutil.copy2(generated / "VexRiscvAscon.v", full / "VexRiscvAscon.v")
        for source in (rtl / "top.sv", rtl / "ascon/component.sv",
                       rtl / "ascon/ascon_rsrs_cep.sv"):
            shutil.copy2(source, full / source.name)
        if platform == "fpga":
            for name in FPGA_CLOCK_NAMES:
                shutil.copy2(rtl / "clock" / name, full / name)

        output = work / platform
        extract(full, output, platform)
        names = BASE_NAMES + (FPGA_CLOCK_NAMES if platform == "fpga" else ())
        summary[platform] = {
            "spinal_output_sha256": sha256(full / "VexRiscvAscon.v"),
            "full_source_sha256": {p.name: sha256(p) for p in full.iterdir()},
            "extracted_source_sha256": {name: sha256(output / name) for name in names},
            "output": str(output),
        }
        print(f"{platform}: generated {len(names)} extracted source files in {output}")
    (work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(work / "summary.json")


if __name__ == "__main__":
    main()
