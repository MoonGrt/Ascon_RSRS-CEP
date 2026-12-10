#!/usr/bin/env python3
"""Device ownership, programming, and metadata helpers for measured capture."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())
PYTHON = ROOT / 'tools/python/venv/bin/python'
VIVADO = Path('/opt/Xilinx/2025.2/Vivado/bin/vivado')
SERIAL, HOST = 'FTAFYYMZ', '10.101.15.128'
CONFIG = dict(sample_rate=2.5e9, bandwidth='OFF', eres='None', scale=.001, offset=-.9884)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.new')
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temp.replace(path)


def utc():
    return datetime.now(timezone.utc).isoformat()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def usb_matches(vendor, product):
    result = []
    for path in Path('/sys/bus/usb/devices').glob('*/idVendor'):
        if path.read_text().strip() == vendor and (path.parent / 'idProduct').read_text().strip() == product:
            result.append(path.parent)
    return result


def opener_check():
    controllers = [p for p in usb_matches('0403', '6010') if (p / 'serial').is_file()
                   and (p / 'serial').read_text().strip() == SERIAL]
    targets = usb_matches('03fd', '0008')
    if len(controllers) != 1 or len(targets) != 1:
        raise RuntimeError('Expected exactly one SASEBO controller and Xilinx USB cable')
    nodes = [f'/dev/bus/usb/{int((p / "busnum").read_text()):03d}/{int((p / "devnum").read_text()):03d}'
             for p in controllers + targets]
    owners = subprocess.run(['fuser', *nodes], text=True, capture_output=True, check=False)
    if owners.returncode == 0 or owners.stdout.strip() or owners.returncode > 1:
        raise RuntimeError('SASEBO or JTAG device in use: ' + (owners.stdout + owners.stderr).strip())
    connections = subprocess.check_output(['ss', '-Htn', 'state', 'established'], text=True)
    if any(f'{HOST}:1861' in line for line in connections.splitlines()):
        raise RuntimeError('Oscilloscope has an active VICP client')
    return nodes


@contextmanager
def device_locks():
    scope_id = hashlib.sha256(f'{HOST}:1861'.encode()).hexdigest()[:24]
    names = (f'sasebo-capture-{SERIAL}.lock', f'cipherarena-scope-{scope_id}.lock', 'sasebo_run.lock')
    with ExitStack() as stack:
        streams = [stack.enter_context((Path('/tmp') / name).open('a+')) for name in sorted(names)]
        for stream in streams:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError(f'Acquisition device busy: {stream.name}') from error
        nodes = opener_check()
        for stream in streams:
            stream.seek(0); stream.truncate(); stream.write(str(os.getpid())); stream.flush()
        yield nodes


def program_image(work, task):
    helper = load('_capture_program_helper', work / 'runtime/program.py')
    os.environ['PATH'] = str(VIVADO.parent) + ':' + os.environ.get('PATH', '')
    for ordinal in range(3):
        opener_check()
        folder = work / 'programming' / f'attempt-{time.time_ns()}'
        folder.mkdir(parents=True)
        with helper.programming_session(folder / 'hw-server.log') as server:
            env = dict(os.environ, SASEBO_HW_SERVER=server)
            with (folder / 'program.log').open('w') as log:
                process = subprocess.run([str(VIVADO), '-mode', 'batch', '-nojournal', '-nolog',
                                          '-source', str(work / 'runtime/program.tcl'), '-tclargs', task['bitstream']],
                                         cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=180)
            output = (folder / 'program.log').read_text()
        if process.returncode == 0 and 'PROGRAM_STATUS: DONE=1 CRC_ERROR=0' in output:
            save(work / 'programmed.json', dict(state='pass', bitstream_sha256=task['bitstream_sha256'],
                                               attempt=ordinal + 1, evidence=str(folder), completed_utc=utc()))
            return
        if ordinal < 2 and 'Labtools 27-3733' in output and 'cs_server initialization' in output:
            time.sleep(2)
            continue
        raise RuntimeError('FPGA programming failed: ' + output[-5000:])
