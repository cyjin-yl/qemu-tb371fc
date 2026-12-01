#!/usr/bin/env python3
"""R7 native MDSS UBWC continuation with the previously observed early suppliers."""
import argparse, hashlib, json, re, struct, subprocess, sys, time
from pathlib import Path
repo=Path('/work/r7-transient-cleanup-cf805-20261129')
sys.path.insert(0,str(repo/'scripts/research'))
import launch_second_stage as launch
from second_stage_layout import validate_observed_layout
ap=argparse.ArgumentParser(description=__doc__)
ap.add_argument('--build',type=Path,required=True)
ap.add_argument('--out',type=Path,required=True)
ap.add_argument('--limit',type=int,choices=(256,4110),required=True)
ap.add_argument('--candidate',type=Path,required=True)
ap.add_argument('--initrd',type=Path,required=True)
ap.add_argument('--initrd-sha256',required=True)
ap.add_argument('--initrd-receipt',type=Path,required=True)
ap.add_argument('--wall-seconds',type=int,default=240)
a=ap.parse_args()
if not re.fullmatch(r'[0-9a-f]{64}',a.initrd_sha256) or not 60<=a.wall_seconds<=900: raise ValueError('invalid controlled input or observation bound')
candidate_bytes=a.candidate.read_bytes()
candidate=json.loads(candidate_bytes)
if candidate.get('kind')!='local-qemu-candidate' or candidate.get('base_commit')!='6af27223cc5c7b2d5595c443702405bf2d26bff9':
    raise ValueError('wrong local candidate base')
if not all(re.fullmatch(r'[0-9a-f]{40}',candidate[k]) for k in ('source_commit','source_tree')):
    raise ValueError('invalid candidate source identity')
if not re.fullmatch(r'[0-9a-f]{64}',candidate['binary_sha256']):
    raise ValueError('invalid candidate binary identity')
qualification=candidate.get('qualification',{})
if qualification.get('passed') is not True or qualification.get('binary_unchanged') is not True:
    raise ValueError('missing fresh candidate qualification')
qualification_raw=Path(qualification['report_path']).read_bytes()
if hashlib.sha256(qualification_raw).hexdigest()!=qualification['report_sha256']:
    raise ValueError('candidate qualification receipt changed')
qualification_report=json.loads(qualification_raw)
if qualification_report.get('status')!='passed' or qualification_report.get('binary_unchanged') is not True or qualification_report.get('source_blobs_unchanged') is not True or qualification_report.get('protected_inputs_unchanged') is not True:
    raise ValueError('incomplete candidate build and qualification')
if qualification_report['source']['commit']!=candidate['source_commit'] or qualification_report['source']['tree']!=candidate['source_tree'] or qualification_report['binary']['sha256']!=candidate['binary_sha256']:
    raise ValueError('qualification source or binary binding differs')
required_tests={'pmic':11,'aop-image':13,'aop-old':30,'spmi-old':26,'mdss-ubwc':12,'display-provider-regression':10}
if qualification_report.get('qualified_groups')!=sum(required_tests.values()):
    raise ValueError('candidate qualified group total differs')
if qualification_report['binary']['path']!=candidate['binary_path']:
    raise ValueError('candidate binary path binding differs')
bound_steps={step['name']:step for step in qualification_report['steps'] if 'report' in step}
if set(bound_steps)!=set(required_tests):
    raise ValueError('candidate build suite set differs')
if len(qualification['test_reports'])!=len(required_tests) or {item['name'] for item in qualification['test_reports']}!=set(required_tests):
    raise ValueError('candidate receipt suite set differs or contains duplicates')
for item in qualification['test_reports']:
    expected=required_tests[item['name']]
    step=bound_steps[item['name']]
    if step.get('qualified') is not True or step.get('returncode')!=0 or step.get('expected_groups')!=expected or step.get('actual_groups')!=expected or item['expected_groups']!=expected:
        raise ValueError('component build qualification differs: '+item['name'])
    if {key:item[key] for key in ('path','bytes','sha256')}!=step['report']:
        raise ValueError('component report is not the qualified build result: '+item['name'])
    payload=Path(item['path']).read_bytes()
    if len(payload)!=item['bytes'] or hashlib.sha256(payload).hexdigest()!=item['sha256']:
        raise ValueError('component receipt changed: '+item['path'])
    report=json.loads(payload)
    if report.get('passed') is not True or len(report.get('checks',[]))!=expected or not all(check.get('passed') is True for check in report['checks']):
        raise ValueError('component qualification incomplete: '+item['path'])
work=Path('/work/native-pgtable-diagnostic-cf805-01')
root=Path('/work/fedora-r7-system-oomd-journal-cf805-01/fedora45-research7-rpmh-clock.ext4')
paths={'qemu':Path(candidate['binary_path']),'dtb':Path('/work/native-pgtable-diagnostic-cf805-01/inputs/gpucc-rpmh-cx-parent-cf805-01/board-model-geni-console-rpmh-cx-v1.dtb'),
       'kernel':a.build/'artifacts/Image','config':a.build/'artifacts/kernel.config',
       'initrd':a.initrd,
       'rootfs':root}
args='console=tty0 console=ttyMSM0,115200n8 rdinit=/init.tmpfs rd.tb371fc.early-selinux=1 rd.tb371fc.tmpfs-root=1 root=LABEL=tb371fc-r7-f45 rw rootwait selinux=1 enforcing=1 module.sig_enforce=1 loglevel=8 panic=0 initcall_debug'
a.out.mkdir(mode=0o700,exist_ok=False)
record={'scope':'Native MDSS UBWC continuation from runtime84-display002. The exact 84-module kernel/config, DT, early-supplier initrd, root and bootargs are retained. Only the qualified QEMU binary and one explicit MDSS UBWC service option change. PMIC I/O and AOP image services remain disabled for this comparison. This models three configuration words and real input-derived IRQ summary; no DPU, DMA, AXI carrier, display frame or physical hardware success is supplied.', 'diagnostic_only':True,'limit':a.limit,'bootargs':args,'started_utc':launch.utc_now(),'early_allocator_check_passed':False,'boot_acceptance_passed':False}
process=qmp=None

def capture_power(label):
    sample={'label':label,'captured_utc':launch.utc_now(),'guest_paused':True,'read_only_qom':True,'properties':{},'errors':{}}
    nodes={
      '/machine/gpu-cx-gdsc':('control','control-known','state-known','power-on','transition-pending','transition-deadline-ns','parent-known','parent-on','external-known','external-vote','state'),
      '/machine/rpmh':('res.cx.lvl.present','res.cx.lvl.address','res.cx.lvl.value','res.cx.lvl.enabled'),
    }
    for path,properties in nodes.items():
        sample['properties'][path]={}
        for name in properties:
            try:
                sample['properties'][path][name]=qmp.command('qom-get',{'path':path,'property':name})
            except Exception as error:
                sample['errors'][path+'.'+name]=repr(error)
    return sample

try:
    build_bytes=(a.build/'build-result.json').read_bytes()
    if hashlib.sha256(build_bytes).hexdigest()!='3c1a915e1a14b6cbf53a127c6a67b706a112c6b35540f30eb7fb8fe12cc881d0': raise ValueError('kernel build receipt changed')
    build_result=json.loads(build_bytes)
    if build_result['passed'] is not True: raise ValueError('unfinished build')
    qualified_path=Path('/work/fedora-r7-system-oomd-journal-cf805-01/r7-generic-vm-result.json')
    qualified_bytes=qualified_path.read_bytes()
    qualified_sha=hashlib.sha256(qualified_bytes).hexdigest()
    if qualified_sha!='14f2d29accd74153d4d296238b0af16970af894860a5fa016db762207c87b917':
        raise ValueError('canonical generic qualification receipt changed')
    qualified=json.loads(qualified_bytes)
    if not all(qualified.get(k) is True for k in ('passed','generic_virt_acceptance','inputs_reverified')) or qualified.get('rootfs_phase')!='generic-vm-verified-v1' or qualified.get('error') is not None:
        raise ValueError('canonical source is not generic qualified')
    phases=qualified.get('phases',[])
    if [p.get('phase') for p in phases]!=['label','verify'] or not all(p.get('exit_code')==0 and p.get('acceptance_reparsed') is True for p in phases):
        raise ValueError('canonical label/verify phases incomplete')
    if not all(p.get('child_reaped') is True and p.get('all_owned_descendants_reaped') is True and p.get('process_group_empty') is True and p.get('orphan_descendants_found')==[] for p in phases):
        raise ValueError('source VM process ownership not complete')
    if qualified.get('final_rootfs')!={'bytes':4294967296,'sha256':'2332b3c0702c3c66fe01a4b5feb2fe31db2a3825e137697ae043b119c31b5a21'} or phases[1].get('rootfs_after')!=qualified['final_rootfs']:
        raise ValueError('canonical final root identity differs')
    same_build_pins={'r7-module-contract.json':'4c404e6c8cb672482013549272fca082f0722c52e0d10524b8868c3c6b868708','runtime.json':'970a0509b70ed0048df4b98253dccbff5bae75fab0df0a7acf948cb52f908dca','rootfs/usr/share/tb371fc/6.12.114-tb371fc-research7-rpmh-clock/research7-build.json':'3c1a915e1a14b6cbf53a127c6a67b706a112c6b35540f30eb7fb8fe12cc881d0','r7-construction-result.json':'e35d64113c19e13c73b5ae402968babd4b16c8ea524e805f896e54a12b5e64a3'}
    for name,pin in same_build_pins.items():
        if hashlib.sha256((qualified_path.parent/name).read_bytes()).hexdigest()!=pin:
            raise ValueError('canonical same-build evidence changed: '+name)
    record['source_qualification']={'receipt':str(qualified_path),'sha256':qualified_sha,'generic_virt_pass':True,'inherited_as_board_pass':False,'label_and_verify_phases_passed':True,'inputs_reverified':True,'all_source_children_reaped':True,'source_wrapper_final_rootfs':qualified['final_rootfs'],'same_build_evidence':same_build_pins,'diagnostic_root_identity_source':'canonical wrapper final_rootfs; paired initrd and every actual runtime input are rehashed below'}
    raw={k:paths[k].read_bytes() for k in ('kernel','config','initrd','dtb')}
    if b'CONFIG_RODATA_FULL_DEFAULT_ENABLED=y\n' not in raw['config']: raise ValueError('full rodata missing')
    if b'CONFIG_ARM64_4K_PAGES=y\n' not in raw['config']: raise ValueError('4K granule missing')
    for key in (b'CONFIG_ARM_PSCI_CPUIDLE=y\n',b'CONFIG_ARM_PSCI_CPUIDLE_DOMAIN=y\n'):
        if key not in raw['config']: raise ValueError('PSCI provider configuration missing')
    pins={'kernel':'e096d8b0f21e8f9644abe78df0eef8098b5a9baa03abfee7f28f5a1a71646965','config':'cd721e940ae899b57296af7370615a1b135947cde2eb943818d001dab9556f7f','qemu':candidate['binary_sha256'],'dtb':'e3e23375aa81d35433c3186a7f612c232f58c05b513d7bdead2fc3c0f17c90a1','initrd':a.initrd_sha256,'rootfs':'2332b3c0702c3c66fe01a4b5feb2fe31db2a3825e137697ae043b119c31b5a21'}
    initrd_receipt_bytes=a.initrd_receipt.read_bytes()
    initrd_receipt=json.loads(initrd_receipt_bytes)
    if initrd_receipt.get('schema')!='tb371fc-early-suppliers-initrd-v1' or initrd_receipt.get('completed') is not True or initrd_receipt.get('changed_members')!=['init','init.tmpfs-wait'] or initrd_receipt.get('all_other_records_and_payloads_unchanged') is not True or initrd_receipt.get('original_inputs_unchanged') is not True:
        raise ValueError('incomplete paired bootstrap/waiter initrd derivation')
    if initrd_receipt['candidate']['sha256']!=a.initrd_sha256 or initrd_receipt['candidate']['path']!=str(a.initrd) or initrd_receipt['source_initrd']['sha256']!='897222f21a9d513631d0ef7348ad4b4a16f91d932daf3c7de9418e5df6a333d9':
        raise ValueError('derivation is not the controlled 84-module initrd pair')
    record['initrd_derivation_receipt']={'path':str(a.initrd_receipt),'sha256':hashlib.sha256(initrd_receipt_bytes).hexdigest(),'content':initrd_receipt}
    record['new_initrd_generic_virt_qualified']=False
    record['qemu_candidate']=candidate
    record['qemu_candidate_receipt_sha256']=hashlib.sha256(candidate_bytes).hexdigest()
    record['files']={}
    for name,path in paths.items():
        h=hashlib.sha256()
        with path.open('rb') as f:
            for chunk in iter(lambda:f.read(1<<20),b''): h.update(chunk)
        record['files'][name]={'path':str(path),'bytes':path.stat().st_size,'sha256':h.hexdigest()}
        if name in pins and h.hexdigest()!=pins[name]: raise ValueError('input changed: '+name)
    symbols={line.split()[-1]:int(line.split()[0],16) for line in (a.build/'artifacts/System.map').read_text().splitlines()}
    nm=subprocess.run(['/usr/lib/llvm-19/bin/llvm-nm','-S','--defined-only',str(a.build/'out/vmlinux')],check=True,capture_output=True,text=True).stdout
    row=next(line.split() for line in nm.splitlines() if line.split()[-1]=='tb371fc_early_pgtable_pool')
    pool=symbols['tb371fc_early_pgtable_pool']; pool_size=int(row[1],16)
    header=launch.parse_arm64_image(raw['kernel'])
    if pool_size!=a.limit*4096: raise ValueError('wrong actual pool size')
    if not symbols['__bss_start']<=pool<pool+pool_size<=symbols['__bss_stop']<=symbols['_end']: raise ValueError('pool not permanent BSS')
    if symbols['__init_end']>symbols['__bss_start']: raise ValueError('BSS overlaps init memory')
    if symbols['_end']-symbols['_text']!=header['image_size']: raise ValueError('Image memory footprint differs')
    record['image_layout']={'header':header,'symbols':{k:hex(symbols[k]) for k in ('_text','__init_begin','__init_end','__bss_start','__bss_stop','_end','tb371fc_early_pgtable_pool','tb371fc_early_pgtable_pool_used','rodata_full')},'pool_bytes':pool_size,'pool_in_permanent_bss':True}
    inputs={'paths':paths,'raw':raw,'kernel_load_base':0xa0000000,'bootargs':args}
    command=launch.make_command(inputs,a.out,a.out/'qmp.sock','linux-reference-v1',10)
    reference_machine=['spmi-profile=reference','geni-i2c-enabled=on','prng-virtual=on','stm-legacy-devarch-reference=on','psci-cpuidle-reference=on','usb-reference=on']
    command[command.index('-M')+1]+=','+','.join(reference_machine)
    command.extend(['-d','guest_errors,unimp','-D',str(a.out/'mmio.log')])
    record['additional_reference_machine_properties']=reference_machine
    record['additional_reference_scope']='USB controller/PHY/PMIC use the candidate digital reference profile with no attached test peer, test-host or ADC sample. Synthetic SPMI v5/APID identity subset, empty I2C buses returning NACK, host-entropy virtual PRNG and legacy STM reserved DEVARCH zero. No analog PMIC/peripheral/trace fidelity. Corresponding nodes are enabled in the supplied R7 DT. PSCI accepts the two R7 extended power states with retained-context standby and independent sticky GIC WakeRequest; no physical power-down or context-loss fidelity.'
    reference_globals=["qcom-pdc.reference-version=0x20000","qcom-refgen.boot-disabled-reference=on","qcom-gpu-cx-gdsc.boot-collapsed-reference=on","qcom-gdsc.enabled-reference=on","qcom-sm8250-gpucc.enabled-reference=on","qcom-noc-qos.enabled-reference=on","qcom-smmuv500.enabled-reference=on","qcom-smmuv500.reference-hw-version=0x02000000","qcom-tsens24xx.enabled-reference=on","qcom-tsens24xx.reference-boot-enable-mask=0xffff","qcom-tsens24xx.reference-temperature-millicelsius=25000","qcom-cpufreq-hw-epss.enabled-reference=on","qcom-cpufreq-hw-epss.reference-boot-perf-index=0","qcom-sm8250-rpmh.reference-wait-mask-reserved=on","qcom-mdss-gdsc.enabled-reference=on","qcom-video-gdsc.enabled-reference=on","qcom-sm8250-dispcc.enabled-reference=on","qcom-sm8250-videocc.enabled-reference=on","qcom-sm8250-dsi-pll.enabled-reference=on","qcom-sm8250-dp-pll.enabled-reference=on","qcom-sm8250-llcc.enabled-reference=on","qcom-sm8250-rpm-stats-offset.enabled-reference=on","qcom-sm8250-ddr-stats-offset.enabled-reference=on","qcom-sm8250-geni-hs.enabled-reference=on","qcom-sm8250-qce-bam.enabled-reference=on"]
    added_globals=['qcom-sm8250-mdss-ubwc.enabled-reference=on']
    reference_globals.extend(added_globals)
    for item in reference_globals: command.extend(['-global',item])
    record['reference_globals']=reference_globals
    record['reference_values_are_physical_observations']=False
    record['reference_policy']='Existing digital opt-in models only. PDC 2.0, SMMUv500 2.0, TSENS 25 C/all enabled and EPSS perf index 0 are synthetic. Camera/NPU/SPSS/devfreq profiles stay at defaults. DT selection is device presence, not proof of a compatible hardware recipe.'
    record['qemu_code_commit']=candidate['source_commit']
    record['qemu_source_tree']=candidate['source_tree']
    record['qemu_ci_qualification_passed']=False
    record['qemu_local_component_qualification']=candidate.get('qualification')
    record['qemu_diagnostic_boundary']={'public_ci_binary':False,'fresh_boot_only':True,'npu_reference_enabled':False,'migration_exercised':False,'reason':'fresh qualified PMIC/MDSS candidate; only MDSS UBWC service enabled in this run; other input bytes match the failed display002 baseline'}
    record['comparison']={'baseline':'runtime84-display002','changed_inputs':['qemu'],'added_global_options':added_globals,'same_other_five_input_bytes':True,'same_bootargs':True,'same_machine_options':True,'physical_idle_acceptance':False,'purpose':'observe actual MDSS configuration writes and the next driver boundary after early supplier loading'}
    record['generic_virt_acceptance_inherited']=False
    record['physical_hardware_tested']=False
    record['observability_policy']='Early GENI debug console and keep_bootcon removed after an observed gated-MMIO panic. Normal tty0/ttyMSM0 and bounded RAM printk capture remain; systemd uses its normal logging target. Model-only DT still enables serial@a90000 and serial0 alias, preserving providers. No physical UART or display claim.'
    record['panic_policy']='panic=0 only holds a faulted guest for observation'
    record['observation_limits']={'wall_seconds':a.wall_seconds,'per_log_bytes':32 << 20}
    baseline_out=Path('/work/r7-early-display-b1eed-01/runtime84-display002')
    baseline_bytes=(baseline_out/'result.json').read_bytes()
    if hashlib.sha256(baseline_bytes).hexdigest()!='4de5533d62599afa1273702632eb42e5a9635011f583c9958687c76beb560798':
        raise ValueError('baseline result changed')
    baseline=json.loads(baseline_bytes)
    if any(baseline['files'][name]['sha256']!=record['files'][name]['sha256'] for name in ('initrd','kernel','config','dtb','rootfs')):
        raise ValueError('baseline fixed input identity differs')
    if baseline['bootargs']!=args:
        raise ValueError('baseline bootargs differ')
    def normalized(cmd,out):
        cmd=list(cmd)
        for option in added_globals:
            if option in cmd:
                index=cmd.index(option)
                if not index or cmd[index-1]!='-global': raise ValueError('malformed MDSS option')
                del cmd[index-1:index+1]
        values=[v.replace(str(out),'<RUN>').replace(',usb-reference=on','') for v in cmd]
        values=[v.replace(baseline['files']['qemu']['path'],'<QEMU>').replace(str(paths['qemu']),'<QEMU>') for v in values]
        for name in ('rootfs','initrd','dtb'):
            values=[v.replace(baseline['files'][name]['path'],'<'+name+'>').replace(str(paths[name]),'<'+name+'>') for v in values]
        return values
    if normalized(baseline['command'],baseline_out)!=normalized(command,a.out):
        raise ValueError('unexpected command difference beyond QEMU and the one declared MDSS option')
    record['comparison']['command_delta_verified']=True
    record['command']=command
    (a.out/'command.json').write_text(json.dumps(command,indent=2)+'\n')
    print('DIAGNOSTIC START',str(a.out),flush=True)
    with launch.record_interrupts() as interrupts:
        with (a.out/'qemu-stdout.log').open('xb') as stdout,(a.out/'qemu-stderr.log').open('xb') as stderr:
            process=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,start_new_session=True)
            qmp=launch.open_qmp(a.out/'qmp.sock',process)
            record['layout']=launch.check_paused_layout(inputs,a.out,qmp,validate_observed_layout,'linux-reference-v1',10)
            if interrupts['signal'] is not None: raise InterruptedError('interrupted before cont')
            psci=qmp.command('qom-get',{'path':'/machine','property':'psci-cpuidle-reference'})
            if psci is not True: raise ValueError('PSCI reference property readback differs')
            record['psci_reference_readback']=psci
            npu={name:qmp.command('qom-get',{'path':'/machine/npu-gdsc','property':name}) for name in ('enabled-reference','unknown-feedback-pending')}
            if any(value is not False for value in npu.values()): raise ValueError('NPU profiles must both remain disabled for this diagnosis')
            record['npu_reference_readback']=npu
            uart_properties=('reset-held','m-ahb-clock-period','s-ahb-clock-period','se-clock-period')
            record['uart_before']={name:qmp.command('qom-get',{'path':'/machine/uart','property':name}) for name in uart_properties}
            record['block_graph_before']=qmp.command('query-block')
            record['blockstats_before']=qmp.command('query-blockstats')
            record['gpu_before']=capture_power('initial-paused')
            def capture_mdss():
                properties=('enabled-reference','enabled-profile','reference-identity','configuration-words','mapped-bytes','irq-mask','physical-base','reg.144','reg.150','reg.154','power-known','power-on','child-level-bits','register-accessible','irq-level','configuration-matches-sm8250','input.iface.period','input.core.period')
                return {name:qmp.command('qom-get',{'path':'/machine/mdss-ubwc','property':name}) for name in properties}
            record['mdss_before']=capture_mdss()
            if record['mdss_before']['enabled-reference'] is not True: raise ValueError('MDSS UBWC opt-in not enabled')
            record['other_new_services_disabled']={
                'pmic_io':qmp.command('qom-get',{'path':'/machine/spmi','property':'io-reference'}),
                'aop_image':qmp.command('qom-get',{'path':'/machine/aop-peer','property':'image-load-state-reference'})}
            if any(value is not False for value in record['other_new_services_disabled'].values()): raise ValueError('comparison must keep other new services disabled')
            record['usb_reference_readback']=qmp.command('qom-get',{'path':'/machine','property':'usb-reference'})
            if record['usb_reference_readback'] is not True: raise ValueError('USB reference option not enabled')
            qmp.command('cont')
            record['cont_issued']=True
            deadline=time.monotonic()+a.wall_seconds
            while time.monotonic()<deadline and process.poll() is None and interrupts['signal'] is None:
                if any((a.out / name).stat().st_size > (32 << 20) for name in ('serial.log', 'mmio.log')):
                    record['observation_stop_reason']='log-size-bound'
                    break
                current_serial=(a.out/'serial.log').read_text(errors='replace')
                if 'Kernel panic - not syncing:' in current_serial:
                    record['observation_stop_reason']='guest-panic'
                    break
                time.sleep(.05)
            if process.poll() is not None:
                raise RuntimeError('QEMU exited before capture; inspect retained serial log')
            if interrupts['signal'] is not None: raise InterruptedError('interrupted during observation')
            qmp.command('stop')
            if qmp.command('query-status')['running'] is not False: raise ValueError('did not stop')
            entry=record['layout']['observed']['kernel_address']
            record['runtime']={}
            for name,size in [('tb371fc_early_pgtable_pool_used',4),('rodata_full',1)]:
                address=entry+symbols[name]-symbols['_text']
                path=a.out/(name+'.bin')
                value=launch.guest_copy(qmp,{'start':address,'size':size},path,size)
                record['runtime'][name]={'physical_address':hex(address),'value':int.from_bytes(value,'little')}
            record['blockstats_after']=qmp.command('query-blockstats')
            record['registers']=qmp.command('human-monitor-command',{'command-line':'info registers -a'})
            record['uart_after']={name:qmp.command('qom-get',{'path':'/machine/uart','property':name}) for name in uart_properties}
            record['gpu_after']=capture_power('final-paused')
            record['mdss_after']=capture_mdss()
            record['llcc_after']={'optional_diagnostic':True,'path':'/machine/llcc','guest_paused':True,'read_only':True,'early_timeout_causality_proven':False,'properties':{},'errors':{}}
            llcc_properties=[f'slice{sid}.{field}' for sid in (1,13,31) for field in ('active','status','recipe-valid','phase','deadline-ns','captured-attr0','captured-attr1','captured-flags')]
            llcc_offsets=('01000','0d000','1f000','21008','2100c','21068','2106c','210f8','210fc','21f00','21f04','21f20')
            llcc_properties.extend(f'{kind}.{offset}' for offset in llcc_offsets for kind in ('reg','written'))
            for prop in llcc_properties:
                try:
                    record['llcc_after']['properties'][prop]=qmp.command('qom-get',{'path':'/machine/llcc','property':prop})
                except Exception as llcc_error:
                    record['llcc_after']['errors'][prop]=repr(llcc_error)
            record['printk_capture']={'optional_diagnostic':True,'passed':False}
            record['printk_panic_observed']=None
            printk_text_for_observation=''
            try:
                def kernel_symbol_value(name,size):
                    address=symbols[name]
                    if not symbols['_text']<=address<address+size<=symbols['_end']:
                        raise ValueError('kernel variable outside Image footprint: '+name)
                    pa=entry+address-symbols['_text']
                    data=launch.guest_copy(qmp,{'start':pa,'size':size},a.out/(name+'-value.bin'),size)
                    return int.from_bytes(data,'little')
                log_pointer=kernel_symbol_value('log_buf',8)
                log_length=kernel_symbol_value('log_buf_len',4)
                if not (4096<=log_length<=2<<20 and log_length & (log_length-1)==0):
                    raise ValueError('printk length outside bounded power-of-two range')
                if symbols['_text']<=log_pointer and log_pointer+log_length<=symbols['_end']:
                    log_pa=entry+log_pointer-symbols['_text']
                    translation='kernel Image mapping'
                elif b'CONFIG_ARM64_VA_BITS=48\n' in raw['config'] and (1<<64)-(1<<48)<=log_pointer<log_pointer+log_length<=(1<<64)-(1<<47):
                    memstart=kernel_symbol_value('memstart_addr',8)
                    log_pa=log_pointer-((1<<64)-(1<<48))+memstart
                    translation='48-bit linear map with captured memstart_addr'
                else:
                    raise ValueError('unsupported printk pointer mapping')
                data=launch.guest_copy(qmp,{'start':log_pa,'size':log_length},a.out/'printk-log-buffer.bin',2<<20)
                fragments=re.findall(rb'[\x20-\x7e\t]{8,}',data)
                (a.out/'printk-text-fragments.txt').write_text('\n'.join(x.decode('ascii') for x in fragments)+'\n')
                record['printk_capture'].update({'passed':True,'virtual_pointer':hex(log_pointer),'physical_address':hex(log_pa),'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest(),'translation':translation,'fragment_order':'physical ring-buffer order, not a reconstructed chronological transcript'})

                record['printk_panic_observed']=b'Kernel panic - not syncing:' in data
                # Translate captured x8 only at the two verified loads in the pinned
                # Image. gva2gpa is a page-table query; it does not read target MMIO.
                fragment_text='\n'.join(x.decode('ascii') for x in fragments)
                printk_text_for_observation=fragment_text
                faults=[]
                for fault in re.findall(r'Internal error: synchronous external abort:.*?(?=Call trace:|$)',fragment_text,re.S):
                    pc=re.search(r'pc\s*:\s*(geni_i2c_probe\+0x2d8/0x630|geni_se_get_qup_hw_version\+0x18/0x28)',fault)
                    if not pc:
                        continue
                    reason=('pinned Image ldr w8,[x8] at geni_i2c_probe+0x2d8' if pc.group(1).startswith('geni_i2c_probe') else 'pinned Image ldr w0,[x8] at geni_se_get_qup_hw_version+0x18')
                    cpum=re.search(r'CPU:\s*([0-7])\s+UID:',fault)
                    vam=re.search(r'\bx8\s*:\s*([0-9a-f]{16})',fault)
                    if cpum and vam:
                        cpu=int(cpum.group(1)); va=int(vam.group(1),16)
                        if (1<<64)-(1<<47)<=va<(1<<64):
                            faults.append((cpu,va,reason))
                record['i2c_fault_address_translations']=[]
                for cpu,va,reason in sorted(set(faults))[:8]:
                    item={'cpu':cpu,'virtual_address':hex(va),'reason':reason,'target_mmio_read':False}
                    try:
                        item['hmp']=qmp.command('human-monitor-command',{'command-line':'gva2gpa '+hex(va),'cpu-index':cpu})
                    except Exception as translation_error:
                        item['error']=repr(translation_error)
                    record['i2c_fault_address_translations'].append(item)
            except Exception as capture_error:
                record['printk_capture']['error']=repr(capture_error)

            serial=(a.out/'serial.log').read_text(errors='replace')
            record['serial_panic_observed']='Kernel panic - not syncing:' in serial
            record['guest_panic_observed']=record['serial_panic_observed'] or record['printk_panic_observed'] is True
            record['panic_observation_complete']=record['printk_capture']['passed']
            record['last_serial_lines']=serial.splitlines()[-45:]
            observed_text=serial+'\n'+printk_text_for_observation
            record['early_boot_marker_sources']='serial plus captured printk text fragments'
            display_patterns=('early-supplier','preload','dispcc','mdss','simplefb','simple-framebuffer','deferred probe','failed with error -110')
            record['display_observation_lines']=[line for line in observed_text.splitlines() if any(p in line.lower() for p in display_patterns)]
            record['display_observation_scope']='actual serial/printk lines; driver probe outcomes require inspection, no pass inferred from absence'
            record['mdss_observation_lines']=[line for line in observed_text.splitlines() if any(word in line.lower() for word in ('early_supplier','early-supplier','mdss','dispcc','dpu','drm','external abort','kernel panic'))]
            record['mdss_configuration_words_observed']=(record['mdss_after']['reg.144']==0x103e and record['mdss_after']['reg.150']==2 and record['mdss_after']['reg.154']==1)
            record['display_scanout_observed']=False
            used=record['runtime']['tb371fc_early_pgtable_pool_used']['value']
            record['pool_exhaustion_observed']='TB371FC embedded early page-table pool exhausted' in observed_text
            record['explicit_memblock_observed']='TB371FC early page tables: explicit memblock allocator' in observed_text
            record['eight_cpus_observed']='Brought up 1 node, 8 CPUs' in observed_text
            record['setup_arch_completed']='Kernel command line:' in observed_text
            record['early_allocator_check_passed']=record['runtime']['rodata_full']['value']==1 and not record['explicit_memblock_observed'] and ((a.limit==256 and used==256 and record['pool_exhaustion_observed']) or (a.limit==4110 and 256<used<=4110 and record['setup_arch_completed'] and not record['pool_exhaustion_observed']))
except BaseException as error:
    record['error']=repr(error)
    raise
finally:
    record['cleanup']=launch.cleanup_child(process,qmp)
    record['runtime_inputs_recheck']={}
    for input_name,input_meta in record.get('files',{}).items():
        try:
            input_path=Path(input_meta['path']);digest=hashlib.sha256()
            with input_path.open('rb') as stream:
                for chunk in iter(lambda:stream.read(1<<20),b''): digest.update(chunk)
            current={'bytes':input_path.stat().st_size,'sha256':digest.hexdigest()}
            record['runtime_inputs_recheck'][input_name]={**current,'unchanged':all(current[k]==input_meta[k] for k in current)}
        except Exception as input_error:
            record['runtime_inputs_recheck'][input_name]={'unchanged':False,'error':repr(input_error)}
    record['runtime_inputs_unchanged']=(len(record['runtime_inputs_recheck'])==6 and all(item['unchanged'] is True for item in record['runtime_inputs_recheck'].values()))
    record['diagnostic_observation_completed']=(record.get('error') is None and record['runtime_inputs_unchanged'] is True and record.get('early_allocator_check_passed') is True and record.get('panic_observation_complete') is True and record.get('guest_panic_observed') is False and record['cleanup'].get('child_reaped') is True and record['cleanup'].get('qemu_returncode')==0 and record['cleanup'].get('quit_requested') is True and record['cleanup'].get('terminate_sent') is False and record['cleanup'].get('kill_sent') is False and not record['cleanup'].get('errors'))
    record['finished_utc']=launch.utc_now()
    (a.out/'result.json').write_text(json.dumps(record,indent=2,sort_keys=True)+'\n')
    print(json.dumps({k:record.get(k) for k in ('diagnostic_only','boot_acceptance_passed','generic_virt_acceptance_inherited','qemu_ci_qualification_passed','early_allocator_check_passed','guest_panic_observed','runtime','pool_exhaustion_observed','eight_cpus_observed','error','cleanup')}),flush=True)
if not record['diagnostic_observation_completed']: raise SystemExit(1)
