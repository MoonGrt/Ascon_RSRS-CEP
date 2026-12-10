#!/usr/bin/env python3
"""Checked direct-LBUS capture for frozen ASCON baseline and hiding variants.

The caller owns /tmp/sasebo-capture-FTAFYYMZ.lock for the entire campaign.
This module never acquires that lock and never programs or builds an FPGA.
"""
import contextlib
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import socket
import sys
import time

import h5py
import numpy as np

ROOT=next(p for p in Path(__file__).resolve().parents if (p/'AGENTS.md').is_file())
HERE=Path(__file__).resolve().parent
if not (HERE/'scope.py').exists():sys.path.insert(0,str(ROOT/'tmp/scripts/sasebo'))
from scope import Scope
from host import Board,FtdiTransport

KEY,NONCE,AD,PT,CT=0x100,0x110,0x120,0x140,0x180
FIXED=dict(key=bytes(range(16)),nonce=bytes(range(16,32)),
           ad=bytes(range(48,64)),plaintext=bytes(range(32,48)))
CYCLE_BOUNDS={'baseline':(53,53),'ncvcfb':(62,74),'rcsc':(55,61),'stall':(53,293)}
CLOCK_HZ=24_000_000
STOP=False


def atomic_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.new')
    temp.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n');temp.replace(path)


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


class Control:
    def __enter__(self):
        self.io=Scope.__new__(Scope);self.io._sequence=0
        self.io._socket=socket.create_connection(('10.101.15.128',1861),timeout=30)
        self.io._socket.settimeout(30)
        self.io._socket.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        return self
    def __exit__(self,*args):self.io._socket.close()
    def get(self,prop):return self.io._vbs(prop)
    def set(self,prop,value):self.io.write(f"VBS '{prop}={json.dumps(value)}'")
    def snapshot(self):
        props=['Horizontal.SampleMode','Horizontal.Maximize','Horizontal.SampleRate',
               'C1.EnhanceResType','C3.EnhanceResType','C1.AverageSweeps','C3.AverageSweeps']
        queries=['*IDN?','TRMD?','DISP?','TDIV?','TRDL?','TRSE?','BWL?',
                 'C1:VDIV?','C1:OFST?','C1:CPL?','C1:ATTN?','C3:TRLV?','C3:TRSL?']
        return dict(properties={p:self.get('app.Acquisition.'+p) for p in props},
                    commands={q:self.io.query(q) for q in queries})


def geometry(variant,margin=100e-9):
    low,high=CYCLE_BOUNDS[variant]
    busy=high/CLOCK_HZ
    target=max(2.6e-6,busy+4*margin)
    tdiv=2e-6 if variant=='stall' else .5e-6
    delay=-4e-6 if variant=='stall' else -.8e-6
    # LeCroy's negative TRDL moves the acquisition centre after the trigger:
    # parent interval = [-5*TDIV-TRDL, +5*TDIV-TRDL]. The whole zoom must fit
    # the parent record; otherwise rare maximum-wait jobs can lose their tail.
    parent_start,parent_end=-5*tdiv-delay,5*tdiv-delay
    zoom_start,zoom_end=busy/2-target/2,busy/2+target/2
    if not (parent_start<=zoom_start<=-margin and
            busy+margin<=zoom_end<=parent_end):
        raise ValueError('Scope geometry does not cover full zoom and worst-case busy margins')
    return dict(max_cycles=high,min_cycles=low,max_busy_seconds=busy,
                time_division=tdiv,trigger_delay=delay,
                parent_start=parent_start,parent_end=parent_end,
                zoom_center=busy/2,zoom_span=target,zoom_factor=10*tdiv/target)


def configure(config,variant,margin=100e-9):
    g=geometry(variant,margin)
    with Control() as c:
        before=c.snapshot();c.io.write('TRMD STOP')
        c.set('app.Acquisition.Horizontal.SampleMode','RealTime')
        c.set('app.Acquisition.Horizontal.Maximize','FixedSampleRate')
        c.io.write(f"TDIV {g['time_division']}");c.io.write(f"TRDL {g['trigger_delay']}")
        c.set('app.Acquisition.Horizontal.SampleRate',config['sample_rate'])
        for channel in ('C1','C3'):
            c.set(f'app.Acquisition.{channel}.AverageSweeps',1)
            c.set(f'app.Acquisition.{channel}.InterpolateType','Linear')
            c.set(f'app.Acquisition.{channel}.EnhanceResType',config['eres'] if channel=='C1' else 'None')
        for command in ('C1:CPL D50','C1:ATTN 1',f"C1:VDIV {config['scale']}",
                        f"C1:OFST {config['offset']}",'C3:TRSL NEG','C3:TRLV 1.27',
                        f"BWL C1,{config['bandwidth']}"):
            c.io.write(command)
        for zoom,source in (('Z1','C1'),('Z3','C3')):
            c.set(f'app.Zoom.{zoom}.Source',source);c.set(f'app.Zoom.{zoom}.View',True)
            c.set(f'app.Zoom.{zoom}.Zoom.HorCenter',g['zoom_center'])
            c.set(f'app.Zoom.{zoom}.Zoom.HorZoom',g['zoom_factor'])
        c.io.query('*OPC?')
        error=c.io.query('CMR?')
        if c.io._integer(error):raise RuntimeError('Scope rejected configuration: '+error)
        actual=c.snapshot()
        for name,value in [('Horizontal.SampleRate',config['sample_rate']),('C1.AverageSweeps',1),('C3.AverageSweeps',1)]:
            if not math.isclose(float(actual['properties'][name]),value,rel_tol=1e-9):raise RuntimeError('Scope property mismatch: '+name)
        for channel,expected in [('C1',config['eres']),('C3','None')]:
            if actual['properties'][channel+'.EnhanceResType'].lower()!=expected.lower():raise RuntimeError('ERes readback mismatch')
        if f"C1,{config['bandwidth']}" not in actual['commands']['BWL?'].upper():raise RuntimeError('Bandwidth mismatch')
        for query,value in [('C1:VDIV?',config['scale']),('C1:OFST?',config['offset']),
                            ('TDIV?',g['time_division']),('TRDL?',g['trigger_delay'])]:
            got=float(actual['commands'][query].split()[1])
            if not math.isclose(got,value,rel_tol=1e-5,abs_tol=1e-10):raise RuntimeError('Scope command mismatch: '+query)
        return dict(before=before,actual=actual,geometry=g)


class Oracle:
    def __init__(self,library):
        self.lib=ctypes.CDLL(str(library));self.fn=self.lib.crypto_aead_encrypt
        self.fn.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_ulonglong,
                         ctypes.c_void_p,ctypes.c_ulonglong,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p]
    def encrypt(self,nonce):
        out=ctypes.create_string_buffer(32);length=ctypes.c_ulonglong()
        code=self.fn(out,ctypes.byref(length),FIXED['plaintext'],16,FIXED['ad'],16,None,nonce,FIXED['key'])
        if code or length.value!=32:raise RuntimeError('NIST C oracle failed')
        return out.raw


class DirectBoard(Board):
    def initialize(self,variant,seed_hex):
        if (self.read16(4),self.read16(0xfffc))!=(0x8600,0xac02):raise RuntimeError('Wrong direct ASCON board identity')
        self.write16(2,4);self.write16(2,0)
        if self.read16(6)!=0:raise RuntimeError('Reset did not clear board status')
        capability=self.read16(0x212)
        expected_required=variant!='baseline'
        if bool(capability&8)!=expected_required:raise RuntimeError(f'Wrong seed capability for {variant}: {capability:#x}')
        if capability&7:raise RuntimeError('Seed state did not clear after reset')
        if expected_required:
            seed=bytes.fromhex(seed_hex or '')
            if len(seed)!=16 or not any(seed):raise ValueError('Defense requires independent nonzero 128-bit seed')
            self.write_bytes(0x200,seed);self.write16(0x210,1)
            deadline=time.monotonic()+self.timeout
            while True:
                status=self.read16(0x212)
                if status&2:raise RuntimeError('Defense seed rejected')
                if status&1:
                    if status&15!=9:raise RuntimeError('Unexpected seeded/busy capability')
                    break
                if time.monotonic()>deadline:raise TimeoutError('Seed commit timeout')
        for address,name in ((KEY,'key'),(AD,'ad'),(PT,'plaintext')):self.write_bytes(address,FIXED[name])

    def encrypt(self,variant):
        self.write16(2,1);deadline=time.monotonic()+self.timeout
        while True:
            status=self.read16(6)
            if status&1:
                if status&2:raise RuntimeError('Result published while board busy')
                break
            if time.monotonic()>deadline:raise TimeoutError('ASCON encryption timeout')
        result=self.read_bytes(CT,32);raw=self.read_bytes(8,4)
        cycles=int.from_bytes(raw[:2],'big')|(int.from_bytes(raw[2:],'big')<<16)
        low,high=CYCLE_BOUNDS[variant]
        if not low<=cycles<=high:raise RuntimeError(f'{variant} unexpected busy cycles: {cycles}, expected {low}..{high}')
        return result,cycles


class VariableBusyScope(Scope):
    def capture(self):
        # All freshness, timestamp, and trigger checks remain active. Width is
        # independently checked against this task's hardware cycle counter.
        self._trigger_width=None
        return super().capture()


def crop(wave,cycles,margin):
    m=wave.metadata;trig=m['trigger_validation']
    if not m['fresh_acquisition'] or not trig['power_window_covers_busy']:raise RuntimeError('Unverified/incomplete waveform')
    fall,rise=trig['falling_edge_seconds'],trig['rising_edge_seconds']
    tolerance=max(5e-9,2*trig['dt'])
    if abs(rise-fall-cycles/CLOCK_HZ)>tolerance:raise RuntimeError('C3 pulse does not match actual hardware cycles')
    first=math.ceil((fall-margin-m['t0'])/m['dt']);end=math.ceil((rise+margin-m['t0'])/m['dt'])
    if first<0 or end>len(wave.samples):raise RuntimeError('Requested busy margins omitted from power record')
    return wave.samples[first:end],m['t0']+first*m['dt'],(fall,rise)


def append_batch(h5,batch,start):
    end=start+len(batch)
    for ds in h5.values():ds.resize(end,axis=0)
    traces=np.zeros((len(batch),h5['traces'].shape[1]),dtype=np.int16)
    for i,row in enumerate(batch):traces[i,:len(row[0])]=row[0]
    h5['traces'][start:end]=traces
    h5['valid_samples'][start:end]=[len(r[0]) for r in batch]
    for name,values in [('nonce',[r[1] for r in batch]),('ciphertext',[r[2][:16] for r in batch]),
                        ('tag',[r[2][16:] for r in batch]),('trigger_timestamp',[r[5] for r in batch])]:
        h5[name][start:end]=np.frombuffer(b''.join(values),dtype=np.uint8).reshape(-1,16)
    h5['t0'][start:end]=[r[3] for r in batch];h5['trigger_edges'][start:end]=[r[4] for r in batch]
    h5['cycles'][start:end]=[r[6] for r in batch]


def capture(config,output,count,status_path,*,variant,library,provenance_files,seed_hex,
            mode='feedback',resume=False,initial_nonce=FIXED['nonce'],margin=100e-9,commit_rows=1000):
    """One final H5 per group; only CT/tag+fresh waveform-validated rows commit.

    A resumed segment resets/reseeds the PRNG and explicitly records that fact.
    Replaying the last accepted transaction restores the physical permutation
    register state; that warmup is not recorded as a new trace.
    """
    if variant not in CYCLE_BOUNDS or mode not in ('feedback','fixed'):raise ValueError('Unknown variant or input mode')
    if len(initial_nonce)!=16 or count<=0 or not 1<=commit_rows<=1000:raise ValueError('Invalid capture request')
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists() and not resume:raise FileExistsError(output)
    library=Path(library)
    files=[Path(p).resolve() for p in provenance_files]
    hashes={str(p.relative_to(ROOT)):sha(p) for p in files}
    oracle=Oracle(library);started=time.monotonic();stamp=datetime.now(timezone.utc).isoformat()
    n=start_count=0;h5=None;state='starting';error=None;batch=[];nonce=initial_nonce
    total_prior_seconds=0.;minimum=None;maximum=None;cycle_sum=0
    timings=dict(nonce_write=0.,arm=0.,board=0.,reference=0.,scope=0.)
    def status():
        elapsed=time.monotonic()-started
        value=dict(state=state,variant=variant,completed_count=n,planned_count=count,
                   session_start_count=start_count,session_elapsed_seconds=elapsed,
                   elapsed_seconds=total_prior_seconds+elapsed,traces_per_second=(n-start_count)/elapsed if elapsed else 0.,
                   started_utc=stamp,updated_utc=datetime.now(timezone.utc).isoformat(),h5=str(output.resolve()),
                   file_bytes=output.stat().st_size if output.exists() else 0,configuration=config,
                   input_mode=mode,group_label='random' if mode=='feedback' else 'fixed',
                   reference_verified_rows=n,cycle_min=minimum,cycle_max=maximum,
                   cycle_mean=cycle_sum/n if n else None,timings_seconds=timings,error=error)
        atomic_json(status_path,value);return value
    def flush():
        nonlocal n,minimum,maximum,cycle_sum
        if not batch:return
        cs=[r[6] for r in batch]
        append_batch(h5,batch,n);n+=len(batch);batch.clear()
        minimum=min(cs) if minimum is None else min(minimum,min(cs));maximum=max(cs) if maximum is None else max(maximum,max(cs));cycle_sum+=sum(cs)
        h5.attrs.modify('committed_count',n)
        h5.attrs['cycle_min']=minimum;h5.attrs['cycle_max']=maximum;h5.attrs['cycle_sum']=cycle_sum
        h5.attrs['elapsed_seconds']=total_prior_seconds+time.monotonic()-started
        h5.flush();status()
    status()
    try:
        if resume and output.exists():
            h5=h5py.File(output,'r+')
            if (json.loads(h5.attrs['config_json'])!=config or int(h5.attrs['planned_count'])!=count
                    or h5.attrs['variant']!=variant or h5.attrs['input_mode']!=mode):raise RuntimeError('Resume configuration/count/variant/mode mismatch')
            for name,value in FIXED.items():
                wanted=initial_nonce if name=='nonce' else value
                if h5.attrs[name+'_hex']!=wanted.hex():raise RuntimeError('Resume fixed-input mismatch')
            if json.loads(h5.attrs['sources_sha256_json'])!=hashes or h5.attrs['reference_sha256']!=sha(library):raise RuntimeError('Resume frozen provenance mismatch')
            n=int(h5.attrs['committed_count']);start_count=n
            if n>count:raise RuntimeError('Committed extent exceeds request')
            for ds in h5.values():
                if len(ds)<n:raise RuntimeError('Invalid committed dataset extent')
                ds.resize(n,axis=0)
            total_prior_seconds=float(h5.attrs.get('elapsed_seconds',0.))
            if n:
                cs=h5['cycles'][:n];minimum=int(cs.min());maximum=int(cs.max());cycle_sum=int(cs.astype(np.uint64).sum())
            if n==count and h5.attrs['complete']:
                state='complete';return status()
        initial=configure(config,variant,margin)
        from pyftdi.usbtools import UsbTools
        UsbTools.flush_cache()
        with contextlib.closing(FtdiTransport(serial='FTAFYYMZ',backend='pyftdi',timeout=3)) as transport:
            board=DirectBoard(transport,timeout=3);board.initialize(variant,seed_hex)
            segment=dict(utc=stamp,committed_count=n,seed_hex=seed_hex if variant!='baseline' else None,
                         reset=True,prng_reseed=variant!='baseline',warmup_replayed_last_job=bool(n),
                         continuity='nonce chain continues; PRNG is reseeded for this explicitly recorded segment')
            calibration=None
            if h5 is not None:
                calibration=tuple(float(h5.attrs[k]) for k in ('dt','gain','offset'))
                if n:
                    previous=h5['nonce'][n-1].tobytes();board.write_bytes(NONCE,previous)
                    result,_=board.encrypt(variant)
                    if result!=oracle.encrypt(previous) or result!=h5['ciphertext'][n-1].tobytes()+h5['tag'][n-1].tobytes():raise RuntimeError('Resume replay failed')
                    nonce=result[16:] if mode=='feedback' else initial_nonce
                segments=json.loads(h5.attrs.get('segments_json','[]'));segments.append(segment)
                h5.attrs['segments_json']=json.dumps(segments);h5.flush()
            state='running';status()
            with VariableBusyScope(host='10.101.15.128',source='Z1',timeout=30,fast=True) as scope:
                if n:scope._last_trigger=h5['trigger_timestamp'][n-1].tobytes().hex()
                for i in range(n,count):
                    if STOP:break
                    if mode=='fixed' and nonce!=initial_nonce:raise RuntimeError('Fixed-group nonce changed')
                    a=time.monotonic();board.write_bytes(NONCE,nonce);b=time.monotonic()
                    scope.arm();c=time.monotonic();actual,cycles=board.encrypt(variant);d=time.monotonic()
                    if actual!=oracle.encrypt(nonce):raise RuntimeError(f'NIST ciphertext/tag mismatch at {i}')
                    e=time.monotonic();wave=scope.capture();f=time.monotonic()
                    for k,duration in zip(timings,(b-a,c-b,d-c,e-d,f-e)):timings[k]+=duration
                    data,t0,edges=crop(wave,cycles,margin);m=wave.metadata
                    if not math.isclose(m['dt']*config['sample_rate'],1.,rel_tol=1e-5):raise RuntimeError('Actual waveform sampling interval mismatch')
                    if h5 is None:
                        width=math.ceil((CYCLE_BOUNDS[variant][1]/CLOCK_HZ+2*margin)/m['dt'])+8
                        if width>=65536:raise RuntimeError('Trace extent exceeds uint16 valid_samples')
                        h5=h5py.File(output,'x')
                        h5.attrs.update(schema='ascon_campaign_v1',variant=variant,input_mode=mode,
                            group_label='random' if mode=='feedback' else 'fixed',complete=False,committed_count=0,
                            planned_count=count,started_utc=stamp,elapsed_seconds=0.,clock_hz=CLOCK_HZ,
                            nonce_rule='nonce[i+1] = tag[i]' if mode=='feedback' else 'nonce[i] = fixed initial nonce',
                            dt=m['dt'],gain=m['gain'],offset=m['offset'],margin_seconds=margin,nominal_bits=m['nominal_bits'],
                            voltage_formula='traces * gain - offset',time_formula='t0[i] + j*dt; only j<valid_samples[i]',
                            config_json=json.dumps(config),readback_json=json.dumps(initial),scope_json=json.dumps(scope.metadata),
                            first_waveform_json=json.dumps(m),reference_sha256=sha(library),sources_sha256_json=json.dumps(hashes),
                            segments_json=json.dumps([segment]),defense_parameters='CM_ENABLE=WAIT_ENABLE=AUX_ENABLE=1; CFU_ENABLE=0',
                            defense_prng='explicit independent seed, xorshift prototype; segment reseeds recorded')
                        for name,value in FIXED.items():h5.attrs[name+'_hex']=(initial_nonce if name=='nonce' else value).hex()
                        for name,dtype,trailing in [('traces','i2',(width,)),('valid_samples','u2',()),('nonce','u1',(16,)),
                            ('ciphertext','u1',(16,)),('tag','u1',(16,)),('trigger_timestamp','u1',(16,)),
                            ('t0','f8',()),('trigger_edges','f8',(2,)),('cycles','u2',())]:
                            h5.create_dataset(name,shape=(0,)+trailing,maxshape=(None,)+trailing,dtype=dtype,
                                              chunks=(64,)+trailing,compression='lzf',shuffle=True,fletcher32=True)
                        calibration=(m['dt'],m['gain'],m['offset'])
                    if (m['dt'],m['gain'],m['offset'])!=calibration:raise RuntimeError('Waveform calibration changed within a group')
                    if len(data)>h5['traces'].shape[1]:raise RuntimeError('Waveform exceeds variant busy bound')
                    batch.append((data,nonce,actual,t0,edges,bytes.fromhex(m['trigger_time_raw_hex']),cycles))
                    nonce=actual[16:] if mode=='feedback' else initial_nonce
                    if len(batch)>=commit_rows or i+1==count:flush()
                flush();state='complete' if n==count else 'stopped'
                if h5 is not None:
                    h5.attrs.modify('complete',n==count);h5.attrs['elapsed_seconds']=total_prior_seconds+time.monotonic()-started;h5.flush()
    except BaseException as exc:
        state='failed';error=repr(exc)
        if h5 is not None and batch:flush()
        raise
    finally:
        if h5 is not None:h5.close()
        status()
    return status()
