#!/usr/bin/env python3
"""One isolated, paired 80-module R7 boot through early suppliers and MDSS."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import zlib

BASELINE = Path('/work/r7-native-psci-init-1248-20261129-16')
EARLY = Path('/work/r7-display-suppliers-9811/construction03')
EARLY_INITRD_SHA = '524058710c06a4e93456941276f0743d0edb8a987dcf7867a2750b322f4af6ea'
EARLY_BUILD_SHA = '8bf2e2c4206322519a0b0f32808e4c6f1c36a46d4e1d7985484b265f78b04249'
EARLY_RECEIPT_SHA = 'd5104f9852c125a094c92fdd033e5fd7f6f74a460fbbf6ac784cc0c75229b339'
HELPER_SHA = 'da328f6408244b35c3bd6d5f8d16cbf5641178fe277ccf753f81c1f1b8ce4847'
assert hashlib.sha256((BASELINE / 'runtime-source/scripts/research/launch_second_stage.py')
                      .read_bytes()).hexdigest() == HELPER_SHA
sys.path.insert(0, str(BASELINE / 'runtime-source/scripts/research'))
from launch_second_stage import open_qmp, cleanup_child


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def stamp(path):
    st = Path(path).stat()
    return {name: getattr(st, name) for name in
            ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')}


def display_observation(qmp, enable_dpu, include_dsi=False):
    """Pure QOM observations; no peripheral writes, IRQ injection or repair."""
    fields = {
        '/machine/dispcc': ('enabled-reference', 'lucid-status-reference',
            'pll-status-register-count', 'pll-status-mapped-bytes',
            'reg.0020', 'reg.1020', 'pll0-calibrated', 'pll1-calibrated',
            'pll0-locked', 'pll1-locked', 'pll0-lock-pending', 'pll1-lock-pending'),
        '/machine/mdss-rsc': ('enabled-reference', 'boot-handoff-awake',
            'reference-identity', 'phase', 'request-known', 'request-on',
            'power-known', 'power-on', 'input.iface.period', 'input.gdsc.period'),
        '/machine/mdss-gdsc': ('reference-identity', 'parent-known', 'parent-on',
            'domain0.control', 'domain0.hw-request-known', 'domain0.hw-request',
            'domain0.state-known', 'domain0.powered'),
        '/machine/mdss-ubwc': ('enabled-reference', 'power-known', 'power-on',
            'register-accessible', 'configuration-matches-sm8250',
            'reg.144', 'reg.150', 'reg.154', 'input.iface.period',
            'input.core.period'),
    }
    if enable_dpu:
        fields['/machine/dpu-linear'] = ('frames-rendered', 'underruns',
            'successful-dma-bytes', 'dma-faults', 'frame-width', 'frame-height',
            'last-error', 'has-complete-frame')
    if include_dsi:
        for bank in range(2):
            fields[f'/machine/dsi-host{bank}'] = (
                'phase', 'phy-ready', 'completed-transfers',
                'successful-dma-bytes', 'dma-faults', 'bta-timeouts',
                'packets-transmitted', 'wire-bytes-transmitted')
    observed = {'wall_time': time.time(), 'devices': {}, 'errors': []}
    for path, names in fields.items():
        values = observed['devices'][path] = {}
        for name in names:
            try:
                values[name] = qmp.command('qom-get', {'path': path, 'property': name})
            except Exception as error:
                observed['errors'].append({'path': path, 'property': name,
                                           'error': str(error)})
    return observed


def dsi_pll_observation(qmp, label, trigger_line=None):
    """Bounded sequential QOM reads, not an atomic fault-instant snapshot."""
    offsets = (
        0x0024, 0x002c, 0x003c, 0x0504, 0x0510, 0x0518, 0x0520,
        0x0524, 0x0528, 0x0544, 0x0568, 0x0578, 0x0590, 0x0594,
        0x05a8, 0x05b8, 0x05bc, 0x05c8, 0x05e0, 0x05e4, 0x05e8,
        0x05ec, 0x0650, 0x0658, 0x0660, 0x0668, 0x0670, 0x0678,
        0x0690, 0x0694, 0x0740, 0x0748, 0x0750, 0x0758, 0x0760,
    )
    fields = ['power-known', 'power-on', 'last-xo-period']
    bank_fields = (
        'environment-qualified', 'config-complete', 'recipe-valid',
        'pll-locked', 'lock-pending', 'bias-settled', 'digital-ready',
        'phy-reset', 'refgen-ready', 'bias-deadline', 'lock-deadline',
        'lock-qualify-after', 'configured-vco-hz', 'active-vco-hz',
        'captured-xo-period',
    )
    for bank in range(2):
        fields += [f'bank{bank}-{name}' for name in bank_fields]
        for offset in offsets:
            fields += [f'{prefix}.{offset + bank * 0x2000:04x}'
                       for prefix in ('reg', 'written')]
        clocks = (
            f'dsi{bank}pll_vco_clk', f'dsi{bank}pll_pll_out_div',
            f'dsi{bank}pll_bitclk_src', f'dsi{bank}_phy_pll_out_byteclk',
            f'dsi{bank}_phy_pll_out_dsiclk',
        )
        fields += [f'clk.{name}.{unit}' for name in clocks
                   for unit in ('hz', 'period')]
    assert len(fields) == len(set(fields)) == 193
    started = time.monotonic()
    sample = {'label': label, 'trigger_serial_line': trigger_line,
              'started_wall': time.time(), 'started_monotonic': started,
              'atomic': False, 'guest_paused_for_sample': False,
              'read_only_qmp': True, 'path': '/machine/dsi-pll',
              'budget_seconds': 15, 'requested_properties': fields,
              'values': {}, 'read_monotonic': {}, 'errors': []}
    deadline = started + sample['budget_seconds']
    for name in fields:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            sample['errors'].append({'property': name,
                                     'error': 'sampling budget exhausted'})
            break
        try:
            value = qmp.command('qom-get', {'path': '/machine/dsi-pll',
                                           'property': name},
                                timeout=min(0.5, remaining / 2))
        except Exception as error:
            sample['errors'].append({'property': name, 'error': str(error)})
            break
        sample['values'][name] = value
        sample['read_monotonic'][name] = time.monotonic()
    sample['finished_wall'] = time.time()
    sample['finished_monotonic'] = time.monotonic()
    sample['read_count'] = len(sample['values'])
    sample['complete'] = sample['read_count'] == len(fields) and not sample['errors']
    return sample


def ppm_to_png(path):
    magic, dimensions, maximum, rgb = path.read_bytes().split(b'\n', 3)
    assert magic == b'P6' and maximum == b'255'
    width, height = map(int, dimensions.split())
    assert len(rgb) == width * height * 3
    stride = width * 3
    scanlines = b''.join(b'\0' + rgb[y * stride:(y + 1) * stride]
                         for y in range(height))

    def chunk(kind, data):
        payload = kind + data
        return (struct.pack('!I', len(data)) + payload +
                struct.pack('!I', zlib.crc32(payload)))

    png = (b'\x89PNG\r\n\x1a\n' +
           chunk(b'IHDR', struct.pack('!IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
           chunk(b'IDAT', zlib.compress(scanlines, 6)) + chunk(b'IEND', b''))
    destination = path.with_suffix('.png')
    destination.write_bytes(png)
    return {'ppm': str(path), 'png': str(destination), 'width': width,
            'height': height, 'rgb_bytes': len(rgb),
            'nonzero_rgb_bytes': len(rgb) - rgb.count(0),
            'png_sha256': hashlib.sha256(png).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--qemu-sha256', required=True)
    parser.add_argument('--qemu-source-commit', required=True)
    parser.add_argument('--enable-dpu-linear', action='store_true')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--run-seconds', type=int, default=120)
    args = parser.parse_args()
    assert 0 < args.run_seconds <= 120
    assert re.fullmatch('[0-9a-f]{40}', args.qemu_source_commit)
    assert not args.out.exists()
    args.out.mkdir(parents=True)
    out = args.out.resolve()
    identity_path, command_path = (BASELINE / 'input-identities.json',
                                   BASELINE / 'board-run-01/command.json')
    assert sha(identity_path) == '9dc763d5e62d0d2406ce8537a9c72242e3ff21b55950007c5c971d3d4d04f26b'
    assert sha(command_path) == '073df0ba07a06c9bb44f93a69be8b1860928f2c3a78a1871fec95bde0bd9ac96'
    baseline = json.loads(identity_path.read_text())
    command = json.loads(command_path.read_text())
    assert sha(args.qemu) == args.qemu_sha256
    qemu_before = stamp(args.qemu)
    inputs = {}
    for role in ('kernel', 'initrd', 'dtb'):
        expected = baseline['identities'][role]
        actual = {'path': expected['path'], 'sha256': sha(expected['path']),
                  'bytes': Path(expected['path']).stat().st_size}
        assert actual['sha256'] == expected['sha256']
        assert actual['bytes'] == expected['bytes']
        inputs[role] = actual
    source_initrd = inputs['initrd']
    early_build, early_receipt = (EARLY / 'bootstrap/build-result.json',
                                   EARLY / 'initrd/receipt.json')
    assert sha(early_build) == EARLY_BUILD_SHA
    assert sha(early_receipt) == EARLY_RECEIPT_SHA
    build, receipt = json.loads(early_build.read_text()), json.loads(early_receipt.read_text())
    assert build['completed'] and receipt['completed']
    assert build['parent_profile'] == receipt['parent_profile'] == 'native-development-v1'
    assert receipt['changed_members'] == ['init', 'init.tmpfs-wait']
    assert receipt['all_other_records_and_payloads_unchanged']
    assert receipt['source_initrd'] == source_initrd
    assert receipt['native_media_binding']['kernel'] == inputs['kernel']
    assert receipt['native_media_binding']['root_module_count'] == 80
    assert receipt['module_inventory']['included_module_count'] == 20
    new_initrd = EARLY / 'initrd/initramfs-early-suppliers.img'
    assert sha(new_initrd) == EARLY_INITRD_SHA == receipt['candidate']['sha256']
    inputs['initrd'] = receipt['candidate']
    inputs_before = {name: stamp(item['path']) for name, item in inputs.items()}
    command[command.index('-initrd') + 1] = str(new_initrd)
    root = baseline['identities']['rootfs']
    root_before = stamp(root['path'])
    assert root_before['st_size'] == root['bytes']
    # The Docker invocation mounts /work read-only. QEMU owns only a transient
    # writable snapshot; this does not duplicate or rewrite the source image.
    drive = command[command.index('-drive') + 1]
    assert drive == ('file=' + root['path'] +
                     ',if=none,format=raw,id=stage2-root,snapshot=on')
    machine_index = command.index('-M') + 1
    assert 'spmi-profile=reference' in command[machine_index].split(',')
    assert 'usb-reference=on' in command[machine_index].split(',')
    assert 'firmware-framebuffer=' not in command[machine_index]
    command[0] = str(args.qemu.resolve())
    command[machine_index] += ',firmware-framebuffer=on,dsi-host-reference=on'
    command += ['-global', 'qcom-pm8150-usb.rtc-use-qemu-time=on',
                '-rtc', 'base=utc,clock=vm']
    existing_globals = [command[i + 1] for i, value in enumerate(command) if value == '-global']
    for required in ('qcom-mdss-gdsc.enabled-reference=on',
                     'qcom-sm8250-dispcc.enabled-reference=on'):
        assert required in existing_globals
    display_globals = ['qcom-sm8250-dispcc.lucid-status-reference=on',
                       'qcom-sm8250-mdss-ubwc.enabled-reference=on',
                       'qcom-sm8250-mdss-rsc.enabled-reference=on',
                       'qcom-sm8250-mdss-rsc.boot-handoff-awake=on']
    if args.enable_dpu_linear:
        display_globals += ['qcom-sm8250-dpu-linear.enabled-reference=on']
    for item in display_globals:
        assert not any(x.split('=')[0] == item.split('=')[0] for x in existing_globals)
        command += ['-global', item]
    command += ['-d', 'unimp,guest_errors,invalid_mem', '-D', str(out / 'guest-errors.log')]
    command[command.index('-serial') + 1] = 'file:' + str(out / 'serial.log')
    result = {'started': time.time(), 'source_baseline': str(BASELINE),
              'qemu_sha256': args.qemu_sha256, 'inputs': inputs,
              'qemu_source_commit': args.qemu_source_commit,
              'source_initrd': source_initrd, 'early_build_receipt_sha256': EARLY_BUILD_SHA,
              'early_initrd_receipt_sha256': EARLY_RECEIPT_SHA,
              'parent_profile': 'native-development-v1',
              'initrd_changed_members': receipt['changed_members'],
              'kernel_dtb_modules_policy_changed': False,
              'panel_mode_or_dsc_changed': False, 'host_pixel_writes': False,
              'host_peripheral_writes': False, 'host_irq_injection': False,
              'display_globals': display_globals, 'dpu_enabled': args.enable_dpu_linear,
              'display_observations': [], 'screenshots': {}, 'screenshot_errors': [],
              'pll_observations': [], 'pll_first_failure_seen': False,
              'pll_diagnostic_complete': False,
              'pll_sampling_atomic': False, 'pll_sampling_pauses_guest': False,
              'source_rootfs': root, 'rootfs_before': root_before,
              'rootfs_snapshot_mode': True, 'rootfs_rehashed': False,
              'guest_input_mount_readonly': not os.access(root['path'], os.W_OK),
              'added_options': ['firmware-framebuffer=on', 'dsi-host-reference=on',
                                'qcom-pm8150-usb.rtc-use-qemu-time=on',
                                '-rtc base=utc,clock=vm'],
              'run_seconds_limit': args.run_seconds,
              'userspace_passed': False, 'physical_tablet_tested': False,
              'guest_rebind_attempted': False, 'errors': []}
    process = qmp = None
    try:
        assert result['guest_input_mount_readonly'], 'source /work must be read-only'
        assert not os.access(args.qemu, os.W_OK), 'frozen binary must be mounted read-only'
        assert all(not os.access(item['path'], os.W_OK) for item in inputs.values())
        pixman = Path('/opt/qemu-libs/libpixman-1.so.0')
        assert sha(pixman) == '806ef6cd6ff8dace4332b8d611afe2f1c5ec0c1b743ea7ed0ebd48ed307618cd'
        dependency = subprocess.run(['ldd', str(args.qemu)], capture_output=True, text=True)
        (out / 'runtime-ldd.txt').write_text(dependency.stdout + dependency.stderr)
        assert dependency.returncode == 0 and 'not found' not in dependency.stdout
        result['runtime_dependencies_resolved'] = True
        with tempfile.TemporaryDirectory(prefix='tb-complete-r7-') as temp:
            command[command.index('-qmp') + 1] = (
                'unix:' + temp + '/qmp.sock,server=on,wait=off')
            result['command'] = command
            (out / 'command.json').write_text(json.dumps(command, indent=2) + '\n')
            with (out / 'stdout.log').open('xb') as stdout, \
                    (out / 'stderr.log').open('xb') as stderr:
                try:
                    process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                               stdout=stdout, stderr=stderr,
                                               start_new_session=True)
                    result['owned_qemu_pid'] = process.pid
                    qmp = open_qmp(Path(temp) / 'qmp.sock', process, 20)
                    scheduling = result['qemu_scheduling'] = {
                        'pid': process.pid,
                        'nice': os.getpriority(os.PRIO_PROCESS, process.pid),
                    }
                    io_priority = subprocess.run(['ionice', '-p', str(process.pid)],
                                                 capture_output=True, text=True)
                    scheduling['ionice_returncode'] = io_priority.returncode
                    scheduling['ionice'] = io_priority.stdout.strip()
                    scheduling['ionice_stderr'] = io_priority.stderr.strip()
                    assert scheduling['nice'] == 10, 'actual QEMU nice must be 10'
                    assert (io_priority.returncode == 0 and
                            scheduling['ionice'] == 'best-effort: prio 7'), (
                                'actual QEMU I/O priority must be best-effort 7')
                    result['qemu_version'] = qmp.command('query-version')
                    result['block_devices'] = qmp.command('query-block')
                    result['framebuffer_enabled'] = qmp.command(
                        'qom-get', {'path': '/machine', 'property': 'firmware-framebuffer'})
                    assert result['framebuffer_enabled'] is True
                    result['display_observations'].append(display_observation(qmp, args.enable_dpu_linear))
                    assert qmp.command('query-status')['running'] is False
                    qmp.command('cont')
                    deadline = time.monotonic() + args.run_seconds
                    checkpoint = time.monotonic()
                    supplier_observed = False
                    result['stop_reason'] = 'observation_deadline'
                    while process.poll() is None and time.monotonic() < deadline:
                        path = out / 'serial.log'
                        if path.exists():
                            assert path.stat().st_size < 16 * 1024 * 1024, 'serial bound'
                            serial = path.read_text(errors='replace')
                            if 'Kernel panic - not syncing' in serial:
                                result['stop_reason'] = 'kernel_panic'
                                break
                            if not result['pll_first_failure_seen']:
                                trigger = next((line for line in serial.split('\n')[:-1]
                                    if 'DSI PLL(0) lock failed' in line), None)
                                if trigger is not None:
                                    result['pll_first_failure_seen'] = True
                                    result['pll_observations'].append(
                                        dsi_pll_observation(qmp, 'first-pll-lock-failure', trigger))
                                    (out / 'pll-observations.json').write_text(
                                        json.dumps(result['pll_observations'], indent=2) + '\n')
                            supplier_marker = 'TB371FC_EARLY_SUPPLIERS_V1 COMPLETE '
                            if supplier_marker in serial and not supplier_observed:
                                supplier_observed = True
                                result['display_observations'].append(
                                    display_observation(qmp, args.enable_dpu_linear))
                            marker = 'TB371FC_NATIVE_USERSPACE_VERIFIED '
                            if marker in serial:
                                line = serial.split(marker, 1)[1].split('\n', 1)[0]
                                try:
                                    result['native_userspace_proof'] = json.loads(line)
                                except ValueError:
                                    pass  # The console may still be writing the line.
                                else:
                                    proof = result['native_userspace_proof']
                                    assert proof['schema'] == 'tb371fc-native-userspace-readonly-v1'
                                    assert proof['samples'] == 3
                                    assert proof['stable_guest_seconds'] >= 59
                                    assert proof['module_files_verified'] == 80
                                    assert proof['runtime_files_verified'] == 177
                                    result['userspace_passed'] = True
                                    # Record proof without ending this diagnostic window;
                                    # retain the deadline and existing failure conditions.
                        if time.monotonic() - checkpoint >= 30:
                            checkpoint = time.monotonic()
                            result['elapsed'] = time.time() - result['started']
                            result['display_observations'].append(
                                display_observation(qmp, args.enable_dpu_linear))
                            (out / 'progress.json').write_text(json.dumps(result, indent=2) + '\n')
                            print(json.dumps({'elapsed': result['elapsed'],
                                              'serial_bytes': path.stat().st_size if path.exists() else 0}),
                                  flush=True)
                        guest_errors = out / 'guest-errors.log'
                        if guest_errors.exists() and guest_errors.stat().st_size > 64 * 1024 * 1024:
                            result['stop_reason'] = 'guest_error_log_bound'
                            break
                        qmp.receive(.2)
                    if process.poll() is None:
                        label = ('observation-deadline' if result['stop_reason'] ==
                                 'observation_deadline' else 'early-stop-final')
                        result['pll_observations'].append(dsi_pll_observation(qmp, label))
                        (out / 'pll-observations.json').write_text(
                            json.dumps(result['pll_observations'], indent=2) + '\n')
                        result['display_observations'].append(
                            display_observation(qmp, args.enable_dpu_linear, include_dsi=True))
                        selectors = [('firmware', 'firmware-framebuffer')]
                        if args.enable_dpu_linear:
                            selectors.append(('dpu', 'dpu-linear'))
                        for name, device in selectors:
                            try:
                                ppm = out / (name + '.ppm')
                                qmp.command('screendump', {'filename': str(ppm),
                                            'device': device, 'head': 0}, timeout=30)
                                result['screenshots'][name] = {**ppm_to_png(ppm),
                                                                'device': device, 'head': 0}
                            except Exception as error:
                                result['screenshot_errors'].append({'device': device, 'error': str(error)})
                    else:
                        result['stop_reason'] = 'qemu_exited'
                finally:
                    result['cleanup'] = cleanup_child(process, qmp)
                    if qmp:
                        (out / 'qmp.json').write_text(json.dumps(qmp.messages, indent=2) + '\n')
                    process = qmp = None
    except Exception:
        result['errors'].append(traceback.format_exc())
    finally:
        if process is not None or qmp is not None:
            result['cleanup'] = cleanup_child(process, qmp)
        serial = ((out / 'serial.log').read_text(errors='replace')
                  if (out / 'serial.log').exists() else '')
        result['kernel_panic_observed'] = 'Kernel panic - not syncing' in serial
        result['native_verifier_failed'] = 'TB371FC_NATIVE_USERSPACE_FAILED ' in serial
        if result['kernel_panic_observed'] or result['native_verifier_failed']:
            result['userspace_passed'] = False
            result['errors'].append('guest panic or native verifier failure in final serial')
        cleanup = result.get('cleanup', {})
        if (not cleanup.get('child_reaped') or cleanup.get('qemu_returncode') != 0 or
                cleanup.get('terminate_sent') or cleanup.get('kill_sent') or cleanup.get('errors')):
            result['errors'].append('QEMU did not exit normally after the observation')
        samples = result['pll_observations']
        result['pll_diagnostic_complete'] = (
            [sample['label'] for sample in samples] ==
                ['first-pll-lock-failure', 'observation-deadline'] and
            all(sample['complete'] for sample in samples) and
            cleanup.get('child_reaped') and cleanup.get('qemu_returncode') == 0 and
            not cleanup.get('terminate_sent') and not cleanup.get('kill_sent') and
            not cleanup.get('errors'))
        result['login_observed'] = ' login:' in serial
        result['supplier_log'] = [x for x in serial.splitlines() if 'TB371FC_EARLY_SUPPLIERS_V1' in x]
        result['supplier_completed_enforcing'] = bool(re.search(
            r'TB371FC_EARLY_SUPPLIERS_V1 COMPLETE uptime=[0-9.]+ kmod_exit=0 enforcing=1', serial))
        if not result['supplier_completed_enforcing']:
            result['errors'].append('early suppliers did not report COMPLETE under Enforcing')
        result['simpledrm_bound'] = ('Initialized simpledrm' in serial or
                                     'fb0: simpledrmdrmfb frame buffer device' in serial)
        result['rtc_log'] = [line for line in serial.splitlines()
                             if 'rtc-pm8xxx' in line or 'setting system clock' in line]
        result['display_log'] = [line for line in serial.splitlines()
                                 if any(token in line for token in
                                        ('simple-framebuffer', 'simpledrm', 'fb0:', 'fbcon: Taking over',
                                         'msm_drm', 'dpu', 'mdss', 'DSC', 'dsi', 'panel'))]
        result['lucid_status_profile_observed'] = any(
            sample['devices'].get('/machine/dispcc', {}).get('lucid-status-reference') is True and
            sample['devices'].get('/machine/dispcc', {}).get('pll-status-register-count') == 2
            for sample in result['display_observations'])
        result['dispcc_pll_calibrated_observed'] = {
            str(p): any(sample['devices'].get('/machine/dispcc', {}).get(
                'pll%d-calibrated' % p) is True for sample in result['display_observations'])
            for p in range(2)}
        result['ubwc_sm8250_configuration_observed'] = any(
            sample['devices'].get('/machine/mdss-ubwc', {}).get('configuration-matches-sm8250') is True
            for sample in result['display_observations'])
        result['rsc_gdsc_request_and_power_observed'] = any(
            sample['devices'].get('/machine/mdss-rsc', {}).get('request-on') is True and
            sample['devices'].get('/machine/mdss-rsc', {}).get('power-known') is True and
            sample['devices'].get('/machine/mdss-rsc', {}).get('power-on') is True and
            sample['devices'].get('/machine/mdss-gdsc', {}).get('domain0.hw-request-known') is True and
            sample['devices'].get('/machine/mdss-gdsc', {}).get('domain0.hw-request') is True and
            sample['devices'].get('/machine/mdss-gdsc', {}).get('domain0.control', 0) & 2
            for sample in result['display_observations'])
        result['native_dpu_frame_observed'] = any(
            sample['devices'].get('/machine/dpu-linear', {}).get('has-complete-frame') is True and
            sample['devices'].get('/machine/dpu-linear', {}).get('frames-rendered', 0) > 0
            for sample in result['display_observations'])
        result['rootfs_after'] = stamp(root['path'])
        result['rootfs_metadata_unchanged'] = result['rootfs_after'] == root_before
        result['qemu_metadata_unchanged'] = stamp(args.qemu) == qemu_before
        if not result['rootfs_metadata_unchanged']:
            result['errors'].append('source rootfs metadata changed during run')
        if not result['qemu_metadata_unchanged']:
            result['errors'].append('QEMU binary metadata changed during run')
        result['inputs_after'] = {name: stamp(item['path']) for name, item in inputs.items()}
        result['guest_inputs_metadata_unchanged'] = result['inputs_after'] == inputs_before
        if not result['guest_inputs_metadata_unchanged']:
            result['errors'].append('kernel/initrd/DTB metadata changed during run')
        result['finished'] = time.time()
        (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps({key: result.get(key) for key in
                          ('userspace_passed', 'login_observed', 'simpledrm_bound',
                           'supplier_completed_enforcing', 'ubwc_sm8250_configuration_observed',
                           'rsc_gdsc_request_and_power_observed', 'native_dpu_frame_observed',
                           'screenshots', 'stop_reason', 'errors', 'cleanup')}), flush=True)
    return 0 if result['userspace_passed'] and not result['errors'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
