#!/usr/bin/env python3
"""Copy per-design power H5 files into one standalone, grouped H5."""

import argparse
from pathlib import Path

import h5py


def merge(output: Path, inputs: list[tuple[str, Path]]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    with h5py.File(output, "w") as dest:
        for name, source in inputs:
            if name in dest:
                raise ValueError(f"Duplicate design {name}")
            with h5py.File(source, "r") as item:
                if item.attrs["variant"] != name:
                    raise ValueError(f"{source}: variant attribute differs from {name}")
                if "traces" not in item or "lengths" not in item:
                    raise ValueError(f"{source}: required trace datasets missing")
                group = dest.create_group(name)
                for key, value in item.attrs.items():
                    group.attrs[key] = value
                for key in item:
                    item.copy(key, group)
    print(f"Merged {len(inputs)} designs to {output}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--input", action="append", required=True,
                   help="design=/path/to/traces.h5; repeat for each design")
    args = p.parse_args()
    inputs = []
    for entry in args.input:
        if "=" not in entry:
            p.error(f"Invalid --input {entry!r}")
        name, path = entry.split("=", 1)
        if not name or not path:
            p.error(f"Invalid --input {entry!r}")
        inputs.append((name, Path(path).resolve(strict=True)))
    merge(args.output.resolve(), inputs)


if __name__ == "__main__":
    main()
