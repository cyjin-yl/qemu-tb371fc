#!/usr/bin/env python3
import hashlib,json,os,subprocess,time,traceback
from pathlib import Path
base=Path('/work/dbd0-gpu-20261130')
repo=base/'repo'
tests=repo/'tb371fc/tests'
out=Path('/work/dbd0-r1130b')
receipt=json.loads((base/'build002/build.json').read_text())
assert receipt['completed'] and receipt['passed']
qemu=receipt['binary']
sha=receipt['binary_sha256']
digest=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
assert digest(qemu)==sha
old='/work/native-adreno-cf805-20261129/qemu-system-aarch64-native010'
oldsha='6b58e49c9996193bafd087f0d412e26c5531c45d6a9e57f85b218ddde46071f6'
assert digest(old)==oldsha
fwdir=Path('/work/stock-android-frontier-cf805-20261129/native-a650-firmware')
sqe=str(fwdir/'a650_sqe.fw')
gmu=str(fwdir/'a650_gmu.bin')
fixture=str(repo/'tb371fc/tests/results/gmu-lm-config-20261130/fixture/lm-unconfigured-diagnostic.bin')
fixture_sha='5b786102982eaf11f4ca28f1e83c3ccc6b7ae5e3cf0d3d47cfa3c8161569380e'
triangle=str(tests/'fixtures/adreno-a650-triangle.json')
env=dict(os.environ)
env['PYTHONPATH']='/work/qemu-native-adreno-cf805-001/tb371fc/tests'
out.mkdir(exist_ok=False)
result={'schema_version':1,'completed':False,'passed':False,'full_gpu_startup_passed':False,
        'qemu':qemu,'qemu_sha256':sha,'build_receipt':str(base/'build002/build.json'),
        'tests':[],'scope':'component regression and explicit original-firmware fault-frontier checks; not full Android GPU startup',
        'dependency_sha256':{str(p):digest(p) for p in [
            Path(env['PYTHONPATH'])/'test_rpmh_display.py',
            Path(env['PYTHONPATH'])/'test_rpmh_sm8250.py']}}
def save():
    (out/'summary.json').write_text(json.dumps(result,indent=2)+'\n')
def command(name,script,args,expected=0,frontier=None):
    argv=['python3',str(tests/script),*map(str,args)]
    entry={'name':name,'argv':argv,'test_sha256':digest(tests/script),'passed':False,
           'expected_returncode':expected}
    result['tests'].append(entry)
    save()
    started=time.monotonic()
    print('RUN '+name,flush=True)
    try:
        with (out/(name+'.log')).open('wb') as log:
            proc=subprocess.run(argv,cwd=repo,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=180)
        entry['returncode']=proc.returncode
        entry['passed']=proc.returncode==expected
        if frontier:
            d=json.loads((out/frontier['dir']/'result.json').read_text())
            checks={
                'no_startup_success':d['success'] is False and d['core_fw_start_acked'] is False,
                'seven_real_acks':d['ack_count']==7,
                'guest_fault':d.get('termination_reason')=='guest_fault' and d['fault_detected'],
                'not_runner_error_or_timeout':'runner_error' not in d and not d['harness_timeout'],
                'exact_unsupported_read':len(d['unsupported_cm3_accesses'])==1 and
                    d['unsupported_cm3_accesses'][0]['direction']=='read' and
                    d['unsupported_cm3_accesses'][0]['register']==frontier['register'] and
                    d['unsupported_cm3_accesses'][0]['instruction_pc']==frontier['pc'],
                'fault_address':d['fault_addresses']==[frontier['address']],
                'architectural_bus_fault':d['snapshot']['cfsr']=='0x00008200' and
                    d['snapshot']['bfar']==frontier['address'] and d['snapshot']['bfar_valid'],
            }
            fw_writes=[x for x in d['lm_configuration_writes'] if x['instruction_pc']!='0x00000000']
            if frontier['conditional']:
                checks['explicit_conditional_input']=d['conditional_initial_state'] is True and d['inputs']['lm_config_initial_state']['silicon_reset_values_observed'] is False
                checks['six_original_firmware_stores']=[int(x['value'],16) for x in fw_writes]==[0x1000c,0xc1606,0,0x7060706,0x7a108a7,0xffffffff]
            else:
                checks['no_injected_lm_state']=d['conditional_initial_state'] is False and not fw_writes
            entry['frontier_checks']=checks
            entry['firmware_startup_passed']=d['success']
            entry['passed']=entry['passed'] and all(checks.values())
    except Exception as e:
        entry['error']=repr(e)
        traceback.print_exc()
    entry['seconds']=round(time.monotonic()-started,3)
    save()
    print(('PASS ' if entry['passed'] else 'FAIL ')+name,flush=True)
command('lm-mmio','test_gmu_lm_config.py',['--qemu',qemu,'--qemu-sha256',sha,'--firmware',gmu,'--out',out/'lm-mmio'])
command('lm-migration','test_gmu_lm_migration.py',['--qemu',qemu,'--qemu-sha256',sha,'--legacy-qemu',old,'--legacy-qemu-sha256',oldsha,'--out',out/'lm-migration'])
fwargs=['--qemu',qemu,'--qemu-sha256',sha,'--firmware',gmu,'--hfi','/work/native-gmu-cf805-20261129/hfi-startup-commands.bin','--cmd-db','/work/aop-stable-vrm-0a68/stable-vrm.bin','--timeout','45']
command('gmu-default-frontier','test_gmu_core_fw_start.py',[*fwargs,'--out',out/'gmu-default'],1,{'dir':'gmu-default','register':'0x1f966','pc':'0x000079ee','address':'0x1807e598','conditional':False})
command('gmu-conditional-frontier','test_gmu_core_fw_start.py',[*fwargs,'--out',out/'gmu-conditional','--lm-config-initial-state',fixture,'--lm-config-initial-state-sha256',fixture_sha],1,{'dir':'gmu-conditional','register':'0x1f8d0','pc':'0x00006b7a','address':'0x1807e340','conditional':True})
command('gpu-rsc','test_rpmh_gpu.py',['--qemu',qemu,'--legacy-qemu',old,'--work-dir',out/'gpu-rsc'])
command('unorm8-evidence','test_adreno_a650_unorm8.py',['--out',out/'unorm8-analysis.json'])
command('original-physical26','test_adreno_a650_physical.py',['--qemu',qemu,'--sqe',sqe,'--out',out/'original26','--timeout-per-case','30'])
command('original-double','test_adreno_a650_raster.py',['--qemu',qemu,'--sqe',sqe,'--fixture',triangle,'--out',out/'double','--draws','2'])
command('original-label-double','test_adreno_a650_raster.py',['--qemu',qemu,'--sqe',sqe,'--fixture',triangle,'--out',out/'label-double','--draws','2','--label-tracking'])
command('authored-physical26','test_adreno_a650_physical.py',['--qemu',qemu,'--out',out/'authored26','--timeout-per-case','30'])
command('authored-readonly','test_adreno_a650_raster_afuc.py',['--qemu',qemu,'--fixture',triangle,'--out',out/'authored-ro','--mode','readonly'])
command('original-compute','test_adreno_a650_native.py',['--qemu',qemu,'--sqe',sqe,'--out',out/'compute'])
result['completed']=True
result['passed']=all(t['passed'] for t in result['tests'])
save()
print(json.dumps({'completed':True,'passed':result['passed'],'qemu_sha256':sha,'tests':[{k:v for k,v in t.items() if k in ['name','passed','returncode','seconds','error','frontier_checks']} for t in result['tests']]},indent=2),flush=True)
raise SystemExit(0 if result['passed'] else 1)
