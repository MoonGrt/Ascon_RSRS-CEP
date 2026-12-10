#!/usr/bin/env python3
"""100-frame sequence capture of the current direct-LBUS BRSS4."""
from __future__ import annotations
import argparse
from contextlib import closing
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

ROOT = next(p for p in Path(__file__).resolve().parents if (p/'AGENTS.md').is_file())
HERE = Path(__file__).resolve().parent
BATCH = 100
KEY_HEX = '00112233445566778899aabbccddeeff'
VARIANT = 'brss4'
MIN_CYCLES, MAX_CYCLES = 49, 97
TOTAL = 1_010_000
TIME_DIVISION, TRIGGER_DELAY = 5e-7, -2.2e-6
OFFSET = -.9884
SCALE = .002


def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
    return module


base=load('_brss4_capture_base', ROOT/'tmp/init-baseline-capture/launch.py' if HERE.name=='brss4-scope' else HERE/'base.py')
save,sha=base.save,base.sha


def prepare(work,data):
    if not work.is_relative_to(ROOT/'build') or not data.is_relative_to(work):
        raise ValueError('Capture must live in its own build directory')
    if data.exists() or (work/'runtime').exists() or (work/'task.json').exists():
        raise FileExistsError('Use the existing run with --resume')
    image=work/'image'
    bitstream=image/'top_ascon.bit'
    metrics=json.loads((image/'metrics.json').read_text())
    if (metrics['state']!='pass' or metrics['top']!='top_ascon' or metrics['sboxes']!=64):
        raise RuntimeError('Need a verified direct-LBUS FPGA image')
    source_files=work/'source'
    frozen_core=source_files/'ascon_brss.sv'
    if sha(frozen_core)!=sha(ROOT/'rtl/verilog/ascon/ascon_brss4.sv'):
        raise RuntimeError('BRSS4 RTL changed since the bitstream was built')
    for line in (work/'source-sha256.txt').read_text().splitlines():
        digest,filename=line.split(maxsplit=1)
        if sha(source_files/Path(filename).name)!=digest:
            raise RuntimeError('Frozen FPGA source changed: '+filename)
    runtime=work/'runtime'
    runtime.mkdir()
    data.mkdir()
    latest=ROOT/'tmp/riscv-tight-three-newkey/runtime'
    for name in ('scope.py','host.py','capture_primitives.py','scope_common.py','data_paths.py','program.py','program.tcl'):
        shutil.copy2(latest/name,runtime/name)
    shutil.copy2(base.__file__,runtime/'base.py')
    shutil.copy2(__file__,runtime/'sequence.py')
    direct=(ROOT/'data/ascon/init/capture/runtime/capture.py').read_text()
    direct=direct.replace('key=bytes(range(16))',f"key=bytes.fromhex('{KEY_HEX}')")
    direct=direct.replace('CYCLE_BOUNDS={',f"CYCLE_BOUNDS={{'brss4':({MIN_CYCLES},{MAX_CYCLES}),")
    direct=direct.replace("expected_required=variant!='baseline'", "expected_required=variant not in ('baseline','brss4')")
    direct=direct.replace("if capability&7:raise RuntimeError('Seed state did not clear after reset')",
                          "if capability&7 != 1:raise RuntimeError('Core was not ready after reset')")
    (runtime/'capture.py').write_text(direct)
    sequence=(latest/'capture.py').read_text().replace('RISC-V','direct-LBUS BRSS4')
    sequence=sequence.replace('-0.9854',str(OFFSET)).replace('-.9854',str(OFFSET))
    sequence=sequence.replace('C1:VDIV 0.001',f'C1:VDIV {SCALE}').replace("split()[1]), .001, rel_tol",f"split()[1]), {SCALE}, rel_tol")
    sequence=sequence.replace('TDIV 2e-6',f'TDIV {TIME_DIVISION}').replace('TRDL -8e-6',f'TRDL {TRIGGER_DELAY}')
    sequence=sequence.replace('math.isclose(tdiv, 2e-6',f'math.isclose(tdiv, {TIME_DIVISION}').replace('abs(delay + 8e-6)',f'abs(delay - ({TRIGGER_DELAY}))')
    (runtime/'sequence_capture.py').write_text(sequence)
    primitives=runtime/'capture_primitives.py'
    primitives.write_text(primitives.read_text().replace('CYCLE_BOUNDS = {',f"CYCLE_BOUNDS = {{'brss4':({MIN_CYCLES},{MAX_CYCLES}),"))
    reference=work/'reference'
    shutil.copytree(ROOT/'source/ascon-c/crypto_aead/asconaead128/ref',reference)
    shutil.copy2(ROOT/'source/ascon-c/tests/crypto_aead.h',reference)
    library=work/'libnist_reference.so'
    with (work/'reference-build.log').open('w') as log:
        subprocess.run(['gcc','-shared','-fPIC','-O2','-I'+str(reference),str(reference/'aead.c'),'-o',str(library)],
                       stdout=log,stderr=subprocess.STDOUT,check=True,timeout=60)
    task=dict(schema='brss4_sequence_capture_v1',work=str(work),data=str(data),batch_size=BATCH,
              groups=[dict(id='random',mode='feedback',count=1_000_000,h5=str(data/'random.h5')),
                      dict(id='fixed',mode='fixed',count=10_000,h5=str(data/'fix.h5'))],
              key_hex=KEY_HEX,clock_hz=24000000,busy_cycles=[MIN_CYCLES,MAX_CYCLES],
              bitstream=str(bitstream),bitstream_sha256=sha(bitstream),
              library=str(library),library_sha256=sha(library),image_metrics=metrics,
              source_sha256={str(p.relative_to(work)):sha(p) for parent in (source_files,reference) for p in parent.iterdir() if p.is_file()},
              runtime_sha256={p.name:sha(p) for p in runtime.iterdir() if p.is_file()},
              config=dict(base.CONFIG,scale=SCALE,offset=OFFSET,time_division=TIME_DIVISION,trigger_delay=TRIGGER_DELAY),
              protocol='Random nonce[i+1]=tag[i]; fixed nonce/AD/plaintext; same test key and AD/plaintext in both groups',
              scheduler='LFSR runs continuously including during LBUS reset; the bitstream initializes the seed',
              scope_restore=False,prepared_utc=base.utc())
    save(work/'task.json',task)
    shutil.copy2(work/'task.json',data/'task.json')
    return task


def verify(work):
    task=json.loads((work/'task.json').read_text())
    if (task['batch_size']!=BATCH or task['schema']!='brss4_sequence_capture_v1' or
            task['key_hex']!=KEY_HEX or sum(group['count'] for group in task['groups'])!=TOTAL):
        raise RuntimeError('Not the frozen BRSS4 capture contract')
    for folder,key in ((work,'source_sha256'),(work/'runtime','runtime_sha256')):
        for name,digest in task[key].items():
            if sha(folder/name)!=digest:raise RuntimeError('Frozen file changed: '+str(folder/name))
    for name in ('bitstream','library'):
        if sha(Path(task[name]))!=task[name+'_sha256']:raise RuntimeError('Frozen '+name+' changed')
    return task


def runtime_modules(work):
    sys.path.insert(0,str(work/'runtime'))
    os.environ['ASCON_CAPTURE_VARIANT']=VARIANT
    seq=load('_init_sequence_capture',work/'runtime/sequence_capture.py')
    direct=load('_init_direct_capture',work/'runtime/capture.py')
    if seq.VARIANT!=VARIANT or (seq.MIN_CYCLES,seq.MAX_CYCLES)!=(MIN_CYCLES,MAX_CYCLES):
        raise RuntimeError('Sequence crop does not enforce the BRSS4 busy bounds')
    if direct.FIXED['key'].hex()!=KEY_HEX or seq.common.FIXED!=direct.FIXED:
        raise RuntimeError('Direct board and sequence reference inputs differ')
    return seq,direct


def fingerprint(config):
    return dict(properties=config['properties'],segments=config['segments'],
                commands={k:v for k,v in config['commands'].items() if k not in ('TRMD?','DISP?')})


def batch_capture(seq,direct,control,board,oracle,nonce,mode,buffer,trial=False):
    import numpy as np
    buffer.mkdir(parents=True,exist_ok=False)
    seq.wait_ready(control.io)
    inputs,outputs,board_cycles=[],[],[]
    initial=direct.FIXED['nonce']
    for index in range(BATCH):
        if mode=='fixed' and nonce!=initial:raise RuntimeError('Fixed-group nonce changed')
        board.write_bytes(direct.NONCE,nonce)
        output,cycles=board.encrypt(VARIANT)
        if not MIN_CYCLES<=cycles<=MAX_CYCLES or output!=oracle.encrypt(nonce):
            raise RuntimeError(f'Board cycles/NIST CT/tag mismatch at sequence row {index}')
        inputs.append(nonce);outputs.append(output);board_cycles.append(cycles)
        nonce=output[16:] if mode=='feedback' else initial
    deadline=time.monotonic()+10
    while not control.io.query('TRMD?').endswith('STOP'):
        if time.monotonic()>deadline:raise TimeoutError('Sequence did not stop after 100 board jobs')
        time.sleep(.005)
    control.io.query('*OPC?')
    payload={ch:control.io.query_binary(f'{ch}:WF? ALL') for ch in ('C1','C3')}
    power,trigger=(seq.parse_sequence(payload[ch],BATCH) for ch in ('C1','C3'))
    # Physical C1 parent-window rails; zoom bounds are not ADC rails.
    volts=power[0].astype(float)*power[3]['gain']-power[3]['offset']
    rail=float(np.mean(np.abs(volts+OFFSET)>=.98*4*SCALE))
    if rail>.0001:raise RuntimeError(f'C1 physical window may clip (rail fraction {rail})')
    nonces=np.frombuffer(b''.join(inputs),dtype='u1').reshape(BATCH,16)
    values=np.frombuffer(b''.join(outputs),dtype='u1').reshape(BATCH,32)
    if mode=='feedback' and not np.array_equal(nonces[1:],values[:-1,16:]):
        raise RuntimeError('Within-batch nonce feedback chain differs')
    record,cycles=seq.crop_channels(power,trigger,buffer,seq.SAMPLE_RATE,
        'tag-feedback' if mode=='feedback' else 'fixed',nonces,values,
        h5_attrs=dict(trial=trial,purpose='preflight' if trial else 'intermediate_conversion_buffer',
                      variant=VARIANT,core_variant=VARIANT,key_hex=KEY_HEX,
                      input_mode=mode,hardware_cycle_counter_verified=True,
                      nonce_rule='nonce[i+1] = tag[i]' if mode=='feedback' else 'nonce[i] = fixed initial nonce'))
    if cycles!=[count+2 for count in board_cycles]:
        raise RuntimeError('C3 busy widths disagree with the LBUS cycle counter plus two wrapper cycles')
    record.update(physical_rail_fraction=rail,all_nist_outputs_match=True,hardware_cycles=board_cycles,
                  first_nonce=inputs[0].hex(),last_tag=outputs[-1][16:].hex(),trial=trial)
    return buffer/'traces.h5',nonce,record


def open_master(path,group,task,configured):
    import h5py
    import numpy as np
    path=Path(path)
    if path.exists():
        h=h5py.File(path,'r+')
        try:
            if (h.attrs.get('key_hex')!=KEY_HEX or h.attrs.get('input_mode')!=group['mode']
                    or int(h.attrs.get('planned_count',-1))!=group['count']
                    or h.attrs.get('bitstream_sha256')!=task['bitstream_sha256']
                    or h.attrs.get('task_sha256')!=sha(Path(task['work'])/'task.json')):
                raise RuntimeError('Existing master H5 differs from the frozen capture')
            n=int(h.attrs['committed_count'])
            if n%BATCH or n>group['count']:raise RuntimeError('Master extent is not an exact batch boundary')
            for name in ('traces','valid_samples','cycles','nonce','ciphertext','tag','group',
                         't0_seconds','trigger_edges_seconds','segment_trigger_time_seconds','trigger_timestamp','sequence_batch'):
                if len(h[name])<n:raise RuntimeError('Master committed extent is missing data')
                h[name].resize(n,axis=0)
            return h,n
        except BaseException:h.close();raise
    # C3 gate permits up to 5 ns (~12.5 native samples) of width error;
    # floor/ceil crop endpoints add at most two more. Sixteen guard columns
    # therefore cover accepted variations while valid_samples marks real ADCs.
    width=math.ceil((MAX_CYCLES/24e6+2*(100e-9+64/2.5e9))*2.5e9)+16
    h=h5py.File(path,'x')
    h.attrs.update(schema='ascon_brss4_sequence_v1',variant=VARIANT,core_variant=VARIANT,
        input_mode=group['mode'],group_label=group['id'],planned_count=group['count'],
        committed_count=0,complete=False,key_hex=KEY_HEX,nonce_hex=bytes(range(16,32)).hex(),
        ad_hex=bytes(range(48,64)).hex(),plaintext_hex=bytes(range(32,48)).hex(),
        clock_hz=24000000,min_busy_cycles=MIN_CYCLES,max_busy_cycles=MAX_CYCLES,batch_size=BATCH,bitstream_sha256=task['bitstream_sha256'],
        task_sha256=sha(Path(task['work'])/'task.json'),reference_sha256=task.get('library_sha256',''),config_json=json.dumps(task['config']),
        scope_configured_json=json.dumps(configured),created_utc=base.utc(),segments_json='[]',
        nonce_rule='nonce[i+1] = tag[i]' if group['mode']=='feedback' else 'nonce[i] = fixed initial nonce',
        sample_storage='unfiltered native 2.5 GS/s int16 ADC codes',
        voltage_formula='traces * gain - offset',time_formula='t0[i] + j*dt; only j<valid_samples[i]',
        trigger_timestamp_encoding='raw WAVEDESC batch calendar header repeated within batch; add per-row segment_trigger_time_seconds')
    for name,dtype,tail in [('traces','i2',(width,)),('valid_samples','u4',()),('cycles','u2',()),
                           ('nonce','u1',(16,)),('ciphertext','u1',(16,)),('tag','u1',(16,)),
                           ('group','u1',()),('t0_seconds','f8',()),('trigger_edges_seconds','f8',(2,)),
                           ('segment_trigger_time_seconds','f8',()),('trigger_timestamp','u1',(16,)),('sequence_batch','u4',())]:
        h.create_dataset(name,shape=(0,)+tail,maxshape=(None,)+tail,dtype=dtype,
                         chunks=(32,)+tail,compression='lzf',shuffle=True,fletcher32=True)
    h['t0']=h['t0_seconds'];h['trigger_edges']=h['trigger_edges_seconds']
    return h,0


def append_master(master,buffer_path,n,group):
    import h5py
    import numpy as np
    with h5py.File(buffer_path,'r') as b:
        if len(b['traces'])!=BATCH or not b.attrs['complete'] or not np.all((b['cycles'][:]>=MIN_CYCLES)&(b['cycles'][:]<=MAX_CYCLES)):
            raise RuntimeError('Conversion buffer is incomplete or wrong-cycle')
        nonce=b['nonce'][:];tag=b['tag'][:]
        if group['mode']=='feedback':
            if n and not np.array_equal(nonce[0],master['tag'][n-1]):raise RuntimeError('Cross-batch feedback chain mismatch')
            if not np.array_equal(nonce[1:],tag[:-1]):raise RuntimeError('Within-batch feedback chain mismatch')
        elif not np.all(nonce==np.frombuffer(bytes(range(16,32)),dtype='u1')):
            raise RuntimeError('Fixed-group buffer contains variable nonce')
        calibration=tuple(float(b.attrs[k]) for k in ('dt_seconds','gain_v_per_code','offset_v'))
        if n and tuple(float(master.attrs[k]) for k in ('dt','gain','offset'))!=calibration:
            raise RuntimeError('ADC calibration changed between sequence batches')
        if not n:
            for name,value in zip(('dt','gain','offset'),calibration):master.attrs[name]=value
            master.attrs['margin_seconds']=float(b.attrs['retained_margin_seconds'])
        header=str(b.attrs['trigger_time_header'])
        unique=hashlib.sha256(bytes.fromhex(header)+b['segment_trigger_time_seconds'][:].tobytes()).hexdigest()
        if n and unique==master.attrs.get('last_sequence_fingerprint'):
            raise RuntimeError('Sequence trigger table repeats the previous committed batch')
        end=n+BATCH
        canonical=('traces','valid_samples','cycles','nonce','ciphertext','tag','group','t0_seconds',
                   'trigger_edges_seconds','segment_trigger_time_seconds','trigger_timestamp','sequence_batch')
        width=b['traces'].shape[1]
        if width>master['traces'].shape[1]:raise RuntimeError('Cropped trace exceeds guarded master width')
        for name in canonical:master[name].resize(end,axis=0)
        master['traces'][n:end]=0;master['traces'][n:end,:width]=b['traces'][:]
        for name in ('valid_samples','cycles','nonce','ciphertext','tag','t0_seconds','trigger_edges_seconds','segment_trigger_time_seconds'):
            master[name][n:end]=b[name][:]
        master['group'][n:end]=0 if group['mode']=='feedback' else 1
        master['trigger_timestamp'][n:end]=np.frombuffer(bytes.fromhex(header),dtype='u1')
        master['sequence_batch'][n:end]=n//BATCH
        master.flush()
        # Verify the real waveform and every copied input/output/timing payload
        # before advancing the committed extent. A failure leaves the conversion
        # buffer intact and the old committed boundary available for recovery.
        if not np.array_equal(master['traces'][n:end,:width],b['traces'][:]):
            raise RuntimeError('Master waveform readback differs before commitment')
        for name in ('valid_samples','cycles','nonce','ciphertext','tag','t0_seconds',
                     'trigger_edges_seconds','segment_trigger_time_seconds'):
            if not np.array_equal(master[name][n:end],b[name][:]):
                raise RuntimeError('Master payload readback differs before commitment: '+name)
        master.attrs['last_sequence_fingerprint']=unique
        master.attrs['committed_count']=end
        master.attrs['complete']=end==group['count']
        master.attrs['updated_utc']=base.utc();master.flush()
    # This is a duplicate build-only conversion buffer; the committed master is retained.
    shutil.rmtree(Path(buffer_path).parent)
    return end


def worker(work):
    import numpy as np
    task=verify(work);seq,direct=runtime_modules(work)
    state=dict(state='starting',pid=os.getpid(),started_utc=base.utc(),planned_count=TOTAL,
        completed_count=0,random_completed=0,fixed_completed=0,groups=[],data=task['data'],
        batch_size=BATCH,key_hex=KEY_HEX,expected_min_busy_cycles=MIN_CYCLES,max_busy_cycles=MAX_CYCLES,analysis_enabled=False,error=None)
    began=time.monotonic();seconds=0.;stop=False
    counts={g['id']:0 for g in task['groups']}
    def publish(**changes):
        state.update(changes,updated_utc=base.utc(),elapsed_seconds=time.monotonic()-began)
        state['completed_count']=sum(counts.values());state['random_completed']=counts['random'];state['fixed_completed']=counts['fixed']
        state['h5_bytes']=sum(Path(g['h5']).stat().st_size for g in task['groups'] if Path(g['h5']).exists())
        state['traces_per_second']=state.get('session_completed',0)/seconds if seconds else 0.
        state['eta_seconds']=(TOTAL-state['completed_count'])/state['traces_per_second'] if seconds else None
        state['groups']=[dict(id=g['id'],completed=counts[g['id']],planned=g['count'],h5=g['h5']) for g in task['groups']]
        save(work/'status.json',state)
    def interrupted(signum,frame):
        nonlocal stop
        stop=True
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    publish()
    try:
        if shutil.disk_usage(Path(task['data'])).free<30_000_000_000 and not any(Path(g['h5']).exists() for g in task['groups']):
            raise RuntimeError('Less than 30 GB free for the BRSS4 traces')
        with base.device_locks():
            with direct.Control() as control:save(work/'scope-before.json',control.snapshot())
            publish(state='programming');base.program_image(work,task)
            oracle=direct.Oracle(task['library'])
            with direct.Control() as control:
                configured=seq.configure(control,BATCH,seq.SAMPLE_RATE)
                save(work/'scope-configured.json',configured)
                frozen=fingerprint(configured)
                selection=work/'preflight-summary.json'
                if not selection.exists():
                    publish(state='preflight');checks=[]
                    for mode in ('feedback','fixed'):
                        if stop:break
                        with closing(direct.FtdiTransport(serial=base.SERIAL,backend='pyftdi',timeout=3)) as transport:
                            board=direct.DirectBoard(transport,timeout=3);board.initialize(VARIANT,None)
                            path,_,record=batch_capture(seq,direct,control,board,oracle,direct.FIXED['nonce'],mode,
                                work/'preflight'/f'{mode}-{time.time_ns()}',trial=True)
                            checks.append(dict(mode=mode,**record));shutil.rmtree(path.parent)
                    if not stop:save(selection,dict(state='pass',checks=checks,completed_utc=base.utc()))
                elif json.loads(selection.read_text()).get('state')!='pass':raise RuntimeError('Incomplete prior preflight')
                for group in task['groups']:
                    if stop:break
                    master,n=open_master(group['h5'],group,task,configured);counts[group['id']]=n
                    with master:
                        if n==group['count']:
                            if not master.attrs['complete']:raise RuntimeError('Complete extent missing completion flag')
                            continue
                        with closing(direct.FtdiTransport(serial=base.SERIAL,backend='pyftdi',timeout=3)) as transport:
                            board=direct.DirectBoard(transport,timeout=3);board.initialize(VARIANT,None)
                            nonce=direct.FIXED['nonce']
                            if n:
                                previous=master['nonce'][n-1].tobytes();board.write_bytes(direct.NONCE,previous)
                                output,cy=board.encrypt(VARIANT)
                                if not MIN_CYCLES<=cy<=MAX_CYCLES or output!=oracle.encrypt(previous) or output!=master['ciphertext'][n-1].tobytes()+master['tag'][n-1].tobytes():
                                    raise RuntimeError('Previous CT/tag does not match after resume')
                                nonce=output[16:] if group['mode']=='feedback' else direct.FIXED['nonce']
                            segments=json.loads(master.attrs['segments_json'])
                            segments.append(dict(utc=base.utc(),committed_count=n,reset=True,lfsr_reset=False,warmup_replayed_last_job=bool(n),
                                first_record_requires_reset_exclusion=True,scope_sequence_batch_size=BATCH))
                            master.attrs['segments_json']=json.dumps(segments);master.flush()
                            publish(state='capturing',current=group['id'])
                            while n<group['count'] and not stop:
                                if shutil.disk_usage(Path(task['data'])).free<2_000_000_000:raise RuntimeError('Free space below 2 GB')
                                begin=time.monotonic()
                                path,next_nonce,record=batch_capture(seq,direct,control,board,oracle,nonce,group['mode'],
                                    work/'intermediate'/group['id']/f'batch-{n//BATCH+1:05d}-{time.time_ns()}')
                                n=append_master(master,path,n,group);nonce=next_nonce
                                seconds+=time.monotonic()-begin;counts[group['id']]=n
                                state['session_completed']=state.get('session_completed',0)+BATCH
                                publish(last_batch=n//BATCH,last_batch_details=record)
                                if n%(100*BATCH)==0:
                                    snapshot=control.snapshot();snapshot['segments']=BATCH
                                    if fingerprint(snapshot)!=frozen:raise RuntimeError('Scope settings changed during capture')
                    save(work/'groups'/f'{group["id"]}.json',dict(state='complete' if n==group['count'] else 'stopped',
                        completed_count=n,planned_count=group['count'],h5=group['h5'],batch_size=BATCH))
                save(work/'scope-after.json',control.snapshot())
            publish(state='stopped' if stop else 'complete',completed_utc=base.utc())
    except BaseException as error:
        publish(state='failed',error=f'{type(error).__name__}: {error}');raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path);parser.add_argument('--data',type=Path)
    parser.add_argument('--check',action='store_true');parser.add_argument('--resume',action='store_true')
    parser.add_argument('--worker',type=Path);parser.add_argument('--prepare-only',action='store_true')
    args=parser.parse_args()
    if args.worker:worker(args.worker.resolve());return
    if args.check:
        import pyftdi,usb,h5py,numpy
        with base.device_locks() as nodes:print(json.dumps(dict(state='ready',devices='idle',nodes=nodes,cycles=[MIN_CYCLES,MAX_CYCLES],batch_size=BATCH)))
        return
    if args.resume:
        if not args.work:parser.error('--resume requires --work')
        work=args.work.resolve();verify(work)
    else:
        if not args.work:parser.error('--work must contain the implemented BRSS4 image')
        work=args.work.resolve()
        data=(args.data or work/'data').resolve()
        if not args.prepare_only:
            with base.device_locks():pass
        prepare(work,data)
    if args.prepare_only:print(json.dumps(dict(state='prepared',work=str(work))));return
    with base.device_locks():pass
    with (work/'capture.log').open('a') as log:
        process=subprocess.Popen([str(base.PYTHON),'-B',str(work/'runtime/sequence.py'),'--worker',str(work)],
            cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True)
    record=dict(state='launched',pid=process.pid,work=str(work),status=str(work/'status.json'),
                data=json.loads((work/'task.json').read_text())['data'],batch_size=BATCH,log=str(work/'capture.log'))
    save(work/'launch.json',record);time.sleep(1)
    if process.poll() is not None:raise RuntimeError('Sequence startup failed; see '+str(work/'capture.log'))
    print(json.dumps(record,indent=2))


if __name__=='__main__':main()
