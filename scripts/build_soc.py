#!/usr/bin/env python3
"""Build the generated, host/TCM-externalized RSRS_CEP SoC from this package."""

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
NAND2_UM2 = 3.7536
BASE_SOURCE_NAMES = (
    "VexRiscvAscon.v",
    "top_riscv_ascon.sv",
    "component.sv",
    "ascon_rsrs_cep.sv",
)
FPGA_CLOCK_NAMES = ("clk_wiz_24_to_240.v", "clk_wiz_24_to_240_clk_wiz.v")


def source_names(platform: str) -> tuple[str, ...]:
    return BASE_SOURCE_NAMES + (FPGA_CLOCK_NAMES if platform == "fpga" else ())


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(work: Path, source: Path, platform: str) -> tuple[Path, dict]:
    staged = work / "source"
    staged.mkdir(parents=True)
    hashes = {}
    for name in source_names(platform):
        original = source / name
        if not original.is_file():
            raise FileNotFoundError(original)
        shutil.copy2(original, staged / name)
        hashes[name] = sha256(original)
    (work / "source-origin.json").write_text(json.dumps({
        "directory": str(source.resolve()), "sha256": hashes,
    }, indent=2) + "\n")
    return staged, hashes


def run(command: list[str], work: Path) -> None:
    (work / "command.json").write_text(json.dumps(command, indent=2) + "\n")
    with (work / "run.log").open("w") as log:
        result = subprocess.run(command, cwd=work, stdout=log,
                                stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"build failed (exit {result.returncode}); see {work / 'run.log'}")


def fpga(work: Path, staged: Path, mode: str, hashes: dict) -> None:
    vivado = os.environ.get("VIVADO") or shutil.which("vivado")
    if not vivado:
        raise RuntimeError("Vivado is not on PATH (or set VIVADO)")
    xdc = PACKAGE / "fpga/config/clock.xdc"
    shutil.copy2(xdc, work / "clock.xdc")
    if mode == "area":
        script = PACKAGE / "scripts/fpga-compact-area-high.tcl"
        tcl_args = ["soc", str(staged), str(work)]
    else:
        script = PACKAGE / "scripts/route.tcl"
        tcl_args = [str(staged), "top_riscv_ascon", "lbus_clkn", mode, str(work)]
    command = [vivado, "-mode", "batch", "-nojournal", "-nolog",
               "-source", str(script), "-tclargs", *tcl_args]
    run(command, work)
    report = work / "hierarchical-route.rpt"
    if not report.is_file():
        raise RuntimeError(f"missing routed utilization report: {report}")
    rows = ([cell.strip() for cell in line.split("|")[1:-1]]
            for line in report.read_text().splitlines())
    top = next((row for row in rows if len(row) == 10 and
                row[0] == "top_riscv_ascon" and row[1] == "(top)"), None)
    if top is None:
        raise RuntimeError("missing top hierarchy row in routed report")
    lut, ff, ramb36, ramb18, dsp = (int(top[i]) for i in (2, 6, 7, 8, 9))
    result = {"platform": "fpga", "mode": mode, "top": "top_riscv_ascon",
              "part": "xc7k160tfbg676-1", "clock_mhz": 24,
              "LUT": lut, "FF": ff, "RAMB36": ramb36, "RAMB18": ramb18,
              "DSP": dsp, "equivalent_area": lut / 4 + ff / 8,
              "source_sha256": hashes}
    (work / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"FPGA {mode}: {lut:,} LUT, {ff:,} FF, {ramb36} RAMB36, {dsp} DSP")
    print(report)


def asic(work: Path, staged: Path, mode: str, hashes: dict,
         pdk_root: Path, launcher: Path | None) -> None:
    if not (pdk_root / "sky130A").is_dir():
        raise FileNotFoundError(f"sky130A PDK not found below {pdk_root}")
    original = PACKAGE / "asic/configs"
    config = json.loads((original / f"{mode}.json").read_text())
    config["VERILOG_FILES"] = [str(staged / name) for name in source_names("asic")]
    if "SYNTH_EXCLUDED_CELL_FILE" in config:
        config["SYNTH_EXCLUDED_CELL_FILE"] = str(original / "no_synth.cells")
    config_path = work / "config.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n")
    scratch = work / "scratch"
    scratch.mkdir()
    command = ["env", f"TMPDIR={scratch}", "librelane", "--pdk-root", str(pdk_root),
               "--pdk", "sky130A", "--scl", "sky130_fd_sc_hd",
               "--flow", "classic", "--from", "Yosys.JsonHeader",
               "--to", "Checker.YosysSynthChecks", "--run-tag", "synthesis",
               "--hide-progress-bar", str(config_path)]
    if launcher is not None:
        if not launcher.is_file():
            raise FileNotFoundError(launcher)
        command = [str(launcher), "--", shlex.join(command)]
    run(command, work)
    reports = work / "runs/synthesis"
    stats = list(reports.glob("*-yosys-synthesis/reports/stat.json"))
    if len(stats) != 1:
        raise RuntimeError("missing or ambiguous Yosys area report")
    area = json.loads(stats[0].read_text())["modules"]["\\top_riscv_ascon"]["area"]
    metrics = json.loads((reports / "final/metrics.json").read_text())
    if not math.isclose(area, metrics["design__instance__area"], abs_tol=.0001):
        raise RuntimeError("LibreLane and Yosys area reports disagree")
    result = {"platform": "asic", "mode": mode, "top": "top_riscv_ascon",
              "pdk": "sky130A", "scl": "sky130_fd_sc_hd", "clock_mhz": 24,
              "area_um2": area, "kGE": area / (1000 * NAND2_UM2),
              "source_sha256": hashes}
    (work / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"ASIC {mode}: {area:,.4f} µm² / {result['kGE']:.4f} kGE")
    print(stats[0])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("fpga", "asic"))
    parser.add_argument("--work", type=Path, required=True,
                        help="fresh output directory, preferably under the package's build/")
    parser.add_argument("--source", type=Path,
                        help="optional regenerated extracted source directory")
    parser.add_argument("--mode", choices=("normal", "area", "stock", "small-xor"))
    parser.add_argument("--pdk-root", type=Path,
                        default=Path(os.environ["PDK_ROOT"]) if "PDK_ROOT" in os.environ else None)
    parser.add_argument("--launcher", type=Path,
                        default=Path(os.environ["LIBRELANE_ENTER"]) if "LIBRELANE_ENTER" in os.environ else None)
    args = parser.parse_args()
    mode = args.mode or ("normal" if args.platform == "fpga" else "small-xor")
    if args.platform == "fpga" and mode not in ("normal", "area"):
        parser.error("FPGA mode must be normal or area")
    if args.platform == "asic" and mode not in ("stock", "small-xor"):
        parser.error("ASIC mode must be stock or small-xor")
    if args.platform == "asic" and args.pdk_root is None:
        parser.error("ASIC build requires --pdk-root or PDK_ROOT")
    work = args.work.resolve()
    if work.exists():
        parser.error(f"choose a fresh output directory: {work}")
    work.mkdir(parents=True)
    if args.source:
        source = args.source.expanduser().resolve()
    else:
        generated_work = work / "regenerated"
        command = [sys.executable, str(PACKAGE / "scripts/regenerate_soc.py"),
                   "--platform", args.platform, "--work", str(generated_work)]
        with (work / "regenerate.log").open("w") as log:
            result = subprocess.run(command, cwd=PACKAGE, stdout=log,
                                    stderr=subprocess.STDOUT)
        if result.returncode:
            raise RuntimeError(f"SoC source generation failed; see {work / 'regenerate.log'}")
        source = generated_work / args.platform
    staged, hashes = snapshot(work, source, args.platform)
    if args.platform == "fpga":
        fpga(work, staged, mode, hashes)
    else:
        asic(work, staged, mode, hashes, args.pdk_root.resolve(), args.launcher)


if __name__ == "__main__":
    main()
