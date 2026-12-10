#!/usr/bin/env python3
"""Bin nominal ASIC output-load switching energy from a verified SDF VCD."""

import argparse
import json
from pathlib import Path
import subprocess

import numpy as np

from cycle_power import SKY130_LIB, SCOPE, artifacts, tcl_path, vcd_header


def driver_loads(final, output, openroad, liberty=SKY130_LIB):
    paths = artifacts(final, liberty)
    table = output / 'loads.tsv'
    tcl = output / 'loads.tcl'
    setup = f'''define_corners tt
read_liberty -corner tt {tcl_path(paths['liberty'])}
read_db {tcl_path(paths['odb'])}
read_sdc {tcl_path(paths['sdc'])}
set_propagated_clock [all_clocks]
read_spef -corner tt {tcl_path(paths['spef'])}
set table [open {tcl_path(table)} w]
'''
    tcl.write_text(setup + '''set corner [sta::find_corner tt]
foreach net [get_nets -hier *] {
  set drivers {}
  foreach pin [sta::net_connected_pins_sorted $net] {
    if {[$pin is_driver]} { lappend drivers $pin }
  }
  if {[llength $drivers] != 1} { continue }
  set pin [lindex $drivers 0]
  if {[$pin is_top_level_port]} { continue }
  set cap [$net capacitance $corner max]
  if {$cap > 0} { puts $table "[get_full_name $pin]\t$cap" }
}
close $table
''')
    with (output / 'loads.log').open('w') as log:
        subprocess.run([openroad, '-exit', str(tcl)], stdout=log, stderr=subprocess.STDOUT, check=True)
    entries = [line.split('\t') for line in table.read_text().splitlines()]
    loads = {name: float(cap) for name, cap in entries}
    if not loads or len(entries) != len(loads):
        raise RuntimeError(f'Empty or duplicate driver list in {table}')
    return loads


def match_drivers(header, loads):
    stack = []
    matches = set()
    capacitances = {}
    for line in header.splitlines():
        fields = line.split()
        if not fields:
            continue
        if fields[0] == '$scope':
            stack.append(fields[2].lstrip('\\'))
        elif fields[0] == '$upscope':
            stack.pop()
        elif fields[0] == '$var' and fields[2] == '1':
            path = '/'.join([*stack, fields[4].lstrip('\\')])
            driver = path.removeprefix(SCOPE + '/')
            if driver in loads and path != driver and driver not in matches:
                code = fields[3]
                matches.add(driver)
                capacitances[code] = capacitances.get(code, 0.0) + loads[driver]
    return matches, capacitances


def energy_bins(vcd, loads, start, end, bin_ps, voltage):
    n = (end - start + bin_ps - 1) // bin_ps
    energy = np.zeros(n, dtype=np.float64)
    toggles = np.zeros(n, dtype=np.uint32)
    values = {}
    unknown = 0
    with vcd.open() as stream:
        header, tick = vcd_header(stream)
        if tick != 1:
            raise ValueError(f'Expected a 1 ps VCD timescale, got {tick} ps')
        matches, cap = match_drivers(header, loads)
        fraction = sum(cap.values()) / sum(loads.values())
        if fraction < 0.99:
            raise ValueError(f'Driver capacitance matched {fraction:.2%}: {sorted(loads.keys() - matches)[:12]}')
        edge_energy = {code: c * voltage**2 / 2 for code, c in cap.items()}
        now = 0
        for line in stream:
            event = line.strip()
            if not event or event[0] == '$':
                continue
            kind = event[0].lower()
            if kind == '#':
                now = int(event[1:])
                if now >= end:
                    break
                continue
            if kind in '01xz':
                new, code = kind, event[1:]
            elif kind == 'b':
                value, code = event[1:].split()
                new = value.lower()
            else:
                continue
            if code not in edge_energy:
                continue
            old = values.get(code)
            values[code] = new
            if now < start or old is None or old == new:
                continue
            if old not in ('0', '1') or new not in ('0', '1'):
                unknown += 1
                continue
            sample = (now - start) // bin_ps
            energy[sample] += edge_energy[code]
            toggles[sample] += 1
        if now < end:
            raise RuntimeError(f'VCD ends before {end} ps')
    audit = {'drivers_total': len(loads), 'drivers_matched': len(matches),
             'cap_fraction_matched': fraction, 'unmatched_drivers': sorted(loads.keys() - matches),
             'unknown_edges_excluded': unknown, 'binary_edges': int(toggles.sum())}
    return energy, toggles, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--layout-final', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--openroad', default='openroad')
    parser.add_argument('--liberty', type=Path, default=SKY130_LIB)
    parser.add_argument('--bin-ps', type=int, default=100)
    args = parser.parse_args()
    if args.bin_ps < 1:
        parser.error('--bin-ps must be positive')
    manifest = json.loads(args.manifest.read_text())
    period = manifest['period_ps']
    start = manifest['start_ps'] + period // 2
    end = start + period * manifest['cycles']
    voltage = 1.8
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    loads = driver_loads(args.layout_final, output, args.openroad, args.liberty)
    energy, toggles, audit = energy_bins(Path(manifest['vcd']), loads, start, end, args.bin_ps, voltage)
    time = np.arange(len(energy), dtype=np.int64) * args.bin_ps
    width = np.minimum(args.bin_ps, end - start - time)
    power = energy / (width * 1e-12)
    np.savez(output / 'switching_bins.npz', time_ps=time, width_ps=width,
             switching_w=power, switching_j=energy, driver_transitions=toggles)
    summary = {'model': '0.5 Cload V² per binary output edge; switching only',
               'window_start_ps': start, 'window_end_ps': end, 'bin_ps': args.bin_ps,
               'samples': len(time), 'voltage_v': voltage, **audit,
               'switching_energy_j': float(energy.sum()),
               'switching_average_w': float(energy.sum() / ((end - start) * 1e-12))}
    (output / 'switching_summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
