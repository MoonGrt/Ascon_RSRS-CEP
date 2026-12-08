#!/usr/bin/env python3
"""Rebuild and measure the RSRS_CEP bare core and RISC-V SoC with small-xor."""

import argparse
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from build_soc import NAND2_UM2, PACKAGE, asic, run, sha256, snapshot


MODE = "small-xor"
CORE = PACKAGE / "asic/rtl/verilog/ascon/ascon_rsrs_cep.sv"
COMPONENT = PACKAGE / "asic/rtl/verilog/ascon/component.sv"
CONFIG_DIR = PACKAGE / "asic/configs"
LOCAL_TOOLS = PACKAGE.parents[1] / "tools"
LOCAL_LIBRELANE = PACKAGE.parents[3] / "OpenSource-ASIC/LibreLane3"


def choose_path(explicit: Path | None, environment: str, fallback: Path) -> Path | None:
    selected = explicit or (Path(os.environ[environment]) if environment in os.environ else None)
    if selected is None and fallback.exists():
        selected = fallback
    return selected.expanduser().resolve() if selected is not None else None


def input_hashes() -> dict[str, str]:
    paths = [
        *sorted((PACKAGE / "asic/rtl/spinal").glob("*.scala")),
        *sorted((PACKAGE / "scripts/spinal").rglob("*.scala")),
        *sorted((PACKAGE / "scripts/spinal").rglob("*.sbt")),
        PACKAGE / "scripts/spinal/generate.sh",
        PACKAGE / "scripts/spinal/project/build.properties",
        PACKAGE / "scripts/extract_soc.py",
        PACKAGE / "scripts/regenerate_soc.py",
        PACKAGE / "scripts/build_soc.py",
        PACKAGE / "scripts/build_asic_area.py",
        PACKAGE / "asic/rtl/verilog/top.sv",
        PACKAGE / "asic/rtl/verilog/lbus.sv",
        CORE, COMPONENT,
        CONFIG_DIR / "small-xor.json",
        CONFIG_DIR / "no_synth.cells",
        *(PACKAGE / f"firmware/prebuilt/ascon{lane}.mem" for lane in range(4)),
    ]
    return {str(path.relative_to(PACKAGE)): sha256(path) for path in paths}


def stat_area(work: Path, top: str) -> tuple[float, int, Path]:
    reports = work / "runs/synthesis"
    found = list(reports.glob("*-yosys-synthesis/reports/stat.json"))
    if len(found) != 1:
        raise RuntimeError(f"Expected one Yosys stat.json under {reports}, found {len(found)}")
    module = json.loads(found[0].read_text())["modules"][f"\\{top}"]
    area = float(module["area"])
    metrics = json.loads((reports / "final/metrics.json").read_text())
    if not math.isclose(area, float(metrics["design__instance__area"]), abs_tol=0.0001):
        raise RuntimeError(f"Yosys and LibreLane area disagree for {top}")
    return area, int(module["num_cells"]), found[0]


def build_bare(work: Path, pdk_root: Path, launcher: Path | None) -> dict:
    source = work / "source"
    source.mkdir(parents=True)
    for path in (CORE, COMPONENT):
        shutil.copy2(path, source / path.name)
    config = json.loads((CONFIG_DIR / "small-xor.json").read_text())
    config.update({
        "DESIGN_NAME": "ascon",
        "VERILOG_FILES": [str(source / "component.sv"), str(source / "ascon_rsrs_cep.sv")],
        "CLOCK_PORT": "clk",
        "SYNTH_EXCLUDED_CELL_FILE": str(CONFIG_DIR / "no_synth.cells"),
    })
    config_path = work / "config.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n")
    scratch = work / "scratch"
    scratch.mkdir()
    command = ["env", f"TMPDIR={scratch}", "librelane", "--pdk-root", str(pdk_root),
               "--pdk", "sky130A", "--scl", "sky130_fd_sc_hd", "--flow", "classic",
               "--from", "Yosys.JsonHeader", "--to", "Checker.YosysSynthChecks",
               "--run-tag", "synthesis", "--hide-progress-bar", str(config_path)]
    if launcher is not None:
        command = [str(launcher), "--", shlex.join(command)]
    run(command, work)
    area, cells, stat = stat_area(work, "ascon")
    result = {"top": "ascon", "mode": MODE, "area_um2": area,
              "kGE": area / (1000 * NAND2_UM2), "cells": cells,
              "source_sha256": {path.name: sha256(source / path.name)
                                for path in (CORE, COMPONENT)},
              "stat_report": str(stat)}
    (work / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def version_line(path: Path, pattern: str) -> str | None:
    match = re.search(pattern, path.read_text(errors="replace"), re.MULTILINE)
    return match.group(0).strip() if match else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="fresh directory under build/")
    parser.add_argument("--pdk-root", type=Path, help="directory containing sky130A")
    parser.add_argument("--launcher", type=Path, help="LibreLane environment launcher")
    parser.add_argument("--sbt-bin", type=Path, help="sbt executable for Spinal regeneration")
    parser.add_argument("--java-home", type=Path, help="Java 8 home for Spinal regeneration")
    parser.add_argument("--expect-bare-um2", type=float, help="optional exact-area regression check")
    parser.add_argument("--expect-soc-um2", type=float, help="optional exact-area regression check")
    args = parser.parse_args()

    work = args.work.expanduser().resolve()
    if work.exists():
        parser.error(f"choose a fresh output directory: {work}")
    if not work.is_relative_to((PACKAGE / "build").resolve()):
        parser.error("--work must be under build/")
    pdk_root = choose_path(args.pdk_root, "PDK_ROOT", LOCAL_LIBRELANE / "pdk")
    launcher = choose_path(args.launcher, "LIBRELANE_ENTER", LOCAL_LIBRELANE / "enter.sh")
    sbt = choose_path(args.sbt_bin, "SBT_BIN", LOCAL_TOOLS / "sbt/bin/sbt")
    java_home = choose_path(args.java_home, "JAVA_HOME", LOCAL_TOOLS / "java")
    if pdk_root is None or not (pdk_root / "sky130A").is_dir():
        parser.error("SKY130 PDK not found; pass --pdk-root")
    if launcher is None and shutil.which("librelane") is None:
        parser.error("LibreLane not found; pass --launcher")
    if sbt is None or not sbt.is_file():
        parser.error("sbt not found; pass --sbt-bin")
    if java_home is None or not (java_home / "bin/java").is_file():
        parser.error("Java not found; pass --java-home")
    liberty = pdk_root / "sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
    if not liberty.is_file():
        parser.error(f"missing SKY130 HD Liberty file: {liberty}")
    liberty_text = liberty.read_text()
    nand2 = re.search(r'cell\s*\("sky130_fd_sc_hd__nand2_1"\).*?\barea\s*:\s*([\d.]+)',
                      liberty_text, re.DOTALL)
    if nand2 is None or not math.isclose(float(nand2[1]), NAND2_UM2, abs_tol=1e-6):
        parser.error("SKY130 HD NAND2 area differs from the expected 3.7536 µm²")

    work.mkdir(parents=True)
    before = input_hashes()
    (work / "input-sha256.json").write_text(json.dumps(before, indent=2) + "\n")
    bare_work = work / "bare"
    bare_work.mkdir()
    bare = build_bare(bare_work, pdk_root, launcher)

    regenerated = work / "regenerated"
    command = [sys.executable, str(PACKAGE / "scripts/regenerate_soc.py"),
               "--platform", "asic", "--work", str(regenerated)]
    (work / "regenerate-command.json").write_text(json.dumps(command, indent=2) + "\n")
    environment = os.environ.copy()
    environment.update({"SBT_BIN": str(sbt), "JAVA_HOME": str(java_home)})
    with (work / "regenerate.log").open("w") as log:
        result = subprocess.run(command, cwd=PACKAGE, env=environment, stdout=log,
                                stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"SoC regeneration failed; see {work / 'regenerate.log'}")
    generated_core = regenerated / "asic/ascon_rsrs_cep.sv"
    if sha256(generated_core) != bare["source_sha256"]["ascon_rsrs_cep.sv"]:
        raise RuntimeError("Bare and regenerated SoC use different RSRS_CEP RTL")

    soc_work = work / "soc"
    soc_work.mkdir()
    staged, hashes = snapshot(soc_work, regenerated / "asic", "asic")
    if hashes["ascon_rsrs_cep.sv"] != bare["source_sha256"]["ascon_rsrs_cep.sv"]:
        raise RuntimeError("Bare and SoC source snapshots differ")
    if hashes["component.sv"] != bare["source_sha256"]["component.sv"]:
        raise RuntimeError("Bare and SoC component snapshots differ")
    asic(soc_work, staged, MODE, hashes, pdk_root, launcher)
    soc = json.loads((soc_work / "summary.json").read_text())
    soc_area, soc_cells, soc_stat = stat_area(soc_work, "top_riscv_ascon")
    if not math.isclose(soc_area, soc["area_um2"], abs_tol=0.0001):
        raise RuntimeError("SoC reports disagree")
    if input_hashes() != before:
        raise RuntimeError("ASIC source or synthesis inputs changed during the run")
    if args.expect_bare_um2 is not None and not math.isclose(
            bare["area_um2"], args.expect_bare_um2, abs_tol=0.0001):
        raise RuntimeError("Bare area differs from --expect-bare-um2")
    if args.expect_soc_um2 is not None and not math.isclose(
            soc_area, args.expect_soc_um2, abs_tol=0.0001):
        raise RuntimeError("SoC area differs from --expect-soc-um2")

    yosys_log = next((soc_work / "runs/synthesis").glob("*-yosys-synthesis/yosys-synthesis.log"))
    version_command = ([str(launcher), "--", "librelane --version"] if launcher else
                       ["librelane", "--version"])
    try:
        version_probe = subprocess.run(version_command, cwd=work, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       timeout=60, check=False)
        version_output = version_probe.stdout
    except (OSError, subprocess.TimeoutExpired) as error:
        version_output = f"version probe failed: {error}\n"
    (work / "librelane-version.log").write_text(version_output)
    result = {
        "mapping": {"pdk": "sky130A", "scl": "sky130_fd_sc_hd", "mode": MODE,
                    "clock_period_ns": 1000 / 24, "area_stage": "mapped synthesis, before placement/CTS",
                    "hclk_timing_constrained": False, "nand2_um2": NAND2_UM2,
                    "pdk_root": str(pdk_root), "pdk_sky130A_realpath": str((pdk_root / "sky130A").resolve()),
                    "liberty": str(liberty.resolve()), "liberty_sha256": sha256(liberty),
                    "excluded_cells_sha256": before["asic/configs/no_synth.cells"]},
        "tools": {"python": sys.version.split()[0],
                  "sbt_java": version_line(regenerated / "spinal-asic.log", r"^\[info\] welcome to sbt.*$"),
                  "yosys": version_line(yosys_log, r"^ Yosys .*"),
                  "librelane": version_line(work / "librelane-version.log", r"^LibreLane v.*$"),
                  "librelane_launcher": str(launcher) if launcher else None},
        "bare": bare,
        "soc": {**soc, "cells": soc_cells, "stat_report": str(soc_stat)},
        "source_input_sha256": before,
        "regeneration_summary": str(regenerated / "summary.json"),
    }
    (work / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"RSRS_CEP bare: {bare['area_um2']:,.4f} µm² / {bare['kGE']:.4f} kGE")
    print(f"RISC-V + RSRS_CEP: {soc_area:,.4f} µm² / {soc['kGE']:.4f} kGE")
    print(work / "summary.json")


if __name__ == "__main__":
    main()
