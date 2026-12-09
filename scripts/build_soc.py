#!/usr/bin/env python3
"""Regenerate the area SoC from the archived Spinal and VexRiscv sources."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path



ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def remove_git_banner(data: bytes) -> bytes:
    """Drop only Spinal's checkout-dependent comment, leaving HDL untouched."""
    result, count = re.subn(rb"(?m)^// Git hash  : [0-9a-f]{40}\n", b"", data)
    if count > 1:
        raise ValueError("more than one Spinal Git banner")
    return result


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f'Expected one RTL marker: {old}')
    return text.replace(old, new, 1)


def declarations(ports, indent):
    return ',\n'.join(f'{indent}{direction} wire {width}{port}'
                      for direction, width, port, _ in ports)


def assignments(ports):
    lines = []
    for direction, _, port, signal in ports:
        left, right = (signal, port) if direction == 'input' else (port, signal)
        lines.append(f'  assign {left} = {right};\n')
    return ''.join(lines)


def connections(ports):
    return ',\n'.join(f'        .{port}({port})' for _, _, port, _ in ports)


HOST_PORTS = (
    ('output', '', 'host_req', 'lbus_word_req_i'),
    ('output', '', 'host_we', 'native_dbus_pipeline_io_downstream_cmd_payload_wr'),
    ('output', '[11:0] ', 'host_addr', 'lbus_word_addr_i'),
    ('output', '[31:0] ', 'host_wdata', 'native_dbus_pipeline_io_downstream_cmd_payload_data'),
    ('output', '[3:0] ', 'host_be', 'native_dbus_pipeline_io_downstream_cmd_payload_mask'),
    ('output', '', 'host_rstn', 'lbus_word_rst_ni'),
    ('input', '[31:0] ', 'host_rdata', 'lbus_word_rdata_o'),
    ('input', '', 'host_error', 'lbus_word_error_o'),
    ('input', '', 'host_soft_reset', 'lbus_word_soft_reset_o'),
)

SOC_LBUS_PORTS = ('  input  wire [15:0]   io_lbus_di_a,\n'
                  '  output wire [15:0]   io_lbus_do,\n'
                  '  input  wire          io_lbus_wrn,\n'
                  '  input  wire          io_lbus_rdn')
TOP_LBUS_PORTS = ('    input  wire [15:0] lbus_di_a,\n'
                  '    output wire [15:0] lbus_do,\n'
                  '    input  wire        lbus_wrn,\n'
                  '    input  wire        lbus_rdn')


def externalize_tcm(soc):
    ram = re.search(r'(?m)^  \(\* ram_style = "block" \*\) reg \[7:0\] native_ram_symbol0 \[0:(\d+)\];$', soc)
    if not ram:
        raise ValueError('Expected the first byte lane of the TCM')
    width = int(ram[1]).bit_length()
    expected_words = 1 << width
    if int(ram[1]) + 1 != expected_words:
        raise ValueError('Expected a power-of-two TCM depth')
    tcm = (
        ('output', '', 'tcm_fetch_en', 'iBus_cmd_fire'),
        ('output', f'[{width-1}:0] ', 'tcm_fetch_addr', '_zz_iBus_rsp_payload_inst'),
        ('input', '[31:0] ', 'tcm_fetch_data', 'native_ram_spinal_port0'),
        ('output', '', 'tcm_data_en', '_zz_io_downstream_rsp_data'),
        ('output', f'[{width-1}:0] ', 'tcm_data_addr', '_zz_io_downstream_rsp_data_1'),
        ('output', '', 'tcm_data_we', 'native_dbus_pipeline_io_downstream_cmd_payload_wr'),
        ('output', '[3:0] ', 'tcm_data_wmask', 'native_dbus_pipeline_io_downstream_cmd_payload_mask'),
        ('output', '[31:0] ', 'tcm_data_wdata', '_zz_io_downstream_rsp_data_2'),
        ('input', '[31:0] ', 'tcm_data_rdata', 'native_ram_spinal_port1'),
    )
    end = soc.index('  (* keep_hierarchy = "TRUE" *) BufferCC bufferCC_1 (', ram.start())
    soc = soc[:ram.start()] + assignments(tcm) + '\n' + soc[end:]
    for lane in range(2):
        name = f'native_ram_spinal_port{lane}'
        soc = replace_once(soc, f'  reg        [31:0]   {name};', f'  wire       [31:0]   {name};')
    return soc, tcm


def extract(source, output, platform):
    original_soc = (source / 'VexRiscvAscon.v').read_text()
    soc, tcm = externalize_tcm(original_soc)
    soc = replace_once(soc, SOC_LBUS_PORTS, declarations(HOST_PORTS + tcm, '  '))

    # SaseboWordLink's CPU-side word port always accepts requests.
    soc, count = re.subn(r'(?ms)^  SaseboWordLink lbus_word \(\n.*?^  \);\n',
                         "  assign lbus_word_ready_o = 1'b1;\n" + assignments(HOST_PORTS), soc)
    if count != 1:
        raise ValueError('Expected one SaseboWordLink instance')
    soc = replace_once(soc, '  wire       [15:0]   lbus_word_lbus_do;\n', '')
    soc = replace_once(soc, '  assign io_lbus_do = lbus_word_lbus_do;\n', '')
    if any(token in soc for token in ('SaseboWordLink', 'native_ram_symbol0', 'io_lbus_di_a')):
        raise ValueError('The original LBUS or TCM appeared after externalization')

    original_top = (source / 'top.sv').read_text()
    start = original_top.index('module top_riscv_ascon (')
    top = original_top[start:original_top.index('endmodule', start) + len('endmodule')]
    if platform == 'asic':
        top = replace_once(top, '''    wire refclk, clk, ascon_busy;
    IBUF clock_input (.I(lbus_clkn), .O(refclk));
    BUFG clock_global (.I(refclk), .O(clk));''', '    wire ascon_busy;\n    wire clk = lbus_clkn;')
    top = replace_once(top, TOP_LBUS_PORTS, declarations(HOST_PORTS, '    '))
    top = replace_once(top, '    output wire        trig\n);',
                       '    output wire        trig,\n' + declarations(tcm, '    ') + '\n);')
    old_connections = ',\n'.join(f'        .io_{name}({name})' for name in
                               ('lbus_di_a', 'lbus_do', 'lbus_wrn', 'lbus_rdn'))
    top = replace_once(top, old_connections, connections(HOST_PORTS))
    top = replace_once(top, '        .io_trig(ascon_busy)\n    );',
                       '        .io_trig(ascon_busy),\n' + connections(tcm) + '\n    );')

    output.mkdir(parents=True, exist_ok=True)
    (output / 'VexRiscvAscon.v').write_text(soc)
    (output / 'top_riscv_ascon.sv').write_text('`timescale 1ns/1ps\n' + top + '\n')
    core = source / 'ascon_rsrs_cep.sv'
    for path in (source / 'component.sv', core):
        shutil.copy2(path, output)
    if platform == 'fpga':
        for name in ('clk_wiz_24_to_240.v', 'clk_wiz_24_to_240_clk_wiz.v'):
            shutil.copy2(source / name, output / name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True,
                        help="fresh output directory, preferably under build/")
    parser.add_argument("--platform", choices=("fpga", "asic", "both"), default="both")
    parser.add_argument("--firmware-prefix", type=Path,
                        default=ROOT / "prebuild/firmware/ascon")
    parser.add_argument("--verify-expected", action="store_true",
                        help="require generated SoC hashes to match the area manifest")
    args = parser.parse_args()
    work = args.work.expanduser().resolve()
    if work.exists():
        parser.error(f"choose a fresh --work directory: {work}")
    firmware = args.firmware_prefix.expanduser().resolve()
    for lane in range(4):
        if not Path(f"{firmware}{lane}.mem").is_file():
            parser.error(f"missing firmware lane {lane}: {firmware}{lane}.mem")
    work.mkdir(parents=True)
    expected = json.loads((ROOT / "manifest.json").read_text())["expected"]
    platforms = ("fpga", "asic") if args.platform == "both" else (args.platform,)
    report = {"firmware_sha256": {f"ascon{lane}.mem": digest(Path(f"{firmware}{lane}.mem"))
                                  for lane in range(4)}, "platforms": {}}
    for platform in platforms:
        generated = work / f"generated-{platform}"
        command = [str(ROOT / "scripts/spinal/generate.sh"), platform,
                   str(generated), str(firmware)]
        log = work / f"spinal-{platform}.log"
        environment = dict(os.environ, ASCON_BUNDLE_BUILD_ROOT=str(work / "sbt-cache"))
        with log.open("w") as output:
            subprocess.run(command, cwd=ROOT, stdout=output,
                           stderr=subprocess.STDOUT, env=environment, check=True)

        full = work / f"full-source-{platform}"
        full.mkdir()
        netlist = full / "VexRiscvAscon.v"
        netlist.write_bytes(remove_git_banner((generated / netlist.name).read_bytes()))
        shutil.copy2(RTL / f"verilog/top_{platform}.sv", full / "top.sv")
        shutil.copy2(RTL / "verilog/ascon/component.sv", full / "component.sv")
        shutil.copy2(RTL / "verilog/ascon/ascon_rsrs_cep.sv", full / "ascon_rsrs_cep.sv")
        if platform == "fpga":
            for name in ("clk_wiz_24_to_240.v", "clk_wiz_24_to_240_clk_wiz.v"):
                shutil.copy2(RTL / "clock" / name, full / name)
        extracted = work / platform
        extract(full, extracted, platform)
        matched = (digest(netlist) == expected["spinal_full_sha256"] and
                   digest(extracted / "VexRiscvAscon.v") ==
                   expected["spinal_extracted_sha256"])
        if platform == "fpga":
            matched = matched and (digest(extracted / "top_riscv_ascon.sv") ==
                                   expected["spinal_fpga_top_sha256"])
        if args.verify_expected and not matched:
            raise RuntimeError(f"{platform} regenerated SoC differs from area manifest")
        report["platforms"][platform] = {
            "full_soc_sha256": digest(netlist),
            "extracted_soc_sha256": digest(extracted / "VexRiscvAscon.v"),
            "matches_area_manifest": matched,
            "extracted_source": str(extracted),
        }
        print(f"{platform}: regenerated and extracted SoC; manifest match={matched}", flush=True)
    (work / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(work / "summary.json")


if __name__ == "__main__":
    main()
