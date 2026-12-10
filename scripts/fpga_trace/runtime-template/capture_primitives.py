#!/usr/bin/env python3
"""RISC-V tight ASCON mailbox adapter; no FPGA cycle counter is exposed."""
from __future__ import annotations

import time

from host import Board

KEY, NONCE, AD, PT, CT = 0x100, 0x110, 0x120, 0x140, 0x180
FIXED = dict(key=bytes.fromhex('00112233445566778899aabbccddeeff'), nonce=bytes(range(16, 32)),
             ad=bytes(range(48, 64)), plaintext=bytes(range(32, 48)))
CYCLE_BOUNDS = {'riscv_tight_baseline': (48, 48),
                'riscv_tight_brss1': (48, 216),
                'riscv_tight_brss2': (48, 216)}


class RiscvBoard(Board):
    """Host mailbox; core timing is measured separately from C3."""

    def initialize(self, variant, seed_hex):
        if variant not in CYCLE_BOUNDS or seed_hex not in (None, ''):
            raise ValueError('RISC-V tight ASCON uses a build-time seed only')
        if self.read16(0xfffc) != 0xac01:
            raise RuntimeError('Wrong RISC-V mailbox identity')
        self.write16(2, 4)
        self.write16(2, 0)
        self.wait_ready()
        if (self.read16(4), self.read16(0xfffc)) != (0x8110, 0xac01):
            raise RuntimeError('Wrong RISC-V tight firmware identity')
        if self.read16(6) != 0:
            raise RuntimeError('Reset did not clear mailbox status')
        for address, name in ((KEY, 'key'), (AD, 'ad'), (PT, 'plaintext')):
            self.write_bytes(address, FIXED[name])

    def encrypt(self, variant):
        if variant not in CYCLE_BOUNDS:
            raise ValueError('Wrong RISC-V variant')
        self.write16(2, 1)
        deadline = time.monotonic() + self.timeout
        while True:
            status = self.read16(6)
            if status & 1:
                if status & 2:
                    raise RuntimeError('Result published while board busy')
                break
            if time.monotonic() > deadline:
                raise TimeoutError('ASCON encryption timeout')
        # The tight mailbox publishes only ciphertext and tag. C3 low width
        # supplies an independently measured per-trace busy cycle count.
        return self.read_bytes(CT, 32)
