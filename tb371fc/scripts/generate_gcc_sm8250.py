#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Generate SM8250 GCC descriptors with pinned Kona control supplements.

The parser deliberately accepts one audited source revision only. It extracts
register facts, not arbitrary C. Run in the development container:
  python3 tb371fc/scripts/generate_gcc_sm8250.py /path/to/linux-6.12.114 \\
    --vendor-gcc /path/to/pinned/gcc-kona.c \\
    --vendor-branch /path/to/pinned/clk-branch.c \\
    --vendor-gdsc /path/to/pinned/gdsc-regulator.c \\
    --vendor-ufs /path/to/lenovo/ufs-qcom.c \\
    --vendor-dts /path/to/lenovo/kona.dtsi \\
    --vendor-usb /path/to/lenovo/dwc3-msm.c \\
    --vendor-usb-dts /path/to/lenovo/kona-usb.dtsi
"""
import argparse
import hashlib
import json
import re
from pathlib import Path

PIN = 'linux-6.12.114'
VENDOR_REVISION = '94304e12a3509eac7b3716bf574ce0b1fcaacbae'
VENDOR_PATH = 'drivers/clk/qcom/gcc-kona.c'
VENDOR_SHA256 = 'ed208678508c983d0989f1f135fac898c5a9a91c14af1fa42cd7ea2f24cd14cd'
VENDOR_URL = ('https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/'
              'blob/' + VENDOR_REVISION + '/' + VENDOR_PATH)
VENDOR_BRANCH_PATH = 'drivers/clk/qcom/clk-branch.c'
VENDOR_BRANCH_SHA256 = '375830dc9cd0ecbc12ea018eee1d260d8ba724dc52f1ac8b3589a07bc75d08aa'
VENDOR_BRANCH_URL = ('https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/'
                     'blob/' + VENDOR_REVISION + '/' + VENDOR_BRANCH_PATH)
VENDOR_GDSC_PATH = 'drivers/clk/qcom/gdsc-regulator.c'
VENDOR_GDSC_SHA256 = '41acd7aa326c656db5b9dbe57c5fe05f1783abf8a299aaf9f8d4c58b9ecea3d2'
VENDOR_GDSC_URL = ('https://github.com/OnePlusOSS/android_kernel_oneplus_sm8250/'
                   'blob/' + VENDOR_REVISION + '/' + VENDOR_GDSC_PATH)
LENOVO_REVISION = '9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1'
LENOVO_UFS_PATH = 'drivers/scsi/ufs/ufs-qcom.c'
LENOVO_UFS_SHA256 = '5914361ac55598d1e2ffb6105bbe161d93536aba7144310cc67cb94d400ac739'
LENOVO_DTS_PATH = 'arch/arm64/boot/dts/vendor/qcom/kona.dtsi'
LENOVO_DTS_SHA256 = '165d219cd6f0d9cebe9b75af145e508fd9b1ca78138d8517cdbc19217fa6bd8e'
LENOVO_USB_PATH = 'drivers/usb/dwc3/dwc3-msm.c'
LENOVO_USB_SHA256 = '4bb1b6325e760bb18a40e9bd6645b8c82a4f40c45947b574bf1eb7635b5c148b'
LENOVO_USB_DTS_PATH = 'arch/arm64/boot/dts/vendor/qcom/kona-usb.dtsi'
LENOVO_USB_DTS_SHA256 = 'd89473bae977e911fdbd1f7a8b57508d0af0318068df253e526ddb71e17d5c18'
LENOVO_URL = ('https://github.com/tem423/android_kernel_lenovo_tb371fc/'
              'blob/' + LENOVO_REVISION + '/')
PRIMARY = 'https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/tree/'
SYMBOLS = {'P_BI_TCXO': -1, 'P_SLEEP_CLK': -2, 'P_AUD_REF_CLK': -3,
           'P_GPLL0_OUT_MAIN': 0, 'P_GPLL0_OUT_EVEN': 1,
           'P_GPLL4_OUT_MAIN': 2, 'P_GPLL9_OUT_MAIN': 3}

def required(pattern, text):
    m = re.search(pattern, text)
    if not m:
        raise ValueError('unsupported source shape: ' + pattern)
    return m

def number(body, key, default=None):
    m = re.search(r'\.' + re.escape(key) + r'\s*=\s*(0x[0-9a-f]+|[0-9]+)\b', body)
    if m:
        return int(m.group(1), 0)
    if default is None:
        raise ValueError('missing integer ' + key)
    return default

def bit(body, key, default=None):
    m = re.search(r'\.' + re.escape(key) + r'\s*=\s*BIT\(([0-9]+)\)', body)
    if m:
        return 1 << int(m.group(1))
    if default is None:
        raise ValueError('missing bit ' + key)
    return default

def definitions(source, typ):
    pattern = r'static (?:const )?struct ' + typ + r'\s+(\w+)(?:\[\])?\s*=\s*\{([\s\S]*?)\n\};'
    return [(m.group(1), m.group(2), source.count('\n', 0, m.start()) + 1)
            for m in re.finditer(pattern, source)]

def gdsc_retain_field(source):
    """Extract the pinned regulator driver's retained digital request field."""
    macro = required(r'(?m)^#define[ \t]+RETAIN_FF_ENABLE_MASK[ \t]+'
                     r'BIT\((\d+)\)[ \t]*$', source)
    retain_bit = int(macro.group(1))
    if retain_bit != 11:
        raise ValueError('unexpected Kona GDSCR retain-FF field')
    enable = required(r'static int gdsc_enable\([^)]*\)\s*\{([\s\S]*?)\n\}',
                      source).group(1)
    collapse = required(r'regmap_read\(sc->regmap, REG_OFFSET, &regval\);\s*'
                        r'regval &= ~SW_COLLAPSE_MASK;\s*'
                        r'regmap_write\(sc->regmap, REG_OFFSET, regval\);',
                        enable)
    poll = required(r'ret = poll_gdsc_status\(sc, ENABLED\);', enable)
    retain = required(r'if \(sc->retain_ff_enable && '
                      r'!\(regval & RETAIN_FF_ENABLE_MASK\)\) \{\s*'
                      r'regval \|= RETAIN_FF_ENABLE_MASK;\s*'
                      r'regmap_write\(sc->regmap, REG_OFFSET, regval\);\s*\}',
                      enable)
    if not collapse.end() < poll.start() < retain.start():
        raise ValueError('unexpected Kona GDSCR enable/retain order')
    disable = required(r'static int gdsc_disable\([^)]*\)\s*\{([\s\S]*?)\n\}',
                       source).group(1)
    required(r'regmap_read\(sc->regmap, REG_OFFSET, &regval\);\s*'
             r'regval \|= SW_COLLAPSE_MASK;\s*'
             r'regmap_write\(sc->regmap, REG_OFFSET, regval\);', disable)
    if 'RETAIN_FF_ENABLE_MASK' in disable:
        raise ValueError('unexpected Kona retain-FF disable behavior')
    parse_dt = required(r'static int gdsc_parse_dt_data\([^)]*\)\s*'
                        r'\{([\s\S]*?)\n\}', source).group(1)
    required(r'sc->retain_ff_enable = of_property_read_bool\(dev->of_node,\s*'
             r'"qcom,retain-regs"\);', parse_dt)
    return retain_bit, source.count('\n', 0, macro.start()) + 1


def gdsc_retain_domains(dts_source, gdscs):
    """Bind qcom,retain-regs to every existing GCC GDSCR in the pinned DT."""
    by_name = {d['name']: d for d in gdscs}
    seen, bound, excluded = set(), [], []
    pattern = r'(\w+):\s*qcom,gdsc@([0-9a-f]+)\s*\{([^}]+)\}'
    for match in re.finditer(pattern, dts_source):
        name, address, body = match.groups()
        address = int(address, 16)
        if name not in by_name:
            if 0x100000 <= address < 0x200000:
                raise ValueError('unbound GCC regulator in pinned DT: ' + name)
            continue
        domain = by_name[name]
        expected = 0x100000 + domain['reg']
        reg = required(r'\breg\s*=\s*<(0x[0-9a-f]+)\s+(0x[0-9a-f]+)>;',
                       body)
        required(r'\bcompatible\s*=\s*"qcom,gdsc";', body)
        regulator = required(r'\bregulator-name\s*=\s*"([^"]+)";', body)
        if (name in seen or address != expected or
                (int(reg.group(1), 16), int(reg.group(2), 16)) != (expected, 4) or
                regulator.group(1) != name):
            raise ValueError('GCC regulator binding changed: ' + name)
        seen.add(name)
        record = dict(name=name, power_domain_id=domain['id'],
                      register_offset=domain['reg'], physical_address=address,
                      size=4, dts_line=dts_source.count('\n', 0, match.start()) + 1)
        if re.search(r'\bqcom,retain-regs\s*;', body):
            bound.append(record)
        else:
            excluded.append(dict(**record, reason='qcom,retain-regs absent'))
    absent = sorted(set(by_name) - seen)
    if absent != ['ufs_card_gdsc'] or {d['power_domain_id'] for d in bound} != {
            0, 1, 2, 4, 5, 6}:
        raise ValueError('unexpected pinned GCC retain-regs domain category')
    if {d['power_domain_id'] for d in excluded} != {7, 8, 9, 10}:
        raise ValueError('unexpected GCC domains without retain-regs')
    for name in absent:
        domain = by_name[name]
        excluded.append(dict(name=name, power_domain_id=domain['id'],
                             register_offset=domain['reg'],
                             reason='regulator absent from pinned DT'))
    return dict(registers=sorted(bound, key=lambda d: d['power_domain_id']),
                excluded=sorted(excluded, key=lambda d: d['power_domain_id']))


def ufs_cbcr_contract(vendor_source, branch_source, ufs_source, dts_source, clocks):
    """Bound the UFS request fields to registered, source-described CBCRs."""
    fields = {}
    for name, set_flag, clear_flag, expected_bit in (
            ('periph_off', 'PERIPH_OFF_SET', 'PERIPH_OFF_CLEAR', 12),
            ('retain_periph', 'RETAIN_PERIPH', 'NORETAIN_PERIPH', 13),
            ('retain_mem', 'RETAIN_MEM', 'NORETAIN_MEM', 14)):
        set_bit = int(required(r'case CLKFLAG_' + set_flag +
                              r':\s*cbcr_val = cbcr_mask = BIT\((\d+)\);',
                              branch_source).group(1))
        clear_bit = int(required(r'case CLKFLAG_' + clear_flag +
                                r':\s*cbcr_mask = BIT\((\d+)\);',
                                branch_source).group(1))
        if set_bit != expected_bit or clear_bit != expected_bit:
            raise ValueError('unexpected UFS CBCR flag field')
        fields[name] = expected_bit
    for ops_name in ('clk_branch2_ops', 'clk_branch2_hw_ctl_ops'):
        ops = required(r'const struct clk_ops ' + ops_name +
                       r' = \{([\s\S]*?)\n\};', branch_source).group(1)
        required(r'\.set_flags\s*=\s*clk_branch_set_flags\b', ops)
    callback = required(r'static int clk_branch_set_flags\([^)]*\)\s*'
                        r'\{([\s\S]*?)\n\}', branch_source).group(1)
    required(r'return clk_cbcr_set_flags\(br->clkr.regmap, br->halt_reg, flags\);',
             callback)
    request = required(r'static void ufs_qcom_force_mem_config\([^)]*\)\s*'
                       r'\{([\s\S]*?)\n\}', ufs_source)
    required(r'list_for_each_entry\(clki, &hba->clk_list_head, list\)', request.group(1))
    required(r'if \(!strcmp\(clki->name, "core_clk_ice"\) \|\|\s*'
             r'!strcmp\(clki->name, "core_clk_ice_hw_ctl"\)\)\s*'
             r'clk_set_flags\(clki->clk, CLKFLAG_RETAIN_MEM\);\s*else\s*'
             r'clk_set_flags\(clki->clk, CLKFLAG_NORETAIN_MEM\);\s*'
             r'clk_set_flags\(clki->clk, CLKFLAG_NORETAIN_PERIPH\);\s*'
             r'clk_set_flags\(clki->clk, CLKFLAG_PERIPH_OFF_CLEAR\);',
             request.group(1))
    notify = required(r'static int ufs_qcom_hce_enable_notify\([^)]*\)\s*'
                      r'\{([\s\S]*?)\n\}', ufs_source).group(1)
    required(r'case PRE_CHANGE:\s*ufs_qcom_force_mem_config\(hba\);', notify)
    by_name = {d['name']: d for d in clocks}
    branches = []
    for name, body, line in definitions(vendor_source, 'clk_branch'):
        if not re.fullmatch(r'gcc_(?:aggre_)?ufs_\w+', name):
            continue
        ops = required(r'\.ops\s*=\s*&(\w+)', body).group(1)
        if ops not in ('clk_branch2_ops', 'clk_branch2_hw_ctl_ops'):
            raise ValueError('unsupported UFS branch operation')
        reg, enable = number(body, 'halt_reg'), number(body, 'enable_reg')
        mask = bit(body, 'enable_mask')
        canonical = name.replace('_hw_ctl_clk', '_clk')
        desc = by_name[canonical]
        if (reg, enable) != (desc['reg'], desc['enable_reg']):
            raise ValueError('UFS CBCR register differs across pinned sources')
        if name == canonical:
            if mask != desc['enable_mask'] or ops != 'clk_branch2_ops':
                raise ValueError('UFS software gate differs across sources')
        elif (mask, desc['hwcg_reg'], desc['hwcg_mask'], ops) != (
                2, reg, 2, 'clk_branch2_hw_ctl_ops'):
            raise ValueError('UFS HW_CTL alias differs across sources')
        branches.append(dict(name=name, model_clock_id=desc['id'],
                             register_offset=reg, enable_mask=mask,
                             ops=ops, source_line=line))
    offsets = sorted({d['register_offset'] for d in branches})
    if len(branches) != 29 or len(offsets) != 19:
        raise ValueError('unexpected UFS CBCR class size')
    node = required(r'ufshc_mem:\s*ufshc@1d84000\s*\{([\s\S]*?)\n\t\};',
                    dts_source).group(1)
    names = re.findall(r'"(\w+)"', required(r'clock-names\s*=\s*([^;]+);',
                                          node).group(1))
    bindings = re.findall(r'<&(\w+)\s+(\w+)>',
                          required(r'\bclocks\s*=\s*([^;]+);', node).group(1))
    expected = [
        ('core_clk', 'clock_gcc', 'GCC_UFS_PHY_AXI_CLK'),
        ('bus_aggr_clk', 'clock_gcc', 'GCC_AGGRE_UFS_PHY_AXI_CLK'),
        ('iface_clk', 'clock_gcc', 'GCC_UFS_PHY_AHB_CLK'),
        ('core_clk_unipro', 'clock_gcc', 'GCC_UFS_PHY_UNIPRO_CORE_CLK'),
        ('core_clk_ice', 'clock_gcc', 'GCC_UFS_PHY_ICE_CORE_CLK'),
        ('ref_clk', 'clock_rpmh', 'RPMH_CXO_CLK'),
        ('tx_lane0_sync_clk', 'clock_gcc', 'GCC_UFS_PHY_TX_SYMBOL_0_CLK'),
        ('rx_lane0_sync_clk', 'clock_gcc', 'GCC_UFS_PHY_RX_SYMBOL_0_CLK'),
        ('rx_lane1_sync_clk', 'clock_gcc', 'GCC_UFS_PHY_RX_SYMBOL_1_CLK')]
    if [(n, *b) for n, b in zip(names, bindings)] != expected or len(names) != len(bindings):
        raise ValueError('unexpected Kona UFS HBA clock consumer list')
    consumers = []
    for name, provider, binding in expected:
        row = dict(name=name, provider=provider, binding=binding)
        if provider == 'clock_gcc':
            desc = by_name[binding.lower()]
            if desc['reg'] not in offsets:
                raise ValueError('UFS HBA consumer lacks a bound CBCR')
            row.update(register_offset=desc['reg'],
                       model_clock_id=desc['id'],
                       requested_flag_value=(1 << 14) if name == 'core_clk_ice' else 0)
        else:
            row['scope'] = 'RPMh reference clock; no GCC CBCR is added'
        consumers.append(row)
    return dict(field_bits=fields,
                write_mask=sum(1 << bit for bit in fields.values()),
                branches=branches, register_offsets=offsets,
                consumer_function='ufs_qcom_force_mem_config',
                consumer_source_line=ufs_source.count('\n', 0, request.start()) + 1,
                consumers=consumers)



def registered_cbcr_contract(vendor_source, branch_source, clocks,
                             field_bits, usb_source, usb_dts_source):
    """Expose flags only for registered branches with an explicit modeled CBCR."""
    ops = {}
    for name, body in re.findall(r'const struct clk_ops (\w+) = \{([\s\S]*?)\n\};',
                                 branch_source):
        match = re.search(r'\.set_flags\s*=\s*(\w+)', body)
        ops[name] = match.group(1) if match else None
    registered = required(r'static struct clk_regmap \*gcc_kona_clocks\[\] = '
                          r'\{([\s\S]*?)\n\};', vendor_source).group(1)
    bindings = {name: symbol for symbol, name in re.findall(
        r'\[(\w+)\]\s*=\s*&(\w+)\.clkr', registered)}
    by_name = {d['name']: d for d in clocks}
    branches, excluded, registers = [], [], {}
    for name, body, line in definitions(vendor_source, 'clk_branch'):
        op = required(r'\.ops\s*=\s*&(\w+)', body).group(1)
        row = dict(name=name, ops=op, source_line=line)
        canonical = name.replace('_hw_ctl_clk', '_clk')
        if name not in bindings:
            excluded.append(dict(**row, reason='not-registered'))
            continue
        row['binding'] = bindings[name]
        if ops.get(op) != 'clk_branch_set_flags':
            excluded.append(dict(**row, reason='no-supported-set-flags-callback'))
            continue
        if canonical not in by_name or by_name[canonical]['kind'] != 'BRANCH':
            excluded.append(dict(**row, reason='no-modeled-branch'))
            continue
        halt = number(body, 'halt_reg', 0xffffffff)
        if halt == 0xffffffff:
            # Four GPLL source gates deliberately omit halt_reg. C's zero
            # initializer is not evidence that PLL MODE is their CBCR.
            excluded.append(dict(**row, reason='no-explicit-cbcr'))
            continue
        desc = by_name[canonical]
        enable, enable_mask = number(body, 'enable_reg'), bit(body, 'enable_mask')
        probe_only = desc['reg'] == 0xffffffff
        if enable != desc['enable_reg'] or (
                desc['reg'] != halt and not (probe_only and halt == enable)):
            raise ValueError('registered CBCR differs from modeled register owner: ' + name)
        if canonical == name:
            if enable_mask != desc['enable_mask']:
                raise ValueError('registered branch enable mask differs: ' + name)
        elif (enable_mask, desc['hwcg_reg'], desc['hwcg_mask']) != (2, halt, 2):
            raise ValueError('registered HW_CTL alias differs: ' + name)
        row.update(register_offset=halt, enable_register=enable,
                   enable_mask=enable_mask, model_clock_id=desc['id'],
                   model_clock_name=canonical, probe_only=probe_only)
        branches.append(row)
        facts = dict(offset=halt, model_clock_id=desc['id'],
                     model_clock_name=canonical, enable_register=desc['enable_reg'],
                     enable_mask=desc['enable_mask'], hwcg_register=desc['hwcg_reg'],
                     hwcg_mask=desc['hwcg_mask'], modeled_halt_status=not probe_only)
        if halt in registers and registers[halt] != facts:
            raise ValueError('CBCR aliases disagree about modeled ownership')
        registers[halt] = facts
    if len(branches) != 151 or len(registers) != 141 or len(excluded) != 4:
        raise ValueError('unexpected registered CBCR class size')
    if {d['name'] for d in excluded} != {
            'gcc_gpu_gpll0_clk_src', 'gcc_gpu_gpll0_div_clk_src',
            'gcc_npu_gpll0_clk_src', 'gcc_npu_gpll0_div_clk_src'} or any(
                d['reason'] != 'no-explicit-cbcr' for d in excluded):
        raise ValueError('unexpected unsupported branch set')
    for action in ('RETAIN_MEM', 'RETAIN_PERIPH', 'NORETAIN_MEM', 'NORETAIN_PERIPH'):
        required(r'clk_set_flags\(mdwc->core_clk, CLKFLAG_' + action + r'\);',
                 usb_source)
    resume = required(r'static int dwc3_msm_resume\([^)]*\)\s*'
                      r'\{([\s\S]*?)\n\}', usb_source)
    required(r'clk_set_flags\(mdwc->core_clk, CLKFLAG_RETAIN_MEM\);\s*'
             r'clk_set_flags\(mdwc->core_clk, CLKFLAG_RETAIN_PERIPH\);',
             resume.group(1))
    usb = []
    for index, suffix, node_address, cbcr in (
            (0, 'PRIM', 'a600000', 0xf010),
            (1, 'SEC', 'a800000', 0x10010)):
        node = required(r'usb' + str(index) + r':\s*ssusb@' + node_address +
                        r'\s*\{([\s\S]*?)\n\t\};', usb_dts_source).group(1)
        names = re.findall(r'"(\w+)"',
                           required(r'clock-names\s*=\s*([^;]+);', node).group(1))
        refs = re.findall(r'<&(\w+)\s+(\w+)>',
                          required(r'\bclocks\s*=\s*([^;]+);', node).group(1))
        if names != ['core_clk', 'iface_clk', 'bus_aggr_clk', 'utmi_clk',
                     'sleep_clk', 'xo'] or len(refs) != len(names):
            raise ValueError('unexpected USB wrapper clock list')
        ref = refs[names.index('core_clk')]
        expected = 'GCC_USB30_' + suffix + '_MASTER_CLK'
        if ref != ('clock_gcc', expected):
            raise ValueError('USB core clock does not bind the pinned branch')
        name = expected.lower()
        if by_name[name]['reg'] != cbcr or cbcr not in registers:
            raise ValueError('USB flag consumer has no modeled CBCR')
        usb.append(dict(instance=index, name='core_clk', binding=expected,
                        register_offset=cbcr,
                        resume_set_mask=(1 << 13) | (1 << 14),
                        suspend_clear_mask=(1 << 13) | (1 << 14),
                        suspend_condition='not in host mode and no active VBUS'))
    return dict(field_bits=field_bits,
                write_mask=sum(1 << bit for bit in field_bits.values()),
                registered_branch_count=155, supported_branch_count=151,
                register_count=141, ops_callbacks=ops,
                branches=branches, registers=[registers[r] for r in sorted(registers)],
                excluded=excluded, usb_consumers=usb,
                usb_resume_source_line=usb_source.count('\n', 0, resume.start()) + 1)



def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('linux', type=Path)
    ap.add_argument('--vendor-gcc', type=Path, required=True,
                    help='Exact pinned official OnePlus gcc-kona.c input')
    ap.add_argument('--vendor-branch', type=Path, required=True,
                    help='Exact pinned official OnePlus clk-branch.c input')
    ap.add_argument('--vendor-gdsc', type=Path, required=True,
                    help='Exact pinned official OnePlus gdsc-regulator.c input')
    ap.add_argument('--vendor-ufs', type=Path, required=True,
                    help='Exact pinned Lenovo UFS consumer')
    ap.add_argument('--vendor-dts', type=Path, required=True,
                    help='Exact pinned Lenovo Kona device tree')
    ap.add_argument('--vendor-usb', type=Path, required=True,
                    help='Exact pinned Lenovo USB flag consumer')
    ap.add_argument('--vendor-usb-dts', type=Path, required=True,
                    help='Exact pinned Lenovo Kona USB device tree')
    ap.add_argument('--output-root', type=Path, default=Path(__file__).resolve().parents[2])
    args = ap.parse_args()
    driver = args.linux / 'drivers/clk/qcom/gcc-sm8250.c'
    binding = args.linux / 'include/dt-bindings/clock/qcom,gcc-sm8250.h'
    source, header = driver.read_text(), binding.read_text()
    vendor_bytes = args.vendor_gcc.read_bytes()
    if hashlib.sha256(vendor_bytes).hexdigest() != VENDOR_SHA256:
        raise ValueError('gcc-kona.c differs from the pinned official OnePlus source')
    vendor_source = vendor_bytes.decode('utf-8')
    branch_bytes = args.vendor_branch.read_bytes()
    if hashlib.sha256(branch_bytes).hexdigest() != VENDOR_BRANCH_SHA256:
        raise ValueError('clk-branch.c differs from the pinned official OnePlus source')
    branch_source = branch_bytes.decode('utf-8')
    gdsc_bytes = args.vendor_gdsc.read_bytes()
    if hashlib.sha256(gdsc_bytes).hexdigest() != VENDOR_GDSC_SHA256:
        raise ValueError('gdsc-regulator.c differs from the pinned official OnePlus source')
    gdsc_source = gdsc_bytes.decode('utf-8')
    ufs_bytes, dts_bytes = args.vendor_ufs.read_bytes(), args.vendor_dts.read_bytes()
    if hashlib.sha256(ufs_bytes).hexdigest() != LENOVO_UFS_SHA256:
        raise ValueError('ufs-qcom.c differs from the pinned Lenovo source')
    if hashlib.sha256(dts_bytes).hexdigest() != LENOVO_DTS_SHA256:
        raise ValueError('kona.dtsi differs from the pinned Lenovo source')
    ufs_source, dts_source = ufs_bytes.decode('utf-8'), dts_bytes.decode('utf-8')
    usb_bytes = args.vendor_usb.read_bytes()
    usb_dts_bytes = args.vendor_usb_dts.read_bytes()
    if hashlib.sha256(usb_bytes).hexdigest() != LENOVO_USB_SHA256:
        raise ValueError('dwc3-msm.c differs from the pinned Lenovo source')
    if hashlib.sha256(usb_dts_bytes).hexdigest() != LENOVO_USB_DTS_SHA256:
        raise ValueError('kona-usb.dtsi differs from the pinned Lenovo source')
    usb_source, usb_dts_source = usb_bytes.decode('utf-8'), usb_dts_bytes.decode('utf-8')
    hashes = {str(p.relative_to(args.linux)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (driver, binding)}
    # These checks prevent a changed driver from silently producing partial data.
    if hashes['drivers/clk/qcom/gcc-sm8250.c'] != 'b3b3865de3a297f906d5562a720d8d304538cef3c8d3703dee026cfd6dba06c8':
        raise ValueError('gcc-sm8250.c differs from the audited Linux 6.12.114 source')
    if hashes['include/dt-bindings/clock/qcom,gcc-sm8250.h'] != '34682c01e5b21bb13db125afa3504c73606c294c23cfb3a96f6ea52cdffd2ff7':
        raise ValueError('binding differs from the audited Linux 6.12.114 source')
    retain_ff_bit, retain_ff_line = gdsc_retain_field(gdsc_source)
    ids = {name: int(value) for name, value in re.findall(r'^#define\s+(\w+)\s+(\d+)\s*$', header, re.M)}
    clock_array = required(r'static struct clk_regmap \*gcc_sm8250_clocks\[\] = \{([\s\S]*?)\n\};', source).group(1)
    clock_ids = {name: ids[symbol] for symbol, name in re.findall(r'\[(\w+)\]\s*=\s*&(\w+)\.clkr', clock_array)}
    parent_maps = {}
    for name, body, _ in definitions(source, 'parent_map'):
        parent_maps[name] = {int(sel): SYMBOLS[parent]
                            for parent, sel in re.findall(r'\{\s*(P_\w+),\s*(\d+)\s*\}', body)}
    clocks = []
    def common(name, body, line, kind):
        parent = re.search(r'&(\w+)\.clkr\.hw', body)
        return dict(id=clock_ids[name], name=name, kind=kind, line=line,
                    reg=0, enable_reg=0, enable_mask=0, parent=clock_ids[parent.group(1)] if parent else -4,
                    mnd_width=0, hid_width=0, hwcg_reg=0, hwcg_mask=0,
                    parent_map=[parent_maps['gcc_parent_map_3'].get(i, -127) for i in range(8)],
                    external=-1)
    for typ, kind in [('clk_alpha_pll', 'PLL'), ('clk_alpha_pll_postdiv', 'POSTDIV'),
                      ('clk_rcg2', 'RCG'), ('clk_regmap_div', 'DIV'), ('clk_branch', 'BRANCH')]:
        for name, body, line in definitions(source, typ):
            d = common(name, body, line, kind)
            if kind == 'PLL':
                d.update(reg=number(body, 'offset'), enable_reg=number(body, 'enable_reg'),
                         enable_mask=bit(body, 'enable_mask'), parent=-1)
            elif kind == 'POSTDIV':
                d.update(reg=number(body, 'offset') + 0xc, hid_width=number(body, 'width'),
                         mnd_width=number(body, 'post_div_shift'))
            elif kind == 'RCG':
                mapname = required(r'\.parent_map\s*=\s*(\w+)', body).group(1)
                d.update(reg=number(body, 'cmd_rcgr'), mnd_width=number(body, 'mnd_width'),
                         hid_width=number(body, 'hid_width'),
                         parent_map=[parent_maps[mapname].get(i, -127) for i in range(8)])
                d['frequency_table'] = required(r'\.freq_tbl\s*=\s*(\w+)', body).group(1)
            elif kind == 'DIV':
                d.update(reg=number(body, 'reg'), mnd_width=number(body, 'shift'), hid_width=number(body, 'width'))
            else:
                d.update(reg=number(body, 'halt_reg', 0xffffffff), enable_reg=number(body, 'enable_reg'),
                         enable_mask=bit(body, 'enable_mask'), hwcg_reg=number(body, 'hwcg_reg', 0),
                         hwcg_mask=1 << number(body, 'hwcg_bit', 0) if '.hwcg_reg' in body else 0)
                d['halt_check'] = required(r'\.halt_check\s*=\s*(\w+)', body).group(1)
                if required(r'\.ops\s*=\s*&(\w+)', body).group(1) != 'clk_branch2_ops':
                    raise ValueError('unsupported branch operation')
            clocks.append(d)
    if len(clocks) != 192:
        raise ValueError('expected 192 explicit clock descriptions')
    # These six CBCRs are deliberately enabled in gcc_sm8250_probe(), without
    # corresponding clk_branch declarations. Keep that provenance explicit.
    for symbol, reg in [('GCC_VIDEO_AHB_CLK', 0xb004), ('GCC_CAMERA_AHB_CLK', 0xb008),
                        ('GCC_DISP_AHB_CLK', 0xb00c), ('GCC_CPUSS_DVM_BUS_CLK', 0x4818c),
                        ('GCC_GPU_CFG_AHB_CLK', 0x71004), ('GCC_SYS_NOC_CPUSS_AHB_CLK', 0x52000)]:
        name = symbol.lower()
        pos = required(r'qcom_branch_set_clk_en\(regmap, 0x0*' + format(reg, 'x') + r'\)', source).start()
        clocks.append(dict(id=ids[symbol], name=name, kind='BRANCH', line=source.count('\n', 0, pos) + 1,
                           reg=0xffffffff, enable_reg=reg, enable_mask=1, parent=-4, mnd_width=0, hid_width=0,
                           hwcg_reg=0, hwcg_mask=0, parent_map=[-127]*8, external=-1,
                           halt_check='probe-only CBCR'))
    # Mainline only sets this critical vote during probe. Its official Kona
    # declaration supplies the separate CBCR and the existing CPUSS parent.
    # Apply the supplement before external-parent numbering; VMState v2 rejects
    # the old 84-entry external array and its synthetic parent interpretation.
    vendor = {name: (body, line)
              for name, body, line in definitions(vendor_source, 'clk_branch')}
    # The actual camera GDSCs call clk_set_flags on this branch. Keep
    # retention request storage separate from its unknown external clock.
    camera_body, camera_line = vendor['gcc_camera_ahb_clk']
    camera_facts = (number(camera_body, 'halt_reg'),
                    number(camera_body, 'enable_reg'),
                    bit(camera_body, 'enable_mask'),
                    required(r'\.ops\s*=\s*&(\w+)', camera_body).group(1))
    if camera_facts != (0xb008, 0xb008, 1, 'clk_branch2_ops'):
        raise ValueError('unexpected Kona camera AHB branch description')
    display_body, display_line = vendor['gcc_disp_ahb_clk']
    display_facts = (number(display_body, 'halt_reg'),
                     number(display_body, 'enable_reg'),
                     bit(display_body, 'enable_mask'),
                     required(r'\.ops\s*=\s*&(\w+)', display_body).group(1))
    if display_facts != (0xb00c, 0xb00c, 1, 'clk_branch2_ops'):
        raise ValueError('unexpected Kona display AHB branch description')
    npu_body, npu_line = vendor['gcc_npu_cfg_ahb_clk']
    npu_facts = (number(npu_body, 'halt_reg'),
                 number(npu_body, 'enable_reg'),
                 bit(npu_body, 'enable_mask'),
                 required(r'\.ops\s*=\s*&(\w+)', npu_body).group(1))
    if npu_facts != (0x4d004, 0x4d004, 1, 'clk_branch2_ops'):
        raise ValueError('unexpected Kona NPU configuration AHB description')
    video_body, video_line = vendor['gcc_video_ahb_clk']
    video_facts = (number(video_body, 'halt_reg'),
                   number(video_body, 'enable_reg'),
                   bit(video_body, 'enable_mask'),
                   required(r'\.ops\s*=\s*&(\w+)', video_body).group(1))
    if video_facts != (0xb004, 0xb004, 1, 'clk_branch2_ops'):
        raise ValueError('unexpected Kona video AHB branch description')
    branch_ops = required(r'const struct clk_ops clk_branch2_ops = \{([\s\S]*?)\n\};',
                          branch_source).group(1)
    required(r'\.set_flags\s*=\s*clk_branch_set_flags\b', branch_ops)
    set_flags = required(r'static int clk_branch_set_flags\([^)]*\)\s*\{([\s\S]*?)\n\}',
                          branch_source).group(1)
    required(r'return clk_cbcr_set_flags\(br->clkr.regmap, br->halt_reg, flags\);',
             set_flags)
    retention_fields = {}
    for name, expected_bit in [('PERIPH', 13), ('MEM', 14)]:
        pattern = (r'case CLKFLAG_RETAIN_' + name +
                   r':\s*cbcr_val = cbcr_mask = BIT\((\d+)\);\s*break;')
        field = int(required(pattern, branch_source).group(1))
        clear = int(required(r'case CLKFLAG_NORETAIN_' + name +
                             r':\s*cbcr_mask = BIT\((\d+)\);\s*break;',
                             branch_source).group(1))
        if field != clear or field != expected_bit:
            raise ValueError('unexpected Kona CBCR retention field')
        retention_fields['retain_' + name.lower()] = field
    retention_mask = sum(1 << value for value in retention_fields.values())
    name = 'gcc_sys_noc_cpuss_ahb_clk'
    body, vendor_line = vendor[name]
    parent_name = required(
        r'\.parent_names\s*=\s*\(const char \*\[\]\)\{\s*"(\w+)"\s*,?\s*\}',
        body).group(1)
    halt_check = required(r'\.halt_check\s*=\s*(\w+)', body).group(1)
    facts = (number(body, 'halt_reg'), number(body, 'enable_reg'),
             bit(body, 'enable_mask'), parent_name, halt_check)
    if facts != (0x48198, 0x52000, 1,
                 'gcc_cpuss_ahb_postdiv_clk_src', 'BRANCH_HALT_VOTED'):
        raise ValueError('unexpected Kona SYS_NOC/CPUSS branch description')
    if required(r'\.ops\s*=\s*&(\w+)', body).group(1) != 'clk_branch2_ops':
        raise ValueError('unsupported Kona SYS_NOC/CPUSS branch operation')
    desc = next(d for d in clocks if d['name'] == name)
    if (desc['reg'], desc['enable_reg'], desc['enable_mask']) != (
            0xffffffff, facts[1], facts[2]):
        raise ValueError('mainline probe vote and Kona branch disagree')
    probe_line = desc['line']
    desc.update(reg=facts[0], parent=clock_ids[parent_name],
                halt_check=halt_check, line=vendor_line,
                source='oneplus-kona', upstream_probe_line=probe_line)
    clocks.sort(key=lambda d: d['id'])
    ext = 0
    for d in clocks:
        if d['kind'] == 'BRANCH' and d['parent'] == -4:
            d['external'] = ext
            ext += 1
    if ext != 83 or len({d['id'] for d in clocks}) != 198:
        raise ValueError('unexpected external clock or duplicate binding')
    # Upstream leaves binding slots 189/195 empty and directly exposes the
    # two PHY pipe inputs. Retain those input slots/names, but route each
    # branch through its officially described Kona selector.
    muxes = {name: (body, line)
             for name, body, line in definitions(vendor_source, 'clk_regmap_mux')}
    vendor_maps = {name: body
                   for name, body, _ in definitions(vendor_source, 'parent_map')}
    for suffix, selector_reg, map_name, input_symbol, input_name in [
            ('prim', 0xf060, 'gcc_parent_map_6',
             'P_USB3_PHY_WRAPPER_GCC_USB30_PIPE_CLK',
             'usb3_phy_wrapper_gcc_usb30_pipe_clk'),
            ('sec', 0x10060, 'gcc_parent_map_7',
             'P_USB3_UNI_PHY_SEC_GCC_USB30_PIPE_CLK',
             'usb3_uni_phy_sec_gcc_usb30_pipe_clk')]:
        branch_name = 'gcc_usb3_' + suffix + '_phy_pipe_clk'
        mux_name = branch_name + '_src'
        mux_body, mux_line = muxes[mux_name]
        names_name = 'gcc_parent_names_' + ('6' if suffix == 'prim' else '7')
        mux_facts = (number(mux_body, 'reg'), number(mux_body, 'shift'),
                     number(mux_body, 'width'),
                     required(r'\.parent_map\s*=\s*(\w+)', mux_body).group(1),
                     required(r'\.parent_names\s*=\s*(\w+)', mux_body).group(1),
                     number(mux_body, 'num_parents'),
                     required(r'\.ops\s*=\s*&(\w+)', mux_body).group(1))
        if mux_facts != (selector_reg, 0, 2, map_name, names_name, 3,
                         'clk_regmap_mux_closest_ops'):
            raise ValueError('unexpected Kona USB pipe mux description')
        source_map = re.findall(r'\{\s*(P_\w+),\s*(\d+)\s*\}',
                                vendor_maps[map_name])
        if source_map != [(input_symbol, '0'), ('P_CORE_BI_PLL_TEST_SE', '1'),
                          ('P_BI_TCXO', '2')]:
            raise ValueError('unexpected Kona USB pipe selector map')
        names_body = required(
            r'static const char \* const ' + names_name +
            r'\[\] = \{([\s\S]*?)\n\};', vendor_source).group(1)
        parent_names = re.findall(r'"([^"]+)"', names_body)
        if parent_names != [input_name, 'core_bi_pll_test_se', 'bi_tcxo']:
            raise ValueError('unexpected Kona USB pipe parent names')
        branch = next(d for d in clocks if d['name'] == branch_name)
        branch_body, branch_line = vendor[branch_name]
        vendor_parent = required(
            r'\.parent_names\s*=\s*\(const char \*\[\]\)\{\s*"(\w+)"\s*,?\s*\}',
            branch_body).group(1)
        if (number(branch_body, 'halt_reg'), number(branch_body, 'enable_reg'),
                bit(branch_body, 'enable_mask'), vendor_parent,
                required(r'\.halt_check\s*=\s*(\w+)', branch_body).group(1)) != (
                    branch['reg'], branch['enable_reg'], branch['enable_mask'],
                    mux_name, 'BRANCH_HALT_DELAY'):
            raise ValueError('mainline and Kona USB pipe branch disagree')
        if branch['external'] < 0 or branch['parent'] != -4:
            raise ValueError('USB pipe external input layout changed')
        mux_id = ids[mux_name.upper()]
        upstream_line = branch['line']
        branch.update(parent=mux_id, line=branch_line, source='oneplus-kona',
                      upstream_line=upstream_line,
                      external_parent_role='USB PHY input feeding the mux',
                      external_parent_name=input_name)
        clocks.append(dict(
            id=mux_id, name=mux_name, kind='MUX', line=mux_line,
            reg=selector_reg, enable_reg=0, enable_mask=0, parent=-4,
            mnd_width=0, hid_width=2, hwcg_reg=0, hwcg_mask=0,
            parent_map=[-4, -5, -1, -127, -127, -127, -127, -127],
            external=branch['external'], source='oneplus-kona',
            parent_names=parent_names,
            external_input_clock=branch_name + '_parent'))
    clocks.sort(key=lambda d: d['id'])
    if len(clocks) != 200 or len({d['id'] for d in clocks}) != 200:
        raise ValueError('expected all 200 clocks after Kona mux supplement')
    # A CCF branch with no declared parent has a gate-state contract even
    # when its fabric rate is unavailable. Derive this category from the
    # pinned vendor declarations, never from an inferred missing QEMU wire.
    parentless = []
    for d in clocks:
        if d['kind'] != 'BRANCH':
            continue
        body, line = vendor[d['name']]
        if re.search(r'\.(?:parent_names|parent_hws|parent_data|num_parents)\b', body):
            continue
        if (number(body, 'enable_reg'), bit(body, 'enable_mask')) != (
                d['enable_reg'], d['enable_mask']):
            raise ValueError('parentless branch control differs: ' + d['name'])
        d['parentless_gate'] = True
        d['parentless_source_line'] = line
        parentless.append(d)
    if len(parentless) != 81:
        raise ValueError('unexpected pinned parentless branch category')
    resets = []
    body = required(r'static const struct qcom_reset_map gcc_sm8250_resets\[\] = \{([\s\S]*?)\n\};', source).group(1)
    for name, reg, more in re.findall(r'\[(\w+)\]\s*=\s*\{\s*(0x[0-9a-f]+)([^}]*)\}', body):
        resets.append(dict(id=ids[name], name=name, reg=int(reg, 16), mask=1 << number(more, 'bit', 0)))
    gdsc_ids = {name: ids[symbol] for symbol, name in re.findall(r'\[(\w+)\]\s*=\s*&(\w+),', required(r'static struct gdsc \*gcc_sm8250_gdscs\[\] = \{([\s\S]*?)\n\};', source).group(1))}
    gdscs = [dict(id=gdsc_ids[name], name=name, reg=number(body, 'gdscr'), line=line,
                  votable='VOTABLE' in body, retention='PWRSTS_RET_ON' in body)
             for name, body, line in definitions(source, 'gdsc')]
    if len(resets) != 45 or len(gdscs) != 11:
        raise ValueError('unexpected reset/power binding count')
    ufs_phy = next(d for d in gdscs if d['name'] == 'ufs_phy_gdsc')
    if (ufs_phy['id'], ufs_phy['reg'], ufs_phy['retention']) != (4, 0x77004, False):
        raise ValueError('unexpected UFS PHY GDSC register or power states')
    retain_ff_extra = []
    for name, expected_id, expected_reg in (
            ('pcie_0_gdsc', 0, 0x6b004), ('usb30_prim_gdsc', 5, 0xf004),
            ('usb30_sec_gdsc', 6, 0x10004)):
        domain = next(d for d in gdscs if d['name'] == name)
        if (domain['id'], domain['reg'], domain['retention']) != (
                expected_id, expected_reg, True):
            raise ValueError('unexpected USB/PCIe GDSC register or power states')
        retain_ff_extra.append(domain)
    retain_domains = gdsc_retain_domains(dts_source, gdscs)
    ufs_contract = ufs_cbcr_contract(vendor_source, branch_source,
                                    ufs_source, dts_source, clocks)
    cbcr_contract = registered_cbcr_contract(
        vendor_source, branch_source, clocks, ufs_contract['field_bits'],
        usb_source, usb_dts_source)
    # Known addresses and write/RO masks: no catch-all MMIO backing store.
    regs = {}
    def add(reg, rw=0, ro=0):
        d = regs.setdefault(reg, [0, 0])
        d[0] |= rw
        d[1] |= ro
    for d in clocks:
        r = d['reg']; kind = d['kind']
        if kind == 'PLL':
            add(r, 0x01ffff87, 0xf0000000)
            for off in (4, 8, 0x40): add(r + off, 0xffff)
            add(r + 0xc, 0xf07)
            for off in (0x10, 0x14, 0x18, 0x1c, 0x20, 0x24, 0x28, 0x2c): add(r + off)
            add(r + 0x30, ro=1 << 27)
            add(r + 0x38, 1)
            add(d['enable_reg'], d['enable_mask'])
        elif kind == 'RCG':
            add(r, 3, 0x800000f0)
            add(r + 4, 0x103700 | ((1 << d['hid_width']) - 1))
            if d['mnd_width']:
                for off in (8, 12, 16): add(r + off, (1 << d['mnd_width']) - 1)
            if 'qupv3' in d['name']: add(r + 0x14)
        elif kind == 'DIV':
            # Linux declares these read-only. POR is a model default divide1.
            add(r, ro=((1 << d['hid_width']) - 1) << d['mnd_width'])
        elif kind == 'MUX':
            add(r, ((1 << d['hid_width']) - 1) << d['mnd_width'])
        elif kind == 'BRANCH':
            if r != 0xffffffff: add(r, ro=0xf0000000)
            add(d['enable_reg'], d['enable_mask'])
            if d['hwcg_reg']: add(d['hwcg_reg'], d['hwcg_mask'])
    add(camera_facts[0], retention_mask)
    add(display_facts[0], retention_mask)
    add(npu_facts[0], retention_mask)
    add(video_facts[0], retention_mask)
    for facts in cbcr_contract['registers']:
        if facts['offset'] not in regs:
            raise ValueError('CBCR flags must not create a new address')
        add(facts['offset'], cbcr_contract['write_mask'])
    for d in resets: add(d['reg'], d['mask'])
    for d in gdscs: add(d['reg'], 0xfff007, 0x80000000)
    # Complete the source-declared class; do not infer retention for TBU/card
    # domains without this DT property. Power-state transitions stay unchanged.
    for domain in retain_domains['registers']:
        add(domain['register_offset'], 1 << retain_ff_bit)
    add(0x4d110, 3); add(0x71028, 3)
    for reg, (rw, ro) in regs.items():
        if rw & ro: raise ValueError('overlapping rw/ro bits at ' + hex(reg))
    manifest = dict(schema=1, source_revision=PIN, source_url=PRIMARY + 'drivers/clk/qcom/gcc-sm8250.c?h=v6.12.114',
                    sha256=hashes,
                    source_supplements=[dict(name='oneplus-kona', revision=VENDOR_REVISION,
                                             path=VENDOR_PATH, url=VENDOR_URL,
                                             sha256=VENDOR_SHA256,
                                             clock_ids=[ids[symbol] for symbol in (
                                                 'GCC_SYS_NOC_CPUSS_AHB_CLK',
                                                 'GCC_USB3_PRIM_PHY_PIPE_CLK',
                                                 'GCC_USB3_PRIM_PHY_PIPE_CLK_SRC',
                                                 'GCC_USB3_SEC_PHY_PIPE_CLK',
                                                 'GCC_USB3_SEC_PHY_PIPE_CLK_SRC')]),
                                       dict(name='oneplus-kona-camera-ahb-retention',
                                            revision=VENDOR_REVISION,
                                            path=VENDOR_BRANCH_PATH, url=VENDOR_BRANCH_URL,
                                            sha256=VENDOR_BRANCH_SHA256,
                                            clock_ids=[ids['GCC_CAMERA_AHB_CLK']],
                                            register_offset=camera_facts[0],
                                            write_mask=retention_mask,
                                            field_bits=retention_fields,
                                            register_owner=dict(path=VENDOR_PATH,
                                                                sha256=VENDOR_SHA256,
                                                                line=camera_line),
                                            scope='Digital request fields only; no retained payload or clock availability is inferred'),
                                       dict(name='oneplus-kona-mdss-ahb-retention',
                                            revision=VENDOR_REVISION,
                                            path=VENDOR_BRANCH_PATH, url=VENDOR_BRANCH_URL,
                                            sha256=VENDOR_BRANCH_SHA256,
                                            clock_ids=[ids['GCC_DISP_AHB_CLK']],
                                            register_offset=display_facts[0],
                                            write_mask=retention_mask,
                                            field_bits=retention_fields,
                                            register_owner=dict(path=VENDOR_PATH,
                                                                sha256=VENDOR_SHA256,
                                                                line=display_line),
                                            scope='Digital request fields only; no retained payload or clock availability is inferred'),
                                       dict(name='oneplus-kona-npu-ahb-retention',
                                            revision=VENDOR_REVISION,
                                            path=VENDOR_BRANCH_PATH, url=VENDOR_BRANCH_URL,
                                            sha256=VENDOR_BRANCH_SHA256,
                                            clock_ids=[ids['GCC_NPU_CFG_AHB_CLK']],
                                            register_offset=npu_facts[0],
                                            write_mask=retention_mask,
                                            field_bits=retention_fields,
                                            register_owner=dict(path=VENDOR_PATH,
                                                                sha256=VENDOR_SHA256,
                                                                line=npu_line),
                                            scope='Digital request fields only; no retained payload or clock availability is inferred'),
                                       dict(name='oneplus-kona-video-ahb-retention',
                                            revision=VENDOR_REVISION,
                                            path=VENDOR_BRANCH_PATH, url=VENDOR_BRANCH_URL,
                                            sha256=VENDOR_BRANCH_SHA256,
                                            clock_ids=[ids['GCC_VIDEO_AHB_CLK']],
                                            register_offset=video_facts[0],
                                            write_mask=retention_mask,
                                            field_bits=retention_fields,
                                            register_owner=dict(path=VENDOR_PATH,
                                                                sha256=VENDOR_SHA256,
                                                                line=video_line),
                                            scope='Digital request fields only; no retained payload or clock availability is inferred'),
                                       dict(name='oneplus-kona-ufs-phy-retain-ff',
                                            revision=VENDOR_REVISION,
                                            path=VENDOR_GDSC_PATH, url=VENDOR_GDSC_URL,
                                            sha256=VENDOR_GDSC_SHA256,
                                            power_domain_ids=[ufs_phy['id']],
                                            register_offset=ufs_phy['reg'],
                                            write_mask=1 << retain_ff_bit,
                                            field_bits=dict(retain_ff=retain_ff_bit),
                                            macro_line=retain_ff_line,
                                            dt_property='qcom,retain-regs',
                                            register_owner=dict(path='drivers/clk/qcom/gcc-sm8250.c',
                                                                sha256=hashes['drivers/clk/qcom/gcc-sm8250.c'],
                                                                line=ufs_phy['line']),
                                            scope='UFS PHY digital retain request only; no retained payload or new power state. Existing XO and virtual transition conditions still apply.')] +
                    [dict(name='oneplus-kona-' + d['name'].replace('_gdsc', '').replace('_', '-') + '-retain-ff',
                          revision=VENDOR_REVISION,
                          path=VENDOR_GDSC_PATH, url=VENDOR_GDSC_URL,
                          sha256=VENDOR_GDSC_SHA256,
                          power_domain_ids=[d['id']],
                          register_offset=d['reg'],
                          write_mask=1 << retain_ff_bit,
                          field_bits=dict(retain_ff=retain_ff_bit),
                          macro_line=retain_ff_line,
                          dt_property='qcom,retain-regs',
                          register_owner=dict(path='drivers/clk/qcom/gcc-sm8250.c',
                                              sha256=hashes['drivers/clk/qcom/gcc-sm8250.c'],
                                              line=d['line']),
                          scope='USB/PCIe digital retain request only; no retained payload or new power state. Existing XO and virtual transition conditions still apply.')
                     for d in retain_ff_extra] +
                    [dict(name='lenovo-kona-retain-regs-domains',
                          revision=LENOVO_REVISION,
                          path=LENOVO_DTS_PATH,
                          url=LENOVO_URL + LENOVO_DTS_PATH,
                          sha256=LENOVO_DTS_SHA256,
                          dt_property='qcom,retain-regs',
                          write_mask=1 << retain_ff_bit,
                          field_provider=dict(path=VENDOR_GDSC_PATH,
                                              url=VENDOR_GDSC_URL,
                                              sha256=VENDOR_GDSC_SHA256,
                                              macro_line=retain_ff_line),
                          scope='All six source-declared GCC digital retain requests; no retained payload, new power state, inferred fuse, or clock availability',
                          **retain_domains),
                     dict(name='lenovo-kona-ufs-cbcr-flags',
                          revision=LENOVO_REVISION,
                          path=LENOVO_UFS_PATH,
                          url=LENOVO_URL + LENOVO_UFS_PATH,
                          sha256=LENOVO_UFS_SHA256,
                          device_tree=dict(path=LENOVO_DTS_PATH,
                                           url=LENOVO_URL + LENOVO_DTS_PATH,
                                           sha256=LENOVO_DTS_SHA256),
                          register_owner=dict(path=VENDOR_PATH, url=VENDOR_URL,
                                              sha256=VENDOR_SHA256),
                          flag_provider=dict(path=VENDOR_BRANCH_PATH,
                                             url=VENDOR_BRANCH_URL,
                                             sha256=VENDOR_BRANCH_SHA256),
                          scope='Digital request fields for all registered UFS CBCRs, including shared HW_CTL aliases; no retained RAM, new clock availability or analog power is inferred',
                          **ufs_contract),
                     dict(name='kona-registered-cbcr-flags',
                          revision=VENDOR_REVISION,
                          path=VENDOR_PATH, url=VENDOR_URL,
                          sha256=VENDOR_SHA256,
                          flag_provider=dict(path=VENDOR_BRANCH_PATH,
                                             url=VENDOR_BRANCH_URL,
                                             sha256=VENDOR_BRANCH_SHA256),
                          usb_consumer=dict(revision=LENOVO_REVISION,
                                            path=LENOVO_USB_PATH,
                                            url=LENOVO_URL + LENOVO_USB_PATH,
                                            sha256=LENOVO_USB_SHA256),
                          usb_device_tree=dict(path=LENOVO_USB_DTS_PATH,
                                               url=LENOVO_URL + LENOVO_USB_DTS_PATH,
                                               sha256=LENOVO_USB_DTS_SHA256),
                          scope='Digital request fields for each registered, modeled branch with a source-defined set_flags callback and explicit CBCR; no retained payload, rate, new register address or clock availability is inferred',
                          **cbcr_contract)],
                    clocks=clocks, resets=resets, power_domains=gdscs,
                    registers=[dict(offset=reg, write_mask=rw, status_mask=ro) for reg, (rw, ro) in sorted(regs.items())])
    (args.output_root / 'tb371fc/docs/gcc-sm8250-registers.json').write_text(json.dumps(manifest, indent=2) + '\n')
    out = ['/* SPDX-License-Identifier: GPL-2.0-only */',
           '/* Generated register facts from Linux v6.12.114 gcc-sm8250.c.',
           ' * Source copyright (c) 2018-2020, The Linux Foundation. All rights reserved.',
           ' * CPUSS, USB muxes, registered CBCR flags and GDSCR retain-FF use pinned Kona facts.',
           ' * Regenerate with tb371fc/scripts/generate_gcc_sm8250.py; see manifest.',
           ' */', 'static const GccClockDesc gcc_clocks[GCC_CLOCKS] = {']
    for d in clocks:
        pm = ', '.join(str(v) for v in d['parent_map'])
        if d.get('source') == 'oneplus-kona':
            origin = f'oneplus-kona line {d["line"]}'
            if 'upstream_probe_line' in d:
                origin += f'; upstream probe line {d["upstream_probe_line"]}'
            elif 'upstream_line' in d:
                origin += f'; upstream line {d["upstream_line"]}'
        else:
            origin = f'upstream line {d["line"]}'
        out += [f'    /* {origin} */',
                f'    [{d["id"]}] = {{ "{d["name"]}", GCC_{d["kind"]},',
                f'        0x{d["reg"]:x}, 0x{d["enable_reg"]:x}, 0x{d["enable_mask"]:x}, {d["parent"]},',
                f'        {d["mnd_width"]}, {d["hid_width"]}, 0x{d["hwcg_reg"]:x}, 0x{d["hwcg_mask"]:x},',
                f'        {{ {pm} }}, {d["external"]} }},']
    out += ['};', '/* No CCF parent declared by the pinned Kona driver. */',
            'static const bool gcc_parentless[GCC_CLOCKS] = {']
    for d in parentless:
        out.append(f'    [{d["id"]}] = true, /* {d["name"]}; Kona line {d["parentless_source_line"]} */')
    out += ['};', 'static const GccResetDesc gcc_resets[GCC_RESETS] = {']
    for d in sorted(resets, key=lambda d:d['id']):
        out.append(f'    [{d["id"]}] = {{ 0x{d["reg"]:x}, 0x{d["mask"]:x} }}, /* {d["name"]} */')
    out += ['};', 'static const GccPowerDesc gcc_power[GCC_POWER_DOMAINS] = {']
    for d in sorted(gdscs, key=lambda d:d['id']):
        out.append(f'    [{d["id"]}] = {{ 0x{d["reg"]:x} }}, /* {d["name"]} */')
    out += ['};', 'static const GccRegisterDesc gcc_registers[] = {']
    for reg, (rw, ro) in sorted(regs.items()):
        out.append(f'    {{ 0x{reg:05x}, 0x{rw:08x}, 0x{ro:08x} }},')
    out += ['};', '']
    (args.output_root / 'hw/misc/qcom-sm8250-gcc-data.inc').write_text('\n'.join(out))
    print(json.dumps({'clock_descriptors':len(clocks), 'external_parents':ext,
                      'registers':len(regs), 'resets':len(resets), 'power_domains':len(gdscs)}))

if __name__ == '__main__':
    main()
