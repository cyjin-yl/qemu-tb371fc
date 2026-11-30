#!/usr/bin/env python3
"""Pure local construction/validation of the native08 PR47 input contract.

This module never starts a process, contacts a device, or reads media payloads.
JSON is parsed by Python so nanosecond identities remain exact integers.
"""
import copy
import hashlib
import json
from pathlib import Path
import re

PR45 = 'f6608c1d50d79e1356335e3109bcaf03b21aa898'
PR47 = '5a45398b8871a52ef03ff6e43a1fbdfb98163d30'
PRODUCTION_SOURCE = '5aed42114869f2fc63906529ad12ba9572e37ba2'
LINUX_WORK = '/tank/hot/tb371fc-build-20261123'
QEMU_WORK = '/tank/docker/doescontainer/docker/volumes/qemu-tb371fc-build/_data'
OUT = LINUX_WORK + '/r7-native-display-9811-08'
NAME = 'tb371fc-r7-native-display-9811-08'
IMAGE = 'sha256:fb12f4c02e029303b49c18dd617ee965b9506ec85a0da93f023fe0ee97970f0f'
REFERENCE_DIGESTS = {
    'native07-plan.json': '69009196aecdf3be1d208bf035ab446161aaed92c33dfc4894c1a29be03760d2',
    'native03-result.json': '4648a1c4aa48a865af10e389163cf6c48908e6f337f722c6fecd493cc7cd6deb',
    'native03-input-preflight.json': '8772866cf85fb853f14feb4872aebc289d912ed45b91ccc9e917470455e4af2f',
    'native03-plan.json': '26b2720b781db33ba49e6473a5e40a401e98d180dcfe4b046e45f4e4b18a980d',
    'native03-sealed-plan.json': '366651cbbf5f4c5eff6f7e2ad306efbe23eaced4ba6f486c31eb8ead1ddd3cd9',
    'native03-docker-argv.json': '2fcf7c0cb6ff478d5700e91da1146f417a61a71ba78fd664c27db8f8c57c0a74',
    'pr47-build-result.json': '69d5bc9250a498c00f499f55b7f44a7c251b5731873b31a0454178772eb15f9b',
    'pr47-media-result.json': 'c72aa29ce2aa8dfc65ef62dbf7c7b46c497d56f6f25357d07e523ca09b959713',
    'pr47-native03-summary.json': 'a7a53c8fc60415b2bfb2f4ca38f4d723b6d5fe82c673a75076ccd82903bdb0e4',
    'pr45-native-display.config': '70f4f0c6f580a470e2ac44cd27d6b6a35fc10ac9b030f4bf5d9bd5c32f5203ef',
}
PRIVATE_ARGV = {0: '/qemu/qemu-system-aarch64', 18: 'file:/out/runtime/serial.log',
                22: 'unix:/tmp/qemu-native-9811-08/m,server=on,wait=off',
                38: '/out/runtime/mmio.log'}
RESOURCE_CONTRACT = {'cpus': 2, 'memory_bytes': 10737418240,
    'memory_swap_bytes': 10737418240, 'pids_limit': 128, 'network': 'none',
    'readonly_rootfs': True, 'nice': 10, 'ionice_class': 2, 'ionice_priority': 7}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def references(base):
    ref = Path(base) / 'reference'
    for name, digest in REFERENCE_DIGESTS.items():
        require(sha(ref / name) == digest, 'reference bytes changed: ' + name)
    read = lambda name: json.loads((ref / name).read_text())
    raw, pre, media = (read(n) for n in ('native03-result.json',
        'native03-input-preflight.json', 'pr47-media-result.json'))
    build, sealed = read('pr47-build-result.json'), read('native03-sealed-plan.json')
    require(raw['input_preflight'] == pre == sealed['input_preflight'], 'preflight chain differs')
    require(raw['argv'] == sealed['argv'], 'executed argv differs from sealed plan')
    require(sealed['docker_argv'] == read('native03-docker-argv.json'), 'Docker argv differs')
    require(pre['passed'] and media['complete'] and build['passed'], 'reference construction failed')
    require(build['module_count'] == media['root_module_count'] == 84, 'wrong module generation')
    require(build['offline_modules_qualified'] and build['native_display_suppliers_builtin'], 'unqualified display build')
    require(raw['source_commit'] == '739b2ec474a4300897dee7ac8018a0702a23036b' and
            raw['binary_sha256'] == 'ddd50c108721ab7d3879cefc83a488cfc8f184f2dedcaaa470d217b511526b61',
            'wrong historical QEMU reference; never use this as the B15 pin')
    for role, key in (('kernel', 'image'), ('initrd', 'initrd'), ('dtb', 'dtb'), ('rootfs', 'rootfs')):
        a, b = pre['inputs'][role], media[key]
        require(a['stat'] == b['stat'] and a['sha256'] == b['sha256'] and a['bytes'] == b['bytes'],
                'exact integer media/preflight identity differs: ' + role)
        require(raw['input_post_stat'][role]['stat'] == a['stat'], 'reference input changed: ' + role)
        require(all(type(a['stat'][n]) is int for n in ('bytes', 'mtime_ns', 'ctime_ns', 'device', 'inode')),
                'stat fields must be exact integers')
    require(build['artifacts']['Image']['sha256'] == pre['inputs']['kernel']['sha256'], 'Image build differs')
    return raw, pre, media, build, sealed


def verify_plan(plan, base, *, allow_pending=False):
    raw, pre, media, _build, _sealed = references(base)
    old = json.loads((Path(base) / 'reference/native07-plan.json').read_text())
    require(plan['qom_observation_fields'] == old['qom_observation_fields'], 'readonly QOM scope changed')
    require(plan['public_evidence_commit'] == PR47 and plan['source_configuration_commit'] == PR45,
            'public source identity differs')
    require(plan['reference_argv'] == raw['argv'], 'reference argv is not executed PR47 native03')
    expected = list(raw['argv'])
    for index, value in PRIVATE_ARGV.items():
        expected[index] = value
    require(plan['argv'] == expected, 'only executable and private output/socket paths may differ')
    require(set(plan['inputs']) == set(pre['inputs']), 'input set differs')
    for role, actual in plan['inputs'].items():
        original = pre['inputs'][role]
        for key in ('bytes', 'sha256', 'original_path', 'runtime_path'):
            require(actual[key] == original[key], 'input identity differs: ' + role + '/' + key)
        require(actual['host_path'] == original['path'] and actual['expected_stat'] == original['stat'],
                'input path or exact nanoseconds differ: ' + role)
    require(plan['runtime_image'] == IMAGE and plan['runtime_resources'] == RESOURCE_CONTRACT,
            'resource contract differs')
    require(plan['container_name'] == NAME and plan['ct_output'] == OUT, 'private namespace differs')
    require(plan['tmpdir'] == '/tmp/qemu-native-9811-08' and
            plan['qmp_socket'] == '/tmp/qemu-native-9811-08/m', 'temporary namespace differs')
    require(plan['observation_seconds'] == 240 and plan['poll_seconds'] == .5 and
            plan['log_limit_bytes'] == 67108864, 'observation bounds differ')
    require(plan['media_receipt']['sha256'] == REFERENCE_DIGESTS['pr47-media-result.json'], 'wrong media receipt')
    require(plan['media_receipt'] == pre['media_receipt'], 'media receipt integer identity differs')
    require(plan['runtime_environment'] == {'TMPDIR': '/tmp/qemu-native-9811-08'}, 'runtime environment differs')
    require(plan['pixman'] == {'path': QEMU_WORK + '/cc12a4bd-hosted-pr94-001/runtime-libs/libpixman-1.so.0',
        'runtime_path': '/usr/lib/x86_64-linux-gnu/libpixman-1.so.0', 'bytes': 706576,
        'sha256': '806ef6cd6ff8dace4332b8d611afe2f1c5ec0c1b743ea7ed0ebd48ed307618cd'}, 'pixman identity differs')
    p = plan['production']
    require(p['build'] == 15 and p['source_commit'] == PRODUCTION_SOURCE, 'wrong B15 source')
    require(p['qemu'] == '/work/qemu-completeness-9811-r3/qemu-system-aarch64-build15', 'not immutable B15 path')
    require(p['build_receipt'] == '/work/qemu-completeness-9811-r3/build15-result.json' and
            p['frozen_receipt'] == '/work/qemu-completeness-9811-r3/frozen-build15.json', 'wrong B15 receipts')
    if not allow_pending:
        require(plan['production_pin_status'] == 'frozen-and-reviewed', 'B15 freeze is still pending; do not launch')
        for key, length in (('source_tree', 40), ('sha256', 64),
                            ('build_receipt_sha256', 64), ('frozen_receipt_sha256', 64)):
            require(isinstance(p.get(key), str) and re.fullmatch('[0-9a-f]{' + str(length) + '}', p[key]),
                    'missing immutable B15 pin: ' + key)
        require(type(p['size']) is int and p['size'] > 0, 'missing B15 size')
    return raw, pre, media


def create_draft(base):
    base = Path(base)
    raw, pre, media, _build, _sealed = references(base)
    old = json.loads((base / 'reference/native07-plan.json').read_text())
    plan = copy.deepcopy(old)
    plan.update(schema='tb371fc-native08-pr47-plan-v1', public_evidence_commit=PR47,
        source_configuration_commit=PR45, reference_argv=raw['argv'], argv=list(raw['argv']),
        production_pin_status='pending-actual-frozen-build15', input_preflight=None,
        container_name=NAME, ct_output=OUT, tmpdir='/tmp/qemu-native-9811-08',
        qmp_socket='/tmp/qemu-native-9811-08/m', root_digest_is_historical=True,
        runtime_resources=RESOURCE_CONTRACT, media_receipt=pre['media_receipt'],
        input_hash_provenance=raw['input_hash_provenance'])
    for k in ('reference_argv_sha256', 'reference_native_receipt_sha256', 'original_shared_receipt_sha256'):
        plan.pop(k, None)
    plan['production'] = {'build': 15, 'source_commit': PRODUCTION_SOURCE,
        'source_tree': None, 'qemu': '/work/qemu-completeness-9811-r3/qemu-system-aarch64-build15',
        'sha256': None, 'size': None, 'build_receipt': '/work/qemu-completeness-9811-r3/build15-result.json',
        'build_receipt_sha256': None, 'frozen_receipt': '/work/qemu-completeness-9811-r3/frozen-build15.json',
        'frozen_receipt_sha256': None}
    plan['inputs'] = {}
    for role in ('kernel', 'initrd', 'dtb', 'rootfs'):
        item = pre['inputs'][role]
        plan['inputs'][role] = {k: item[k] for k in ('original_path', 'runtime_path', 'bytes', 'sha256')}
        plan['inputs'][role].update(host_path=item['path'], expected_stat=item['stat'],
                                   input_digest_source='PR47 matching-media construction receipt')
    for index, value in PRIVATE_ARGV.items():
        plan['argv'][index] = value
    plan['allowed_argv_delta_indices'] = sorted(PRIVATE_ARGV)
    plan['argv_delta_explanation'] = 'Exact executed PR47 native03 guest argv; only QEMU executable and private serial/QMP/MMIO paths change.'
    plan['pixman'] = {'path': QEMU_WORK + '/cc12a4bd-hosted-pr94-001/runtime-libs/libpixman-1.so.0',
        'runtime_path': '/usr/lib/x86_64-linux-gnu/libpixman-1.so.0', 'bytes': 706576,
        'sha256': '806ef6cd6ff8dace4332b8d611afe2f1c5ec0c1b743ea7ed0ebd48ed307618cd'}
    plan['qom_diagnostic_schema_note'] = 'Unchanged native07 canonical 48-property read-only list; no new diagnostic reads.'
    plan['runtime_environment'] = {'TMPDIR': '/tmp/qemu-native-9811-08'}
    plan['runtime_environment_note'] = 'Match original native03: only TMPDIR is explicit; image provides PATH, /work cwd, root user, no entrypoint. Single pixman mount; no LD_LIBRARY_PATH or locale/Python env overrides.'
    plan['success_contract']['strict_80_module_verifier'] = 'Not requested/evaluated/passed; PR47 is the separately paired 84-built/24-initramfs-module media. No all-modules runtime claim.'
    plan['reference_receipts'] = REFERENCE_DIGESTS
    plan['preparation'] = {'guest_executed': False, 'remote_staging_performed': False,
        'input_payloads_read': False, 'source_summary_ns_used': False,
        'actual_B15_binary_frozen': False, 'original_source_binary_is_candidate_pin': False}
    verify_plan(plan, base, allow_pending=True)
    return plan


if __name__ == '__main__':
    base = Path(__file__).resolve().parent
    path = base / 'native08-plan.json'
    require(not path.exists(), 'Refuse to overwrite an existing plan')
    path.write_text(json.dumps(create_draft(base), indent=2) + '\n')
    print(json.dumps({'draft_only': True, 'production_pin_status': 'pending-actual-frozen-build15',
                      'guest_started': False, 'plan_sha256': sha(path)}))
