#!/usr/bin/env python3
"""Read the fixed failed USB/full-DT artifact as data; emit no raw log or payload."""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import zipfile

REPOSITORY = "cyjin-yl/qemu-tb371fc"
REPOSITORY_ID = 1468024382
SOURCE_RUN = 48876859842
SOURCE_JOB = 150307767286
SOURCE_HEAD = "ccb1088d38e20f654ede71d0dcce0f6ca27de052"
SOURCE_TREE = "61586b91b15290100a1965a484e1357cc4c33dfc"
SOURCE_BRANCH = "codex/cpufreq-usb-full-dt-runtime-20261212-847964cc"
READER_BRANCH = "refs/heads/codex/usb-failed-run-data-review-20261212-847964cc"
ARTIFACT_ID = 16571355274
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 16696013,
           "sha256": "5f1b7679c989b4d959ada8868e20acaf2d7d9ca1467ff1b3d45364f8129bb9c4"}
# Same original serial read by the first data-only review; never a new guest.
SERIAL_PIN = {"bytes": 187349,
              "sha256": "38d7f401842be8485a7cb4600e6e45b75a9bf289ac4206ded09f049335ca2307"}
PROBE_SELECTORS = {
    "typec": (b"qcom,pmic-typec", b"pmic@2:typec@1500", b"pmic@2/typec@1500"),
    "retimer": (b"ps5169", b"typec-retimer@28"),
    "sbu_mux": (b"fsa4480", b"typec-mux@42"),
}
# Literal diagnostics from the fixed 6.12.114 drivers and driver core.
# They classify observed text, not the cause or success of a probe.
PROBE_MESSAGES = (
    ("deferred_pending", b"deferred probe pending"),
    ("deferred_timeout", b"deferred probe timeout"),
    ("probe_deferral_requested", b"requests probe deferral"),
    ("supplier_not_ready", b"supplier", b"not ready"),
    ("dependency_cycle", b"fixed dependency cycle"),
    ("probe_failed", b"probe with driver", b"failed with error"),
    ("match_rejected", b"probe with driver", b"rejects match"),
    ("fsa_id_read_failed", b"fsa4480 not found"),
    ("regmap_failed", b"failed to", b"regmap"),
    ("orientation_switch_missing", b"failed to get orientation-switch"),
    ("mode_switch_missing", b"failed to get mode-switch"),
    ("vcc_supply_missing", b"failed to get vcc-supply"),
    ("vcc_enable_failed", b"failed to enable vcc-supply"),
    ("reset_gpio_missing", b"failed to get reset-gpios"),
    ("chip_id_read_failed", b"failed to read chip id"),
    ("chip_id_unexpected", b"unexpected chip id"),
    ("chip_revision_read_failed", b"failed to read chip revision"),
    ("soft_reset_assert_failed", b"failed to assert i2c soft reset"),
    ("soft_reset_release_failed", b"failed to release i2c soft reset"),
    ("signal_settings_failed", b"failed to initialize signal settings"),
    ("aux_bridge_failed", b"failed to register aux_bridge"),
    ("switch_registration_failed", b"failed to register", b"switch"),
    ("mux_registration_failed", b"failed to register typec mux"),
    ("retimer_registration_failed", b"failed to register retimer"),
    ("data_lanes_invalid", b"invalid data-lanes"),
    ("pdphy_enable_failed", b"pdphy_enable fail"),
    ("port_registration_failed", b"failed to register port"),
    ("dummy_supply", b"using dummy regulator"),
    ("unknown_defer_reason", b"(reason unknown)"),
)
PROBE_ERRNO_NAMES = {
    "EPROBE_DEFER", "ENODEV", "ENXIO", "EINVAL", "EIO", "ETIMEDOUT",
    "ENOMEM", "ENOSYS", "EOPNOTSUPP", "ENOTSUPP", "EACCES", "EBUSY",
}

PREFIX = "cpufreq-runtime/"
MIB = 1024 * 1024
REPORT_LIMIT = 128 * 1024
JSON_NAMES = ("prepare.json", "result.json", "ufs-result.json", "usb-result.json",
              "inputs/build.json", "guest/launch.json", "guest/run.json")
USB_MARKER = b"TB371FC_USB_REFERENCE_V1 "
MODULE_FILES = (
    "aux-bridge.ko", "ctn730-wlc.ko", "drm.ko", "drm_display_helper.ko",
    "drm_kms_helper.ko", "drm_panel_orientation_quirks.ko", "gt9772.ko", "hi1339.ko",
    "nt36523_ts.ko", "panel-novatek-nt36523.ko", "ps5169.ko", "s5k4h7.ko",
    "snd-soc-tfa98xx.ko", "tb371fc-ktz8866.ko", "v4l2-cci.ko",
    "aux-hpd-bridge.ko", "phy-qcom-qmp-combo.ko", "phy-qcom-snps-femto-v2.ko",
    "qcom_pmic_tcpm.ko", "qcom_usb_vbus-regulator.ko", "tcpm.ko",
)
MODULE_NAMES = {name[:-3].replace("-", "_") for name in MODULE_FILES}
ROLES = {"wrapper", "core", "hs_phy", "ss_phy", "vbus", "typec", "retimer",
         "sbu_mux", "role_switch", "typec_port"}
NAMES = {"connector", "usb_role_switch", "data_role", "power_role", "orientation"}
RECORD_FIELDS = {
    "configuration": ("module_profile", "manifest_sha256", "plan_sha256", "module_count", "provider_count"),
    "module": ("index", "name", "filename", "sha256", "open_rc", "load_rc", "close_rc"),
    "provider": ("index", "role", "rc"),
    "identity": ("role", "key", "value"),
    "class": ("role", "rc"),
    "link": ("name", "rc", "value"),
    "attribute": ("name", "rc", "value_hex"),
    "unattached": ("scan_rc", "partner_count", "cable_count"),
    "window": ("started_ns", "completed_ns", "attempts"),
    "result": ("module_count", "providers", "classes", "failures"),
}
NUMBER_KEYS = {"index", "rc", "open_rc", "load_rc", "close_rc", "module_count",
               "provider_count", "scan_rc", "partner_count", "cable_count",
               "started_ns", "completed_ns", "attempts", "providers", "classes", "failures",
               "line", "read_rc", "failure_count", "record_count", "complete_line"}
BOOL_KEYS = (
    "passed", "verification_completed", "checks_passed", "launch_inputs_verified",
    "retained_serial_verified", "retained_bundle_verified", "boot_and_pid1_observed",
    "source_and_artifacts_unchanged", "launch_binding_verified", "retained_module_header_verified",
    "complete_board_qualified", "cpu_frequency_qualified_by_this_child",
    "ufs_data_qualified_by_this_child", "phy_ready_mmio_qualified",
    "host_or_gadget_enumeration_qualified", "usb_transfers_qualified",
    "pd_exchange_or_physical_port_qualified", "icc_sync_state_qualified",
    "hidden_role_attribute_read", "class_device_of_node_assumed", "no_peer_observed",
    "atomic_or_persistent_state", "qemu_launch_attempted", "qemu_binary_unchanged",
    "guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed",
    "observation_artifacts_verified_unchanged", "build_completed", "guest_started",
    "kernel_rebuilt", "modules_rebuilt", "physical_hardware_tested", "host_hardware_forwarding",
)

# Literal names and Kbuild paths reviewed in Linux v6.12.114. They select data
# from this same fixed archive; Kconfig defaults are never substituted.
CRYPTO_SOURCE_COMMIT = "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e"
CRYPTO_SOURCE_FILES = {
    "drivers/crypto/Kconfig": "8f4f0677c2fae7bd42ae33e3369970f459e3b248bd6881a83b89a47c72dd2a77",
    "drivers/crypto/qce/Makefile": "eb9b7bbe2c0721cf04c1baa378ea1e45863a1745fa4a20dec1c0e118c6b913fe",
    "drivers/dma/qcom/Kconfig": "33ea68584e4d55162372828d1dd9421eca851b4c882bfb07ab11ef9f0303ab40",
    "drivers/dma/qcom/Makefile": "51979a3fb844ef742ffd12c1c8948726dd33666941680b07b3a3be1c14520f60",
    "crypto/Kconfig": "ddca23794465dc41fabecfc64b08b79bf69207f4d76d31f86c65282a1d738242",
    "crypto/Makefile": "d624d082cab3daa8410a7d3744b8dc073e10b20156b9d29ba0fbed322b5a054f",
}
CRYPTO_SYMBOLS = (
    "CONFIG_CRYPTO_DEV_QCE", "CONFIG_CRYPTO_DEV_QCE_SHA", "CONFIG_CRYPTO_DEV_QCE_SKCIPHER",
    "CONFIG_CRYPTO_DEV_QCE_AEAD", "CONFIG_CRYPTO_DEV_QCE_ENABLE_ALL",
    "CONFIG_CRYPTO_DEV_QCE_ENABLE_SHA", "CONFIG_CRYPTO_DEV_QCE_ENABLE_SKCIPHER",
    "CONFIG_CRYPTO_DEV_QCE_ENABLE_AEAD", "CONFIG_QCOM_BAM_DMA",
    "CONFIG_CRYPTO_HASH", "CONFIG_CRYPTO_SHA1", "CONFIG_CRYPTO_SHA256",
    "CONFIG_CRYPTO_LIB_SHA256", "CONFIG_CRYPTO_HMAC", "CONFIG_CRYPTO_MANAGER",
    "CONFIG_CRYPTO_MANAGER2", "CONFIG_CRYPTO_MANAGER_DISABLE_TESTS",
    "CONFIG_CRYPTO_MANAGER_EXTRA_TESTS", "CONFIG_CRYPTO_TEST", "CONFIG_CRYPTO_USER_API_HASH",
)
CRYPTO_MODULES = {
    "qcrypto.ko": "kernel/drivers/crypto/qce/qcrypto.ko",
    "bam_dma.ko": "kernel/drivers/dma/qcom/bam_dma.ko",
    "sha256_generic.ko": "kernel/crypto/sha256_generic.ko",
    "hmac.ko": "kernel/crypto/hmac.ko",
    "cryptomgr.ko": "kernel/crypto/cryptomgr.ko",
    "tcrypt.ko": "kernel/crypto/tcrypt.ko",
}
CRYPTO_MEMBERS = {name: "inputs/icc-bundle/" + name
                  for name in ("bundle.json", "config", "modules.builtin")}

# Additional finite selectors for the same sealed USB21 inputs. These
# observations do not establish a native probe or module dependency closure.
NATIVE_CONTROL_SOURCE_FILES = {
    "drivers/soc/qcom/Kconfig": "e58dacc7ba0726a9f50cd63a3c8fe477cdec9910aef8337bb31ad84af34a3936",
    "drivers/soc/qcom/Makefile": "9968a6dc2f44fc62eb14432f7a4ef262c70fa784522c09bb8e8430c6fd7a5244",
    "drivers/gpu/drm/msm/Kconfig": "8333a61a10657a79d9326f01b0cdaa563147a041dd09467251399ee73a3ccb2c",
    "drivers/gpu/drm/msm/Makefile": "e0f2b10c2e26b778c382c49703566301cfde14bf4a23560a8ce24bcceaebc1a7",
    "drivers/gpu/drm/Kconfig": "364ab197ffae190add88cbb0b64c3fe32c1c92edf7411f7cfe151325ff81defe",
    "drivers/gpu/drm/Makefile": "a110d5e63f878ffba6348cdf8940f1ec009a5acf132be9c9c7745e88eeb5d721",
    "drivers/media/platform/qcom/venus/Kconfig": "5071ad606f722c5ef50c1db799c6667366051dd261ec328fa119d74326eb862b",
    "drivers/media/platform/qcom/venus/Makefile": "819838fb7a556484f31ae00a60abe922d9eabca0edbc62b7d647c9875c142b66",
    "drivers/clk/qcom/Kconfig": "75d1bebd2c88fb738855414a99601ca6f68922995ed895a36e7de2a8e05d5041",
}
NATIVE_CONTROL_SYMBOLS = (
    "CONFIG_QCOM_ICC_BWMON", "CONFIG_DRM", "CONFIG_DRM_MSM",
    "CONFIG_DRM_MSM_MDSS", "CONFIG_DRM_MSM_DPU",
    "CONFIG_SM_DISPCC_8250", "CONFIG_SM_VIDEOCC_8250", "CONFIG_VIDEO_QCOM_VENUS",
)
NATIVE_CONTROL_MODULES = {
    "icc-bwmon.ko": "kernel/drivers/soc/qcom/icc-bwmon.ko",
    "msm.ko": "kernel/drivers/gpu/drm/msm/msm.ko",
    "venus-core.ko": "kernel/drivers/media/platform/qcom/venus/venus-core.ko",
    "venus-dec.ko": "kernel/drivers/media/platform/qcom/venus/venus-dec.ko",
    "venus-enc.ko": "kernel/drivers/media/platform/qcom/venus/venus-enc.ko",
}

def require(condition, label):
    if not condition:
        raise ValueError(label)

def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}

def snapshot(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= maximum, "snapshot-file")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    require(all(getattr(before, key) == getattr(after, key) for key in fields)
            and len(raw) == after.st_size <= maximum, "snapshot-changed")
    return raw

def object_json(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, "duplicate-json-key")
            value[key] = item
        return value
    def constant(_value):
        raise ValueError("nonfinite-json-number")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    require(type(value) is dict, "json-object-required")
    return value

def pair(value):
    require(type(value) is dict and type(value.get("bytes")) is int and value["bytes"] >= 0
            and type(value.get("sha256")) is str
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]), "identity-schema")
    return {"bytes": value["bytes"], "sha256": value["sha256"]}

def api_binding(run, artifact, job):
    require(type(run.get("id")) is int and run["id"] == SOURCE_RUN
            and run.get("head_sha") == SOURCE_HEAD and run.get("head_branch") == SOURCE_BRANCH
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "push" and run.get("status") == "completed"
            and run.get("conclusion") == "failure"
            and run.get("path") == ".github/workflows/cpufreq-artifact-runtime.yml"
            and type(run.get("repository")) is dict
            and run["repository"].get("full_name") == REPOSITORY
            and type(run["repository"].get("id")) is int
            and run["repository"]["id"] == REPOSITORY_ID
            and type(run.get("head_commit")) is dict
            and run["head_commit"].get("id") == SOURCE_HEAD
            and run["head_commit"].get("tree_id") == SOURCE_TREE, "source-run-api")
    require(type(artifact.get("id")) is int and artifact["id"] == ARTIFACT_ID
            and artifact.get("name") == ARTIFACT_NAME and artifact.get("expired") is False
            and type(artifact.get("size_in_bytes")) is int
            and artifact["size_in_bytes"] == ZIP_PIN["bytes"]
            and artifact.get("digest") == "sha256:" + ZIP_PIN["sha256"], "artifact-api")
    association = artifact.get("workflow_run")
    require(type(association) is dict and type(association.get("id")) is int
            and association["id"] == SOURCE_RUN and association.get("head_sha") == SOURCE_HEAD
            and association.get("head_branch") == SOURCE_BRANCH
            and type(association.get("repository_id")) is int
            and association["repository_id"] == REPOSITORY_ID
            and type(association.get("head_repository_id")) is int
            and association["head_repository_id"] == REPOSITORY_ID, "artifact-run-association")
    require(type(job.get("id")) is int and job["id"] == SOURCE_JOB
            and type(job.get("run_id")) is int and job["run_id"] == SOURCE_RUN
            and job.get("head_sha") == SOURCE_HEAD and job.get("status") == "completed"
            and job.get("name") == "pinned-cpufreq-runtime"
            and job.get("conclusion") == "failure", "source-job-api")
    return {"run_id": SOURCE_RUN, "job_id": SOURCE_JOB, "head": SOURCE_HEAD,
            "tree_from_run_api": SOURCE_TREE, "attempt": 1, "event": "push",
            "original_conclusion": "failure", "artifact_id": ARTIFACT_ID,
            "artifact_name": ARTIFACT_NAME}


def open_archive(raw):
    require(identity(raw) == ZIP_PIN, "zip-identity")
    archive = zipfile.ZipFile(io.BytesIO(raw), "r")
    names, expanded, regular = set(), 0, 0
    infos = archive.infolist()
    require(0 < len(infos) <= 128, "zip-entry-count")
    for item in infos:
        name = item.filename
        clean = name[:-1] if item.is_dir() else name
        parts = clean.split("/")
        require(clean and not name.startswith("/") and "\\" not in name
                and all(part not in ("", ".", "..") for part in parts)
                and all(32 <= ord(char) < 127 for char in name)
                and parts[0] in ("cpufreq-runtime", "cpufreq-fetch")
                and name not in names and not item.flag_bits & 1, "zip-entry-name")
        names.add(name)
        mode = stat.S_IFMT(item.external_attr >> 16)
        require(mode in ((0, stat.S_IFDIR) if item.is_dir() else (0, stat.S_IFREG)),
                "zip-entry-type")
        require(0 <= item.file_size <= 128 * MIB, "zip-entry-size")
        expanded += item.file_size
        regular += not item.is_dir()
        require(expanded <= 512 * MIB, "zip-expanded-budget")
    return archive, {"regular_files": regular, "entries": len(infos),
                     "expanded_bytes_declared": expanded, "extraction_performed": False}

def member(archive, name, cap):
    item = archive.getinfo(PREFIX + name)
    require(not item.is_dir() and 0 <= item.file_size <= cap, "selected-member-size")
    with archive.open(item, "r") as stream:
        raw = stream.read(cap + 1)
        require(stream.read(1) == b"", "selected-member-tail")
    require(len(raw) == item.file_size <= cap, "selected-member-length")
    return raw


def same_json(left, right):
    return json.dumps(left, sort_keys=True, separators=(",", ":"), allow_nan=False) == \
        json.dumps(right, sort_keys=True, separators=(",", ":"), allow_nan=False)


def error_summary(value):
    if value is None:
        return {"present": False}
    if type(value) is dict:
        message = value.get("message")
        kind = value.get("type")
    else:
        message, kind = value, None
    result = {"present": True}
    if type(kind) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", kind):
        result["type"] = kind
    if type(message) is str:
        result.update(identity(message.encode("utf-8")))
        result["message"] = message[:240]
        result["message_truncated"] = len(message) > 240
    else:
        result["message_type"] = type(message).__name__
    return result


def safe_field(key, value):
    """Select finite public ABI fields; omit arbitrary tokens and environment paths."""
    if key in NUMBER_KEYS or key == "qemu_exit_code":
        return value if type(value) is int and -4095 <= value <= 2**64 - 1 else None
    if key in BOOL_KEYS:
        return value if type(value) is bool else None
    if type(value) is not str:
        return None
    if key.endswith("sha256") or key == "sha256":
        return value if re.fullmatch(r"[0-9a-f]{64}", value) else None
    if key == "filename":
        return value if value in MODULE_FILES else None
    if key == "name":
        return value if value in MODULE_NAMES | NAMES else None
    if key == "role":
        return value if value in ROLES else None
    if key == "key":
        return value if value in {"path", "node", "driver", "parent", "entry"} else None
    if key == "module_profile":
        return value if value == "usb21-v1" else None
    if key in {"raw_hex", "value_hex"}:
        return value if value == "-" or re.fullmatch(r"(?:[0-9a-f]{2}){1,63}", value) else None
    if key in {"value", "path", "node", "driver", "parent", "target", "entry"}:
        if value == "unavailable":
            return value
        if (len(value) <= 768 and value.startswith("/sys/") and
                re.fullmatch(r"/sys/[A-Za-z0-9_@,.:+/-]+", value) and
                not {".", ".."}.intersection(value.split("/"))):
            return value
        if re.fullmatch(r"port[0-9]{1,4}|[A-Za-z0-9_@,.:+-]{1,160}-role-switch", value):
            return value
        return None
    if key in {"schema", "phase", "stage", "profile"}:
        return value if re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value) else None
    return None


def selected_fields(record, keys):
    require(type(record) is dict, "diagnostic-record-object")
    result, absent, omitted = {}, [], []
    for key in keys:
        if key not in record:
            absent.append(key)
            continue
        value = safe_field(key, record[key])
        if value is None:
            omitted.append(key)
        else:
            result[key] = value
    if absent:
        result["absent_fields"] = absent
    if omitted:
        result["omitted_invalid_fields"] = omitted
    return result


def record_summary(record):
    result = selected_fields(record, ("schema", "phase", "stage", "profile",
                                     "qemu_exit_code", *BOOL_KEYS))
    result["error"] = error_summary(record.get("error"))
    return result


def usb_summary(record):
    result = record_summary(record)
    result.update(selected_fields(record, ("failure_count", "record_count", "complete_line")))
    # These are the consumer's retained declarations, not rerun qualification.
    rows = record.get("modules")
    if type(rows) is list:
        require(len(rows) <= 21, "usb-module-summary-count")
        result["modules"] = [selected_fields(row, ("line", "name", "filename", "sha256",
                                                   "open_rc", "load_rc", "close_rc", "passed"))
                             for row in rows]
    for group, allowed, keys in (
            ("providers", ROLES, ("line", "rc", "path", "node", "driver")),
            ("classes", ROLES, ("line", "rc", "path", "parent", "entry")),
            ("component_links", NAMES, ("line", "rc", "target")),
            ("typec_attributes", NAMES, ("line", "read_rc", "raw_hex", "passed"))):
        values = record.get(group)
        if type(values) is dict:
            require(len(values) <= 10, "usb-group-summary-count")
            result[group] = {name: selected_fields(row, keys) for name, row in values.items()
                             if name in allowed}
            result[group + "_omitted_names"] = sum(name not in allowed for name in values)
    for name, keys in (
            ("unattached", ("line", "scan_rc", "partner_count", "cable_count", "no_peer_observed")),
            ("observation_window", ("started_ns", "completed_ns", "attempts", "atomic_or_persistent_state"))):
        if type(record.get(name)) is dict:
            result[name] = selected_fields(record[name], keys)
    return result


def plan_summary(value):
    require(type(value) is dict and type(value.get("modules")) is list
            and len(value["modules"]) <= 21, "declared-usb-plan-shape")
    result = selected_fields(value, ("schema", "module_profile", "sha256"))
    result["modules"] = []
    for row in value["modules"]:
        item = selected_fields(row, ("name", "filename"))
        deps = row.get("depends")
        require(type(deps) is list and len(deps) <= 21, "declared-usb-dependency-count")
        item["depends"] = [name for name in deps if type(name) is str and name in MODULE_NAMES]
        item["omitted_dependencies"] = len(deps) - len(item["depends"])
        result["modules"].append(item)
    result["recomputed_or_loaded"] = False
    return result


def serial_records(raw):
    """Read LF-delimited marker fields only; do not re-run the native USB validator."""
    records, count = [], 0
    for number, line in enumerate(raw.split(b"\n"), 1):
        if USB_MARKER not in line:
            continue
        count += 1
        require(count <= 70, "usb-marker-count")
        item = {"physical_line": number, "selected_index": count - 1,
                "line_identity_excluding_lf": identity(line)}
        if line.count(USB_MARKER) != 1:
            item["shape_error"] = "duplicate-marker"
            records.append(item)
            continue
        payload = line.split(USB_MARKER, 1)[1]
        # UART CR immediately before LF is a line terminator for the consumer.
        if payload.endswith(b"\r"):
            payload = payload[:-1]
            item["trailing_cr_removed_for_fields"] = True
        item["payload_identity"] = identity(payload)
        if not 0 < len(payload) <= 960:
            item["shape_error"] = "payload-size"
            records.append(item)
            continue
        try:
            text = payload.decode("ascii")
        except UnicodeError:
            item["shape_error"] = "non-ascii-payload"
            records.append(item)
            continue
        pairs = [part.split("=") for part in text.split(" ")]
        if (not re.fullmatch(r"[!-~]+(?: [!-~]+)*", text) or
                not all(len(pair) == 2 and pair[0] and pair[1] for pair in pairs) or
                len({pair[0] for pair in pairs}) != len(pairs)):
            item["shape_error"] = "ambiguous-fields"
            records.append(item)
            continue
        values = dict(pairs)
        kind = values.get("record")
        if kind not in RECORD_FIELDS:
            item["shape_error"] = "unknown-record-kind"
            records.append(item)
            continue
        keys = RECORD_FIELDS[kind]
        item["record"] = kind
        item["field_set_matches_public_shape"] = set(values) == {"record", *keys}
        item["unknown_field_count"] = len(set(values) - {"record", *keys})
        for key in keys:
            value = values.get(key)
            if key in NUMBER_KEYS and type(value) is str and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,19})", value):
                values[key] = int(value)
        item["fields"] = selected_fields(values, keys)
        records.append(item)
    return {"marker_count": count, "records": records,
            "semantic_validation_executed": False, "raw_lines_emitted": False}


def probe_observations(raw):
    """Classify only three providers in the existing serial, without raw excerpts."""
    require(identity(raw) == SERIAL_PIN, "fixed-original-serial-identity")
    rows = raw.split(b"\n")
    aliases = {name: set() for name in PROBE_SELECTORS}
    # A generic i2c deferred line is attributed only after this same serial
    # explicitly associates its client name with the expected driver/address.
    for line in rows:
        if USB_MARKER in line:
            continue
        for driver, address, role in ((b"ps5169", b"0028", "retimer"),
                                      (b"fsa4480", b"0042", "sbu_mux")):
            pattern = rb"\b" + driver + rb"\s+([0-9]{1,3}-" + address + rb")\b"
            for match in re.finditer(pattern, line.lower()):
                aliases[role].add(match.group(1))
                require(len(aliases[role]) <= 4, "probe-client-alias-count")
    observations = {name: {"matched_line_count": 0, "categories": {},
                           "first": [], "last": []} for name in PROBE_SELECTORS}
    for number, line in enumerate(rows, 1):
        if USB_MARKER in line:
            continue
        lower = line.lower()
        roles = []
        for role, selectors in PROBE_SELECTORS.items():
            literal = any(token in lower for token in selectors)
            alias = any(re.search(rb"(?<![0-9a-z-])" + re.escape(token) +
                                  rb"(?![0-9a-z-])", lower) for token in aliases[role])
            if literal or alias:
                roles.append((role, literal, alias))
        if not roles:
            continue
        categories = [row[0] for row in PROBE_MESSAGES if all(token in lower for token in row[1:])]
        if not categories:
            categories = ["unclassified_provider_message"]
        codes = []
        for match in re.finditer(
                rb"\b(?:error|err|errno|ret|rc|match)(?:[ =:]| is )+(-[0-9]{1,4}|-E[A-Z0-9_]{1,24})\b",
                line):
            token = match.group(1).decode("ascii")
            if token[1:].isdigit() and -4095 <= int(token) <= 0:
                value = int(token)
            elif token[1:] in PROBE_ERRNO_NAMES:
                value = token
            else:
                continue
            if value not in codes:
                codes.append(value)
        require(len(codes) <= 8, "probe-errno-count")
        stamp = re.match(rb"^\[\s*([0-9]{1,8})\.([0-9]{1,9})\]", line)
        item = {"physical_line": number, "line_identity_excluding_lf": identity(line),
                "categories": categories, "observed_error_codes": codes}
        if stamp:
            item["kernel_timestamp_ns"] = (int(stamp.group(1)) * 1000000000 +
                                           int(stamp.group(2).ljust(9, b"0")))
        for role, literal, alias in roles:
            group = observations[role]
            group["matched_line_count"] += 1
            for category in categories:
                occurrence = group["categories"].setdefault(category, {
                    "count": 0, "first_line": number, "last_line": number,
                    "first_error_codes": codes, "last_error_codes": codes})
                occurrence["count"] += 1
                occurrence["last_line"] = number
                occurrence["last_error_codes"] = codes
            entry = {**item, "matched_fixed_provider_literal": literal,
                     "matched_same_serial_driver_client": alias}
            if len(group["first"]) < 4:
                group["first"].append(entry)
            group["last"].append(entry)
            if len(group["last"]) > 8:
                del group["last"][0]
    for role, group in observations.items():
        selected = {row["physical_line"]: row for row in group.pop("first") + group.pop("last")}
        group["records"] = [selected[number] for number in sorted(selected)]
        group["omitted_middle_records"] = group["matched_line_count"] - len(selected)
        group["client_aliases_from_same_serial"] = sorted(token.decode("ascii") for token in aliases[role])
    result = {"serial": SERIAL_PIN, "scope": list(PROBE_SELECTORS),
              "all_serial_bytes_scanned": True, "raw_lines_emitted": False,
              "lexical_categories_only": True, "probe_success_or_root_cause_inferred": False,
              "sample_limit_per_provider": {"first": 4, "last": 8},
              "providers": observations}
    require(len(json.dumps(result, sort_keys=True, ensure_ascii=True).encode("ascii")) <= 24 * 1024,
            "probe-summary-budget")
    return result


def crypto_config_facts(raw, symbols=CRYPTO_SYMBOLS):
    """Whole-file literal observation; absent symbols remain unknown."""
    lines = raw.split(b"\n")
    result = {}
    for symbol in symbols:
        key = symbol.encode("ascii")
        literals = {key + b"=y": "explicit_y", key + b"=m": "explicit_m",
                    key + b"=n": "explicit_n", b"# " + key + b" is not set": "explicit_not_set"}
        count, selected = 0, []
        for number, line in enumerate(lines, 1):
            if line.startswith(key + b"=") or line == b"# " + key + b" is not set":
                count += 1
                if len(selected) < 4:
                    selected.append({"physical_line": number, **identity(line),
                                     "state": literals.get(line, "unrecognized_unknown")})
        state = ("absent_unknown" if count == 0 else "duplicate_unknown" if count != 1
                 else selected[0]["state"])
        result[symbol] = {"state": state, "matching_line_count": count,
                          "line_identities": selected, "identities_truncated": count > len(selected)}
    return result


def crypto_builtin_facts(raw, module_paths=CRYPTO_MODULES):
    """Observe exact Kbuild entries without inferring driver or selftest state."""
    lines, result = raw.split(b"\n"), {}
    for filename, path in module_paths.items():
        count, selected = 0, []
        for number, line in enumerate(lines, 1):
            if line == path.encode("ascii"):
                count += 1
                if len(selected) < 4:
                    selected.append({"physical_line": number, **identity(line)})
        result[filename] = {"path": path, "state": "listed" if count else "not_listed",
                            "matching_line_count": count, "line_identities": selected,
                            "identities_truncated": count > len(selected)}
    return result


def crypto_kernel_inventory(archive, prepare, *, profile="crypto"):
    """Read only present fixed text members, each bound to the old manifest.

    Config selections and delivery declarations are observations, not proof of
    loaded modules, successful probes, crypto selftests or a working engine.
    """
    require(type(profile) is str and profile in ("crypto", "native-control"),
            "unknown fixed kernel inventory profile")
    native = profile == "native-control"
    symbols = NATIVE_CONTROL_SYMBOLS if native else CRYPTO_SYMBOLS
    module_paths = NATIVE_CONTROL_MODULES if native else CRYPTO_MODULES
    source_files = NATIVE_CONTROL_SOURCE_FILES if native else CRYPTO_SOURCE_FILES
    names = {item.filename for item in archive.infolist() if not item.is_dir()}
    presence = {name: PREFIX + path in names for name, path in CRYPTO_MEMBERS.items()}
    result = {
        "scope": ("fixed-native-control-config-builtin-and-delivery-declarations" if native
                  else "fixed-qce-config-builtin-and-delivery-declarations"),
        "observation_complete": False, "status": "not_observed",
        "upstream_reference_commit": CRYPTO_SOURCE_COMMIT, "upstream_reference_files": source_files,
        "candidate_member_presence": {PREFIX + path: presence[name]
                                      for name, path in CRYPTO_MEMBERS.items()},
        "members_read": {}, "manifest_identity_bound_to_prepare": False,
        "config_symbols": {symbol: {"state": "not_observed"} for symbol in symbols},
        "builtin_entries": {name: {"path": path, "state": "not_observed"}
                            for name, path in module_paths.items()},
        "delivery_inventory": {"state": "not_observed"},
        "module_payloads_rehashed": False, "kernel_crypto_execution_qualified": False,
        "driver_binding_inferred": False, "selftest_result_inferred": False,
    }
    if native:
        result.update({"native_probe_qualified": False,
                       "native_control_execution_qualified": False,
                       "module_dependency_closure_measured": False,
                       "firmware_execution_qualified": False})
    if not presence["bundle.json"]:
        result["unavailable_reason"] = "manifest-not-observed"
        return result
    leaves = prepare.get("bundle_leaves")
    summary = prepare.get("icc_kernel_bundle")
    require(type(leaves) is dict and type(summary) is dict, "crypto-prepared-leaf-inventory")
    raw_manifest = member(archive, CRYPTO_MEMBERS["bundle.json"], MIB)
    manifest_id = identity(raw_manifest)
    require(manifest_id == pair(leaves.get("bundle.json")) == pair(summary.get("manifest")),
            "crypto-manifest-identity")
    manifest = object_json(raw_manifest)
    public = manifest.get("public_files")
    rows = manifest.get("modules")
    require(type(public) is dict and type(rows) is list and len(rows) <= 128 and
            all(type(row) is dict and type(row.get("filename")) is str and
                0 < len(row["filename"]) <= 128 for row in rows), "crypto-manifest-inventory")
    result["members_read"][PREFIX + CRYPTO_MEMBERS["bundle.json"]] = manifest_id
    result["manifest_identity"] = manifest_id
    result["manifest_identity_bound_to_prepare"] = True
    filenames = [row["filename"] for row in rows]
    targets = {}
    for filename in module_paths:
        relative = "modules/" + filename
        targets[filename] = {
            "manifest_row_count": filenames.count(filename),
            "manifest_public_file_present": relative in public,
            "archive_member_present": PREFIX + "inputs/icc-bundle/" + relative in names,
            "payload_independently_rehashed": False,
        }
    result["delivery_inventory"] = {
        "state": "observed_declarations", "manifest_module_count": len(rows),
        "manifest_exact_usb21_filenames": filenames == list(MODULE_FILES),
        "targets": targets,
    }
    for name in ("config", "modules.builtin"):
        if not presence[name]:
            continue
        raw = member(archive, CRYPTO_MEMBERS[name], MIB)
        got = identity(raw)
        require(got == pair(leaves.get(name)) == pair(public.get(name)),
                "crypto-text-leaf-identity")
        result["members_read"][PREFIX + CRYPTO_MEMBERS[name]] = got
        if name == "config":
            result["config_symbols"] = crypto_config_facts(raw, symbols)
        else:
            result["builtin_entries"] = crypto_builtin_facts(raw, module_paths)
    result["observation_complete"] = all(presence.values())
    result["status"] = "observed" if result["observation_complete"] else "partial"
    return result


def review_members(archive):
    raw_json = {name: member(archive, name, 2 * MIB) for name in JSON_NAMES}
    docs = {name: object_json(raw) for name, raw in raw_json.items()}
    prepare, finish = docs["prepare.json"], docs["result.json"]
    build, launch, run = (docs[name] for name in ("inputs/build.json", "guest/launch.json", "guest/run.json"))
    for name in ("prepare.json", "result.json", "ufs-result.json", "usb-result.json"):
        record = docs[name]
        require(record.get("workflow_commit") == SOURCE_HEAD
                and record.get("workflow_run_id") == str(SOURCE_RUN)
                and record.get("workflow_run_attempt") == "1", "retained-json-run-association")
    require(prepare.get("phase") == "prepare" and prepare.get("passed") is True
            and finish.get("phase") == "finish" and finish.get("passed") is False,
            "original-prepare-and-failed-finish")
    raw_serial = member(archive, "guest/serial.log", 8 * MIB)
    serial_id = identity(raw_serial)
    snapshots = run.get("observation_snapshot_identities")
    require(type(snapshots) is dict and pair(snapshots.get("serial")) == serial_id,
            "original-consumer-serial-snapshot")
    child = run.get("usb_reference")
    require(type(child) is dict, "retained-consumer-usb-child")
    if "serial" in child:
        require(pair(child["serial"]) == serial_id, "usb-child-serial-snapshot")
    plan = prepare.get("usb_module_plan")
    require(type(plan) is dict, "prepared-usb-plan")
    identities = {PREFIX + name: identity(raw) for name, raw in raw_json.items()}
    identities[PREFIX + "guest/serial.log"] = serial_id
    result = {
        "members_read": identities,
        "original_prepare": record_summary(prepare),
        "original_finish": record_summary(finish),
        "original_build": record_summary(build),
        "original_launch": record_summary(launch),
        "original_consumer": record_summary(run),
        "original_ufs_finish": record_summary(docs["ufs-result.json"]),
        "original_usb_finish": record_summary(docs["usb-result.json"]),
        "original_consumer_usb": usb_summary(child),
        "declared_usb_module_plan": plan_summary(plan),
        "declared_associations": {
            "finish_usb_matches_separate_json": same_json(finish.get("usb_reference"), docs["usb-result.json"]),
            "finish_ufs_matches_separate_json": same_json(finish.get("ufs_reference"), docs["ufs-result.json"]),
            "build_plan_matches_prepare": same_json(build.get("usb_module_plan"), plan),
            "launch_plan_matches_prepare": same_json(launch.get("usb_module_plan"), plan),
            "run_plan_matches_prepare": same_json(run.get("usb_module_plan"), plan),
            "launch_and_run_input_identities_match_build": (
                same_json(launch.get("artifacts"), build.get("artifacts")) and
                same_json(run.get("artifacts"), build.get("artifacts"))),
        },
        "serial_observation": {
            **serial_id, "lf_count": raw_serial.count(b"\n"),
            "physical_line_count": raw_serial.count(b"\n") + int(bool(raw_serial) and not raw_serial.endswith(b"\n")),
            "declared_snapshot_identity_matches": True,
            "consumer_child_has_serial_identity": "serial" in child,
            **serial_records(raw_serial),
        },
        "kernel_probe_observations": probe_observations(raw_serial),
        "crypto_kernel_inventory": crypto_kernel_inventory(archive, prepare),
        "native_control_kernel_inventory": crypto_kernel_inventory(
            archive, prepare, profile="native-control"),
        "bundle_payloads_rehashed": False,
        "qemu_elf_rehashed": False,
        "trace_or_disk_read": False,
        "domain_validator_imported_or_executed": False,
        "original_runtime_requalified": False,
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "run-metadata", "job-metadata", "artifact-metadata", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    report = {"schema": "tb371fc-usb-failed-run-artifact-data-review-v1",
              "diagnostic_completed": False, "original_source_passed": False,
              "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
              "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
              "payload_execution_performed": False, "guest_rerun_performed": False,
              "raw_log_emitted": False, "started_utc": datetime.now(timezone.utc).isoformat()}
    status, retained = 1, {}
    try:
        require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
                and os.environ.get("GITHUB_EVENT_NAME") == "push"
                and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
                and os.environ.get("GITHUB_REF") == READER_BRANCH
                and re.fullmatch(r"[0-9a-f]{40}", os.environ.get("GITHUB_SHA", ""))
                and re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", "")),
                "reader-normal-data-workflow")
        for name, path in (("reader_source", Path(__file__)), ("run_api", args.run_metadata),
                           ("job_api", args.job_metadata), ("artifact_api", args.artifact_metadata)):
            retained[name] = (path, snapshot(path, 2 * MIB))
        run, job, artifact = (object_json(retained[name][1]) for name in ("run_api", "job_api", "artifact_api"))
        report["source"] = api_binding(run, artifact, job)
        zip_raw = snapshot(args.archive, ZIP_PIN["bytes"])
        archive, zip_summary = open_archive(zip_raw)
        with archive:
            report["archive"] = {**ZIP_PIN, **zip_summary}
            report.update(review_members(archive))
        for name, (path, raw) in retained.items():
            require(snapshot(path, 2 * MIB) == raw, "retained-reader-or-metadata-changed")
        require(snapshot(args.archive, ZIP_PIN["bytes"]) == zip_raw, "retained-archive-changed")
        report["retained_inputs"] = {name: identity(raw) for name, (_, raw) in retained.items()}
        report["original_archive_verified_unchanged"] = True
        report["diagnostic_completed"] = True
        status = 0
    except Exception as error:
        report["diagnostic_completed"] = False
        report["error"] = {"type": type(error).__name__}
        # Only our fixed validation labels are emitted; arbitrary exception data is not.
        if type(error) is ValueError and re.fullmatch(r"[a-z0-9-]{1,96}", str(error)):
            report["error"]["label"] = str(error)
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    raw = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > REPORT_LIMIT:
        report = {"schema": report["schema"], "diagnostic_completed": False,
                  "original_source_passed": False, "raw_log_emitted": False,
                  "error": {"label": "finite-report-budget"}, "unemitted_report_identity": identity(raw)}
        raw = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("ascii")
        status = 1
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "review.json").open("xb") as stream:
        stream.write(raw)
    print(raw.decode("utf-8"), end="")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
