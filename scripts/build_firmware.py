#!/usr/bin/env python3
"""Build one runtime-selectable RSRS_CEP firmware for the 16 KiB TCM."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
FIRMWARE = PACKAGE / "firmware/ascon"
SOURCE_FILES = (
    "scripts/build_firmware.py",
    "firmware/ascon/Makefile",
    "firmware/ascon/firmware.mk",
    "firmware/ascon/protocol.h",
    "firmware/ascon/main.c",
    "firmware/ascon/noise_cases.inc",
    "firmware/sdk/build.mk",
    "firmware/sdk/vex.S",
    "firmware/sdk/vex.ld",
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def toolchain_dir(requested: Path | None) -> Path:
    if requested:
        candidate = requested.expanduser().resolve()
    elif os.environ.get("RISCV_PATH"):
        candidate = Path(os.environ["RISCV_PATH"]).expanduser().resolve()
    else:
        compiler = shutil.which("riscv64-unknown-elf-gcc")
        if not compiler:
            raise RuntimeError("RISC-V toolchain missing; pass --toolchain-dir or set RISCV_PATH")
        candidate = Path(compiler).resolve().parent.parent
    for program in ("gcc", "objcopy", "objdump"):
        path = candidate / "bin" / f"riscv64-unknown-elf-{program}"
        if not path.is_file():
            raise FileNotFoundError(path)
    return candidate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PACKAGE / "build/firmware-from-source",
                        help="firmware output directory (default: package build/firmware-from-source)")
    parser.add_argument("--toolchain-dir", type=Path,
                        help="directory containing bin/riscv64-unknown-elf-gcc")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--require-frozen-match", action="store_true",
                        help="fail if the four lanes differ from installed prebuilt")
    parser.add_argument("--install-prebuilt", action="store_true",
                        help="replace firmware/prebuilt after a successful build")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.install_prebuilt and args.require_frozen_match:
        parser.error("--install-prebuilt and --require-frozen-match are mutually exclusive")
    out = args.out.expanduser().resolve()
    prebuilt = PACKAGE / "firmware/prebuilt"
    if out == prebuilt.resolve():
        parser.error("--out must be a build directory, not firmware/prebuilt")
    out.mkdir(parents=True, exist_ok=True)
    compiler_root = toolchain_dir(args.toolchain_dir)
    command = ["make", "-C", str(FIRMWARE), "-j", str(args.jobs), "all",
               "DESIGN=tight", "ASCON_VARIANT=rsrs_cep", "SASEBO_WORD_IO=1",
               "RISCV_ISA=rv32im", "TCM_BYTES=16384", "ASCON_NOISE=0",
               "ASCON_MMIO_STUDY=0", "STACK_SIZE=1024",
               f"RISCV_PATH={compiler_root}", f"OBJDIR={out}"]
    (out / "command.json").write_text(json.dumps(command, indent=2) + "\n")
    with (out / "build.log").open("w") as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"firmware build failed; see {out / 'build.log'}")

    image = out / "ascon.bin"
    if not image.is_file() or not (out / "ascon.elf").is_file():
        raise FileNotFoundError("the firmware ELF or binary image is missing")
    binary = image.read_bytes()
    lanes = {}
    lane_bytes = []
    for lane in range(4):
        path = out / f"ascon{lane}.mem"
        if not path.is_file():
            raise FileNotFoundError(path)
        values = path.read_text().splitlines()
        if not values or any(len(value) != 2 or any(c not in "0123456789abcdefABCDEF" for c in value)
                             for value in values):
            raise ValueError(f"invalid byte-lane contents: {path}")
        lane_bytes.append(bytes.fromhex("".join(values)))
        installed = prebuilt / path.name
        lanes[path.name] = {"sha256": digest(path),
                            "bytes": len(values),
                            "prebuilt_sha256_before": digest(installed) if installed.is_file() else None,
                            "matches_prebuilt_before": (path.read_bytes() == installed.read_bytes()
                                                        if installed.is_file() else False)}
    if len(set(len(chunk) for chunk in lane_bytes)) != 1 or len(lane_bytes[0]) > 16384 // 4:
        raise ValueError("the byte lanes do not fit the 16 KiB TCM")
    reconstructed = bytes(byte for group in zip(*lane_bytes) for byte in group)
    if reconstructed[:len(binary)] != binary or any(reconstructed[len(binary):]):
        raise ValueError("the byte lanes do not reproduce the binary image")

    summary = {"config": "tight RV32IM RSRS_CEP, 16 KiB TCM, 16-bit FIFO host; 41 CPU modes plus direct blocking",
               "toolchain_dir": str(compiler_root),
               "source_sha256": {name: digest(PACKAGE / name) for name in SOURCE_FILES},
               "elf_sha256": digest(out / "ascon.elf"),
               "bin_sha256": digest(image),
               "bin_bytes": len(binary),
               "lanes": lanes,
               "prefix": str(out / "ascon")}
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    matched = sum(value["matches_prebuilt_before"] for value in lanes.values())
    print(f"Firmware: {out / 'ascon.elf'}; four TCM lanes built, {matched}/4 match current prebuilt")
    print(f"Spinal firmware prefix: {out / 'ascon'}")
    if args.require_frozen_match and matched != 4:
        raise RuntimeError("firmware differs from the installed prebuilt image")
    if args.install_prebuilt:
        prebuilt.mkdir(parents=True, exist_ok=True)
        for name in ("ascon.elf", "ascon.bin", *(f"ascon{lane}.mem" for lane in range(4))):
            source = out / name
            with source.open("rb") as source_stream, tempfile.NamedTemporaryFile(
                    dir=prebuilt, prefix=f".{name}.", delete=False) as stream:
                temp = Path(stream.name)
                shutil.copyfileobj(source_stream, stream)
            os.replace(temp, prebuilt / name)
        manifest = {"config": summary["config"],
                    "source_sha256": summary["source_sha256"],
                    "artifacts_sha256": {name: digest(prebuilt / name)
                                         for name in ("ascon.elf", "ascon.bin",
                                                      *(f"ascon{lane}.mem" for lane in range(4)))}}
        with tempfile.NamedTemporaryFile(mode="w", dir=prebuilt, prefix=".manifest.",
                                         delete=False) as stream:
            temp = Path(stream.name)
            json.dump(manifest, stream, indent=2)
            stream.write("\n")
        os.replace(temp, prebuilt / "manifest.json")
        print(f"Installed prebuilt image: {prebuilt}")


if __name__ == "__main__":
    main()
