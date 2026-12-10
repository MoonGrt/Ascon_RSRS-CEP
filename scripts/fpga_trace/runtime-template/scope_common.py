#!/usr/bin/env python3
"""Checked ASCON capture with fixed inputs or nonce <- previous tag."""
import argparse
import contextlib
import ctypes
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
from pathlib import Path
import signal
import socket
import sys
import time

import h5py
import numpy as np

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').exists())
sys.path.insert(0, str(Path(__file__).resolve().parent))
from data_paths import resolve_data_path
from scope import Scope
from host import Board, FtdiTransport

KEY, NONCE, AD, PT, CT = 0x100, 0x110, 0x120, 0x140, 0x180
from capture_primitives import FIXED
STOP = False


def atomic_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.new')
    temp.write_text(json.dumps(value, indent=2) + '\n'); temp.replace(path)


@contextlib.contextmanager
def board_lock():
    with open('/tmp/sasebo-capture-FTAFYYMZ.lock', 'a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock.seek(0); lock.truncate(); lock.write(str(__import__('os').getpid())); lock.flush()
        yield


class Control:
    """Explicit VICP configuration, without acquisition or display side effects."""
    def __enter__(self):
        self.io = Scope.__new__(Scope); self.io._sequence = 0
        self.io._socket = socket.create_connection(('10.101.15.128', 1861), timeout=30)
        self.io._socket.settimeout(30)
        self.io._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return self

    def __exit__(self, *args): self.io._socket.close()
    def get(self, prop): return self.io._vbs(prop)
    def set(self, prop, value):
        self.io.write(f"VBS '{prop}={json.dumps(value)}'")

    def snapshot(self):
        properties = ['Horizontal.SampleMode', 'Horizontal.Maximize', 'Horizontal.SampleRate',
                      'C1.EnhanceResType', 'C3.EnhanceResType', 'C1.AverageSweeps', 'C3.AverageSweeps']
        commands = ['*IDN?', 'TRMD?', 'DISP?', 'TDIV?', 'TRDL?', 'TRSE?', 'BWL?',
                    'C1:VDIV?', 'C1:OFST?', 'C1:CPL?', 'C1:ATTN?', 'C3:TRLV?', 'C3:TRSL?']
        return dict(properties={p: self.get('app.Acquisition.' + p) for p in properties},
                    commands={q: self.io.query(q) for q in commands})


def configure(config):
    with Control() as c:
        before = c.snapshot(); c.io.write('TRMD STOP')
        c.set('app.Acquisition.Horizontal.SampleMode', 'RealTime')
        c.set('app.Acquisition.Horizontal.Maximize', 'FixedSampleRate')
        c.io.write('TDIV 5e-7'); c.io.write('TRDL -8e-7')
        c.set('app.Acquisition.Horizontal.SampleRate', config['sample_rate'])
        for channel in ('C1', 'C3'):
            c.set(f'app.Acquisition.{channel}.AverageSweeps', 1)
            c.set(f'app.Acquisition.{channel}.InterpolateType', 'Linear')
            c.set(f'app.Acquisition.{channel}.EnhanceResType', config['eres'] if channel == 'C1' else 'None')
        for command in ('C1:CPL D50', 'C1:ATTN 1',
                        f"C1:VDIV {config['scale']}", f"C1:OFST {config['offset']}",
                        'C3:TRSL NEG', 'C3:TRLV 1.27', f"BWL C1,{config['bandwidth']}"):
            c.io.write(command)
        for zoom, source in (('Z1', 'C1'), ('Z3', 'C3')):
            c.set(f'app.Zoom.{zoom}.Source', source)
            c.set(f'app.Zoom.{zoom}.View', True)
            c.set(f'app.Zoom.{zoom}.Zoom.HorCenter', 53 / 24e6 / 2)
            c.set(f'app.Zoom.{zoom}.Zoom.HorZoom', 5e-6 / 2.6e-6)
        c.io.query('*OPC?')
        error = c.io.query('CMR?')
        if c.io._integer(error): raise RuntimeError('Scope rejected configuration: ' + error)
        actual = c.snapshot()
        for p, expected in [('Horizontal.SampleRate', config['sample_rate']), ('C1.AverageSweeps', 1)]:
            if float(actual['properties'][p]) != expected:
                raise RuntimeError(f'Unexpected readback {p}: {actual}')
        if actual['properties']['C1.EnhanceResType'].lower() != config['eres'].lower():
            raise RuntimeError('ERes readback mismatch')
        if f"C1,{config['bandwidth']}" not in actual['commands']['BWL?'].upper():
            raise RuntimeError('Bandwidth readback mismatch')
        for command, value in [('C1:VDIV?',config['scale']),('C1:OFST?',config['offset'])]:
            got=float(actual['commands'][command].split()[1])
            if not math.isclose(got,value,rel_tol=1e-5,abs_tol=1e-7):
                raise RuntimeError(f'{command} wanted {value}, read back {got}')
        return dict(before=before, actual=actual)


class Oracle:
    def __init__(self, library=None):
        library = library or ROOT / 'build/ascon-lbus-fsm/libnist_reference.so'
        self.lib = ctypes.CDLL(str(library)); self.fn = self.lib.crypto_aead_encrypt
        self.fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulonglong,
                           ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]

    def encrypt(self, nonce):
        out = ctypes.create_string_buffer(32); length = ctypes.c_ulonglong()
        rc = self.fn(out, ctypes.byref(length), FIXED['plaintext'], 16, FIXED['ad'], 16,
                     None, nonce, FIXED['key'])
        if rc != 0 or length.value != 32: raise RuntimeError('C reference failure')
        return out.raw


class DirectBoard(Board):
    def initialize(self):
        if (self.read16(4), self.read16(0xfffc)) != (0x8600, 0xac02):
            raise RuntimeError('Board does not contain the verified direct ASCON image')
        self.write16(2, 4); self.write16(2, 0)
        for address, name in ((KEY, 'key'), (AD, 'ad'), (PT, 'plaintext')):
            self.write_bytes(address, FIXED[name])

    def encrypt(self):
        self.write16(2, 1); deadline = time.monotonic() + self.timeout
        while True:
            status = self.read16(6)
            if status & 1:
                if status & 2: raise RuntimeError('Board busy with published output')
                break
            if time.monotonic() > deadline: raise TimeoutError('ASCON board timeout')
        result = self.read_bytes(CT, 32)
        # Read both adjacent cycle halfwords in one USB transaction.
        cycles = self.read_bytes(8, 4)
        if cycles != b'\x00\x35\x00\x00': raise RuntimeError(f'Unexpected cycles {cycles.hex()}')
        return result


def crop(wave, margin):
    m = wave.metadata; trig = m['trigger_validation']
    if not m['fresh_acquisition'] or not trig['power_window_covers_busy']:
        raise RuntimeError('Unverified/incomplete waveform')
    fall, rise = trig['falling_edge_seconds'], trig['rising_edge_seconds']
    if abs((rise - fall) - 53 / 24e6) > 5e-9: raise RuntimeError('Wrong busy pulse width')
    first = math.ceil((fall - margin - m['t0']) / m['dt'])
    end = math.ceil((rise + margin - m['t0']) / m['dt'])
    if first < 0 or end > len(wave.samples): raise RuntimeError('Power window omits requested margins')
    return wave.samples[first:end], m['t0'] + first * m['dt'], (fall, rise)


def capture(config, output, count, status_path, margin=100e-9, library=None, preview=False, resume=False,
            mode='feedback', reference_random=None):
    """Never retry/advance silently; only the physically verified tag advances the chain."""
    global STOP
    if mode not in ('feedback','fixed'): raise ValueError('Unknown input mode')
    nonce_rule='nonce[i+1] = tag[i]' if mode=='feedback' else 'nonce[i] = '+FIXED['nonce'].hex()
    output = Path(output); output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not resume: raise FileExistsError(output)
    started = time.monotonic(); n = 0; start_count=0; state = 'starting'; h5 = None; error = None
    stamp = datetime.now(timezone.utc).isoformat(); timings = dict(nonce_write=0., arm=0., board=0., reference=0., scope=0.)
    oracle = Oracle(library)
    reference_calibration=None
    if reference_random is not None:
        with h5py.File(reference_random,'r') as reference:
            if not reference.attrs['complete']:raise RuntimeError('Random reference is incomplete')
            for key,value in FIXED.items():
                if reference.attrs[key+'_hex']!=value.hex():raise RuntimeError('Random reference fixed-input mismatch')
            reference_calibration=tuple(float(reference.attrs[key]) for key in ('dt','gain','offset'))

    def status():
        elapsed = time.monotonic() - started
        value = dict(state=state, completed_count=n, planned_count=count, elapsed_seconds=elapsed,
                     traces_per_second=(n-start_count) / elapsed if elapsed else 0,
                     session_start_count=start_count, started_utc=stamp,
                     input_mode=mode, group_label='fixed' if mode=='fixed' else 'random',
                     reference_random_h5=str(reference_random) if reference_random else None,
                     reference_verified_rows=n,
                     updated_utc=datetime.now(timezone.utc).isoformat(), h5=str(output.resolve()),
                     file_bytes=output.stat().st_size if output.exists() else 0,
                     configuration=config, timings_seconds=timings, error=error)
        atomic_json(status_path, value); return value

    with board_lock(), contextlib.closing(FtdiTransport(serial='FTAFYYMZ', backend='pyftdi', timeout=3)) as transport:
        initial = configure(config)
        board = DirectBoard(transport, timeout=3); board.initialize()
        nonce = FIXED['nonce']; batch = []; state = 'running'; status()
        try:
            if resume and output.exists():
                h5=h5py.File(output,'r+')
                if json.loads(h5.attrs['config_json'])!=config or int(h5.attrs['planned_count'])!=count:
                    raise RuntimeError('Resume configuration/count mismatch')
                if h5.attrs.get('input_mode','feedback')!=mode:
                    raise RuntimeError('Resume input mode mismatch')
                for key,value in FIXED.items():
                    if h5.attrs[key+'_hex']!=value.hex():raise RuntimeError('Resume fixed-input mismatch')
                n=int(h5.attrs['committed_count'])
                start_count=n
                for ds in h5.values():
                    if len(ds)<n:raise RuntimeError('H5 committed extent is invalid')
                    ds.resize(n,axis=0)
                calibration=tuple(float(h5.attrs[key]) for key in ('dt','gain','offset'))
                if n:
                    prior_nonce=h5['nonce'][n-1].tobytes();board.write_bytes(NONCE,prior_nonce)
                    prior_result=board.encrypt()
                    if prior_result!=oracle.encrypt(prior_nonce) or prior_result!=h5['ciphertext'][n-1].tobytes()+h5['tag'][n-1].tobytes():
                        raise RuntimeError('Resume replay mismatch')
                    nonce=prior_result[16:] if mode=='feedback' else FIXED['nonce']
                segments=json.loads(h5.attrs.get('resume_segments_json','[]'))
                segments.append(dict(utc=stamp,committed_count=n,warmup_replayed_last_job=bool(n)))
                h5.attrs['resume_segments_json']=json.dumps(segments)
                h5.flush();status()
            with Scope(host='10.101.15.128', source='Z1', timeout=30, fast=True) as scope:
                if n:scope._last_trigger=h5['trigger_timestamp'][n-1].tobytes().hex()
                for i in range(n,count):
                    if STOP: break
                    if mode=='fixed' and nonce!=FIXED['nonce']:raise RuntimeError('Fixed nonce changed')
                    a=time.monotonic(); board.write_bytes(NONCE, nonce); b=time.monotonic()
                    scope.arm(); c=time.monotonic(); actual=board.encrypt(); d=time.monotonic()
                    if actual != oracle.encrypt(nonce): raise RuntimeError(f'CT/tag mismatch at index {i}')
                    e=time.monotonic(); wave=scope.capture(); f=time.monotonic()
                    for key, duration in zip(timings, (b-a,c-b,d-c,e-d,f-e)): timings[key]+=duration
                    data, t0, edges = crop(wave, margin); m=wave.metadata
                    if reference_calibration is not None and (m['dt'],m['gain'],m['offset'])!=reference_calibration:
                        raise RuntimeError('Random/fixed waveform calibration mismatch')
                    if preview:
                        volts=wave.samples.astype(float)*m['gain']-m['offset']
                        print(json.dumps(dict(index=i, metadata=m, min=float(volts.min()), max=float(volts.max()),
                                              mean=float(volts.mean()), std=float(volts.std()))), flush=True)
                    if h5 is None:
                        h5=h5py.File(output, 'x'); width=math.ceil((53/24e6+2*margin)/m['dt'])+8
                        h5.attrs.update(schema='ascon_tag_feedback_v1' if mode=='feedback' else 'ascon_fixed_input_v1',
                            input_mode=mode,group_label='fixed' if mode=='fixed' else 'random',
                            complete=False, committed_count=0,
                            planned_count=count, started_utc=stamp, nonce_rule=nonce_rule,
                            dt=m['dt'], gain=m['gain'], offset=m['offset'], margin_seconds=margin,
                            nominal_bits=m['nominal_bits'], voltage_formula='traces * gain - offset',
                            time_formula='t0[i] + j * dt; only j < valid_samples[i]',
                            config_json=json.dumps(config), readback_json=json.dumps(initial),
                            scope_json=json.dumps(scope.metadata), first_waveform_json=json.dumps(m),
                            reference_sha256=hashlib.sha256(Path(library or ROOT/'build/ascon-lbus-fsm/libnist_reference.so').read_bytes()).hexdigest())
                        files=[ROOT/'rtl/verilog/ascon.sv',ROOT/'rtl/verilog/lbus.sv',ROOT/'rtl/verilog/top_ascon.sv',
                               ROOT/'build/ascon-lbus-fsm/top_ascon.bit',Path(__file__)]
                        h5.attrs['sources_sha256_json']=json.dumps({str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in files})
                        for key,value in FIXED.items(): h5.attrs[key+'_hex']=value.hex()
                        if reference_random is not None:h5.attrs['reference_random_h5']=str(reference_random)
                        for name, dtype, trailing in [('traces','i2',(width,)), ('valid_samples','u2',()),
                            ('nonce','u1',(16,)), ('ciphertext','u1',(16,)), ('tag','u1',(16,)),
                            ('trigger_timestamp','u1',(16,)), ('t0','f8',()), ('trigger_edges','f8',(2,))]:
                            h5.create_dataset(name, shape=(0,)+trailing, maxshape=(None,)+trailing,
                                dtype=dtype, chunks=(64,)+trailing, compression='lzf', shuffle=True, fletcher32=True)
                        calibration=(m['dt'],m['gain'],m['offset'])
                    if (m['dt'],m['gain'],m['offset']) != calibration: raise RuntimeError('Waveform calibration changed mid-run')
                    if len(data) > h5['traces'].shape[1]: raise RuntimeError('Unexpected waveform length')
                    batch.append((data,nonce,actual,t0,edges,bytes.fromhex(m['trigger_time_raw_hex'])))
                    nonce=actual[16:] if mode=='feedback' else FIXED['nonce']
                    if len(batch)>=1000 or i+1==count or STOP:
                        append_batch(h5, batch, n); n+=len(batch); batch.clear()
                        h5.attrs.modify('committed_count',n); h5.flush(); status()
                        if n%10000==0: print(json.dumps(status()),flush=True)
                if batch:
                    append_batch(h5,batch,n); n+=len(batch); batch.clear()
                state='complete' if n==count else 'stopped'
                if h5 is not None:
                    h5.attrs.modify('committed_count',n); h5.attrs.modify('complete',n==count)
                    h5.attrs['elapsed_seconds']=time.monotonic()-started; h5.flush()
        except BaseException as exc:
            state='failed'; error=repr(exc)
            # Preserve only fully validated rows; unaccepted hardware events do not enter H5.
            if h5 is not None and batch:
                append_batch(h5,batch,n); n+=len(batch); batch.clear(); h5.attrs.modify('committed_count',n)
            raise
        finally:
            if h5 is not None: h5.close()
            status()
    return status()


def append_batch(h5, batch, start):
    if h5.attrs.get('input_mode')=='fixed':
        expected_nonce=bytes.fromhex(h5.attrs['nonce_hex'])
        expected_result=batch[0][2]
        if any(b[1]!=expected_nonce or b[2]!=expected_result for b in batch):
            raise RuntimeError('Fixed batch contains inconsistent nonce/ciphertext/tag')
    end=start+len(batch)
    for ds in h5.values(): ds.resize(end,axis=0)
    traces=np.zeros((len(batch),h5['traces'].shape[1]),dtype=np.int16)
    for i, row in enumerate(batch): traces[i,:len(row[0])]=row[0]
    h5['traces'][start:end]=traces
    h5['valid_samples'][start:end]=[len(b[0]) for b in batch]
    for name, values in [('nonce',[b[1] for b in batch]), ('ciphertext',[b[2][:16] for b in batch]),
                         ('tag',[b[2][16:] for b in batch]),('trigger_timestamp',[b[5] for b in batch])]:
        h5[name][start:end]=np.frombuffer(b''.join(values),dtype=np.uint8).reshape(-1,16)
    h5['t0'][start:end]=[b[3] for b in batch]; h5['trigger_edges'][start:end]=[b[4] for b in batch]


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True); parser.add_argument('--count',type=int,required=True)
    parser.add_argument('--status',type=Path,required=True); parser.add_argument('--preview',action='store_true')
    parser.add_argument('--library',type=Path)
    parser.add_argument('--mode',choices=('feedback','fixed'),default='feedback')
    parser.add_argument('--reference-random',type=Path)
    parser.add_argument('--resume',action='store_true',help='Resume committed rows, replaying the last job once to restore retained RTL state')
    args=parser.parse_args()
    def stop(*_):
        global STOP
        STOP=True
    signal.signal(signal.SIGINT,stop); signal.signal(signal.SIGTERM,stop)
    result=capture(json.loads(args.config.read_text()),args.output,args.count,args.status,
                   library=args.library,preview=args.preview,resume=args.resume,mode=args.mode,
                   reference_random=args.reference_random)
    print(json.dumps(result),flush=True)


if __name__=='__main__': main()
