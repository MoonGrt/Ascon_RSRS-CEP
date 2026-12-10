#!/usr/bin/env python3
"""Route, SDF-simulate and package post-route ASCON power traces.

All generated files stay in --work. Five standalone cores share this runner.
The main H5 /traces dataset contains OpenROAD per-cycle dynamic power.
The /switching_w dataset contains routed-load switching only.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

import h5py
import numpy as np

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parents[1]
VARIANTS = ("baseline", "simple_noise", "simple_stall", "rsrs", "rsrs_cep")
FIELDS = ("key", "nonce", "ad", "pt", "ct", "tag")
PERIOD_PS = 41660


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save_json(path: Path, obj: object) -> None:
    path.write_text(json.dumps(obj, indent=2) + "\n")


def run(command: list[str], log: Path, cwd: Path | None = None,
        env: dict[str, str] | None = None) -> None:
    with log.open("w") as stream:
        result = subprocess.run(command, cwd=cwd, env=env, stdout=stream,
                                stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"Command exited {result.returncode}: {shlex.join(command)}; see {log}")


def run_in_librelane(install: Path, command: list[str], log: Path) -> None:
    # The host's older Icarus does not support -ginterconnect. LibreLane pins
    # the newer toolchain used for the previous routed-SDF experiment.
    run([str(install / "enter.sh"), "--", shlex.join(command)], log)


def paths(final: Path, install: Path) -> dict[str, Path]:
    pdk = install / "pdk/sky130A/libs.ref/sky130_fd_sc_hd"
    return {
        "netlist": final / "nl/ascon.nl.v",
        "sdf": final / "sdf/nom_tt_025C_1v80/ascon__nom_tt_025C_1v80.sdf",
        "odb": final / "odb/ascon.odb",
        "spef": final / "spef/nom/ascon.nom.spef",
        "sdc": final / "sdc/ascon.sdc",
        "liberty": pdk / "lib/sky130_fd_sc_hd__tt_025C_1v80.lib",
        "cells": pdk / "verilog/sky130_fd_sc_hd.v",
        "primitives": pdk / "verilog/primitives.v",
    }


def find_openroad(install: Path, explicit: str | None) -> str:
    if explicit:
        return str(Path(explicit).resolve())
    executable = shutil.which("openroad")
    if executable:
        return executable
    probe = subprocess.run([str(install / "enter.sh"), "--", "which openroad"],
                           capture_output=True, text=True)
    if probe.returncode:
        raise RuntimeError("OpenROAD not found; pass --openroad")
    candidate = probe.stdout.strip().splitlines()[-1]
    if not Path(candidate).is_file():
        raise RuntimeError(f"OpenROAD path invalid: {candidate}")
    return candidate


def route_one(work: Path, variant: str, install: Path, jobs: int,
              core_util: int) -> Path:
    sys.path.insert(0, str(HERE.parent))
    from asic_area import prepare  # frozen-source config, same as area archive
    folder = work / variant / "bare"
    final = folder / "runs/postroute/final"
    expected = paths(final, install)
    source = folder / "source" / f"ascon_{variant}.sv"
    if final.is_dir() and all(expected[k].is_file() for k in ("netlist", "sdf", "odb", "spef", "sdc")):
        original = ARCHIVE / "rtl/verilog/ascon" / f"ascon_{variant}.sv"
        if source.is_file() and digest(source) == digest(original):
            print(f"ROUTE REUSE {variant}: {final}", flush=True)
            return final
        raise RuntimeError(f"{variant}: routed source differs from archive; choose a fresh --work")
    if folder.exists():
        raise RuntimeError(f"{variant}: partial route directory exists; choose a fresh --work")
    prepare(work, variant, "bare", "small-xor", None)
    config_path = folder / "config.json"
    config = json.loads(config_path.read_text())
    config["FP_CORE_UTIL"] = core_util
    config["PL_TARGET_DENSITY_PCT"] = core_util + 10
    save_json(config_path, config)
    cmd = ["librelane", "--jobs", str(jobs), "--pdk-root", str(install / "pdk"),
           "--pdk", "sky130A", "--scl", "sky130_fd_sc_hd", "--flow", "classic",
           "--from", "Yosys.JsonHeader", "--to", "KLayout.StreamOut",
           "--run-tag", "postroute", "--hide-progress-bar", str(folder / "config.json")]
    invocation = [str(install / "enter.sh"), "--", shlex.join(cmd)]
    save_json(folder / "route-command.json", invocation)
    environment = os.environ.copy()
    environment.pop("VERILATOR_ROOT", None)
    begun = time.monotonic()
    print(f"ROUTE START {variant}", flush=True)
    run(invocation, folder / "route.log", cwd=folder, env=environment)
    if not all(expected[k].is_file() for k in ("netlist", "sdf", "odb", "spef", "sdc")):
        raise RuntimeError(f"{variant}: route missing netlist/SDF/ODB/SPEF/SDC")
    save_json(folder / "route-status.json", {"variant": variant, "seconds": time.monotonic()-begun,
                                             "source_sha256": digest(source), "final": str(final)})
    print(f"ROUTE DONE {variant}: {time.monotonic()-begun:.1f}s", flush=True)
    return final


def vector_list(path: Path) -> list[dict[str, str]]:
    vectors = json.loads(path.read_text())
    if not isinstance(vectors, list) or not vectors:
        raise ValueError("vectors JSON must be a nonempty list")
    for vector in vectors:
        for field in FIELDS:
            value = vector[field]
            if len(value) != 32 or bytes.fromhex(value).hex() != value.lower():
                raise ValueError(f"{field} must be 16 bytes hex")
        if vector["key"].lower() != "00112233445566778899aabbccddeeff":
            raise ValueError("all new local vectors must use the repository's test key")
    return vectors


def prepare_model(work: Path, install: Path) -> Path:
    out = work / "sky130_hd_icarus.v"
    source = paths(work, install)["cells"]
    if not out.is_file():
        run([sys.executable, str(HERE / "sky130_icarus_model.py"), str(source), str(out)],
            work / "model.log")
    return out


def sdf_for_icarus(original: Path, output: Path) -> tuple[Path, dict]:
    """Preserve cell/wire delays while omitting passive antenna-diode load arcs.

    The Icarus SDF VPI cannot annotate these nonfunctional diode pins. It also
    requires a populated typical field for two scalar header values.
    """
    filtered = output / "ascon_nom_tt_sim.sdf"
    diode = re.compile(r"^\s*\(INTERCONNECT\s+\S+\s+ANTENNA_\d+\.DIODE\s")
    removed = original_arcs = adjusted = 0
    with original.open() as source, filtered.open("w") as dest:
        for line in source:
            if "(INTERCONNECT " in line:
                original_arcs += 1
            if diode.match(line):
                removed += 1
                continue
            if "(VOLTAGE " in line or "(TEMPERATURE " in line:
                replacement = re.sub(r"(\d+(?:\.\d+)?)::(\d+(?:\.\d+)?)",
                                     r"\1:\1:\2", line)
                adjusted += replacement != line
                line = replacement
            dest.write(line)
    if original_arcs < 1 or filtered.stat().st_size < 1000:
        raise RuntimeError(f"SDF interconnect arcs missing: {original}")
    return filtered, {"interconnect_original": original_arcs,
                      "passive_antenna_arcs_omitted": removed,
                      "interconnect_simulated": original_arcs - removed,
                      "header_typ_filled": adjusted}


def simulate_one(folder: Path, final: Path, index: int, vector: dict[str, str],
                 install: Path, model: Path, cep_half_ps: int,
                 strict_sdf: bool) -> dict:
    p = paths(final, install)
    out = folder / "activity" / f"trace-{index:04d}"
    out.mkdir(parents=True, exist_ok=True)
    sdf, sdf_audit = sdf_for_icarus(p["sdf"], out)
    (out / "vector.hex").write_text("".join(vector[k] for k in FIELDS) + "\n")
    image = folder / "activity/gate.vvp"
    if index == 0 or not image.is_file():
        flags = (["-DGATE_SEED_RSRS_CEP", "-I", str(HERE),
                  f"-Pstream_gate_tb.HCLK_HALF_PS={cep_half_ps}"]
                 if folder.parent.name == "rsrs_cep" else [])
        run_in_librelane(install, ["iverilog", "-g2012", "-ginterconnect", "-gspecify", "-Ttyp", *flags,
             "-s", "stream_gate_tb", "-o", str(image), str(p["primitives"]),
             str(model), str(p["netlist"]), str(HERE / "stream_gate_tb.sv")],
            folder / "activity/compile.log")
    vcd = out / "ascon.vcd"
    command = ["vvp", str(image), f"+VECTOR={out / 'vector.hex'}", f"+VCD={vcd}"]
    sdf_applied = True
    try:
        run_in_librelane(install, [*command, f"+SDF={sdf}"], out / "simulation.log")
    except RuntimeError:
        if folder.parent.name != "rsrs_cep" or strict_sdf:
            raise
        failed_log = (out / "simulation.log").read_text()
        if not re.search(r"FATAL:.*(?:mismatch|Timeout)", failed_log):
            raise
        # RSRS_CEP uses an unreset random scheduler and a generated 10x clock.
        # Its current routed SDF fails the reference vector even after a
        # simulation-only power-up seed. Preserve that failure as evidence and
        # provide a distinct zero-delay gate estimate for this variant.
        shutil.copy2(out / "simulation.log", out / "sdf-failed.log")
        if vcd.is_file():
            vcd.rename(out / "sdf-failed.vcd")
        run_in_librelane(install, command, out / "simulation.log")
        sdf_applied = False
    log = (out / "simulation.log").read_text()
    match = re.search(r"(?m)^PASS start_ps=(\d+) end_ps=(\d+) period_ps=(\d+) cycles=(\d+) outputs=2$", log)
    if not match or not vcd.is_file():
        raise RuntimeError(f"{out}: SDF gate simulation did not verify")
    if re.search(r"SDF ERROR|Unable to match ModPath|VPI error", log, flags=re.IGNORECASE):
        raise RuntimeError(f"{out}: SDF annotation failure")
    start, end, period, cycles = map(int, match.groups())
    expected_period = 20 * cep_half_ps if folder.parent.name == "rsrs_cep" else PERIOD_PS
    if period != expected_period or cycles < 1 or end <= start:
        raise RuntimeError(f"{out}: invalid cycle timing")
    meta = {"variant": folder.parent.name, "index": index, "vector": vector,
            "vcd": str(vcd), "vcd_sha256": digest(vcd), "start_ps": start,
            "end_ps": end, "period_ps": period, "cycles": cycles,
            "sdf_applied": sdf_applied,
            "sdf_sha256": digest(p["sdf"]), "sdf_sim_sha256": digest(sdf),
            "sdf_audit": sdf_audit, "netlist_sha256": digest(p["netlist"])}
    save_json(out / "manifest.json", meta)
    (out / "ascon.gtkw").write_text(
        f'[dumpfile] "{vcd}"\n[timestart] {max(0, start-period)}\n'
        '*-7.8 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 -1\n'
        '@28\nstream_gate_tb.dut.clk\nstream_gate_tb.dut.hclk\n'
        'stream_gate_tb.dut.en\nstream_gate_tb.dut.busy\n'
        'stream_gate_tb.dut.done\nstream_gate_tb.dut.ivalid\n'
        'stream_gate_tb.dut.iready\nstream_gate_tb.dut.ovalid\n')
    return meta


def estimate_one(meta: dict, final: Path, install: Path, openroad: str,
                 bin_ps: int, dynamic: bool) -> tuple[np.ndarray, np.ndarray | None]:
    out = Path(meta["vcd"]).parent
    p = paths(final, install)
    common = ["--layout-final", str(final), "--openroad", openroad,
              "--liberty", str(p["liberty"])]
    # Previous work: routed output-load capacitance from OpenROAD/SPEF and
    # 0.5*C*V^2 per binary gate-output transition in each VCD bin.
    switch = out / "switching"
    switch.mkdir(exist_ok=True)
    run([sys.executable, str(HERE / "switching.py"), "--manifest", str(out / "manifest.json"),
         *common, "--bin-ps", str(bin_ps), "--out", str(switch)], out / "switching.log")
    with np.load(switch / "switching_bins.npz") as data:
        switching = data["switching_w"].astype(np.float32)
    if not dynamic:
        return switching, None
    # OpenROAD VCD activity plus Liberty internal and switching power, one
    # active clock cycle per sample. This is far slower than switching bins.
    power = out / "cycle-power"
    run([sys.executable, str(HERE / "cycle_power.py"), "--vcd", meta["vcd"],
         "--start-ps", str(meta["start_ps"] + meta["period_ps"] // 2),
         "--period-ps", str(meta["period_ps"]), "--cycles", str(meta["cycles"]),
         *common, "--out", str(power)], out / "cycle-power.log")
    with (power / "power_cycles.csv").open() as f:
        rows = list(csv.DictReader(f))
    if len(rows) != meta["cycles"]:
        raise RuntimeError(f"{out}: wrong OpenROAD cycle count")
    series = np.array([float(row["dynamic_w"]) for row in rows], dtype=np.float32)
    if not np.isfinite(series).all() or (series < 0).any():
        raise RuntimeError(f"{out}: invalid OpenROAD dynamic power")
    shutil.rmtree(power / "clips")
    return switching, series


def pack_h5(folder: Path, metas: list[dict], estimates: list[tuple[np.ndarray, np.ndarray | None]],
            bin_ps: int, dynamic: bool) -> Path:
    dest = folder / "traces.h5"
    length = max(len(e[0]) for e in estimates)
    values = np.full((len(estimates), length), np.nan, dtype=np.float32)
    trace_length = np.zeros(len(estimates), dtype=np.int32)
    for i, (switching, _) in enumerate(estimates):
        values[i, :len(switching)] = switching
        trace_length[i] = len(switching)
    with h5py.File(dest, "w") as h:
        h.attrs.update(variant=folder.parent.name, technology="sky130A/sky130_fd_sc_hd",
                       corner="TT", voltage_v=1.8, temperature_c=25,
                       clock_period_ps=metas[0]["period_ps"], bin_ps=bin_ps,
                       trace_count=len(estimates),
                       source_sha256=digest(folder / "source" / f"ascon_{folder.parent.name}.sv"),
                       sdf_applied=all(m["sdf_applied"] for m in metas),
                       method="LibreLane routed ODB/SPEF + Icarus gate VCD + OpenROAD load/activity")
        h.create_dataset("switching_w", data=values, compression="lzf")
        h.create_dataset("lengths", data=trace_length)
        for field in FIELDS:
            h.create_dataset(field + "s", data=np.array(
                [list(bytes.fromhex(m["vector"][field])) for m in metas], dtype=np.uint8))
        h.create_dataset("busy_cycles", data=np.array([m["cycles"] for m in metas], dtype=np.int32))
        if dynamic:
            length = max(len(e[1]) for e in estimates)
            power = np.full((len(estimates), length), np.nan, dtype=np.float32)
            for i, (_, series) in enumerate(estimates):
                power[i, :len(series)] = series
            h.create_dataset("traces", data=power, compression="lzf")
            h.create_dataset("dynamic_lengths", data=np.array([len(e[1]) for e in estimates]))
            h["traces"].attrs["unit"] = "W; OpenROAD internal + switching, per cycle"
        else:
            h.create_dataset("traces", data=values, compression="lzf")
            h["traces"].attrs["unit"] = "W; routed-load switching only"
        h["switching_w"].attrs["unit"] = "W; 0.5*Cload*V^2 per binary edge"
    return dest


def merge_variants(work: Path, variants: list[str]) -> Path:
    """Copy per-variant H5s into one standalone H5, without external links."""
    dest = work / "all_designs.h5"
    with h5py.File(dest, "w") as combined:
        for variant in variants:
            source = work / variant / "bare/traces.h5"
            if not source.is_file():
                raise FileNotFoundError(source)
            with h5py.File(source, "r") as single:
                group = combined.create_group(variant)
                for key, value in single.attrs.items():
                    group.attrs[key] = value
                for key in single:
                    single.copy(key, group)
        combined.attrs["variants"] = json.dumps(variants)
    return dest


def trace_one(work: Path, variant: str, install: Path, openroad: str,
              vectors: list[dict[str, str]], bin_ps: int, dynamic: bool,
              cep_half_ps: int, strict_sdf: bool) -> dict:
    folder = work / variant / "bare"
    final = folder / "runs/postroute/final"
    if not final.is_dir():
        raise RuntimeError(f"{variant}: route is missing; run --stage route first")
    for name in ("component.sv", f"ascon_{variant}.sv"):
        frozen = folder / "source" / name
        archived = ARCHIVE / "rtl/verilog/ascon" / name
        if digest(frozen) != digest(archived):
            raise RuntimeError(f"{variant}: archived source changed after routing: {name}")
    model = prepare_model(work, install)
    metas = []
    estimates = []
    begun = time.monotonic()
    for i, vector in enumerate(vectors):
        print(f"TRACE {variant} {i+1}/{len(vectors)}", flush=True)
        meta = simulate_one(folder, final, i, vector, install, model,
                            cep_half_ps, strict_sdf)
        estimates.append(estimate_one(meta, final, install, openroad, bin_ps, dynamic))
        metas.append(meta)
    h5 = pack_h5(folder, metas, estimates, bin_ps, dynamic)
    result = {"variant": variant, "count": len(vectors), "h5": str(h5),
              "busy_cycles": [m["cycles"] for m in metas],
              "sdf_applied": all(m["sdf_applied"] for m in metas),
              "seconds": round(time.monotonic()-begun, 2),
              "h5_bytes": h5.stat().st_size,
              "source_sha256": digest(folder / "source" / f"ascon_{variant}.sv")}
    save_json(folder / "trace-result.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--librelane-install", required=True, type=Path)
    parser.add_argument("--openroad")
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    parser.add_argument("--vectors-json", type=Path, default=HERE / "reference_vectors.json")
    parser.add_argument("--stage", choices=("all", "route", "trace"), default="all")
    parser.add_argument("--route-workers", type=int, default=2)
    parser.add_argument("--jobs-per-route", type=int, default=6)
    parser.add_argument("--fp-core-util", type=int, default=20,
                        help="LibreLane floorplan utilization percent (default 20)")
    parser.add_argument("--bin-ps", type=int, default=1000)
    parser.add_argument("--cep-hclk-half-ps", type=int, default=2083,
                        help="RSRS_CEP fast-clock half period for gate simulation")
    parser.add_argument("--strict-sdf", action="store_true",
                        help="fail instead of using RSRS_CEP zero-delay gate fallback")
    parser.add_argument("--switching-only", action="store_true",
                        help="Skip slow OpenROAD per-cycle dynamic power")
    args = parser.parse_args()
    work = args.work.expanduser().resolve()
    install = args.librelane_install.expanduser().resolve()
    if args.route_workers < 1 or args.jobs_per_route < 1 or args.bin_ps < 1 or args.cep_hclk_half_ps < 1:
        parser.error("worker counts and bin width must be positive")
    if args.fp_core_util < 5 or args.fp_core_util > 70:
        parser.error("--fp-core-util must be in 5..70")
    if not (install / "enter.sh").is_file():
        parser.error("--librelane-install must contain enter.sh")
    vectors = vector_list(args.vectors_json)
    work.mkdir(parents=True, exist_ok=True)
    openroad = find_openroad(install, args.openroad)
    started = time.monotonic()
    if args.stage in ("all", "route"):
        with ThreadPoolExecutor(max_workers=args.route_workers) as pool:
            futures = {pool.submit(route_one, work, v, install, args.jobs_per_route,
                                   args.fp_core_util): v
                       for v in args.variants}
            for future in as_completed(futures):
                future.result()
    results = []
    if args.stage in ("all", "trace"):
        for variant in args.variants:
            results.append(trace_one(work, variant, install, openroad, vectors,
                                     args.bin_ps, not args.switching_only,
                                     args.cep_hclk_half_ps, args.strict_sdf))
        if len(args.variants) > 1:
            merged = merge_variants(work, args.variants)
            print(f"MERGED H5 {merged}", flush=True)
    save_json(work / "summary.json", {"variants": args.variants, "stage": args.stage,
                                      "seconds": round(time.monotonic()-started, 2),
                                      "results": results})
    print(json.dumps(results, indent=2), flush=True)


if __name__ == "__main__":
    main()
