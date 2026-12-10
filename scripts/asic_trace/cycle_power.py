#!/usr/bin/env python3
"""Estimate mean dynamic power in each active clock cycle of a routed ASIC."""

import argparse
import os
import csv
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import shlex
import shutil
import statistics
import subprocess

from contextlib import ExitStack


LIBRELANE = Path(os.environ.get("LIBRELANE_INSTALL", "/__set_LIBRELANE_INSTALL__"))
SKY130_LIB = LIBRELANE / (
    "pdk/sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
)
UNITS_PS = {"fs": Fraction(1, 1000), "ps": 1, "ns": 1000,
            "us": 1000000, "ms": 1000000000, "s": 1000000000000}
SCOPE = "stream_gate_tb/dut"


def tcl_path(path):
    if any(c in str(path) for c in "{}\n\\"):
        raise ValueError(f"Unsupported Tcl path: {path}")
    return "{" + str(path) + "}"


def vcd_header(stream):
    header = []
    for line in stream:
        header.append(line)
        if "$enddefinitions" in line:
            break
    text = "".join(header)
    scale = re.search(r"\$timescale\s+(\d+)\s*(fs|ps|ns|us|ms|s)\s+\$end", text)
    if not scale or not re.search(r"\$enddefinitions\s+\$end", text):
        raise ValueError("Missing timescale or unsupported VCD header")
    return text, Fraction(int(scale[1]) * UNITS_PS[scale[2]])


def snapshot(out, header, values):
    out.write(header)
    out.write("#0\n$dumpvars\n")
    out.writelines(values.values())
    out.write("$end\n")


def value_id(change):
    if change[0] in "01xXzZ":
        return change[1:].strip()
    if change[0] in "brBR":
        return change.split()[1]
    raise ValueError(f"Unexpected VCD value change: {change}")


def split_vcd(source, path, start_ps, period_ps, cycles):
    """Copy events in [start,end), seeding each clip with its pre-window state."""
    per_cycle = [path / f"cycle-{i:03d}.vcd" for i in range(cycles)]
    whole = path / "whole.vcd"
    values = {}
    timestamp = 0
    latest = 0
    index = -1
    path.mkdir(parents=True, exist_ok=True)

    with source.open() as stream, whole.open("w") as all_out, ExitStack() as outputs:
        header, tick_ps = vcd_header(stream)
        start, period = start_ps / tick_ps, period_ps / tick_ps
        if start.denominator != 1 or period.denominator != 1:
            raise ValueError(f"Window boundaries must align to VCD ticks ({tick_ps} ps)")
        start, period = int(start), int(period)
        end = start + period * cycles
        cycle_out = None

        for line in stream:
            change = line.strip()
            if not change or change.startswith("$"):
                continue
            is_timestamp = change.startswith("#")
            if is_timestamp:
                timestamp = int(change[1:])
                if timestamp < latest:
                    raise ValueError("VCD timestamps are out of order")
                latest = timestamp
            if timestamp >= end:
                break
            if timestamp >= start:
                target = (timestamp - start) // period
                if index < 0:
                    snapshot(all_out, header, values)
                while target > index:
                    if cycle_out:
                        cycle_out.write(f"#{period}\n")
                        cycle_out.close()
                    index += 1
                    cycle_out = outputs.enter_context(per_cycle[index].open("w"))
                    snapshot(cycle_out, header, values)
                if is_timestamp:
                    all_out.write(f"#{timestamp-start}\n")
                    cycle_out.write(f"#{(timestamp-start) % period}\n")
                else:
                    all_out.write(line)
                    cycle_out.write(line)
            if not is_timestamp:
                values[value_id(change)] = line

        if latest < end:
            raise ValueError(f"VCD ends at {latest * tick_ps} ps before requested window end {end * tick_ps} ps")
        if index < 0:
            snapshot(all_out, header, values)
        if cycle_out:
            cycle_out.write(f"#{period}\n")
            cycle_out.close()
        # Quiet tail cycles still need an initialized VCD of the full duration.
        for i in range(index + 1, cycles):
            with per_cycle[i].open("w") as last_out:
                snapshot(last_out, header, values)
                last_out.write(f"#{period}\n")
        all_out.write(f"#{period * cycles}\n")

    return {f"cycle-{i:03d}": vcd for i, vcd in enumerate(per_cycle)} | {"whole": whole}


def artifacts(final, liberty):
    paths = {
        "odb": final / "odb/ascon.odb",
        "sdc": final / "sdc/ascon.sdc",
        "spef": final / "spef/nom/ascon.nom.spef",
        "liberty": liberty,
    }
    return {name: file.resolve(strict=True) for name, file in paths.items()}


def power_reports(out, paths, vcds, executable):
    tcl = out / "cycle_power.tcl"
    log = out / "cycle_power.log"
    data = out / "reports"
    data.mkdir(exist_ok=True)
    lines = [
        "define_corners tt",
        f"read_liberty -corner tt {tcl_path(paths['liberty'])}",
        f"read_db {tcl_path(paths['odb'])}",
        f"read_sdc {tcl_path(paths['sdc'])}",
        "set_propagated_clock [all_clocks]",
        f"read_spef -corner tt {tcl_path(paths['spef'])}",
    ]
    for name, clip in vcds.items():
        lines += [
            f"puts {{=== {name} ===}}",
            f"read_vcd -scope {{{SCOPE}}} {tcl_path(clip)}",
            "report_activity_annotation",
            f"report_power -corner tt -digits 12 -format json > {tcl_path(data / (name + '.json'))}",
        ]
    tcl.write_text("\n".join(lines) + "\n")
    if executable:
        cmd = [executable, "-exit", str(tcl)]
    else:
        cmd = [str(LIBRELANE / "enter.sh"), "--", f"openroad -exit {shlex.quote(str(tcl))}"]
    with log.open("w") as stream:
        proc = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT)
    if proc.returncode:
        raise RuntimeError(f"OpenROAD failed ({proc.returncode}); see {log}")
    chunks = re.split(r"(?m)^=== (\S+) ===\s*$", log.read_text())
    logs = dict(zip(chunks[1::2], chunks[2::2]))
    result = {}
    for name in vcds:
        counts = {source: int(total) for source, total in re.findall(
            r"(?m)^\s*(vcd|saif|input|unannotated)\s+(\d+)\s*$", logs[name])}
        annotated = counts.get("vcd", 0)
        pins = sum(counts.values())
        if not annotated or annotated / pins < 0.95:
            raise RuntimeError(f"{name}: VCD only annotated {annotated}/{pins} pins; see {log}")
        power = json.loads((data / f"{name}.json").read_text())["Total"]
        internal, switching, leakage = (float(power[k]) for k in ("internal", "switching", "leakage"))
        if not all(math.isfinite(w) and w >= 0 for w in (internal, switching, leakage)):
            raise ValueError(f"{name}: invalid power values {power}")
        result[name] = {"internal_w": internal, "switching_w": switching,
                        "dynamic_w": internal + switching, "leakage_w": leakage,
                        "vcd_pins": annotated, "total_pins": pins}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vcd", type=Path, required=True)
    parser.add_argument("--start-ps", type=int, required=True)
    parser.add_argument("--period-ps", type=int, required=True)
    parser.add_argument("--cycles", type=int, required=True)
    parser.add_argument("--layout-final", type=Path, required=True)
    parser.add_argument("--liberty", type=Path, default=SKY130_LIB)
    parser.add_argument("--openroad", default=shutil.which("openroad"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.start_ps < 0 or args.period_ps <= 0 or args.cycles <= 0:
        parser.error("start must be nonnegative, period and cycle count positive")
    out = args.out.resolve()
    paths = artifacts(args.layout_final, args.liberty)
    vcds = split_vcd(args.vcd, out / "clips", args.start_ps, args.period_ps, args.cycles)
    power = power_reports(out, paths, vcds, args.openroad)
    whole = power.pop("whole")
    rows = []
    for i, metrics in enumerate(power.values()):
        rows.append({"cycle": i, "t_start_ps": i * args.period_ps,
                     "t_end_ps": (i+1) * args.period_ps, **metrics})
    with (out / "power_cycles.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    cycle_mean = {key: statistics.fmean(row[key] for row in rows)
                  for key in ("internal_w", "switching_w", "dynamic_w", "leakage_w")}
    summary = {
        "measurement": "OpenROAD VCD-annotated post-route power, one cycle per sample",
        "pvt": {"corner": "tt", "voltage_v": 1.80, "temperature_c": 25},
        "vcd_scope": SCOPE, "vcd": str(args.vcd.resolve()),
        "cycle_period_ps": args.period_ps, "vcd_start_ps": args.start_ps,
        "cycles": args.cycles, "whole_window": whole, "cycle_mean": cycle_mean,
        "whole_window_dynamic_energy_j": whole["dynamic_w"] * args.period_ps * args.cycles * 1e-12,
        "layout_inputs": {key: str(path) for key, path in paths.items()},
    }
    (out / "power_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"{args.cycles} cycles, {whole['dynamic_w'] * 1e3:.6f} mW busy-window breakdown, "
          f"{cycle_mean['dynamic_w'] * 1e3:.6f} mW mean of per-cycle estimates")


if __name__ == "__main__":
    main()
