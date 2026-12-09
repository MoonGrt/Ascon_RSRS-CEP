#!/usr/bin/env python3
"""Reproduce and check the archived 20 FPGA/ASIC area measurements."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


ARCHIVE = Path(__file__).resolve().parents[1]
DESIGNS = ("baseline", "simple_noise", "simple_stall", "rsrs", "rsrs_cep")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_archive(manifest: dict) -> None:
    for relative, expected in manifest["files"].items():
        path = ARCHIVE / relative
        if not path.is_file() or digest(path) != expected:
            raise RuntimeError(f"archive file missing or changed: {relative}")


def run(command: list[str], environment: dict[str, str]) -> None:
    print("RUN", " ".join(command), flush=True)
    subprocess.run(command, check=True, env=environment)


def check_results(work: Path, manifest: dict, flow: str) -> dict:
    expected = {row["variant"]: row for row in manifest["expected"]["rows"]}
    checks: dict[str, dict] = {}
    if flow in ("all", "asic"):
        summary = json.loads((work / "asic/summary.json").read_text())
        if summary["failed"] or len(summary["results"]) != 10:
            raise RuntimeError("ASIC run did not complete all 10 tasks")
        for actual in summary["results"]:
            variant, target = actual["variant"], actual["target"]
            expected_area = expected[variant][f"asic_{target}"]["um2"]
            source = ARCHIVE / f"rtl/verilog/ascon/ascon_{variant}.sv"
            if actual["source_sha256"][source.name] != digest(source):
                raise RuntimeError(f"ASIC source hash mismatch: {variant}/{target}")
            passed = abs(actual["area_um2"] - expected_area) < 0.0001
            checks[f"asic/{variant}/{target}"] = {
                "match": passed, "area_um2": actual["area_um2"],
                "expected_um2": expected_area,
            }
    if flow in ("all", "fpga"):
        summary = json.loads((work / "fpga/summary.json").read_text())
        if len(summary) != 10:
            raise RuntimeError("FPGA run did not complete all 10 tasks")
        for actual in summary:
            variant, target = actual["variant"], actual["target"]
            expected_route = expected[variant][f"fpga_{target}"]
            source = ARCHIVE / f"rtl/verilog/ascon/ascon_{variant}.sv"
            if actual["source_sha256"] != digest(source):
                raise RuntimeError(f"FPGA source hash mismatch: {variant}/{target}")
            passed = all(actual["route"][name] == expected_route[name]
                         for name in ("LUT", "FF", "RAMB36", "RAMB18", "DSP"))
            checks[f"fpga/{variant}/{target}"] = {
                "match": passed, "route": actual["route"],
                "expected_route": expected_route,
            }
    if len(checks) != (20 if flow == "all" else 10):
        raise RuntimeError("wrong number of area results")
    result = {"flow": flow, "checked": len(checks),
              "all_match": all(item["match"] for item in checks.values()),
              "checks": checks}
    (work / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    if not result["all_match"]:
        failures = [name for name, item in checks.items() if not item["match"]]
        raise RuntimeError(f"area result changed: {', '.join(failures)}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True,
                        help="fresh output directory, preferably under build/")
    parser.add_argument("--flow", choices=("all", "fpga", "asic"), default="all")
    parser.add_argument("--rebuild-soc", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--vivado", type=Path,
                        default=Path(os.environ.get("VIVADO", "/opt/Xilinx/2025.2/Vivado/bin/vivado")))
    parser.add_argument("--librelane-install", type=Path,
                        default=Path(os.environ["LIBRELANE_INSTALL"])
                        if "LIBRELANE_INSTALL" in os.environ else None)
    args = parser.parse_args()
    work = args.work.expanduser().resolve()
    if work.exists():
        parser.error("choose a fresh --work directory")
    if args.flow in ("all", "asic") and args.librelane_install is None:
        parser.error("pass --librelane-install for the ASIC flow")
    manifest = json.loads((ARCHIVE / "manifest.json").read_text())
    if tuple(manifest["variants"]) != DESIGNS:
        parser.error("archive variant list changed")
    check_archive(manifest)
    environment = os.environ.copy()
    environment["VIVADO"] = str(args.vivado.expanduser().resolve())
    if args.librelane_install is not None:
        environment["LIBRELANE_INSTALL"] = str(args.librelane_install.expanduser().resolve())
    work.mkdir(parents=True)
    try:
        run([sys.executable, str(ARCHIVE / "scripts/build_soc.py"),
             "--work", str(work / "soc-regenerated"), "--platform",
             "both" if args.flow == "all" else args.flow,
             "--verify-expected"], environment)
        if args.flow in ("all", "asic"):
            run([sys.executable, str(ARCHIVE / "scripts/asic_area.py"),
                 "--work", str(work / "asic"), "--profile", "small-xor",
                 "--variants", *DESIGNS, "--targets", "bare", "soc",
                 "--workers", "5", "--jobs-per-run", "6",
                 "--soc-source", str(work / "soc-regenerated/asic")], environment)
        if args.flow in ("all", "fpga"):
            run([sys.executable, str(ARCHIVE / "scripts/fpga_area.py"),
                 "--work", str(work / "fpga"), "--variants", *DESIGNS,
                 "--targets", "bare", "soc", "--run", "--jobs", "2",
                 "--threads", "24", "--soc-source",
                 str(work / "soc-regenerated/fpga")], environment)
        result = check_results(work, manifest, args.flow)
    except Exception:
        print(f"FAIL: inspect {work}", file=sys.stderr)
        raise
    print(f"REPRODUCED {result['checked']}/{result['checked']} area results: {work / 'result.json'}")


if __name__ == "__main__":
    main()
