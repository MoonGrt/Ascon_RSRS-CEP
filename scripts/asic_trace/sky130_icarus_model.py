#!/usr/bin/env python3
"""Adapt SKY130 HD timing Verilog to Icarus's supported specify subset.

Icarus does not drive delayed-reference outputs of `$setuphold` and `$recrem`.
The unmodified PDK model then propagates X through flip-flops. This local
simulation copy uses direct signals and omits unsupported timing checks; it
retains specify path arcs for post-route SDF IOPATH delays.
"""

import argparse
from pathlib import Path
import re


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source = args.input.read_text()
    checks = ("recrem", "setuphold", "width", "hold", "setup", "period",
              "recovery", "removal", "skew", "nochange", "timeskew", "fullskew")
    pattern = re.compile(r"^\s*\$(?:" + "|".join(checks) + r")\s*\([^;]*;\s*$",
                         flags=re.MULTILINE)
    without_checks, count_checks = pattern.subn("", source)
    without_declarations, count_declarations = re.subn(
        r"^\s*wire\s+[A-Za-z_][A-Za-z0-9_]*_delayed\s*;\s*$", "",
        without_checks, flags=re.MULTILINE)
    transformed = re.sub(r"\b([A-Za-z_][A-Za-z0-9_]*)_delayed\b",
                         r"\1", without_declarations)
    if count_checks < 100 or count_declarations < 100:
        raise RuntimeError(f"Unexpected model: removed {count_checks} checks, "
                           f"{count_declarations} delayed nets")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(transformed)
    print(f"Retained specify paths; removed {count_checks} unsupported checks "
          f"and {count_declarations} delayed-net declarations")


if __name__ == "__main__":
    main()
