#!/usr/bin/env python3
"""Freeze and synthesize five ASCON2 cores and SoCs with LibreLane.

Up to five jobs run concurrently. A finished slot immediately takes the next
queued job. Each LibreLane invocation has its own --jobs 6 limit.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time


ROOT = Path(__file__).resolve().parents[1]
INSTALL = Path(os.environ.get("LIBRELANE_INSTALL", "/__set_LIBRELANE_INSTALL__"))
PDK_ROOT = INSTALL / "pdk"
RTL = ROOT / "rtl/verilog/ascon"
VARIANTS = ("baseline", "simple_noise", "simple_stall", "rsrs", "rsrs_cep")
TARGETS = ("bare", "soc")
UM2_PER_KGE = 3753.6
SMALL_XOR = ROOT / "rtl/config"
LOCK = threading.Lock()
ASIC_RF_READ = """  wire [31:0] asic_rf_sel0, asic_rf_sel1;
  for (genvar r = 0; r < 32; r = r + 1) begin : g_asic_rf_select
    localparam [4:0] INDEX = r;
    assign asic_rf_sel0[r] = decode_RegFilePlugin_regFileReadAddress1 == INDEX;
    assign asic_rf_sel1[r] = decode_RegFilePlugin_regFileReadAddress2 == INDEX;
  end
  for (genvar b = 0; b < 32; b = b + 1) begin : g_asic_rf_read
    wire [31:0] terms0, terms1;
    for (genvar r = 0; r < 32; r = r + 1) begin : g_word
      assign terms0[r] = asic_rf_sel0[r] & RegFilePlugin_regFile[r][b];
      assign terms1[r] = asic_rf_sel1[r] & RegFilePlugin_regFile[r][b];
    end
    assign RegFilePlugin_regFile_spinal_port0[b] = |terms0;
    assign RegFilePlugin_regFile_spinal_port1[b] = |terms1;
  end
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path: Path, value: object) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def patch_asic_soc_regfile(source: Path) -> None:
    """Add an ASIC-only one-hot read network to the generated CPU register file."""
    old = (
        "  assign RegFilePlugin_regFile_spinal_port0 = "
        "RegFilePlugin_regFile[decode_RegFilePlugin_regFileReadAddress1];\n"
        "  assign RegFilePlugin_regFile_spinal_port1 = "
        "RegFilePlugin_regFile[decode_RegFilePlugin_regFileReadAddress2];"
    )
    text = source.read_text()
    if text.count(old) != 1:
        raise ValueError("generated SoC register-file read ports changed")
    replacement = (
        "`ifdef ASCON_ASIC\n" + ASIC_RF_READ.rstrip("\n") +
        "\n`else\n" + old + "\n`endif"
    )
    source.write_text(text.replace(old, replacement))


def prepare(work: Path, variant: str, target: str, profile: str,
            soc_source: Path | None) -> dict:
    folder = work / variant / target
    source = folder / "source"
    source.mkdir(parents=True)
    files = []
    for original in (RTL / "component.sv", RTL / f"ascon_{variant}.sv"):
        dst = source / original.name
        shutil.copy2(original, dst)
        files.append(dst)
    if target == "soc":
        if soc_source is None:
            raise ValueError("SoC target requires --soc-source from build_soc.py")
        generated_soc = soc_source / "VexRiscvAscon.v"
        dst = source / generated_soc.name
        shutil.copy2(generated_soc, dst)
        patch_asic_soc_regfile(dst)
        files.append(dst)
    if variant == "rsrs_cep":
        # Only the frozen ASIC input receives this ideal FPGA-buffer substitute.
        buf = source / "bufg_asic.sv"
        buf.write_text("module BUFG(input wire I, output wire O);\n"
                       "  assign O = I;\nendmodule\n")
        files.append(buf)
    if profile == "small-xor":
        excluded = source / "no_synth.cells"
        shutil.copy2(SMALL_XOR / "no_synth.cells", excluded)
    top = "ascon" if target == "bare" else "VexRiscvAscon"
    clock = "clk" if target == "bare" else "io_clk"
    config = {
        "DESIGN_NAME": top,
        "VERILOG_FILES": [str(path.resolve()) for path in files],
        "CLOCK_PORT": clock,
        "CLOCK_PERIOD": 1000 / 24,
        "USE_SLANG": True,
        "SLANG_ARGUMENTS": ["--allow-use-before-declare"],
        "SYNTH_STRATEGY": "AREA 0",
    }
    config["VERILOG_DEFINES"] = ["ASCON_ASIC"]
    if profile == "small-xor":
        config["SYNTH_SIZING"] = True
        config["SYNTH_EXCLUDED_CELL_FILE"] = str(excluded.resolve())
    write_json(folder / "config.json", config)
    hashes = {path.name: sha(path) for path in files}
    if profile == "small-xor":
        hashes[excluded.name] = sha(excluded)
    write_json(folder / "source-sha256.json", hashes)
    result = {"variant": variant, "target": target, "top": top,
              "config": str(folder / "config.json"), "source_sha256": hashes}
    if target == "soc":
        result["upstream_soc_sha256"] = sha(generated_soc)
        result["asic_regfile_read_sha256"] = hashlib.sha256(ASIC_RF_READ.encode()).hexdigest()
    return result


def update_status(work: Path, campaign: dict, key: str, **changes: object) -> None:
    with LOCK:
        campaign["tasks"][key].update(changes)
        campaign["updated_at"] = now()
        write_json(work / "status.json", campaign)


def run_one(work: Path, state: dict, variant: str, target: str, jobs: int) -> dict:
    key = f"{variant}/{target}"
    folder = work / variant / target
    command = [
        "librelane", "--jobs", str(jobs),
        "--pdk-root", str(PDK_ROOT), "--pdk", "sky130A",
        "--scl", "sky130_fd_sc_hd", "--flow", "classic",
        "--from", "Yosys.JsonHeader", "--to", "Checker.YosysSynthChecks",
        "--run-tag", "synthesis", "--hide-progress-bar",
        str(folder / "config.json"),
    ]
    # enter.sh loads the pinned Nix environment; pass a shell-safe command.
    import shlex
    invocation = [str(INSTALL / "enter.sh"), "--", shlex.join(command)]
    write_json(folder / "command.json", invocation)
    update_status(work, state, key, state="running", started_at=now())
    print(f"START {key}", flush=True)
    started = time.monotonic()
    try:
        with (folder / "run.log").open("w") as log:
            completed = subprocess.run(invocation, cwd=folder, stdout=log,
                                       stderr=subprocess.STDOUT, check=False)
        if completed.returncode:
            raise RuntimeError(f"LibreLane exited {completed.returncode}; see {folder / 'run.log'}")
        metric_path = folder / "runs/synthesis/final/metrics.json"
        metrics = json.loads(metric_path.read_text())
        area = float(metrics["design__instance__area"])
        if area <= 0:
            raise ValueError(f"invalid area {area}")
        result = {"variant": variant, "target": target, "area_um2": area,
                  "kge": area / UM2_PER_KGE,
                  "seconds": round(time.monotonic() - started, 2),
                  "metrics": str(metric_path),
                  "source_sha256": state["tasks"][key]["source_sha256"]}
        write_json(folder / "result.json", result)
        update_status(work, state, key, state="complete", ended_at=now(),
                      area_um2=area, kge=result["kge"], seconds=result["seconds"])
        print(f"DONE {key}: {area:,.1f} µm² / {result['kge']:.3f} kGE", flush=True)
        return result
    except Exception as error:
        update_status(work, state, key, state="failed", ended_at=now(), error=str(error))
        print(f"FAILED {key}: {error}", flush=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--jobs-per-run", type=int, default=6)
    parser.add_argument("--profile", choices=("stock", "small-xor"), default="stock")
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    parser.add_argument("--targets", nargs="+", choices=TARGETS, default=list(TARGETS))
    parser.add_argument("--soc-source", type=Path,
                        help="fresh extracted ASIC directory from build_soc.py")
    args = parser.parse_args()
    work = args.work.resolve()
    if args.workers != 5 or args.jobs_per_run != 6:
        parser.error("this campaign requires exactly five workers and six jobs per run")
    if not (INSTALL / "enter.sh").is_file() or not (PDK_ROOT / "sky130A").is_dir():
        parser.error("set LIBRELANE_INSTALL to the LibreLane installation with enter.sh and pdk/sky130A")
    soc_source = args.soc_source.expanduser().resolve() if args.soc_source else None
    if "soc" in args.targets:
        if soc_source is None:
            parser.error("SoC target requires --soc-source from build_soc.py")
        generated_soc = soc_source / "VexRiscvAscon.v"
        expected = json.loads((ROOT / "manifest.json").read_text())["expected"]["spinal_extracted_sha256"]
        if not generated_soc.is_file() or sha(generated_soc) != expected:
            parser.error(f"generated SoC netlist differs from area manifest: {generated_soc}")
    if args.profile == "small-xor" and not (SMALL_XOR / "no_synth.cells").is_file():
        parser.error("small-xor excluded-cell list is missing")
    work.mkdir(parents=True, exist_ok=True)
    if (work / "status.json").exists():
        parser.error("choose a fresh work directory")
    state = {"created_at": now(), "updated_at": now(), "technology": "sky130A/sky130_fd_sc_hd",
             "clock_mhz": 24, "workers": args.workers, "jobs_per_run": args.jobs_per_run,
             "profile": args.profile,
             "scope": "Yosys mapped logic area; no placement, routing, or timing signoff",
             "soc_boundary": "VexRiscvAscon with external TCM/host and external io_clk/io_hclk; no FPGA PLL",
             "soc_source": str(soc_source) if soc_source else None,
             "tasks": {}}
    tasks = [(variant, target) for variant in args.variants for target in args.targets]
    # Freeze the selected inputs before starting the first worker.
    for variant, target in tasks:
        task = prepare(work, variant, target, args.profile, soc_source)
        state["tasks"][f"{variant}/{target}"] = {**task, "state": "pending"}
    write_json(work / "status.json", state)
    print(f"PREPARED {len(tasks)} jobs; {args.workers} slots x {args.jobs_per_run} threads", flush=True)
    results = []
    failed = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_one, work, state, variant, target,
                               args.jobs_per_run): (variant, target)
                   for variant, target in tasks}
        for future in as_completed(futures):
            variant, target = futures[future]
            try:
                results.append(future.result())
            except Exception as error:
                failed.append(f"{variant}/{target}")
                print(f"WORKER_FAILED {variant}/{target}: {error}", flush=True)
    write_json(work / "summary.json", {"results": results, "failed": failed,
                                        "finished_at": now()})
    if failed:
        raise SystemExit(f"Failed jobs: {', '.join(failed)}")
    print("CAMPAIGN_COMPLETE", flush=True)


if __name__ == "__main__":
    main()
