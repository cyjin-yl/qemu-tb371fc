#!/usr/bin/env python3
"""Audit the TB371FC TLMM pin map against upstream, vendor and device inputs.

The audit is source-derived. It compares the offsets and register fields the
model implements with the pinned upstream Linux pinctrl source, the public
Lenovo TB371FC vendor pinctrl source, and the published real-device device-tree
evidence. It reads no silicon register and claims no electrical behavior.

Only model-versus-source mismatches make --check fail. Real-device device-tree
oddities are reported as notes.
"""
import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("generate_tlmm_map",
                                              HERE / "generate_tlmm_map.py")
MAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MAP)

FIELD_RE = re.compile(r"\.(\w+)\s*=\s*(-?\d+)")
GROUP_RE = re.compile(
    r"\[(\d+)\]\s*=\s*PINGROUP\((\d+),\s*(WEST|SOUTH|NORTH),([^;]*?)\),\s*\n")
FUNCTION_RE = re.compile(r'(?:FUNCTION|MSM_PIN_FUNCTION)\(\s*"?(\w+)?"?')
SDC_GROUP_RE = re.compile(
    r"\[(\d+)\]\s*=\s*SDC(?:_QDSD)?_PINGROUP\((\w+),\s*(0x[0-9a-fA-F]+),\s*"
    r"(\d+),\s*(\d+)\)")
UFS_GROUP_RE = re.compile(r"\[(\d+)\]\s*=\s*UFS_RESET\((\w+),\s*(0x[0-9a-fA-F]+)\)")
I3C_RE = re.compile(r"#define\s+(QUP_I3C_\d+_MODE_OFFSET)\s+(0x[0-9a-fA-F]+)")
PDC_MAP_RE = re.compile(r"sm8250_pdc_map\[\]\s*=\s*\{(.*?)\};", re.S)
PDC_ENTRY_RE = re.compile(r"\{\s*(\d+)\s*,\s*(\d+)\s*\}")
NGPIOS_RE = re.compile(r"\.ngpios\s*=\s*(\d+)")
UINT = r"(0[xX][0-9a-fA-F]{1,8}|0|[1-9][0-9]{0,9})[uU]?"
MODEL_DEFINES = ("UFS_CTL", "UFS_IO", "UFS_CTL_MASK", "SDC2_CTL",
                 "SDC2_CTL_MASK", "CTL_MASK", "CTL_OE", "CTL_MUX_MASK",
                 "IRQ_MASK", "IRQ_ENABLE", "IRQ_POLARITY", "IRQ_RAW_ENABLE",
                 "IRQ_TARGET_KPSS")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def c_int(expr):
    """Accept only the model's 32-bit literals and parenthesized shifts."""
    expr = expr.strip()
    literal = re.fullmatch(UINT, expr)
    if literal:
        value = int(literal[1], 0)
    else:
        shift = re.fullmatch(rf"\(\s*{UINT}\s*<<\s*{UINT}\s*\)", expr)
        if not shift or int(shift[2], 0) >= 32:
            raise ValueError("unsupported C integer expression: %r" % expr)
        value = int(shift[1], 0) << int(shift[2], 0)
    if value > 0xffffffff:
        raise ValueError("C integer exceeds 32 bits: %r" % expr)
    return value


def irq_fields(source, defines):
    """Require the two cfg extracts in their actual detection/routing uses."""
    fields = {"intr_target_kpss_val": defines["IRQ_TARGET_KPSS"]}
    for field, name in (("enable", "IRQ_ENABLE"), ("polarity", "IRQ_POLARITY"),
                        ("raw_status", "IRQ_RAW_ENABLE")):
        mask = defines[name]
        if not mask or mask & (mask - 1):
            raise ValueError("%s must select a single bit" % name)
        fields["intr_%s_bit" % field] = mask.bit_length() - 1

    extract = rf"extract32\(\s*cfg\s*,\s*{UINT}\s*,\s*{UINT}\s*\)"
    for field, pattern in (
            ("detection", r"\bdetection\s*=\s*" + extract + r"\s*;"),
            ("target", r"&&\s*" + extract + r"\s*==\s*IRQ_TARGET_KPSS\s*\)")):
        matches = re.findall(pattern, source)
        if len(matches) != 1:
            raise ValueError("cannot verify IRQ %s extract32" % field)
        start, width = (int(v, 0) for v in matches[0])
        if not width or start + width > 32:
            raise ValueError("invalid IRQ %s extract32" % field)
        fields["intr_%s_bit" % field] = start
        fields["intr_%s_width" % field] = width
    return fields


def macro_body(text, name):
    start = text.index("#define %s(" % name)
    end = text.index("\n\t}", start)
    return text[start:end]


def macro_fields(text, name):
    return {k: int(v) for k, v in FIELD_RE.findall(macro_body(text, name))}


def group_args(text):
    """Return the ordinary pin groups with their raw macro arguments."""
    return {int(pin): [a.strip() for a in rest.split(",")]
            for _, pin, _, rest in GROUP_RE.findall(text)}


def mux_names(args, *, wake_args=0):
    """Return the function name at each mux position, gpio mode excluded."""
    result = {}
    for pin, rest in args.items():
        if len(rest) != 9 + wake_args:
            raise ValueError("pin %d must have nine alternate mux slots" % pin)
        result[pin] = ["_" if a == "NA" else a for a in rest[:9]]
    return result


def function_names(text, array):
    body = re.search(array + r"\[\]\s*=\s*\{(.*?)\n\};", text, re.S)
    return FUNCTION_RE.findall(body.group(1))


def load_model(header, model_c, public_header):
    public = Path(public_header).read_text()
    source = re.sub(r"/\*.*?\*/|//[^\n]*", " ", Path(model_c).read_text(), flags=re.S)
    defines = {}
    for name in MODEL_DEFINES:
        values = re.findall(rf"^[ \t]*#define[ \t]+{name}[ \t]+(.+)$", source, re.M)
        if len(values) != 1:
            raise ValueError("expected one definition of %s" % name)
        defines[name] = c_int(values[0])
    count = int(re.search(r"#define\s+QCOM_TB371FC_TLMM_GPIOS\s+(\d+)",
                          public).group(1))
    offsets = [int(v, 16) for v in
               re.findall(r"0x([0-9a-fA-F]{6}),",
                          Path(header).read_text())]
    if len(offsets) != count:
        raise SystemExit("Model header has %d offsets for %d GPIOs"
                         % (len(offsets), count))
    return {
        "gpio_count": count,
        "offsets": offsets,
        "window_size": int(re.search(r"#define\s+QCOM_TB371FC_TLMM_SIZE\s+"
                                     r"(0x[0-9a-fA-F]+)", public).group(1), 16),
        "reserved": [int(v) for v in re.findall(
            r"#define\s+QCOM_TB371FC_TLMM_RESERVED_(?:FIRST|COUNT)\s+(\d+)",
            public)],
        "defines": defines,
        "irq_fields": irq_fields(source, defines),
    }


def dedicated(groups, tile_base, absolute):
    """Normalize SDC and UFS_RESET groups to absolute window offsets."""
    pads = {}
    for index, name, offset, pull, drv in groups:
        pads[name] = {"group": index, "ctl": offset if absolute
                      else tile_base + offset, "pull_bit": pull, "drv_bit": drv}
    return pads


def ufs_pad(text, tile_base, absolute):
    """Return the UFS_RESET pad with the field positions of its macro."""
    index, name, offset = UFS_GROUP_RE.search(text).groups()
    fields = macro_fields(text, "UFS_RESET")
    ctl = int(offset, 16)
    return {"group": int(index), "name": name,
            "ctl": ctl if absolute else tile_base + ctl,
            "io": (ctl if absolute else tile_base + ctl) + 4,
            "pull_bit": fields["pull_bit"], "drv_bit": fields["drv_bit"],
            "out_bit": fields["out_bit"]}


def parse_upstream(linux_source):
    source = (Path(linux_source) / "drivers/pinctrl/qcom/pinctrl-sm8250.c")
    text = source.read_text()
    groups = MAP.parse_groups(text)
    args = group_args(text)
    sdc = [(int(i), n, int(o, 16), int(p), int(d)) for i, n, o, p, d
           in SDC_GROUP_RE.findall(text)]
    pdc_body = PDC_MAP_RE.search(text).group(1)
    pdc_map = {int(g): int(p) for g, p in PDC_ENTRY_RE.findall(pdc_body)}
    return {
        "sha256": sha256(source),
        "groups": groups,
        "mux_names": mux_names(args),
        "function_names": function_names(text, "sm8250_functions"),
        "fields": macro_fields(text, "PINGROUP"),
        "sdc_pads": dedicated(sdc, MAP.TILES["NORTH"], False),
        "ufs_reset": ufs_pad(text, MAP.TILES["SOUTH"], False),
        "pdc_map": pdc_map,
        "ngpios": int(NGPIOS_RE.search(text).group(1)),
    }


def parse_vendor(path):
    text = Path(path).read_text()
    groups = []
    for index, pin, tile, rest in GROUP_RE.findall(text):
        index, pin = int(index), int(pin)
        wake = [a.strip() for a in rest.split(",")]
        if index != pin or not 0 <= pin < 180:
            raise SystemExit("Vendor group %d is not an ordinary pin" % index)
        groups.append({
            "pin": pin, "tile": tile,
            "offset": MAP.TILES[tile] + pin * 0x1000,
            "wake_reg": MAP.TILES[tile] + int(wake[-2], 0),
            "wake_bit": int(wake[-1], 0),
        })
    if sorted(g["pin"] for g in groups) != list(range(180)):
        raise SystemExit("Vendor source does not describe 180 ordinary pins")
    sdc = [(int(i), n, int(o, 16), int(p), int(d)) for i, n, o, p, d
           in SDC_GROUP_RE.findall(text)]
    return {
        "sha256": sha256(path),
        "groups": groups,
        "mux_names": mux_names(group_args(text), wake_args=2),
        "function_names": function_names(text, "kona_functions"),
        "fields": macro_fields(text, "PINGROUP"),
        "sdc_pads": dedicated(sdc, 0, True),
        "ufs_reset": ufs_pad(text, 0, True),
        "i3c_mode_offsets": {n: int(o, 16) for n, o in I3C_RE.findall(text)},
        "wake_map": {g["pin"]: [g["wake_reg"], g["wake_bit"]] for g in groups
                     if g["wake_bit"] >= 0},
        "ngpios": int(NGPIOS_RE.search(text).group(1)),
    }


def parse_inventory(path):
    nodes = json.loads(Path(path).read_text())["nodes"]
    prefix = "/soc/pinctrl@f000000"
    pin_names = {}
    functions = {}
    consumers = []
    for path_name, node in nodes.items():
        for dep in node.get("dependencies", []):
            if dep.get("provider") != prefix or not dep.get("arguments"):
                continue
            args = dep["arguments"]
            consumers.append({"node": path_name, "property": dep["property"],
                              "pin": args[0],
                              "flags": args[1] if len(args) > 1 else 0})
        if not path_name.startswith(prefix + "/"):
            continue
        props = node.get("properties", {})
        pins = props.get("pins", {}).get("strings", [])
        funcs = props.get("function", {}).get("strings", [])
        for pin in pins:
            pin_names[pin] = pin_names.get(pin, 0) + 1
            if funcs:
                functions.setdefault(pin, set()).update(funcs)
    return {"pin_names": pin_names,
            "functions": {p: sorted(f) for p, f in functions.items()},
            "gpio_consumers": consumers}


def parse_device_dt(path):
    nodes = json.loads(Path(path).read_text())["nodes"]
    tlmm = nodes["/soc/pinctrl@f000000"]["properties"]
    pdc = nodes["/soc/interrupt-controller@b220000"]["properties"]
    pdc_phandle = pdc["phandle"]["be32"][0]
    cells = tlmm["irqdomain-map"]["be32"]
    if len(cells) % 5:
        raise SystemExit("Unexpected irqdomain-map cell count")
    pdc_map = {}
    for i in range(0, len(cells), 5):
        if cells[i + 2] != pdc_phandle:
            raise SystemExit("irqdomain-map entry does not target the PDC")
        pdc_map[cells[i]] = cells[i + 3]
    return {
        "window": tlmm["reg"]["be32"],
        "interrupt": tlmm["interrupts"]["be32"],
        "compatible": tlmm["compatible"]["strings"],
        "wakeup_parent_is_pdc": tlmm["wakeup-parent"]["be32"][0] == pdc_phandle,
        "pdc_map": pdc_map,
    }


def audit(args):
    model = load_model(args.header, args.model_source, args.public_header)
    upstream = parse_upstream(args.linux_source)
    vendor = parse_vendor(args.vendor_source)
    inventory = parse_inventory(args.device_inventory)
    device = parse_device_dt(args.device_dt)
    d = model["defines"]
    problems = []
    notes = []

    up_offsets = [g["offset"] for g in upstream["groups"]]
    ve_offsets = [g["offset"] for g in vendor["groups"]]
    if model["offsets"] != up_offsets:
        problems.append("model offsets differ from the pinned upstream source")
    if model["offsets"] != ve_offsets:
        problems.append("model offsets differ from the vendor source")

    model_fields = {
        "pull_bit": 0,
        "mux_bit": (d["CTL_MUX_MASK"] & -d["CTL_MUX_MASK"]).bit_length() - 1,
        "drv_bit": 6, "oe_bit": d["CTL_OE"].bit_length() - 1,
        "in_bit": 0, "out_bit": 1,
        **model["irq_fields"],
    }
    for name, source in (("upstream", upstream), ("vendor", vendor)):
        # pinctrl-msm defaults to GENMASK(2, 0) without an explicit width.
        fields = {"intr_target_width": 3, **source["fields"]}
        for field, value in model_fields.items():
            if fields.get(field) != value:
                problems.append("model %s differs from the %s source"
                                % (field, name))
    if d["CTL_MASK"] != 0x3ff or d["IRQ_MASK"] != 0xff:
        problems.append("model control or interrupt mask is not the documented "
                        "10-bit / 8-bit field set")

    for name, source in (("upstream", upstream), ("vendor", vendor)):
        pads = source["sdc_pads"]
        if sorted(pads) != ["sdc2_clk", "sdc2_cmd", "sdc2_data"]:
            problems.append("%s source lacks the three SDC2 pads" % name)
            continue
        if {p["ctl"] for p in pads.values()} != {d["SDC2_CTL"]}:
            problems.append("model SDC2 control offset differs from the %s "
                            "source" % name)
        used = 0
        for p in pads.values():
            used |= (3 << p["pull_bit"]) | (7 << p["drv_bit"])
        if used & ~d["SDC2_CTL_MASK"]:
            problems.append("model SDC2 mask drops a %s source field bit" % name)
        if d["SDC2_CTL_MASK"] & ~used:
            notes.append("model SDC2 mask keeps bit(s) %s that the %s source "
                         "does not assign"
                         % (hex(d["SDC2_CTL_MASK"] & ~used), name))
        ufs = source["ufs_reset"]
        if ufs["ctl"] != d["UFS_CTL"] or ufs["io"] != d["UFS_IO"]:
            problems.append("model UFS_RESET offsets differ from the %s source"
                            % name)
        if ((3 << ufs["pull_bit"]) | (7 << ufs["drv_bit"])) != d["UFS_CTL_MASK"]:
            problems.append("model UFS_RESET mask differs from the %s source "
                            "pull and drive fields" % name)

    window = device["window"]
    if window != [0x0f000000, model["window_size"]]:
        problems.append("model window differs from the device tree region")
    if device["interrupt"] != [0, 208, 4]:
        problems.append("device tree summary interrupt is not GIC SPI 208 "
                        "level high")

    ordinary = {}
    for name in inventory["pin_names"]:
        match = re.fullmatch(r"gpio(\d+)", name)
        if match:
            pin = int(match.group(1))
            if pin < model["gpio_count"]:
                ordinary[pin] = name
            else:
                problems.append("device tree names %s outside the model pin "
                                "range" % name)
        elif name not in ("sdc2_clk", "sdc2_cmd", "sdc2_data", "ufs_reset"):
            notes.append("device tree pin name %r is not a model pin" % name)
    consumer_pins = sorted({c["pin"] for c in inventory["gpio_consumers"]})
    for pin in consumer_pins:
        if not 0 <= pin < model["gpio_count"]:
            problems.append("device tree GPIO consumer uses pin %d" % pin)
    reserved = set(range(model["reserved"][0],
                         model["reserved"][0] + model["reserved"][1]))
    notes.append("device tree GPIO consumers on reserved pins: %s"
                 % sorted(reserved & set(consumer_pins)))

    up_mux = upstream["mux_names"]
    ve_mux = vendor["mux_names"]
    if sorted(up_mux) != list(range(180)) or sorted(ve_mux) != list(range(180)):
        problems.append("a source does not list 180 ordinary mux maps")
    debug_named = 0
    other_mux = []
    for pin in range(180):
        if pin not in up_mux or pin not in ve_mux:
            continue
        for position, (up_name, ve_name) in enumerate(zip(up_mux[pin],
                                                          ve_mux[pin]), 1):
            if up_name == ve_name:
                continue
            if ((up_name == "qdss_gpio" and ve_name.startswith("qdss_gpio"))
                    or (up_name == "phase_flag"
                        and ve_name.startswith("phase_flag"))
                    or (up_name == "atest" and ve_name.startswith("atest_"))):
                debug_named += 1
            else:
                other_mux.append({"pin": pin, "position": position,
                                  "upstream": up_name, "vendor": ve_name})
    if other_mux:
        notes.append("%d mux positions name different functions in the "
                     "upstream and vendor sources" % len(other_mux))
    device_functions = sorted({f for names in inventory["functions"].values()
                               for f in names})
    for name, source in (("vendor", vendor), ("upstream", upstream)):
        missing = sorted(set(device_functions) - set(source["function_names"]))
        if missing:
            notes.append("device tree function name(s) %s are absent from the "
                         "%s function table" % (missing, name))

    up_pdc = upstream["pdc_map"]
    ve_wake = vendor["wake_map"]
    device_pdc = device["pdc_map"]
    if set(up_pdc) - set(device_pdc) or set(device_pdc) - set(up_pdc):
        notes.append("device PDC wake set differs from the pinned upstream "
                     "sm8250_pdc_map: device-only %s, upstream-only %s"
                     % (sorted(set(device_pdc) - set(up_pdc)),
                        sorted(set(up_pdc) - set(device_pdc))))
    notes.append("vendor wake registers: %s"
                 % [hex(r) for r in sorted({v[0] for v in ve_wake.values()})])
    if set(ve_wake) != set(device_pdc):
        notes.append("vendor wake pin set differs from the device PDC map")
    if any(up_pdc[g] != device_pdc[g] for g in set(up_pdc) & set(device_pdc)):
        notes.append("device PDC input numbers differ from upstream for some "
                     "shared pins")

    report = {
        "schema_version": 1,
        "kind": "tlmm-pin-map-audit",
        "sources": {
            "model_header": {"path": str(args.header), "sha256": sha256(args.header)},
            "model_source": {"path": str(args.model_source),
                             "sha256": sha256(args.model_source)},
            "upstream_pinctrl": {"sha256": upstream["sha256"]},
            "vendor_pinctrl": {"sha256": vendor["sha256"]},
            "device_inventory": {"path": str(args.device_inventory),
                                 "sha256": sha256(args.device_inventory)},
            "device_dt": {"path": str(args.device_dt),
                          "sha256": sha256(args.device_dt)},
        },
        "model": {"gpio_count": model["gpio_count"],
                  "window_size": model["window_size"],
                  "reserved": model["reserved"], "defines": d,
                  "irq_fields": model["irq_fields"]},
        "upstream": {
            "ordinary_offsets_match": model["offsets"] == up_offsets,
            "ngpios": upstream["ngpios"],
            "fields": upstream["fields"],
            "sdc_pads": upstream["sdc_pads"], "ufs_reset": upstream["ufs_reset"],
            "pdc_map_pins": sorted(up_pdc),
            "mux_positions": {str(p): n for p, n in sorted(up_mux.items())},
            "function_names": upstream["function_names"],
        },
        "vendor": {
            "ordinary_offsets_match": model["offsets"] == ve_offsets,
            "ngpios": vendor["ngpios"],
            "fields": vendor["fields"],
            "sdc_pads": vendor["sdc_pads"], "ufs_reset": vendor["ufs_reset"],
            "i3c_mode_offsets": vendor["i3c_mode_offsets"],
            "wake_map_pins": sorted(ve_wake),
            "mux_positions": {str(p): n for p, n in sorted(ve_mux.items())},
            "function_names": vendor["function_names"],
        },
        "device": {
            "window": window, "interrupt": device["interrupt"],
            "compatible": device["compatible"],
            "wakeup_parent_is_pdc": device["wakeup_parent_is_pdc"],
            "ordinary_pins_named": sorted(ordinary),
            "gpio_consumer_pins": consumer_pins,
            "gpio_consumers": inventory["gpio_consumers"],
            "pin_functions": inventory["functions"],
            "function_names": device_functions,
            "pdc_map_pins": sorted(device_pdc),
        },
        "mux": {
            "pins_compared": len(set(up_mux) & set(ve_mux)),
            "debug_function_renames": debug_named,
            "different_functions": other_mux,
        },
        "problems": problems,
        "notes": notes,
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--header", type=Path, required=True)
    parser.add_argument("--model-source", type=Path, required=True)
    parser.add_argument("--public-header", type=Path, required=True)
    parser.add_argument("--linux-source", type=Path, required=True)
    parser.add_argument("--vendor-source", type=Path, required=True)
    parser.add_argument("--device-inventory", type=Path, required=True)
    parser.add_argument("--device-dt", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        report = audit(args)
    except ValueError as exc:
        parser.error(str(exc))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"problems": report["problems"],
                      "notes": report["notes"],
                      "upstream_offsets_match":
                          report["upstream"]["ordinary_offsets_match"],
                      "vendor_offsets_match":
                          report["vendor"]["ordinary_offsets_match"],
                      "mux": report["mux"]}))
    if args.check and report["problems"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
