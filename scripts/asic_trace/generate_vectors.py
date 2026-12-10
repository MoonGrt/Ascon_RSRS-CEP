#!/usr/bin/env python3
"""Generate 16-byte AD/PT gate-simulation vectors using NIST Ascon C reference."""

import argparse
import ctypes
import json
from pathlib import Path
import random
import subprocess


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reference-c", type=Path, required=True,
                   help="path to source/ascon-c/crypto_aead/asconaead128/ref/aead.c")
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--seed", type=int, default=0xA5C0)
    p.add_argument("--nonce-mode", choices=("independent", "tag-feedback"),
                   default="independent")
    args = p.parse_args()
    if args.count < 1:
        p.error("--count must be positive")
    source = args.reference_c.resolve(strict=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    library = args.out.parent / "libascon_reference.so"
    subprocess.run(["gcc", "-O2", "-fPIC", "-shared", "-I",
                    str(source.parents[3] / "tests"), str(source),
                    "-o", str(library)], check=True)
    encrypt = ctypes.CDLL(str(library)).crypto_aead_encrypt
    encrypt.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_ulonglong),
                        ctypes.c_char_p, ctypes.c_ulonglong, ctypes.c_char_p,
                        ctypes.c_ulonglong, ctypes.c_char_p, ctypes.c_char_p,
                        ctypes.c_char_p]
    encrypt.restype = ctypes.c_int
    rng = random.Random(args.seed)
    key = bytes.fromhex("00112233445566778899aabbccddeeff")
    nonce = rng.randbytes(16)
    vectors = []
    for _ in range(args.count):
        if args.nonce_mode == "independent":
            nonce = rng.randbytes(16)
        ad, pt = rng.randbytes(16), rng.randbytes(16)
        result = ctypes.create_string_buffer(32)
        length = ctypes.c_ulonglong()
        rc = encrypt(result, ctypes.byref(length), pt, 16, ad, 16,
                     None, nonce, key)
        if rc or length.value != 32:
            raise RuntimeError("NIST C encryption failed")
        ct, tag = result.raw[:16], result.raw[16:]
        vectors.append(dict(key=key.hex(), nonce=nonce.hex(), ad=ad.hex(),
                            pt=pt.hex(), ct=ct.hex(), tag=tag.hex()))
        if args.nonce_mode == "tag-feedback":
            nonce = tag
    args.out.write_text(json.dumps(vectors, indent=2) + "\n")
    print(f"Wrote {len(vectors)} independent-reference vectors to {args.out}")


if __name__ == "__main__":
    main()
