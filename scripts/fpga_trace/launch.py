#!/usr/bin/env python3
"""Capture five direct-LBUS ASCON2 cores using prebuilt FPGA images."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

ROOT=next(p for p in Path(__file__).resolve().parents if (p/'AGENTS.md').is_file())
HERE=Path(__file__).resolve().parent
PYTHON=ROOT/'tools/python/venv/bin/python'
TARGETS={'baseline':(500_000,10_000),'simple_noise':(500_000,10_000),
         'simple_stall':(500_000,10_000),'rsrs':(20_000_000,10_000),
         'rsrs_cep':(20_000_000,10_000)}
BOUNDS={'baseline':(40,75),'simple_noise':(40,75),'simple_stall':(40,180),
        'rsrs':(40,180),'rsrs_cep':(40,250)}
GEOMETRY={name:((5e-7,-2.2e-6) if name in ('baseline','simple_noise') else (2e-6,-8e-6))
          for name in TARGETS}
TOTAL=sum(sum(v) for v in TARGETS.values())


def save(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+'.new')
    temporary.write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n')
    temporary.replace(path)


def load(path,name):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
    return module


def replace_once(text,old,new):
    if text.count(old)!=1:raise RuntimeError(f'Template changed: {old!r}')
    return text.replace(old,new)


def freeze_driver(work):
    driver=work/'driver';driver.mkdir()
    for name in ('launch.py','sequence-template.py','base-template.py','direct-template.py'):
        shutil.copy2(HERE/name,driver/name)
    shutil.copytree(HERE/'runtime-template',driver/'runtime-template',
                    ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    package=HERE.parents[1]
    shutil.copytree(package/'reference',driver/'reference')
    shutil.copytree(package/'prebuild/fpga',driver/'prebuild/fpga')
    (driver/'package').mkdir()
    shutil.copy2(package/'manifest.json',driver/'package/manifest.json')
    shutil.copytree(package/'rtl/verilog',driver/'package/rtl/verilog')
    shutil.copytree(package/'rtl/clock',driver/'package/rtl/clock')
    (driver/'package/rtl/config').mkdir(parents=True)
    shutil.copy2(package/'rtl/config/sasebo_giii.xdc',driver/'package/rtl/config/sasebo_giii.xdc')
    hashes={str(p.relative_to(driver)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in driver.rglob('*') if p.is_file()}
    save(work/'driver-manifest.json',{'frozen_utc':datetime.now(timezone.utc).isoformat(),'sha256':hashes})
    return driver


def stage_images(work):
    package=HERE/'package'
    prebuilt=HERE/'prebuild/fpga'
    manifest=json.loads((prebuilt/'manifest.json').read_text())
    archive=json.loads((package/'manifest.json').read_text())['files']
    origins={
        'component.sv':package/'rtl/verilog/ascon/component.sv',
        'lbus.sv':package/'rtl/verilog/lbus.sv',
        'top.sv':package/'rtl/verilog/top_fpga.sv',
        'clk_wiz_24_to_240.v':package/'rtl/clock/clk_wiz_24_to_240.v',
        'clk_wiz_24_to_240_clk_wiz.v':package/'rtl/clock/clk_wiz_24_to_240_clk_wiz.v',
        'sasebo_giii.xdc':package/'rtl/config/sasebo_giii.xdc',
    }
    for variant in TARGETS:
        row=manifest['variants'][variant]
        folder=work/variant;source=folder/'source';image=folder/'image'
        source.mkdir(parents=True);image.mkdir()
        files=dict(origins,**{'ascon_brss.sv':package/f'rtl/verilog/ascon/ascon_{variant}.sv'})
        hashes={}
        for name,path in files.items():
            origin=str(path.relative_to(package))
            expected=archive.get(origin)
            if expected is None or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
                raise RuntimeError(f'Archived RTL changed: {origin}')
            if name=='lbus.sv':
                text=path.read_text()
                text=replace_once(text,'wire core_rst_ni = hclk_reset_release[1];',
                    '''(* ASYNC_REG = "TRUE" *) logic [1:0] clk_reset_release;
    always_ff @(posedge clk_i or negedge raw_core_rst_ni) begin
        if (!raw_core_rst_ni) clk_reset_release <= 2'b00;
        else clk_reset_release <= {clk_reset_release[0], hclk_reset_release[1]};
    end
    wire core_rst_ni = clk_reset_release[1];''')
                (source/name).write_text(text)
            else:shutil.copy2(path,source/name)
            actual=hashlib.sha256((source/name).read_bytes()).hexdigest()
            if actual!=row['frozen_source_sha256'][name]:
                raise RuntimeError(f'Prebuilt image source mismatch: {variant}/{name}')
            hashes[name]=actual
        (folder/'source-sha256.txt').write_text(''.join(f'{value}  {name}\n' for name,value in sorted(hashes.items())))
        bitstream=prebuilt/row['bitstream'];target=image/'top_ascon.bit'
        if hashlib.sha256(bitstream.read_bytes()).hexdigest()!=row['bitstream_sha256']:
            raise RuntimeError(f'Prebuilt image corrupted: {variant}')
        shutil.copy2(bitstream,target)
        if hashlib.sha256(target.read_bytes()).hexdigest()!=row['bitstream_sha256']:
            raise RuntimeError(f'Frozen image copy differs: {variant}')
        metrics=row['image_metrics']
        if (metrics['state']!='pass' or metrics['top']!='top_ascon' or
                metrics['logical_sboxes']!=64 or min(metrics['wns_ns'],metrics['whs_ns'])<0):
            raise RuntimeError(f'Invalid prebuilt timing or structure: {variant}')
        save(image/'metrics.json',metrics)
        save(folder/'prebuilt-binding.json',{'variant':variant,'bitstream_sha256':row['bitstream_sha256'],
             'source_sha256':hashes,'nist_reference_cases':row['nist_reference_cases'],
             'prebuilt_manifest_sha256':hashlib.sha256((prebuilt/'manifest.json').read_bytes()).hexdigest()})
    save(work/'image-status.json',{'state':'pass','variants':list(TARGETS),'source':'prebuilt/fpga'})


def prepare_workers(work,data_root):
    template=(HERE/'sequence-template.py').read_text()
    for variant,(random_count,fixed_count) in TARGETS.items():
        low,high=BOUNDS[variant];tdiv,delay=GEOMETRY[variant]
        folder=work/variant
        script=replace_once(template,"VARIANT = 'brss4'",f"VARIANT = '{variant}'")
        script=replace_once(script,'MIN_CYCLES, MAX_CYCLES = 49, 97',f'MIN_CYCLES, MAX_CYCLES = {low}, {high}')
        script=replace_once(script,'TOTAL = 1_010_000',f'TOTAL = {random_count+fixed_count}')
        script=replace_once(script,'TIME_DIVISION, TRIGGER_DELAY = 5e-7, -2.2e-6',f'TIME_DIVISION, TRIGGER_DELAY = {tdiv!r}, {delay!r}')
        script=replace_once(script,'count=1_000_000',f'count={random_count}')
        script=replace_once(script,"ROOT/'tmp/init-baseline-capture/launch.py' if HERE.name=='brss4-scope' else HERE/'base.py'","HERE/'base.py'")
        script=replace_once(script,"if not work.is_relative_to(ROOT/'build') or not data.is_relative_to(work):",
            "if not work.is_relative_to(ROOT/'build') or not (data.is_relative_to(work) or data.is_relative_to(work.parent/'data')):")
        script=replace_once(script,"metrics['sboxes']!=64","metrics.get('logical_sboxes',metrics['sboxes'])!=64")
        script=replace_once(script,"latest=ROOT/'tmp/riscv-tight-three-newkey/runtime'",f"latest=Path({str(HERE/'runtime-template')!r})")
        script=replace_once(script,"direct=(ROOT/'data/ascon/init/capture/runtime/capture.py').read_text()",
            f"direct=Path({str(HERE/'direct-template.py')!r}).read_text()\n    direct=direct.replace(\"'baseline':(53,53)\",\"'baseline':({low},{high})\")")
        # The existing template itself installs the no-external-seed contract.
        script=script.replace("'brss4'",repr(variant)).replace('brss4_sequence',f'{variant}_sequence').replace('ascon_brss4_sequence',f'ascon_{variant}_sequence')
        script=script.replace("ROOT/'rtl/verilog/ascon/ascon_brss4.sv'",
            f"HERE.parent/'driver/package/rtl/verilog/ascon/ascon_{variant}.sv'")
        script=script.replace("ROOT/'source/ascon-c/crypto_aead/asconaead128/ref'",
            "HERE.parent/'driver/reference'")
        script=script.replace("ROOT/'source/ascon-c/tests/crypto_aead.h'",
            "HERE.parent/'driver/reference/crypto_aead.h'")
        script=script.replace("scheduler='LFSR runs continuously including during LBUS reset; the bitstream initializes the seed'",
            f"scheduler='ASCON2 {variant}; parameter seed frozen in RTL; no external seed'")
        # Publish complete existing extents when a stopped task is resumed.
        script=replace_once(script,
            "if not master.attrs['complete']:raise RuntimeError('Complete extent missing completion flag')\n                            continue",
            "if not master.attrs['complete']:raise RuntimeError('Complete extent missing completion flag')\n                            publish()\n                            continue")
        shutil.copy2(HERE/'base-template.py',folder/'base.py')
        entry=folder/'sequence-launch.py';entry.write_text(script)
        compile(script,str(entry),'exec')
        module=load(entry,f'_bare_prepare_{variant}')
        module.prepare(folder,data_root/variant)
        module.verify(folder)
        for source in (folder/'runtime').glob('*.py'):compile(source.read_text(),str(source),'exec')
        save(folder/'status.json',{'state':'prepared','planned_count':random_count+fixed_count,
             'completed_count':0,'random_completed':0,'fixed_completed':0,'data':str(data_root/variant)})
    save(work/'prepared.json',{'state':'pass','targets':TARGETS,'data':str(data_root)})


def run(work,data_root,resume=False):
    guard=(work/'campaign.lock').open('a+')
    fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
    state={'state':'starting','pid':os.getpid(),'planned_count':TOTAL,'completed_count':0,
           'data':str(data_root),'targets':TARGETS,'current':None,'error':None}
    child=None;stopped=False;began=time.monotonic()
    def publish(**changes):
        state.update(changes,updated_utc=datetime.now(timezone.utc).isoformat(),elapsed_seconds=time.monotonic()-began)
        groups={}
        for variant in TARGETS:
            p=work/variant/'status.json'
            groups[variant]=json.loads(p.read_text()) if p.exists() else {'state':'pending','completed_count':0}
        state['variants']=groups
        state['completed_count']=sum(int(g.get('completed_count',0)) for g in groups.values())
        save(work/'status.json',state)
    def stop(signum,frame):
        nonlocal stopped
        stopped=True
        if child is not None and child.poll() is None:child.send_signal(signal.SIGTERM)
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    publish()
    try:
        base=load(HERE/'base-template.py','_bare_ownership')
        with base.device_locks():pass
        if not resume:
            publish(state='staging_prebuilt_images')
            stage_images(work)
            if stopped:publish(state='stopped');return
            data_root.mkdir(parents=True,exist_ok=False)
            publish(state='preparing_capture')
            prepare_workers(work,data_root)
            save(data_root/'campaign.json',{'work':str(work),'targets':TARGETS,
                 'order':[f'{variant}/{group}' for variant in TARGETS for group in ('random','fixed')],
                 'key_hex':'00112233445566778899aabbccddeeff','clock_hz':24000000,
                 'sample_rate_hz':2500000000,'bandwidth':'Full','ERes':'None',
                 'protocol':'Fixed plaintext and AD; random nonce[i+1]=tag[i]; fixed input unchanged',
                 'core_sources':{variant:f'tmp/ascon/rtl/verilog/ascon/ascon_{variant}.sv' for variant in TARGETS}})
        elif not (work/'prepared.json').exists():raise RuntimeError('Resume requires prepared frozen workers')
        for variant,counts in TARGETS.items():
            if stopped:break
            folder=work/variant;publish(state='capturing',current=variant)
            for attempt in range(1,4):
                publish(attempt=attempt)
                with (folder/'capture.log').open('a') as log:
                    child=subprocess.Popen([str(PYTHON),'-B',str(folder/'runtime/sequence.py'),'--worker',str(folder)],
                        cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
                    while child.poll() is None:publish();time.sleep(2)
                publish()
                result=json.loads((folder/'status.json').read_text())
                if result['state']=='complete' and result['completed_count']==sum(counts):break
                if stopped or result['state']=='stopped':stopped=True;break
                error=result.get('error') or f'worker exited {child.returncode}'
                retryable=any(s in error for s in ('ConnectionResetError','BrokenPipeError','ConnectionAbortedError','TimeoutError','timed out'))
                if not retryable or attempt==3:raise RuntimeError(f'{variant}: {error}')
                publish(state='retrying',error=error);time.sleep(3)
        publish(state='stopped' if stopped else 'complete',current=None)
    except BaseException as error:
        publish(state='failed',error=f'{type(error).__name__}: {error}')
        raise
    finally:guard.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker',action='store_true')
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--work',type=Path)
    parser.add_argument('--data',type=Path)
    args=parser.parse_args()
    if args.worker:
        run(args.work.resolve(),args.data.resolve(),args.resume);return
    base=load(HERE/'base-template.py','_bare_ownership_entry')
    with base.device_locks():pass
    raw_worst=sum((counts[0]+counts[1])*(int(BOUNDS[v][1]/24e6*2.5e9)+660)*2 for v,counts in TARGETS.items())
    if shutil.disk_usage(ROOT/'build').free<raw_worst+10_000_000_000:raise RuntimeError('Insufficient worst-case raw trace space')
    if args.resume:
        if args.work is None:parser.error('--resume needs --work')
        work=args.work.resolve();record=json.loads((work/'launch.json').read_text());data_root=Path(record['data'])
        driver=work/'driver'
    else:
        stamp=datetime.now(ZoneInfo('Asia/Singapore')).strftime('%Y%m%d-%H%M%S')
        work=(args.work or ROOT/'build'/f'ascon-package-five-capture-{stamp}').resolve()
        data_root=(args.data or work/'data').resolve()
        if not work.is_relative_to(ROOT/'build') or not data_root.is_relative_to(work):raise ValueError('Use dedicated build paths')
        work.mkdir(parents=True,exist_ok=False)
        if data_root.exists():raise FileExistsError(data_root)
        driver=freeze_driver(work)
    with (work/'campaign.log').open('a') as log:
        child=subprocess.Popen([str(PYTHON),'-B',str(driver/'launch.py'),'--worker','--work',str(work),'--data',str(data_root)]
            +(['--resume'] if args.resume else []),cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
            start_new_session=True,close_fds=True)
    record={'pid':child.pid,'work':str(work),'data':str(data_root),'targets':TARGETS,'status':str(work/'status.json'),
            'log':str(work/'campaign.log'),'launched_utc':datetime.now(timezone.utc).isoformat()}
    save(work/'launch.json',record)
    time.sleep(1)
    if child.poll() is not None:raise RuntimeError(f'Campaign exited during startup; see {work / "campaign.log"}')
    print(json.dumps(record,indent=2))


if __name__=='__main__':main()
