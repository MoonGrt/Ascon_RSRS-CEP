#!/usr/bin/env python3
"""Checked 100-segment C1/C3 capture for a frozen RISC-V tight ASCON image."""
import argparse
from contextlib import ExitStack, closing, contextmanager
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

import h5py
import numpy as np

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())
HERE = Path(__file__).resolve().parent
# The campaign hashes this runtime snapshot. Import the hashed host/scope
# implementations rather than mutable shared files from the working tree.
sys.path.insert(0, str(HERE))
from host import FtdiTransport
from scope import Waveform, _block, validate_trigger
from capture_primitives import RiscvBoard, FIXED as RISCV_FIXED, CYCLE_BOUNDS

HOST = '10.101.15.128'
SERIAL = 'FTAFYYMZ'
SAMPLE_RATE = 2_500_000_000
MARGIN = 100e-9 + 64 / SAMPLE_RATE
CLOCK = 24e6
VARIANT = os.environ.get('ASCON_CAPTURE_VARIANT', '')
if VARIANT not in CYCLE_BOUNDS:
    raise RuntimeError('ASCON_CAPTURE_VARIANT must name baseline, brss1 or brss2 tight image')
MIN_CYCLES, MAX_CYCLES = CYCLE_BOUNDS[VARIANT]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


common = load(HERE / 'scope_common.py', '_riscv_sequence_common')
if common.FIXED != RISCV_FIXED:
    raise RuntimeError('Capture modules disagree on fixed input vectors')


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, data):
    temp = path.with_suffix('.new')
    temp.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')
    temp.replace(path)


def usb_matches(vendor, product):
    result = []
    for vendor_file in Path('/sys/bus/usb/devices').glob('*/idVendor'):
        device = vendor_file.parent
        if vendor_file.read_text().strip() == vendor and (device / 'idProduct').read_text().strip() == product:
            result.append(device)
    return result


def opener_check():
    controllers = [p for p in usb_matches('0403', '6010') if (p / 'serial').is_file()
                   and (p / 'serial').read_text().strip() == SERIAL]
    targets = usb_matches('03fd', '0008')
    if len(controllers) != 1 or len(targets) != 1:
        raise RuntimeError('Expected exactly one selected SASEBO and one Xilinx Platform Cable USB II')
    nodes = [f'/dev/bus/usb/{int((p/"busnum").read_text()):03d}/{int((p/"devnum").read_text()):03d}'
             for p in controllers + targets]
    uids = subprocess.run(['fuser', *nodes], text=True, capture_output=True, check=False)
    if uids.returncode == 0 or uids.stdout.strip() or uids.returncode > 1:
        raise RuntimeError('SASEBO or JTAG device in use: ' + (uids.stdout + uids.stderr).strip())
    connections = subprocess.check_output(['ss', '-Htn', 'state', 'established'], text=True)
    if any(f'{HOST}:1861' in line for line in connections.splitlines()):
        raise RuntimeError('Oscilloscope has an active VICP client')
    return nodes


@contextmanager
def locks():
    scope_id = hashlib.sha256(f'{HOST}:1861'.encode()).hexdigest()[:24]
    names = (f'sasebo-capture-{SERIAL}.lock', f'cipherarena-scope-{scope_id}.lock', 'sasebo_run.lock')
    with ExitStack() as stack:
        streams = [stack.enter_context((Path('/tmp') / n).open('a+')) for n in sorted(names)]
        for stream in streams:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(f'Acquisition device busy: {stream.name}') from exc
        nodes = opener_check()
        for stream in streams:
            stream.seek(0)
            stream.truncate()
            stream.write(str(os.getpid()))
            stream.flush()
        yield nodes


def parse_sequence(raw, expected):
    block = _block(raw)
    if len(block) < 346 or bytes(block[:8]) != b'WAVEDESC' or bytes(block[16:26]) != b'LECROY_2_3':
        raise RuntimeError('Missing expected LECROY_2_3 WAVEDESC')
    order = bytes(block[34:36])
    if order not in (b'\0\0', b'\1\0'):
        raise RuntimeError('Unexpected waveform byte order')
    endian = '<' if order == b'\1\0' else '>'

    def get(code, offset):
        return struct.unpack_from(endian + code, block, offset)[0]

    lengths = [get('i', i) for i in range(36, 76, 4)]
    actual, nominal, count = get('i', 144), get('h', 174), get('i', 116)
    first, last = get('i', 124), get('i', 128)
    description = {'acquired_segments': actual, 'requested_segments': nominal, 'point_count': count,
                   'first_valid_point': first, 'last_valid_point': last, 'record_type': get('h', 316),
                   'sweeps': get('i', 148), 'lengths': lengths}
    if (actual != expected or nominal != expected or lengths[3] != 16*expected or count <= 0
            or count % expected or get('h', 32) != 1 or lengths[6] != 2*count
            or lengths[0] < 346 or min(lengths) < 0 or lengths[4] or lengths[7]
            or get('i', 132) != 0 or get('i', 136) not in (0, 1) or get('i', 140) != 0
            or get('i', 148) != 1 or get('h', 316) not in (0, 1, 7)
            or get('h', 318) not in (0, 1, 2)):
        raise RuntimeError('Incomplete or incompatible sequence descriptor: ' + repr(description))
    width = count // expected
    if last == count-1:
        last = width-1
    if not 0 <= first <= last < width:
        raise RuntimeError('Invalid per-segment valid point bounds: ' + repr(description))
    timing = np.frombuffer(block, dtype=endian+'f8', count=2*expected,
                           offset=sum(lengths[:3])).reshape(expected, 2).copy()
    if not np.all(np.isfinite(timing)) or not np.all(np.diff(timing[:, 0]) > 0):
        raise RuntimeError('Missing, duplicate, or out-of-order trigger times')
    adcs = np.frombuffer(block, dtype=endian+'i2', count=count, offset=sum(lengths[:6]))
    adcs = adcs.reshape(expected, width)[:, first:last+1].astype('i2', copy=True)
    dt, gain, offset = (get('f', i) for i in (176, 156, 160))
    if not all(math.isfinite(x) for x in (dt, gain, offset)) or dt <= 0 or gain == 0:
        raise RuntimeError('Invalid waveform calibration')
    stamp = bytes(block[296:312]).hex()
    description.update(dt=dt, gain=gain, offset=offset, timestamp_header=stamp, points_per_segment=width,
                       valid_points_per_segment=adcs.shape[1], horiz_offset=get('d', 180))
    return adcs, timing[:, 0], timing[:, 1] + first*dt, description


def configure(control, count, sample_rate):
    if sample_rate != SAMPLE_RATE or count != 100:
        raise ValueError('RISC-V formal sequence requires 100 segments at native 2.5 GS/s')
    io = control.io
    io.write('TRMD STOP')
    io.query('CMR?')
    props = 'app.Acquisition.Horizontal.'
    control.set(props+'SampleMode', 'RealTime')
    control.set(props+'Maximize', 'FixedSampleRate')
    for cmd in ('C1:TRA ON', 'C3:TRA ON', 'TDIV 2e-6', 'TRDL -8e-6',
                'TRSE EDGE,SR,C3,HT,OFF', 'C1:CPL D50', 'C1:ATTN 1',
                'C1:VDIV 0.001', 'C1:OFST -0.9854', 'BWL C1,OFF',
                'C3:TRSL NEG', 'C3:TRLV 1.27', 'CFMT DEF9,WORD,BIN',
                'CORD LO', 'WFSU SP,1,NP,0,FP,0,SN,0'):
        io.write(cmd)
    for channel in ('C1', 'C3'):
        control.set(f'app.Acquisition.{channel}.AverageSweeps', 1)
        control.set(f'app.Acquisition.{channel}.EnhanceResType', 'None')
    control.set(props+'SampleMode', 'Sequence')
    control.set(props+'NumSegments', count)
    control.set(props+'SequenceTimeoutEnable', False)
    control.set(props+'SampleRate', sample_rate)
    if io._integer(io.query('*OPC?')) != 1 or io._integer(io.query('CMR?')) != 0:
        raise RuntimeError('Sequence setup failed')
    snapshot = control.snapshot()
    snapshot['segments'] = int(float(control.get(props+'NumSegments')))
    snapshot['sequence_timeout_enable'] = control.get(props+'SequenceTimeoutEnable')
    commands = snapshot['commands']
    tdiv = float(commands['TDIV?'].split()[1])
    delay = float(commands['TRDL?'].split()[1])
    if not math.isclose(tdiv, 2e-6, rel_tol=1e-5, abs_tol=1e-10):
        raise RuntimeError('RISC-V sequence TDIV readback mismatch')
    if abs(delay + 8e-6) > .025*tdiv + 1e-15:
        raise RuntimeError('RISC-V sequence TRDL readback mismatch')
    parent_start, parent_end = -5*tdiv-delay, 5*tdiv-delay
    if not parent_start <= -MARGIN or not parent_end >= MAX_CYCLES/CLOCK + MARGIN:
        raise RuntimeError('RISC-V sequence parent record omits busy/FIR margins')
    if (snapshot['properties']['C1.EnhanceResType'].lower() != 'none' or
            snapshot['properties']['C3.EnhanceResType'].lower() != 'none' or
            'C1,OFF' not in commands['BWL?'].upper()):
        raise RuntimeError('RISC-V sequence bandwidth/ERes mismatch')
    if (not re.search(r'\bSR,C3(?:,|$)', commands['TRSE?'].upper()) or
            not commands['C3:TRSL?'].upper().endswith('NEG') or
            not math.isclose(float(commands['C3:TRLV?'].split()[1]), 1.27, rel_tol=1e-5) or
            not math.isclose(float(commands['C1:VDIV?'].split()[1]), .001, rel_tol=1e-5) or
            not math.isclose(float(commands['C1:OFST?'].split()[1]), -.9854, rel_tol=1e-5)):
        raise RuntimeError('RISC-V sequence trigger/vertical readback mismatch')
    if (float(snapshot['properties']['C1.AverageSweeps']) != 1 or
            float(snapshot['properties']['C3.AverageSweeps']) != 1):
        raise RuntimeError('RISC-V sequence averaging must be disabled')
    snapshot['parent_window_seconds'] = [parent_start, parent_end]
    snapshot['required_window_seconds'] = [-MARGIN, MAX_CYCLES/CLOCK + MARGIN]
    snapshot['trace_source'] = 'C1'
    snapshot['trigger_source'] = 'C3'
    return snapshot


def wait_ready(io, timeout=10):
    io.query('TRMD STOP;INR?')
    io.write('TRMD SINGLE')
    until = time.monotonic()+timeout
    while time.monotonic() < until:
        register = io._integer(io.query('INR?'))
        if register & 1 or io.query('TRMD?').endswith('STOP'):
            raise RuntimeError('Unexpected trigger or stop before board jobs')
        if register & 8192:
            return
        time.sleep(0.002)
    raise TimeoutError('Sequence trigger never became armed')


def task(board, nonce):
    # The mailbox publishes CT/tag but has no core-cycle counter.
    board.write_bytes(0x110, nonce)
    return board.encrypt(VARIANT)


def crop_channels(power, trigger, work, sample_rate, nonce_mode, nonces, outputs, *, h5_attrs=None):
    a, time_a, t0_a, p = power
    b, time_b, t0_b, q = trigger
    if p['timestamp_header'] != q['timestamp_header'] or not np.array_equal(time_a, time_b):
        raise RuntimeError('C1/C3 sequence trigger tables differ')
    if not all(math.isclose(d['dt'], 1/sample_rate, rel_tol=1e-4) for d in (p, q)):
        raise RuntimeError(f"Expected {sample_rate} S/s in both channels, observed {1/p['dt']}/{1/q['dt']}")
    slack_errors, events, rows, origins, cycles = [], [], [], [], []
    for index in range(len(nonces)):
        metadata = {'trigger_time_raw_hex': f"{p['timestamp_header']}:{time_a[index].hex()}"}
        make = lambda data, m, relative, source: Waveform(data, dict(m, **metadata, t0=float(relative), source=source))
        info = validate_trigger(make(a[index], p, t0_a[index], 'C1'), make(b[index], q, t0_b[index], 'C3'), 1.27)
        width = info['busy_width_seconds']
        c = round(width * CLOCK)
        error = abs(width - c/CLOCK)
        tolerance = max(5e-9, 2*p['dt'], 2*q['dt'])
        if not info['power_window_covers_busy'] or not MIN_CYCLES <= c <= MAX_CYCLES or error > tolerance:
            raise RuntimeError(f'Segment {index+1}: invalid C3-derived busy cycle count {c} ({error*1e9:.3f} ns error)')
        fall, rise = info['falling_edge_seconds'], info['rising_edge_seconds']
        start = math.floor((fall-MARGIN-t0_a[index])/p['dt'])
        stop = math.ceil((rise+MARGIN-t0_a[index])/p['dt'])+1
        if start < 0 or stop > a.shape[1]:
            raise RuntimeError(f'Segment {index+1}: acquisition does not cover both crop guards')
        rows.append(a[index, start:stop])
        origins.append(t0_a[index]+start*p['dt'])
        events.append([fall, rise])
        slack_errors.append(error)
        cycles.append(c)
    matrix = np.zeros((len(cycles), max(map(len, rows))), dtype='i2')
    for j, row in enumerate(rows):
        matrix[j, :len(row)] = row
    if np.any((matrix <= -32760) | (matrix >= 32760)):
        raise RuntimeError('C1 ADC reached the rails in a retained segment')
    paths = work / 'traces.h5', work / 'traces.partial.h5'
    with h5py.File(paths[1], 'x') as h5:
        h5.attrs.update(schema=f'{VARIANT}_sequence_batch_v1', complete=True,
                        fixed_input=nonce_mode == 'fixed', nonce_mode=nonce_mode,
                        dt_seconds=p['dt'], gain_v_per_code=p['gain'], offset_v=p['offset'],
                        trial=False, purpose='formal_capture', trigger_time_header=p['timestamp_header'],
                        expected_clock_hz=int(CLOCK), cycles_source='C3 measured busy pulse',
                        min_busy_cycles=MIN_CYCLES, max_busy_cycles=MAX_CYCLES,
                        retained_margin_seconds=MARGIN,
                        sample_storage='unfiltered native 2.5 GS/s int16 ADC codes')
        if h5_attrs:
            h5.attrs.update(h5_attrs)
        h5.create_dataset('traces', data=matrix, compression='lzf', shuffle=True, fletcher32=True)
        h5.create_dataset('valid_samples', data=np.asarray([len(r) for r in rows], dtype='u4'))
        h5.create_dataset('cycles', data=np.asarray(cycles, dtype='u2'))
        h5.create_dataset('t0_seconds', data=origins)
        h5.create_dataset('trigger_edges_seconds', data=events)
        h5.create_dataset('segment_trigger_time_seconds', data=time_a)
        h5.create_dataset('nonce', data=nonces, dtype='u1')
        h5.create_dataset('ciphertext', data=outputs[:, :16], dtype='u1')
        h5.create_dataset('tag', data=outputs[:, 16:], dtype='u1')
    with h5py.File(paths[1], 'r') as h5:
        if not np.array_equal(h5['traces'][:], matrix):
            raise RuntimeError('H5 waveform readback differs')
        if not np.array_equal(h5['nonce'][:], nonces) or not np.array_equal(h5['tag'][:], outputs[:, 16:]):
            raise RuntimeError('H5 feedback metadata readback differs')
    paths[1].replace(paths[0])
    return {'trace_path': str(paths[0]), 'h5_bytes': paths[0].stat().st_size,
            'h5_sha256': sha(paths[0]), 'saved_width': matrix.shape[1],
            'valid_samples_min': min(map(len, rows)), 'valid_samples_max': max(map(len, rows)),
            'cycles_min': min(cycles), 'cycles_max': max(cycles), 'cycles_mean': float(np.mean(cycles)),
            'cycles_source': 'C3 measured busy pulse',
            'max_busy_width_error_ns': max(slack_errors)*1e9,
            'trigger_spacing_ms_min': float(np.diff(time_a).min()*1000),
            'trigger_spacing_ms_median': float(np.median(np.diff(time_a))*1000),
            'channels': {'C1':p,'C3':q}}, cycles


def collect_batch(control, board, oracle, work, count, sample_rate, nonce_mode, nonce,
                  *, configured=None, campaign_meta=None):
    io = control.io
    if configured is None:
        configured = configure(control, count, sample_rate)
        save(work/'scope-configured.json', configured)
    if configured['properties']['Horizontal.SampleMode'].lower() != 'sequence' or configured['segments'] != count:
        raise RuntimeError(f"Scope accepted {configured['segments']} segments instead of {count}")
    actual_rate = float(configured['properties']['Horizontal.SampleRate'])
    if not math.isclose(actual_rate, sample_rate, rel_tol=1e-6):
        raise RuntimeError(f'Scope reports {actual_rate} S/s instead of {sample_rate} S/s')
    progress = {'state': 'capturing', 'requested': count, 'requested_sample_rate': sample_rate,
                'nonce_mode': nonce_mode, 'first_nonce': nonce.hex()}
    save(work/'status.json', progress)
    fixed_expected = oracle.encrypt(nonce) if nonce_mode == 'fixed' else None
    start = time.monotonic()
    wait_ready(io)
    armed = time.monotonic()
    inputs, outputs = [], []
    for index in range(count):
        output = task(board, nonce)
        expected = fixed_expected if fixed_expected is not None else oracle.encrypt(nonce)
        if output != expected:
            raise RuntimeError(f'NIST CT/tag mismatch at batch row {index}')
        inputs.append(nonce)
        outputs.append(output)
        if nonce_mode == 'tag-feedback':
            nonce = output[16:]
    jobs_done = time.monotonic()
    deadline = jobs_done + 10
    while not io.query('TRMD?').endswith('STOP'):
        if time.monotonic() > deadline:
            raise TimeoutError(f'Sequence did not complete after {count} board jobs')
        time.sleep(0.005)
    io.query('*OPC?')
    stopped = time.monotonic()
    payloads = {channel: io.query_binary(f'{channel}:WF? ALL') for channel in ('C1','C3')}
    transferred = time.monotonic()
    progress.update(state='validating', board_jobs=count, transfer_bytes=sum(map(len,payloads.values())))
    save(work/'status.json', progress)
    nonces = np.frombuffer(b''.join(inputs), dtype='u1').reshape(count, 16)
    values = np.frombuffer(b''.join(outputs), dtype='u1').reshape(count, 32)
    try:
        if nonce_mode == 'tag-feedback' and not np.array_equal(nonces[1:], values[:-1, 16:]):
            raise RuntimeError('Recorded nonce feedback differs from actual board tags')
        results, cycles = crop_channels(parse_sequence(payloads['C1'], count), parse_sequence(payloads['C3'], count),
                                        work, sample_rate, nonce_mode, nonces, values,
                                        h5_attrs=campaign_meta)
    except Exception:
        for channel, raw in payloads.items():
            (work/f'{channel}-rejected-vicp.bin').write_bytes(raw)
        raise
    finished = time.monotonic()
    save(work/'trigger-cycles.json', {'cycles': cycles, 'cycles_source': 'C3 measured busy pulse',
                                      'all_nist_outputs_match': True})
    progress.update(results, state='complete', validated_segments=count, last_tag=outputs[-1][16:].hex(),
                    arm_seconds=armed-start, board_seconds=jobs_done-armed,
                    scope_finalize_seconds=stopped-jobs_done, transfer_seconds=transferred-stopped,
                    split_validate_write_seconds=finished-transferred, batch_seconds=finished-start,
                    traces_per_second=count/(finished-start), c1_transfers=1, c3_transfers=1,
                    includes_programming=False)
    if campaign_meta:
        progress.update({k: v for k, v in campaign_meta.items() if k != 'scope_config_json'})
    save(work/'status.json', progress)
    print(json.dumps({k: progress[k] for k in ('state', 'requested', 'batch_seconds', 'traces_per_second',
                                              'h5_bytes', 'trace_path')}), flush=True)
    return progress, nonce



if __name__ == "__main__":
    raise SystemExit("Use campaign_resumable.py for formal tight ASCON capture")
