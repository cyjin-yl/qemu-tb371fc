#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Real PSCI/GIC sleep contract probes; optional old-binary stall reproduction."""
import argparse,hashlib,json,os,pathlib,shutil,signal,subprocess,time,traceback
if not __debug__:
    raise SystemExit("Run this acceptance without Python -O.")
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--qemu',type=pathlib.Path,required=True)
p.add_argument('--expected-qemu-sha256',required=True)
p.add_argument('--out',type=pathlib.Path,required=True)
p.add_argument('--case',action='append',choices=['original','extended','extended-scm'])
p.add_argument('--expect-stall-case',action='append',default=[],choices=['extended','extended-scm'])
a=p.parse_args();out=a.out.resolve();out.mkdir(exist_ok=False)
qemu=a.qemu.resolve(strict=True);here=pathlib.Path(__file__).resolve().parent/'psci_wake_reference'
digest=lambda f:hashlib.sha256(f.read_bytes()).hexdigest()
r={'scope':'real SMC, retained closed-GIC wake, pending IRQ, and physical/hyp timer wake',
   'board_policy_identity':3,'psci_suspend_feature_bits':2,'historical_rejection_results_inherited':False,
   'resources':'one 128MiB guest at a time, 8 CPUs, TCG single','started':time.time(),
   'qemu':str(qemu),'qemu_sha256':digest(qemu),'runs':[],'fixed_binary_verified':False,'passed':False}
def command(name,argv,timeout=30):
    argv=list(map(str,argv));row={'name':name,'argv':argv}
    with (out/(name+'.log')).open('wb') as log:
        proc=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        row['pid']=proc.pid
        try:row['returncode']=proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            row['timed_out']=True
            os.killpg(proc.pid,signal.SIGTERM)
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
            row['cleanup_returncode']=proc.returncode
        row['child_reaped']=proc.poll() is not None
    row['log']=str(out/(name+'.log'))
    return row
try:
    assert r['qemu_sha256']==a.expected_qemu_sha256
    r['sources']={}
    for name in ('probe.c','start.S','probe.ld'):
        shutil.copyfile(here/name,out/name);r['sources'][name]=digest(out/name)
    row=command('assemble',['aarch64-linux-gnu-gcc','-c','-march=armv8-a',out/'start.S','-o',out/'start.o'])
    assert row.get('returncode')==0,row
    cases=a.case or ['original','extended','extended-scm']
    assert set(a.expect_stall_case)<=set(cases)
    for case in cases:
        ext=case!='original';scm=case=='extended-scm'
        row=command('compile-'+case,['aarch64-linux-gnu-gcc','-c','-O2','-march=armv8-a',
            '-mgeneral-regs-only','-ffreestanding','-fno-stack-protector','-fno-pic',
            '-Wall','-Wextra','-Werror','-DEXTENDED='+str(int(ext)),'-DSCM_PROVIDER='+str(int(scm)),
            out/'probe.c','-o',out/(case+'.o')])
        assert row.get('returncode')==0,row
        row=command('link-'+case,['aarch64-linux-gnu-ld','--build-id=none','-z','noexecstack',
            '-T',out/'probe.ld',out/'start.o',out/(case+'.o'),'-o',out/(case+'.elf')])
        assert row.get('returncode')==0,row
        machine='tb371fc,hyp-timer-ppi=10,ufs-enabled='+('on' if scm else 'off')
        if ext:machine+=',psci-cpuidle-reference=on'
        if scm:machine+=',ufs-crypto-reference=on'
        row=command('run-'+case,[qemu,'-machine',machine,'-accel','tcg,thread=single',
            '-m','128M','-smp','8','-display','none','-monitor','none','-serial','none',
            '-nodefaults','-no-reboot','-semihosting-config','enable=on,target=native',
            '-kernel',out/(case+'.elf')],timeout=8)
        log=pathlib.Path(row['log']).read_text(errors='replace')
        row['expect_stall']=case in a.expect_stall_case
        if row['expect_stall']:
            row['passed']=bool(row.get('timed_out')) and 'GIC_SLEEP_PENDING:' in log and 'POWERDOWN_REFUSED:' not in log and row['child_reaped']
            row['outcome']='old-sleep-stall-reproduced' if row['passed'] else 'unexpected-reproducer-result'
        else:
            row['passed']=row.get('returncode')==0 and 'PSCI_SLEEP_CONTRACT_PASS' in log and row['child_reaped']
            row['outcome']='sleep-contract-and-timer-wake-passed' if row['passed'] else 'probe-failed'
        row['log_sha256']=digest(pathlib.Path(row['log']))
        r['runs'].append(row)
        print(json.dumps(row),flush=True);print(log,flush=True)
    r['qemu_unchanged']=digest(qemu)==r['qemu_sha256']
    r['source_unchanged']=all(digest(out/n)==v for n,v in r['sources'].items())
    r['passed']=all(x['passed'] for x in r['runs']) and r['qemu_unchanged'] and r['source_unchanged']
    r['fixed_binary_verified']=r['passed'] and not a.expect_stall_case and set(cases)=={'original','extended','extended-scm'}
except BaseException as error:
    r['error']=repr(error);traceback.print_exc()
finally:
    r['finished']=time.time()
    (out/'result.json').write_text(json.dumps(r,indent=2)+'\n')
    print(json.dumps(r,indent=2),flush=True)
raise SystemExit(0 if r['passed'] else 1)
