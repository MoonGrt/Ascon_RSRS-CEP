#!/usr/bin/env python3
"""Measure five cores bare and in a freshly generated RISC-V SoC."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
RTL = ROOT / "rtl"
CORE_DIR = RTL / "verilog/ascon"
COMPONENT = CORE_DIR / "component.sv"
VARIANTS = ("baseline", "simple_noise", "simple_stall", "rsrs", "rsrs_cep")
CLOCK_FILES = {
    "clk_wiz_24_to_240.v": RTL / "clock/clk_wiz_24_to_240.v",
    "clk_wiz_24_to_240_clk_wiz.v": RTL / "clock/clk_wiz_24_to_240_clk_wiz.v",
}
XDC = RTL / "config/clock.xdc"
VIVADO = Path("/opt/Xilinx/2025.2/Vivado/bin/vivado")


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            value.update(block)
    return value.hexdigest()


def count(report: str, name: str) -> int:
    match = re.search(r"(?m)^\s*\|\s*" + re.escape(name)
                      + r"\*?\s*\|\s*([\d,]+)\s*\|", report)
    return int(match.group(1).replace(",", "")) if match else 0


def stage(work: Path, variants: list[str], targets: list[str],
          soc_source: Path | None) -> dict:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    for name, path in {**CLOCK_FILES, "component.sv": COMPONENT,
                       "clock.xdc": XDC}.items():
        if digest(path) != manifest["files"][str(path.relative_to(ROOT))]:
            raise RuntimeError(f"archived source changed: {name}")
    soc_files = {}
    if "soc" in targets:
        if soc_source is None:
            raise ValueError("SoC target requires --soc-source from build_soc.py")
        soc_files = {
            "VexRiscvAscon.v": soc_source / "VexRiscvAscon.v",
            "top_riscv_ascon.sv": soc_source / "top_riscv_ascon.sv",
            **CLOCK_FILES,
        }
        for name, expected_key in (("VexRiscvAscon.v", "spinal_extracted_sha256"),
                                   ("top_riscv_ascon.sv", "spinal_fpga_top_sha256")):
            if digest(soc_files[name]) != manifest["expected"][expected_key]:
                raise RuntimeError(f"generated SoC source changed: {name}")
    input_hashes = {"component.sv": digest(COMPONENT),
                    "extracted_soc": {name: digest(path) for name, path in soc_files.items()}}
    for variant in variants:
        core = CORE_DIR / f"ascon_{variant}.sv"
        if not core.is_file():
            raise FileNotFoundError(core)
        if digest(core) != manifest["files"][str(core.relative_to(ROOT))]:
            raise RuntimeError(f"archived source changed: {core.name}")
        input_hashes[f"ascon_{variant}.sv"] = digest(core)
        for target in targets:
            source = work / variant / target / "source"
            source.mkdir(parents=True)
            shutil.copy2(core, source / "ascon_rsrs_cep.sv")
            shutil.copy2(COMPONENT, source / "component.sv")
            if target == "soc":
                for name, path in soc_files.items():
                    shutil.copy2(path, source / name)
                shutil.copy2(XDC, source / "clock.xdc")
    (work / "input-hashes.json").write_text(json.dumps(input_hashes, indent=2) + "\n")
    return input_hashes


def utilization(report: Path) -> dict:
    text = report.read_text()
    if "Slice LUTs" not in text or "Register as Flip Flop" not in text:
        raise RuntimeError(f"missing LUT/FF rows in {report}")
    lut = count(text, "Slice LUTs")
    ff = count(text, "Register as Flip Flop")
    if lut <= 0 or ff <= 0:
        raise RuntimeError(f"zero or unparsed LUT/FF in {report}: {lut}/{ff}")
    return {"LUT": lut, "FF": ff,
            "RAMB36": count(text, "RAMB36/FIFO"),
            "RAMB18": count(text, "RAMB18"),
            "DSP": count(text, "DSPs"),
            "equivalent_area": lut / 4 + ff / 8}


def synthesize(work: Path, variant: str, target: str, vivado: Path, threads: int) -> dict:
    directory = work / variant / target
    command = [str(vivado), "-mode", "batch", "-nojournal", "-nolog",
               "-source", str(HERE / "route.tcl"), "-tclargs", target,
               str(directory / "source"), str(directory)]
    (directory / "command.json").write_text(json.dumps(command, indent=2) + "\n")
    env = dict(os.environ, ASCON2_VIVADO_THREADS=str(threads))
    with (directory / "vivado.log").open("w") as log:
        result = subprocess.run(command, cwd=directory, stdout=log,
                                stderr=subprocess.STDOUT, env=env)
    if result.returncode:
        raise RuntimeError(f"Vivado failed for {variant}/{target}: {directory / 'vivado.log'}")
    if "ASCON2_AREA_DONE" not in (directory / "vivado.log").read_text(errors="replace"):
        raise RuntimeError(f"no completion marker for {variant}/{target}")
    metrics = {"variant": variant, "target": target, "top": "ascon" if target == "bare" else "top_riscv_ascon",
               "part": "xc7k160tfbg676-1", "clock_mhz": 24, "hclk_mhz": 240,
               "stage": "postroute", "synthesis": utilization(directory / "utilization-synth.rpt"),
               "route": utilization(directory / "utilization-route.rpt"),
               "source_sha256": digest(directory / "source/ascon_rsrs_cep.sv"),
               "component_sha256": digest(directory / "source/component.sv")}
    (directory / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print(f"{variant:13s} {target:4s}: route {metrics['route']['LUT']:,} LUT, "
          f"{metrics['route']['FF']:,} FF, area {metrics['route']['equivalent_area']:.3f}", flush=True)
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="fresh directory below build/")
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    parser.add_argument("--targets", nargs="+", choices=("bare", "soc"), default=["bare", "soc"])
    parser.add_argument("--soc-source", type=Path,
                        help="fresh extracted FPGA directory from build_soc.py")
    parser.add_argument("--run", action="store_true", help="invoke Vivado; otherwise only stage sources")
    parser.add_argument("--jobs", type=int, default=1, help="concurrent Vivado runs, default 1")
    parser.add_argument("--threads", type=int, default=24, help="Vivado threads per run, default 24")
    args = parser.parse_args()
    work = args.work.expanduser().resolve()
    if work.exists():
        parser.error("choose a fresh --work directory")
    if args.jobs < 1 or args.threads < 1 or args.jobs * args.threads > 48:
        parser.error("jobs and threads must be positive, with jobs*threads <= 48")
    work.mkdir(parents=True)
    hashes = stage(work, args.variants, args.targets,
                   args.soc_source.expanduser().resolve() if args.soc_source else None)
    (work / "run-config.json").write_text(json.dumps({
        "variants": args.variants, "targets": args.targets, "run": args.run,
        "vivado": str(VIVADO), "jobs": args.jobs, "threads": args.threads,
        "template": str(RTL), "input_hashes": hashes,
    }, indent=2) + "\n")
    if not args.run:
        print(f"Prepared {work}; Vivado was not invoked. Pass --run with a NEW --work when ready.")
        return
    vivado = Path(os.environ.get("VIVADO", str(VIVADO)))
    if not vivado.is_file():
        raise FileNotFoundError(vivado)
    tasks = [(work, variant, target, vivado, args.threads)
             for variant in args.variants for target in args.targets]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda task: synthesize(*task), tasks))
    (work / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    print(work / "summary.json")


if __name__ == "__main__":
    main()
