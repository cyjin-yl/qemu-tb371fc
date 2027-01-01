# SPDX-License-Identifier: GPL-2.0-or-later
"""Diskless TCG boot and fixed QMP hotplug policy for the USB input test."""
import struct
import subprocess

from model_only import validate_command


def launch(qemu, directory):
    # The CPU idles while the board timers advance. No external payload.
    idle = directory / 'idle.bin'
    idle.write_bytes(struct.pack('<II', 0xd503207f, 0x17ffffff))  # wfi, b -4
    command = [qemu, '-M', 'tb371fc,ufs-enabled=off,gcc-boot-configured=off,'
               'spmi-profile=reference,usb-reference=on',
               '-accel', 'tcg,thread=single', '-smp', '8', '-m', '128M', '-S',
               '-display', 'none', '-serial', 'none', '-monitor', 'none',
               '-global', 'qcom-adreno-a650.sp-backend=cpu',
               '-device', f'loader,file={idle},addr=0x80200000,cpu-num=0,force-raw=on',
               '-qtest', f'unix:{directory}/qtest,server=on,wait=off',
               '-qtest-log', '/dev/null',
               '-qmp', f'unix:{directory}/qmp,server=on,wait=off']
    validate_command(command)
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def validate_qmp(execute, args):
    # The shared argv guard has no hotplug protocol. Approve only these exact
    # software models and properties on the primary controller's connector.
    if execute == 'device_add':
        for driver in ('usb-hub', 'usb-kbd', 'usb-mouse'):
            if args == {'driver': driver, 'id': 'peripheral', 'bus': 'usb-bus.0', 'port': '1'}:
                return
        # The same keyboard model behind the emulated hub's first port.
        if args == {'driver': 'usb-kbd', 'id': 'child', 'bus': 'usb-bus.0', 'port': '1.1'}:
            return
    elif execute == 'device_del' and args in ({'id': 'peripheral'}, {'id': 'child'}):
        return
    elif execute in ('qmp_capabilities', 'cont', 'quit') and args is None:
        return
    elif execute == 'input-send-event':
        return
    raise ValueError('unapproved USB input test command: ' + execute)
