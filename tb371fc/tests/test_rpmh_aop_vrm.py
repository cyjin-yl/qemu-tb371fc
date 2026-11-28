#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the private conditional stable-VRM command database in real QEMU.

This checks the digital resource service under the replay's shared enumeration
assumptions. It does not prove live PMIC topology or analog regulator behavior.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import traceback

from test_rpmh_sm8250 import RpmhRig, RESOURCES, check, ISSUED, COMPLETE


def decode(blob):
    entries = {}
    records = 0
    for group in range(8):
        slave, head, aux, count, version, _, _, _ = struct.unpack_from(
            '<8H', blob, 8 + 16 * group)
        if not slave:
            continue
        for index in range(count):
            name, p0, p1, address, length, offset = struct.unpack_from(
                '<8sIIIHH', blob, 144 + head + index * 24)
            name = name.rstrip(b'\0').decode('ascii')
            row = dict(name=name, priority=[p0, p1], address=address,
                       aux_hex=blob[144 + aux + offset:144 + aux + offset + length].hex())
            check(name not in entries or entries[name] == row, 'Conflicting DB name')
            entries[name] = row
            records += 1
    return entries, records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--cmd-db-file', type=Path, required=True)
    parser.add_argument('--replay-receipt', type=Path, required=True)
    parser.add_argument('--work-dir', type=Path)
    args = parser.parse_args()
    args.qemu = str(args.qemu.resolve())
    args.qom_path = '/machine/rpmh'
    args.base = 0x18200000
    args.cmd_db_base = 0x80860000
    args.cmd_db_file = args.cmd_db_file.resolve()
    args.machine = ('tb371fc,rpmh-profile=file,rpmh-boot-configured=off,'
                    'ufs-enabled=off,rpmh-cmd-db=' + str(args.cmd_db_file))
    directory = args.work_dir or Path(tempfile.mkdtemp(prefix='tb-vrm-'))
    directory.mkdir(parents=True, exist_ok=True)
    provenance = json.loads(args.replay_receipt.read_text())
    digest = hashlib.sha256(args.cmd_db_file.read_bytes()).hexdigest()
    check(digest == provenance['private_stable_vrm_partial']['sha256'],
          'Unexpected stable VRM command-db file')
    table = {row['name']: row for row in provenance['stable_vrm_resources']}
    excluded = {row['name'] for row in provenance['excluded_variant_vrm_resources']}
    check(len(table) == 58 and excluded == {'smpf2', 'ldof1', 'ldof3'},
          'Unexpected pinned-firmware intersection')
    regulators = [name for name in table if name in RESOURCES and
                  RESOURCES[name]['kind'] == 'VRM_REGULATOR']
    check(len(regulators) == 43, 'Unexpected modeled stable regulator count')
    with open(args.qemu, 'rb') as stream:
        binary_sha = hashlib.file_digest(stream, 'sha256').hexdigest()
    checks = []
    report = dict(
        schema_version=1, suite='AOP conditional stable VRM actual QTest',
        qemu=args.qemu, qemu_sha256=binary_sha, machine=args.machine,
        firmware_sha256=provenance['firmware_sha256'], command_db_sha256=digest,
        live_command_db_captured=False, reconstructed_table_complete=False,
        native_enumeration_proven=False, linux_driver_probe_tested=False,
        expected_checks=8, checks=checks)
    rig = None
    try:
        rig = RpmhRig(args, directory)
        check(rig.monitor('qom-get', {'path': args.qom_path,
                                     'property': 'cmd-db-sha256'}) == digest,
              'Effective command-db digest differs')
        guest_blob = rig.db()
        check(hashlib.sha256(guest_blob).hexdigest() == digest, 'Guest DB bytes differ')
        entries, count = decode(guest_blob)
        check(count == 127, 'Expected 69 static plus 58 stable VRM records')
        for name, row in table.items():
            check(entries[name] == row, name + ' public ABI fields differ')
        check(not (excluded & set(entries)), 'Variant-dependent entries were included')
        checks.append(dict(check='exact_127_record_database_and_exclusions', status='pass'))

        for name in table:
            if name in RESOURCES:
                check(rig.resource(name, 'present') == 1, name + ' absent')
                check(rig.resource(name, 'address') == table[name]['address'],
                      name + ' address differs')
        checks.append(dict(check='all_48_modeled_stable_resources_bind', status='pass'))

        for name in regulators:
            address, limit = table[name]['address'], RESOURCES[name]['max_mv']
            rig.run_one(name, limit, address=address)
            check(rig.status() == ISSUED | COMPLETE and rig.resource(name) == limit,
                  name + ' voltage vote did not complete')
            rig.run_one(name, 7, address=address + 8)
            check(rig.status() == ISSUED | COMPLETE and rig.resource(name, 'mode') == 7,
                  name + ' HPM/PWM mode vote did not complete')
            rig.run_one(name, 1, address=address + 4)
            check(rig.status() == ISSUED | COMPLETE and rig.resource(name, 'enabled') == 1,
                  name + ' enable vote did not complete')
            rig.run_one(name, 0, address=address + 4)
            check(rig.resource(name, 'enabled') == 0, name + ' disable failed')
            rig.run_one(name, 0, address=address)
        checks.append(dict(check='all_43_regulators_voltage_mode_enable_disable',
                           status='pass', regulators=regulators))

        for name, mv in [('ldoa2', 1800), ('ldoa12', 1800), ('ldoa18', 1200),
                         ('ldoc5', 3300), ('bobc1', 3300)]:
            address = table[name]['address']
            rig.run_one(name, mv, address=address)
            rig.run_one(name, 1, address=address + 4)
            check(rig.resource(name) == mv and rig.resource(name, 'enabled') == 1,
                  name + ' boot consumer supply request failed')
            rig.run_one(name, 0, address=address + 4)
            rig.run_one(name, 0, address=address)
        checks.append(dict(check='five_previously_absent_boot_supplies', status='pass'))

        address = table['ldoa12']['address']
        rig.run_one('ldoa12', 1100, drv=0, address=address)
        rig.run_one('ldoa12', 1800, drv=2, address=address)
        check(rig.resource('ldoa12') == 1800, 'Cross-DRV maximum vote failed')
        rig.run_one('ldoa12', 0, drv=2, address=address)
        check(rig.resource('ldoa12') == 1100, 'Releasing one DRV lost remaining vote')
        rig.run_one('ldoa12', 0, drv=0, address=address)
        check(rig.resource('ldoa12') == 0, 'Final regulator vote not released')
        checks.append(dict(check='derived_regulator_votes_aggregate_across_drvs',
                           status='pass'))

        for name in regulators:
            address, limit = table[name]['address'], RESOURCES[name]['max_mv']
            before = rig.resource(name)
            for value, target in [(limit + 1, address), (2, address + 4),
                                  (0xffffffff, address + 8), (1, address + 12)]:
                rig.run_one(name, value, address=target)
                rig.expect_stall(before, name)
        checks.append(dict(check='invalid_voltage_enable_mode_and_field_rejected',
                           status='pass'))

        rig.run_one('ldoa12', 1, field=1)
        rig.expect_stall(0, 'ldoa12')
        for name in excluded:
            check(rig.resource(name, 'present') == 0, name + ' should be absent')
        # Neither variant's moved tail addresses may acquire an unrelated ACK.
        for address in (0x43200, 0x43300, 0x43400):
            rig.run_one('ldoa12', 1, address=address + 4)
            rig.expect_stall(0, 'ldoa12')
        checks.append(dict(check='synthetic_and_variant_dependent_addresses_have_no_fallback',
                           status='pass'))

        # The complete common metadata also contains two clocks outside the
        # model's typed catalogue. Metadata presence alone must not grant ACK.
        for name in ('rfclkd3', 'rfclkd4'):
            rig.run_one('ldoa12', 1, address=table[name]['address'] + 4)
            rig.expect_stall(0, 'ldoa12')
        checks.append(dict(check='unimplemented_stable_names_remain_unacknowledged',
                           status='pass'))
        report['success'] = True
    except Exception:
        report.update(success=False, error=traceback.format_exc())
    finally:
        if rig:
            rig.close()
    print(json.dumps(report, indent=2))
    return 0 if report['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
