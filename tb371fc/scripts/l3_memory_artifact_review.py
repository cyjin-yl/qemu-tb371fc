#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read a fixed public artifact cohort without running a guest.

The default historical #197 route keeps its eight-member snapshot-success
contract. The reviewed ff50 decoder reconstructs the retained snapshot and
the payload layer observes only the three 0008 formats and snapshot-local order.

The explicit --census route selects the separate corrected #200 cohort and
seven retained members. That cohort requires exactly one extractor error in
the entire original serial, then independently decodes the census. It never
synthesizes or reads a snapshot member, treats a transport error as memory
success, associates output order with seq0, or replays the strict L3 validator.
The separate --native-videocc-census route selects corrected #202, requires
snapshot success plus the same-serial census, and checks the declared native
VIDEOCC phases and command selection against fixed 39d9/46a source contracts.
It does not replay driver probes or independently read the config, DT or model.
The fourth --native-venus-v2-runtime route selects fixed #207 and the reviewed
43b V2 decoder. It checks N32/root/header declarations without importing a second
consumer or replaying its graph, module loading or probe validators. The new
global_synced_at_open boolean describes only that one snapshot open, never seq0.
The fifth --native-venus-discovery-runtime route selects the later bb28 run and
its corrected discovery C declaration. It uses the same two reviewed decoders
and derives census and source-message observations from that run's own serial.
No trace, device, consumer helper or runtime source is opened.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import sys
from types import ModuleType
import zipfile

REPOSITORY = "cyjin-yl/qemu-tb371fc"
REPOSITORY_ID = 1468024382
SOURCE_RUN = 48984465641
SOURCE_HEAD = "53d970d3e1c055a075f9b9e42b20467383d701cd"
SOURCE_TREE = "5ba4f5872e191ac2c9ddc7aeb2c98c648661583d"
SOURCE_BRANCH = "codex/native-mdss-l3-memory-runtime-20261212-847964cc"
READER_BRANCH = "refs/heads/codex/l3-memory-artifact-review-20261212-847964cc"
ARTIFACT_ID = 16621077065
ARTIFACT_NAME = "tb371fc-cpufreq-runtime-" + SOURCE_HEAD + "-1"
ZIP_PIN = {"bytes": 18118569,
           "sha256": "d413a8f08e4d3e5f7bff440bf250380a744a5075ec83b37227b140340b76f8ff"}
PREFIX = "cpufreq-runtime/"
MEMBER_PINS = {
    "prepare.json": {"bytes": 103464, "sha256": "0bc2e479ea046efb4487b9b51bec227733a6e919ac7f5a6efc60fd3a79485657"},
    "inputs/build.json": {"bytes": 93386, "sha256": "c329f4e51afe75f1908c209302284210dd35fc72451d6e0fd68250f714189c3b"},
    "guest/launch.json": {"bytes": 108610, "sha256": "3be8833a95d64fbd2378421aa2113f7f8f7f96b03e5b14ce4e49156b3c40e331"},
    "guest/run.json": {"bytes": 209565, "sha256": "dceb73e779f461cb53a5af7337493a3eb5e61c46929aadea450d253659a006d4"},
    "guest/serial.log": {"bytes": 321255, "sha256": "84c459610ac925f4a4a363031db306bb8a3f7b40368b19725b05ff64f095efa6"},
    "guest/l3-icc-memory-snapshot.bin": {"bytes": 50996, "sha256": "6d05cca7a0bd7102256808f46f893f668eeb4add7cac322533a10d861fd44207"},
    "inputs/icc-bundle/bundle.json": {"bytes": 86725, "sha256": "cc9d457278687595a57bffc6b8f77ae40befa7ef4441395b09516b8025165fed"},
    "inputs/init": {"bytes": 72744, "sha256": "82bcfea1f6b0ff1277639d0ea2d13064e1795a78d77260089f13e9e2f316ccb4"},
}
LINUX_COMMIT = "ff50a90aaf03abe122d885289ce47e42a01c8c3d"
LINUX_TREE = "1c469fca687be3f8b4f7c639106fac1e6e98b5af"
LINUX_PREFIX = "scripts/research/system-kernel/research7-rpmh-clock/"
DECODER_PATH = LINUX_PREFIX + "l3_icc_memory_transport.py"
DECODER_PIN = {"bytes": 10107, "sha256": "edde08bf67f7d979ae93e2c576a80444cb77e535d6bec133848287142de3e158"}
C_PIN = {"bytes": 135067, "sha256": "22cf4fcffa40940a3e99db94c289ded11fb736366c438deb29778119d11c524c"}
CONSUMER_PIN = {"bytes": 459255, "sha256": "f02b8aeeadfd634828c77e3eeb9843fb09c9d1e0154b6418ea38e138e380d315"}
PATCH_PATH = "mainline-port/backports/linux-6.12/icc-bundle/0008-interconnect-snapshot-l3-init-floor.patch"
PATCH_PIN = {"bytes": 7754, "sha256": "a5e309a7481996eb0e7d63527b6eee812c55c07d952bec573be050520df1e973"}
PROFILE = "mm8013-ktz-pdc-llcc-adc5-28-tsens-cpufreq-reference-v1"
MEMORY_PROFILE = "icc-l3-floor-memory-snapshot-v1"
MODULE_PROFILE = "usb-qce-hash-bwmon-msm28-v1"
SNAPSHOT_NAME = "l3-icc-memory-snapshot.bin"
FIELDS = (
    "l3_icc_memory_snapshot_extract_configuration",
    "l3_icc_memory_snapshot_extract_init",
    "l3_icc_memory_snapshot_extract_capture",
    "l3_icc_memory_snapshot_extract_result",
)
MIB = 1024 * 1024
REPORT_LIMIT = 128 * 1024
SNAPSHOT_LIMIT = 73823
PAYLOAD_LIMIT = 73728
RECORD_LIMIT = 257
LINE_LIMIT = 511
PAIR_LIMIT = 128
PAIR_SAMPLE_LIMIT = 16
ISSUE_SAMPLE_LIMIT = 8
REQUEST_LIMIT = 64
SCHEMA = "tb371fc-l3-memory-artifact-review-v1"
PAYLOAD_SCHEMA = "tb371fc-l3-memory-payload-observation-v1"
PAYLOAD_MARKER = b"TB371FC_L3_ICC_DIAGNOSTIC_V1 "
HEADER_MARKER = "TB371FC_L3_ICC_MEMORY_SNAPSHOT_V1"
L3_FAILURE_PREFIX = ("selected CPU transition lacks the derived L3 request; "
                     "unresolved ICC sync floor is not a pass; diagnostic=")
RESULT_FALSE = (
    "qualified", "runtime_qualified", "physical_qualified", "live_seq0_associated",
    "complete_capture_proven", "icc_causality_proven", "synchronous_console_cause_proven",
)
TRANSPORT_FALSE = (
    "qualified", "snapshot_timestamp_available", "live_seq0_associated",
    "source_or_binary_identity_authenticated", "icc_causality_proven",
    "complete_capture_proven", "runtime_qualified", "physical_qualified",
    "raw_snapshot_or_serial_in_report",
)
SCOPE_FALSE = (
    "qualified", "original_runtime_requalified", "guest_rerun_performed", "payload_execution_performed",
    "consumer_imported_or_executed", "kernel_patch_executed", "strict_l3_recomputed",
    "legacy184_recomputed", "live_seq0_associated", "complete_capture_proven",
    "icc_causality_proven", "synchronous_console_cause_proven", "effective_l3_clock_verified",
    "physical_qualified", "runtime_qualified", "gpu_qualified", "raw_serial_or_snapshot_emitted",
    "trace_member_read", "config_or_image_bytes_read", "cms_or_depmod_reverification_performed",
    "original_runtime_fd_reopened", "original_capture_inode_reobserved",
    "original_runtime_source_files_reobserved", "producer_source_bytes_read",
    "private_preflight_or_operation_receipts_read",
)

# The transport file is byte-identical in later checkouts. Its original fixed
# provenance must not be confused with the runtime consumer's LINUX_COMMIT.
TRANSPORT_ORIGIN_COMMIT = "ff50a90aaf03abe122d885289ce47e42a01c8c3d"
TRANSPORT_ORIGIN_TREE = "1c469fca687be3f8b4f7c639106fac1e6e98b5af"
CENSUS_PATH = LINUX_PREFIX + "l3_icc_provider_census.py"
CENSUS_PIN = {"bytes": 21990,
              "sha256": "07d5b1dffd667a11322a839c7cd993dc8926f1cfd9f02d002a56276d82274aa7"}
CENSUS_ORIGIN_COMMIT = "975e1a0096b46e8769ab3ff2b6699c906341b289"
CENSUS_ORIGIN_TREE = "bbec771344e595ed624d4542929368be80e1b98b"
CENSUS_C_PIN = {"bytes": 154686,
                "sha256": "d5e8ff4633837b499376ecd179ccba22c8b18d20646742884b7c1ca8244b7342"}
# This distinct cohort is selected only by --census. The historical constants
# above remain the default snapshot-success contract. Mode is an explicit pin,
# never inferred from a missing member or from a decoder exception.
CENSUS_READER_BRANCH = "refs/heads/codex/l3-provider-census-artifact-review-20261212-847964cc"
CENSUS_COHORT_PIN = {
    "transport_mode": "extractor-error",
    "run": 48997179278,
    "head": "3566f4eb13c1eb85c07a79efaab8f70bf99edef2",
    "tree": "efca3b18aa1e36083dbe5bba53c47607b954e206",
    "branch": "codex/l3-icc-provider-census-runtime-20261212-847964cc",
    "artifact_id": 16625979674,
    "artifact_name": "tb371fc-cpufreq-runtime-3566f4eb13c1eb85c07a79efaab8f70bf99edef2-1",
    "zip": {"bytes": 17986221,
            "sha256": "f27bb6a6e87057d9ea1462bad7d2ec7e7aa4bbf09ef03d3eaa831911ca6aa05d"},
    "archive_regular_files": 106,
    "members": {
        "prepare.json": {"bytes": 103685, "sha256": "d0d42cbfc97d6c052f6e787b871747680b5cd22b3d5948da913a571abacfdf55"},
        "inputs/build.json": {"bytes": 93386, "sha256": "33d8fa265c58c299b6f9ab23fdb07cf1753601a16f7c5b58ab134ce4768cb88c"},
        "guest/launch.json": {"bytes": 108610, "sha256": "72c943cc661a119c67788f5a92be5d36e5fe6c6e592e2a1a749311fba92c360f"},
        "guest/run.json": {"bytes": 206851, "sha256": "cde399afb163a3100392656f7e229dfb629de7a9da6c556d3b399700f8c9659f"},
        "guest/serial.log": {"bytes": 232970, "sha256": "65030fbd6dd1c3280a136edbb86d6d5a2e13a868f61f9c5aca270a096659d319"},
        "inputs/icc-bundle/bundle.json": {"bytes": 86725, "sha256": "cc9d457278687595a57bffc6b8f77ae40befa7ef4441395b09516b8025165fed"},
        "inputs/init": {"bytes": 73808, "sha256": "38f291a0addf23d0729dfa2571f9b2cfa1090a267021dbb5e44faa5fcba02e8b"},
    },
    "runtime_linux": {
        "commit": "ccfccb2c0a9c9047cbf1e51e54e5764d587b60a1",
        "tree": "c9e3c274f2befc212721708676798223802bb993",
        "c_source": dict(CENSUS_C_PIN),
        "consumer_source": {"bytes": 459255,
                            "sha256": "932ec3665995d9bac8ffc90ef96b36ecae09a9c187500798e51ef7e07ab8f668"},
    },
}
# The checkout provides the two reviewed decoders, not the runtime consumer.
# Source byte identities are reobserved here; checkout Git metadata is not.
CENSUS_DECODER_CHECKOUT = {
    "commit": "46aabe64cbd578a1aa8a732433649073ad255bce",
    "tree": "83f44e1b61628f1da28bd1ce4ef2f372b7fcc394",
}

# The third, explicit cohort succeeded in snapshot transport and also emitted
# the census. Its native VIDEOCC declarations use 39d9, never the old 4409 ELF.
NATIVE_VIDEOCC_READER_BRANCH = "refs/heads/codex/native-videocc-census-artifact-review-20261212-847964cc"
NATIVE_VIDEOCC_COHORT_PIN = {
    "transport_mode": "snapshot",
    "run": 49001719415,
    "head": "190bd3dd4fae8099f4404c1034b653da5da1fc3a",
    "tree": "3fc45f919e7253470bcb59e20b656c8880b83750",
    "branch": "codex/native-videocc-provider-census-20261212-847964cc",
    "artifact_id": 16627599632,
    "artifact_name": "tb371fc-cpufreq-runtime-190bd3dd4fae8099f4404c1034b653da5da1fc3a-1",
    "zip": {
        "bytes": 18167199,
        "sha256": "cf16f0405a1c353a2a2c0796f8f6956b04d4628e874f144671e84da5671b3ec1"
    },
    "archive_regular_files": 107,
    "members": {
        "prepare.json": {
            "bytes": 109041,
            "sha256": "cf4d1fe13de3348c5408169b8533b81a6ffb81813000ebc7393cdb5dfd7df3d9"
        },
        "inputs/build.json": {
            "bytes": 97166,
            "sha256": "602194f1f4de7bbacedf9f9f62432b27f08db8fca21173aa20e5b18d882ac9e4"
        },
        "guest/launch.json": {
            "bytes": 113658,
            "sha256": "5a7822fdd4f7fbf66f046179cca222dd67e8e66cac267c6e0b718161cfa687b1"
        },
        "guest/run.json": {
            "bytes": 214679,
            "sha256": "b4333b1adff23a77e9ce2b54f1ddea73f0e54b8a691c09384f955f9129324716"
        },
        "guest/serial.log": {
            "bytes": 345070,
            "sha256": "cedfee87205b22d86a38982d0bd65abd2ae8419be58fe7584a655dd16132e752"
        },
        "guest/l3-icc-memory-snapshot.bin": {
            "bytes": 51003,
            "sha256": "1a38d61187fcc309c4f234e094bbc45e9bd7fef6d2f3d291fe5bd26f151eb9b0"
        },
        "inputs/icc-bundle/bundle.json": {
            "bytes": 86725,
            "sha256": "cc9d457278687595a57bffc6b8f77ae40befa7ef4441395b09516b8025165fed"
        },
        "inputs/init": {
            "bytes": 73808,
            "sha256": "38f291a0addf23d0729dfa2571f9b2cfa1090a267021dbb5e44faa5fcba02e8b"
        }
    },
    "runtime_linux": {
        "commit": "46aabe64cbd578a1aa8a732433649073ad255bce",
        "tree": "83f44e1b61628f1da28bd1ce4ef2f372b7fcc394",
        "c_source": {
            "bytes": 154686,
            "sha256": "d5e8ff4633837b499376ecd179ccba22c8b18d20646742884b7c1ca8244b7342"
        },
        "consumer_source": {
            "bytes": 473243,
            "sha256": "95e592e5b6cdb219fb0a99dbe0439b879f8813a9d81debd9847928fcdce0ea80"
        }
    }
}


# Fourth fixed cohort: V2 memory transport and the explicit N32 Venus runtime.
# Runtime declarations are cross-linked; this reader opens only the eight members.
NATIVE_VENUS_V2_READER_BRANCH = "refs/heads/codex/l3-venus-v2-runtime-review-20261212-847964cc"
V2_DECODER_CHECKOUT = {
    "commit": "43b449e43433ccdbd7dc69241b78a33ebf0d388c",
    "tree": "1da2d32e0161b7a1d855ed1dd01af63c2d0b79cc",
}
V2_DECODER_PIN = {"bytes": 10873,
                  "sha256": "9c24cec59aae8e0c9e02550ef59ae50f937f3602e390c924e3e217b01f83a702"}
V2_C_PIN = {"bytes": 167435,
            "sha256": "52a23714e157a0664271feed1bbc8fae95212b26b3f0c6ee2581a4f9bfd0e597"}
V2_HEADER_MARKER = "TB371FC_L3_ICC_MEMORY_SNAPSHOT_V2"
NATIVE_VENUS_V2_COHORT_PIN = {
    "transport_mode": "snapshot", "archive_regular_files": 113,
    "run": 49041698712,
    "head": "a97c698472575a89b624540dfe6bfb2d1f98242e",
    "tree": "b361959eb5078220adf6d305a4fb8ff55a60c465",
    "branch": "codex/native-venus-v2-runtime-20261212-847964cc",
    "artifact_id": 16645856321,
    "artifact_name": "tb371fc-cpufreq-runtime-a97c698472575a89b624540dfe6bfb2d1f98242e-1",
    "zip": {"bytes": 18509503,
            "sha256": "fb052631ba3efad6d1a392585656bc8eeb99ebf38a1ce6a32e5e36d429dcb36b"},
    "members": {
        "prepare.json": {"bytes": 133918, "sha256": "fd4fbd24d6a8086aba133955e88fbedc5168e09511ce69be85ed501930b95305"},
        "inputs/build.json": {"bytes": 156746, "sha256": "02eab4f7549e2652095e756b5b359c8715e7ff7bd3f12f596d7a9a61be09188f"},
        "guest/launch.json": {"bytes": 174923, "sha256": "dbd05de6940f1ca9a08104abe6e2533c0a774106c398e4c5642dd263418940c4"},
        "guest/run.json": {"bytes": 283779, "sha256": "82472bfebf92e1f38f0a9241fa3c6095edc6d336603c77ff227b45965b142a6e"},
        "guest/serial.log": {"bytes": 351370, "sha256": "dd774bf35f733ed19d4dd74a93df7660c7000fcfbb687f8e42dff28e3d4ad7b5"},
        "guest/l3-icc-memory-snapshot.bin": {"bytes": 50988, "sha256": "6fe8bf9153351823dd347c61c05f7f2e0a8beac3e3fb0ec5ba84b66bdac7ea4a"},
        "inputs/icc-bundle/bundle.json": {"bytes": 134662, "sha256": "c2c23dc3b8d6d1fdeb62ab32b8e979861f8c4b55d975e8dc29993255f4eeebd1"},
        "inputs/init": {"bytes": 140008, "sha256": "dc6bf44fbf8f8b3a5cdd08f1889e1c3f0290e004465b0439ba5e5a0e65ce3e95"},
    },
    "runtime_linux": {
        **V2_DECODER_CHECKOUT, "c_source": dict(V2_C_PIN),
        "consumer_source": {"bytes": 562249,
                            "sha256": "4c6ac3f6cc71d587f9e66022244b1207d44f32e90e13560c64c67d2bcbd3d76b"},
    },
}

# Fifth fixed cohort: the later discovery correction changes the runtime C and
# retained inputs. Its two decoders are byte-identical to the fixed 43b checkout.
# The 113-file count is an uploader declaration until open_archive checks it.
NATIVE_VENUS_DISCOVERY_READER_BRANCH = "refs/heads/codex/l3-venus-discovery-runtime-review-20261213-847964cc"
DISCOVERY_LINUX_CHECKOUT = {
    "commit": "52ace76cf705c8ecf2e24ef39c5a77c2ec8c56a1",
    "tree": "bfc61f4b97f462b1e96f5d02405edffea913cafa",
}
DISCOVERY_C_PIN = {"bytes": 170003,
                   "sha256": "35e8cecb2fe88e12d5fc0e3b258ea2366fa96e7c4648008ff47b1c17f4d713c3"}
NATIVE_VENUS_DISCOVERY_COHORT_PIN = {
    "transport_mode": "snapshot", "archive_regular_files": 113,
    "run": 49050336504,
    "head": "bb28a0c2a25ce0b3f8d21ec7461d389a6e2644de",
    "tree": "54f2c7daf85bec8950c6ed77bf1466897c577cbf",
    "branch": "codex/native-venus-v2-runtime-20261212-847964cc",
    "artifact_id": 16649088600,
    "artifact_name": "tb371fc-cpufreq-runtime-bb28a0c2a25ce0b3f8d21ec7461d389a6e2644de-1",
    "zip": {"bytes": 18465456,
            "sha256": "41be731f65293785ff13d79c8b35bcb42e78306b5cc7ea35eb43fe218e0c6867"},
    "members": {
        "prepare.json": {"bytes": 133918, "sha256": "c2095fd4aaedf35befac68f2bc1a1c11ca55391d73c1f71abe077f352f505780"},
        "inputs/build.json": {"bytes": 156746, "sha256": "dd76ae65cf392a0d527704b9334cf397b21f791a37bfa54c17447348f1b81e68"},
        "guest/launch.json": {"bytes": 174940, "sha256": "27b396499fc48ec3a2e19351aa7c211ea7d8276a8360a06c3a2deb2d15ded4be"},
        "guest/run.json": {"bytes": 283870, "sha256": "0a62036cd9dcf0ffa0daf0e504b1cb0a4a0a923c382059f11124af8ec87c8c79"},
        "guest/serial.log": {"bytes": 351462, "sha256": "5dbe18f38ab9668c94f8c60e50c1e63a4baf0de01415f067ad6e1c8b02d0dc9d"},
        "guest/l3-icc-memory-snapshot.bin": {"bytes": 50996, "sha256": "d4e5bd70998130828f1ce2f154cd2d4a796c627414c349937b86bace07a5ebec"},
        "inputs/icc-bundle/bundle.json": {"bytes": 134662, "sha256": "c2c23dc3b8d6d1fdeb62ab32b8e979861f8c4b55d975e8dc29993255f4eeebd1"},
        "inputs/init": {"bytes": 140064, "sha256": "3accae888dae80c2ffc984a613c01e8572ee45af530d3f7bfb657a08c411718b"},
    },
    "runtime_linux": {
        **DISCOVERY_LINUX_CHECKOUT, "c_source": dict(DISCOVERY_C_PIN),
        "consumer_source": {"bytes": 562249,
                            "sha256": "096c59e920603ceba033b91f3313fd10df10e149e15632ad66c425528b94dd96"},
    },
}

CENSUS_SCOPE_FALSE = (
    "atomic_snapshot", "managed_flag_observed", "state_callback_proven",
    "icc_global_synced_observed", "pending_set_complete", "snapshot_time_associated",
    "seq0_associated", "icc_cause_proven", "runtime_qualified", "physical_qualified",
)

def require(condition, label):
    if not condition:
        raise ValueError(label)


def identity(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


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


def same_json(left, right):
    return json.dumps(left, sort_keys=True, separators=(",", ":"), allow_nan=False) == \
        json.dumps(right, sort_keys=True, separators=(",", ":"), allow_nan=False)



def snapshot_cohort():
    """Keep the preexisting default constants and owned identity fixtures."""
    return {
        "transport_mode": "snapshot", "archive_regular_files": None,
        "run": SOURCE_RUN, "head": SOURCE_HEAD, "tree": SOURCE_TREE, "branch": SOURCE_BRANCH,
        "artifact_id": ARTIFACT_ID, "artifact_name": ARTIFACT_NAME, "zip": ZIP_PIN,
        "members": MEMBER_PINS,
        "runtime_linux": {"commit": LINUX_COMMIT, "tree": LINUX_TREE,
                          "c_source": C_PIN, "consumer_source": CONSUMER_PIN},
    }


def census_cohort_binding(*, cohort=None, native_venus_v2=False, native_venus_discovery=False):
    """Validate the explicitly selected census cohort; do not fall back."""
    require(type(native_venus_v2) is bool and type(native_venus_discovery) is bool
            and (not native_venus_discovery or native_venus_v2), "venus-v2-cohort-selector")
    pin = CENSUS_COHORT_PIN if cohort is None else cohort
    decoder_checkout = V2_DECODER_CHECKOUT if native_venus_v2 else CENSUS_DECODER_CHECKOUT
    c_pin = DISCOVERY_C_PIN if native_venus_discovery else V2_C_PIN if native_venus_v2 else CENSUS_C_PIN
    if native_venus_v2:
        expected = NATIVE_VENUS_DISCOVERY_COHORT_PIN if native_venus_discovery else NATIVE_VENUS_V2_COHORT_PIN
        require(cohort is not None and same_json(pin, expected),
                "venus-v2-explicit-cohort")
    require(type(pin) is dict and type(decoder_checkout) is dict,
            "census-cohort-not-pinned")
    require(set(pin) == {"transport_mode", "archive_regular_files", "run", "head", "tree",
                         "branch", "artifact_id", "artifact_name", "zip", "members", "runtime_linux"}
            and pin["transport_mode"] in ("snapshot", "extractor-error"),
            "census-cohort-pin-schema")
    linux = pin["runtime_linux"]
    require(type(linux) is dict and set(linux) == {"commit", "tree", "c_source", "consumer_source"},
            "census-cohort-linux-schema")
    require(type(pin["run"]) is int and pin["run"] > 0 and pin["run"] != 48984465641
            and type(pin["artifact_id"]) is int and pin["artifact_id"] > 0
            and pin["artifact_id"] != 16621077065
            and pin["head"] != "53d970d3e1c055a075f9b9e42b20467383d701cd"
            and linux["commit"] != TRANSPORT_ORIGIN_COMMIT
            and same_json(linux["c_source"], c_pin),
            "historical-cohort-is-not-census")
    for value in (pin["head"], pin["tree"], linux["commit"], linux["tree"]):
        require(type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value),
                "census-cohort-source-id")
    require(type(pin["branch"]) is str and re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", pin["branch"])
            and type(pin["artifact_name"]) is str
            and re.fullmatch(r"[A-Za-z0-9._-]{1,200}", pin["artifact_name"]),
            "census-cohort-label")
    require(type(pin["archive_regular_files"]) is int and 0 < pin["archive_regular_files"] <= 128,
            "census-archive-file-count")
    pair(pin["zip"]); pair(linux["consumer_source"])
    expected = set(MEMBER_LIMITS)
    if pin["transport_mode"] == "extractor-error":
        expected.remove("guest/" + SNAPSHOT_NAME)
    require(type(pin["members"]) is dict and set(pin["members"]) == expected,
            "census-selected-member-inventory")
    for name, wanted in pin["members"].items():
        require(type(wanted) is dict and set(wanted) == {"bytes", "sha256"},
                "census-member-pin-shape")
        require(0 < pair(wanted)["bytes"] <= MEMBER_LIMITS[name], "census-member-pin-budget")
    require(set(decoder_checkout) == {"commit", "tree"}
            and all(type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value)
                    for value in decoder_checkout.values()),
            "census-decoder-checkout-declaration")
    return {
        "transport_mode": pin["transport_mode"],
        "selected_payload_member_count": len(pin["members"]),
        "runtime_linux_commit": linux["commit"], "runtime_linux_tree": linux["tree"],
        "runtime_c_source_declaration": dict(linux["c_source"]),
        "runtime_consumer_source_declaration": dict(linux["consumer_source"]),
        "decoder_source_checkout_declaration": dict(decoder_checkout),
        "decoder_checkout_git_metadata_reobserved": False,
        "original_runtime_source_files_reobserved": False,
        "cohort_matches_fixed_reader_pins": True,
    }

def load_census_decoder(raw, path):
    require(type(raw) is bytes and identity(raw) == CENSUS_PIN, "fixed-census-decoder-source")
    module = ModuleType("reviewed_l3_icc_provider_census")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    require(callable(getattr(module, "decode_census", None)), "fixed-census-decoder-interface")
    return module


def review_census(serial, transport, decoder, *, after_error=False):
    """Keep the complete bounded decoder report, including all output samples."""
    value = decoder.decode_census(serial)
    require(type(value) is dict and value.get("schema") ==
            "tb371fc-l3-icc-provider-census-observation-v1"
            and value.get("protocol_complete") is True
            and value.get("observation_consistent") is True
            and value.get("qualified") is False, "reviewed-census-result")
    require(type(value.get("scope")) is dict and set(value["scope"]) == set(CENSUS_SCOPE_FALSE)
            and all(item is False for item in value["scope"].values())
            and all(value.get(key) is False for key in (
                "source_or_binary_identity_authenticated", "sysfs_reread",
                "driver_probe_succeeded_inferred", "nonactive_is_a_blocker_set", "raw_serial_in_report")),
            "reviewed-census-scope")
    wanted_serial = {**identity(serial),
                     "physical_lines": serial.count(b"\n") + int(bool(serial) and not serial.endswith(b"\n")),
                     "ends_with_newline": serial.endswith(b"\n")}
    require(same_json(value.get("serial_identity"), wanted_serial)
            and same_json(transport.get("serial_identity"), wanted_serial),
            "reviewed-census-original-serial")
    begin = value.get("begin")
    end = transport.get("error") if after_error else transport.get("end")
    require(type(begin) is dict and type(end) is dict
            and type(begin.get("physical_lf")) is int and type(end.get("physical_lf")) is int
            and begin["physical_lf"] > end["physical_lf"] > 0,
            "census-must-follow-memory-transport")
    return value

def open_archive(raw, *, cohort=None):
    selected = snapshot_cohort() if cohort is None else cohort
    require(identity(raw) == selected["zip"], "zip-identity")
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
    if selected["archive_regular_files"] is not None:
        require(regular == selected["archive_regular_files"], "fixed-archive-regular-file-count")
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


def file_snapshot(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= maximum, "snapshot-file")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    before_identity = tuple(getattr(before, key) for key in fields)
    after_identity = tuple(getattr(after, key) for key in fields)
    require(before_identity == after_identity and len(raw) == after.st_size <= maximum,
            "snapshot-changed")
    return raw, after_identity



def api_binding(run, artifact, repository, *, cohort=None):
    selected = snapshot_cohort() if cohort is None else cohort
    require(type(repository.get("id")) is int and repository["id"] == REPOSITORY_ID
            and repository.get("full_name") == REPOSITORY
            and repository.get("private") is False and repository.get("visibility") == "public",
            "public-repository-api")
    require(type(run.get("id")) is int and run["id"] == selected["run"]
            and run.get("head_sha") == selected["head"] and run.get("head_branch") == selected["branch"]
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "push" and run.get("status") == "completed"
            and run.get("conclusion") == "failure"
            and run.get("path") == ".github/workflows/cpufreq-artifact-runtime.yml"
            and type(run.get("repository")) is dict
            and run["repository"].get("full_name") == REPOSITORY
            and type(run["repository"].get("id")) is int
            and run["repository"]["id"] == REPOSITORY_ID
            and type(run.get("head_commit")) is dict
            and run["head_commit"].get("id") == selected["head"]
            and run["head_commit"].get("tree_id") == selected["tree"], "source-run-api")
    require(type(artifact.get("id")) is int and artifact["id"] == selected["artifact_id"]
            and artifact.get("name") == selected["artifact_name"] and artifact.get("expired") is False
            and type(artifact.get("size_in_bytes")) is int
            and artifact["size_in_bytes"] == selected["zip"]["bytes"]
            and artifact.get("digest") == "sha256:" + selected["zip"]["sha256"], "artifact-api")
    association = artifact.get("workflow_run")
    require(type(association) is dict and type(association.get("id")) is int
            and association["id"] == selected["run"] and association.get("head_sha") == selected["head"]
            and association.get("head_branch") == selected["branch"]
            and type(association.get("repository_id")) is int
            and association["repository_id"] == REPOSITORY_ID
            and type(association.get("head_repository_id")) is int
            and association["head_repository_id"] == REPOSITORY_ID, "artifact-run-association")
    return {"run_id": selected["run"], "head": selected["head"], "tree_from_run_api": selected["tree"],
            "attempt": 1, "event": "push", "original_conclusion": "failure",
            "artifact_id": selected["artifact_id"], "artifact_name": selected["artifact_name"],
            "public_repository": True, "completed_main_log_read": False}


def load_decoder(raw, path, *, native_venus_v2=False):
    require(type(native_venus_v2) is bool, "venus-v2-decoder-selector")
    wanted = V2_DECODER_PIN if native_venus_v2 else DECODER_PIN
    require(type(raw) is bytes and identity(raw) == wanted, "fixed-decoder-source")
    module = ModuleType("reviewed_l3_memory_transport")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    require(callable(getattr(module, "decode_transport", None)), "fixed-decoder-interface")
    return module


class PayloadError(ValueError):
    def __init__(self, code, number, raw):
        self.details = {"code": code, "snapshot_physical_lf": number,
                        "record_identity": identity(raw)}
        super().__init__(code)


U32 = rb"(0|[1-9][0-9]{0,9})"
S32 = rb"(0|-?[1-9][0-9]{0,9})"
DEVICE = rb"([\x21-\x7e]{1,24})"
BEFORE_FIELDS = (
    "call", "src", "dst", "request_dev", "request_tag", "request_enabled",
    "request_peak", "raw_peak", "maximum_dev", "maximum_tag", "scanned", "enabled",
    "scan_complete", "init_peak", "synced", "aggregate_peak",
)
BEFORE = re.compile(re.escape(PAYLOAD_MARKER) + rb"phase=before units=kBps "
    + rb"call=" + U32 + rb" src=" + U32 + rb" dst=" + U32 + rb" request_dev=" + DEVICE
    + rb" request_tag=" + U32 + rb" request_enabled=([01]) request_peak=" + U32
    + rb" raw_peak=" + U32 + rb" maximum_dev=" + DEVICE + rb" maximum_tag=" + U32
    + rb" scanned=" + U32 + rb" enabled=" + U32 + rb" scan_complete=([01]) init_peak=" + U32
    + rb" synced=([01]) aggregate_peak=" + U32 + rb"\n")
AFTER_FIELDS = ("call", "src", "dst", "set_rc", "aggregate_peak")
AFTER = re.compile(re.escape(PAYLOAD_MARKER) + rb"phase=after call=" + U32
    + rb" src=" + U32 + rb" dst=" + U32 + rb" set_rc=" + S32
    + rb" aggregate_peak=" + U32 + rb"\n")
EXHAUSTED = PAYLOAD_MARKER + b"phase=budget_exhausted limit=128 complete=0\n"



def device_observation(value):
    if value == "-":
        return {"kind": "none", "name": "-"}
    if re.fullmatch(r"cpu[0-7]", value):
        return {"kind": "cpu-device-name", "name": value}
    return {"kind": "other-device-token", "identity": identity(value.encode("ascii"))}


def before_observation(row):
    return {**row, "request_dev": device_observation(row["request_dev"]),
            "maximum_dev": device_observation(row["maximum_dev"])}


def finite_ends(rows, limit):
    return rows if len(rows) <= limit else rows[:limit // 2] + rows[-(limit // 2):]


# Fixed public Linux 6.12.114 message formats. These are source references, not
# runtime source bytes re-read by this eight-member data review.
VENUS_MESSAGE_SOURCE_COMMIT = "85d82e0d7c2dfd3e75d34f35b7ebbf41f45c9c4e"
VENUS_MESSAGE_SOURCES = {
    "drivers/base/dd.c": {"bytes": 38838, "sha256": "d7321d96a19b4dbf2fdea8bae5ac3cbd1956a775668c70f34845c6594cab6689"},
    "drivers/base/firmware_loader/main.c": {"bytes": 43901, "sha256": "3978495072e91a47c362f0af8f122860ce6f4ee3a980f7f3ccf32d6b443b5bea"},
    "drivers/media/platform/qcom/venus/pm_helpers.c": {"bytes": 25726, "sha256": "04e8647f7886696f892db754529c722341336f87a4959708a5a8d1278a0a410c"},
    "drivers/media/platform/qcom/venus/firmware.c": {"bytes": 8426, "sha256": "faf2f558e6a3c559f37783956c699a578580e2f8ee30a0bd45514bc4909bb8a6"},
    "drivers/soc/qcom/mdt_loader.c": {"bytes": 13187, "sha256": "135cca918b03f795d31cd12831aa84cab03a21ee39cda8665d09218d2cca5567"},
    "drivers/media/platform/qcom/venus/hfi_venus.c": {"bytes": 41698, "sha256": "89e0dbeac4cf94d200eb9ebfc6a7798079408935cb3f5bdc4109e0c73f634b43"},
}
VENUS_MESSAGE_LINE_LIMIT = 512  # Includes LF and an optional single preceding CR.
VENUS_MESSAGE_SCAN_LIMIT = 1_000_000
VENUS_MESSAGE_SAMPLE_LIMIT = 16
VENUS_MESSAGE_PREFIX = re.compile(
    rb"(?:<[0-7]>)?(?:\[[ ]*[0-9]{1,12}(?:\.[0-9]{1,9})?\][ ]+)?"
    rb"(?:(?P<driver>[A-Za-z0-9_.-]{1,64}) "
    rb"(?P<device>[A-Za-z0-9_.:@+-]{1,96}): )?(?P<message>[ -~]+)")
VENUS_MESSAGE_RC = rb"(?P<rc>0|-?[1-9][0-9]{0,9})"
VENUS_MESSAGE_TOKEN = rb"[!-~]{1,192}"  # Matched but never emitted, including paths.
VENUS_MESSAGE_FORMATS = (
    ("probe-error", rb"probe with driver qcom-venus failed with error " + VENUS_MESSAGE_RC),
    ("probe-defer", rb"Driver qcom-venus requests probe deferral"),
    ("probe-reject", rb"probe with driver qcom-venus rejects match " + VENUS_MESSAGE_RC),
    ("nonlegacy-binding", rb"non legacy binding"),
    ("opp-table-error", rb"invalid OPP table in device tree"),
    ("firmware-load-error", rb"fail to load video firmware"),
    ("firmware-direct-error", rb"Direct firmware load for " + VENUS_MESSAGE_TOKEN
     + rb" failed with error " + VENUS_MESSAGE_RC),
    ("firmware-memory-region-missing", rb"no memory-region specified"),
    ("firmware-memory-region-lookup-error", rb"failed to lookup reserved memory-region"),
    ("mdt-metadata-error", rb"error " + VENUS_MESSAGE_RC + rb" reading firmware "
     + VENUS_MESSAGE_TOKEN + rb" metadata"),
    ("mdt-init-error", rb"error " + VENUS_MESSAGE_RC + rb" initializing firmware " + VENUS_MESSAGE_TOKEN),
    ("mdt-setup-error", rb"error " + VENUS_MESSAGE_RC + rb" setting up firmware " + VENUS_MESSAGE_TOKEN),
    ("mdt-segment-load-error", rb"error " + VENUS_MESSAGE_RC + rb" loading " + VENUS_MESSAGE_TOKEN),
    ("mdt-segment-range-error", rb"segment outside memory range"),
    ("hfi-uc-region-error", rb"invalid setting for UC_REGION"),
    ("hfi-core-reset-error", rb"failed to reset venus core"),
    ("hfi-command-queue-error", rb"write to iface cmd queue failed \(" + VENUS_MESSAGE_RC + rb"\)"),
)


def observe_venus_source_messages(raw):
    """Project listed formats in physical LF order; no probe/errno causality."""
    require(type(raw) is bytes and len(raw) <= MEMBER_LIMITS["guest/serial.log"],
            "venus-message-input-budget")
    cursor = lines = matched = other_device = unattributed = 0
    overlong = controls = rc_out_of_range = 0
    categories, samples, fragment = {}, [], None
    while cursor < len(raw) and lines < VENUS_MESSAGE_SCAN_LIMIT:
        end = raw.find(b"\n", cursor)
        if end < 0:
            fragment = {"physical_lf": lines + 1, "identity": identity(raw[cursor:])}
            cursor = len(raw)
            break
        lines += 1
        wire = raw[cursor:end + 1]
        cursor = end + 1
        if len(wire) > VENUS_MESSAGE_LINE_LIMIT:
            overlong += 1
            continue
        body = wire[:-1]
        if body.endswith(b"\r"):
            body = body[:-1]
        if any(value < 32 or value > 126 for value in body):
            controls += 1
            continue
        prefix = VENUS_MESSAGE_PREFIX.fullmatch(body)
        if prefix is None:
            continue
        for category, pattern in VENUS_MESSAGE_FORMATS:
            message = re.fullmatch(pattern, prefix["message"])
            if message is None:
                continue
            rc = message.groupdict().get("rc")
            rc = None if rc is None else int(rc)
            if rc is not None and not -(2**31) <= rc <= 0:
                rc_out_of_range += 1
                break
            if prefix["driver"] is None:
                unattributed += 1
                break
            if prefix["driver"] != b"qcom-venus" or prefix["device"] != b"aa00000.video-codec":
                other_device += 1
                break
            matched += 1
            row = categories.setdefault(category, {"count": 0, "first_physical_lf": lines,
                                                   "last_physical_lf": lines})
            row["count"] += 1
            row["last_physical_lf"] = lines
            samples.append({"category": category, "physical_lf": lines, "message_errno": rc,
                            "target_driver_matched": True, "target_device_token_matched": True,
                            "line_identity": identity(wire)})
            samples = finite_ends(samples, VENUS_MESSAGE_SAMPLE_LIMIT)
            break
    return {
        "schema": "tb371fc-venus-source-message-observation-v1",
        "serial_identity": identity(raw),
        "source_format_references": {"repository": "gregkh/linux",
                                     "commit": VENUS_MESSAGE_SOURCE_COMMIT,
                                     "files": VENUS_MESSAGE_SOURCES},
        "target": {"driver": "qcom-venus", "device": "aa00000.video-codec"},
        "line_identity_includes_lf_and_any_terminal_cr": True,
        "physical_lf_lines_scanned": lines, "physical_lf_limit": VENUS_MESSAGE_SCAN_LIMIT,
        "line_bytes_limit": VENUS_MESSAGE_LINE_LIMIT,
        "scan_reached_end": cursor == len(raw),
        "format_coverage_complete": cursor == len(raw) and fragment is None
                                    and overlong == controls == rc_out_of_range == 0,
        "unterminated_fragment": fragment,
        "overlong_line_count": overlong, "control_or_nonascii_line_count": controls,
        "out_of_range_errno_line_count": rc_out_of_range,
        "known_message_other_device_count": other_device,
        "known_message_without_device_prefix_count": unattributed,
        "target_message_count": matched,
        "observation_status": "observed" if matched else "not-observed",
        "categories": categories, "samples": samples,
        "sample_limit": VENUS_MESSAGE_SAMPLE_LIMIT, "emitted_sample_count": len(samples),
        "omitted_target_message_count": matched - len(samples),
        "sample_selection": "first eight and last eight target matches in the scanned LF prefix",
        "scope": {
            "physical_serial_order_only": True, "only_listed_formats_recognized": True,
            "other_device_messages_counted_as_target": False, "raw_lines_or_paths_emitted": False,
            "source_bytes_reobserved": False, "complete_capture_proven": False,
            "single_probe_attempt_associated": False, "probe_callback_entry_proven": False,
            "probe_success_proven": False, "message_errno_is_probe_errno": False,
            "firmware_or_hfi_success_proven": False, "failure_cause_inferred": False,
            "seq0_associated": False, "runtime_qualified": False, "physical_qualified": False,
        },
    }



def observe_snapshot_payload(snapshot, snapshot_format, *, native_venus_v2=False):
    """Observe source-format records in one decoded prefix, not a live time window."""
    require(type(native_venus_v2) is bool, "venus-v2-payload-selector")
    require(type(snapshot) is bytes and 0 < len(snapshot) <= SNAPSHOT_LIMIT
            and type(snapshot_format) is dict, "payload-input-shape")
    keys = {"header_identity", "payload_identity", "committed_records", "committed_bytes",
            "capture_failed", "record_limit", "record_bytes_limit", "payload_bytes_limit",
            "header_bytes_limit", "payload_fields_interpreted", "request_pairing_checked"}
    if native_venus_v2:
        keys.add("global_synced_at_open")
        require(type(snapshot_format.get("global_synced_at_open")) is bool,
                "payload-global-synced-at-open-type")
    require(set(snapshot_format) == keys and
            type(snapshot_format["committed_records"]) is int and
            0 <= snapshot_format["committed_records"] <= RECORD_LIMIT and
            type(snapshot_format["committed_bytes"]) is int and
            0 <= snapshot_format["committed_bytes"] <= PAYLOAD_LIMIT and
            type(snapshot_format["capture_failed"]) is bool and
            snapshot_format["payload_fields_interpreted"] is False and
            snapshot_format["request_pairing_checked"] is False and
            same_json({key: snapshot_format[key] for key in
                       ("record_limit", "record_bytes_limit", "payload_bytes_limit", "header_bytes_limit")},
                      {"record_limit": RECORD_LIMIT, "record_bytes_limit": LINE_LIMIT,
                       "payload_bytes_limit": PAYLOAD_LIMIT, "header_bytes_limit": 95}),
            "payload-decoder-contract")
    if native_venus_v2:
        header = (V2_HEADER_MARKER + " records=" + str(snapshot_format["committed_records"])
                  + " bytes=" + str(snapshot_format["committed_bytes"])
                  + " capture_failed=" + str(int(snapshot_format["capture_failed"]))
                  + " synced_at_open=" + str(int(snapshot_format["global_synced_at_open"])) + "\n").encode("ascii")
    else:
        header = (HEADER_MARKER + " committed_records=" + str(snapshot_format["committed_records"])
                  + " committed_bytes=" + str(snapshot_format["committed_bytes"])
                  + " capture_failed=" + str(int(snapshot_format["capture_failed"])) + "\n").encode("ascii")
    require(snapshot.startswith(header) and len(header) <= 95, "payload-decoded-header")
    payload = snapshot[len(header):]
    require(identity(header) == pair(snapshot_format["header_identity"])
            and identity(payload) == pair(snapshot_format["payload_identity"])
            and len(payload) == snapshot_format["committed_bytes"]
            and (not payload or payload.endswith(b"\n")), "payload-decoded-identity")
    rows = [part + b"\n" for part in payload.split(b"\n")[:-1]] if payload else []
    # Only physical LF is a record delimiter; reject all other control bytes.
    require(len(rows) == snapshot_format["committed_records"] and len(rows) <= RECORD_LIMIT,
            "payload-decoded-record-count")
    pairs, pending, budget = [], None, None
    issues = ([{"kind": "capture-failed-prefix", "snapshot_physical_lf": 1,
                "record_identity": identity(header)}] if snapshot_format["capture_failed"] else [])
    next_call = 1
    scanned_partial = synced_true = set_errors = 0
    for ordinal, wire in enumerate(rows, 1):
        number = ordinal + 1
        def need(condition, code):
            if not condition:
                raise PayloadError(code, number, wire)
        need(len(PAYLOAD_MARKER) < len(wire) <= LINE_LIMIT and wire.endswith(b"\n")
             and b"\n" not in wire[:-1] and all(32 <= byte < 127 for byte in wire[:-1]),
             "payload-record-bytes")
        need(budget is None, "payload-record-after-budget")
        row_id = {"snapshot_physical_lf": number, **identity(wire)}
        match = BEFORE.fullmatch(wire)
        if match is not None:
            need(pending is None, "payload-before-without-after")
            row = {key: (value.decode("ascii") if key.endswith("_dev") else int(value))
                   for key, value in zip(BEFORE_FIELDS, match.groups())}
            need(all(type(value) is str or 0 <= value <= 0xffffffff for value in row.values()),
                 "payload-before-integer-range")
            need(row["call"] == next_call <= PAIR_LIMIT and row["src"] == 10000
                 and row["dst"] == 10001, "payload-before-call-or-endpoints")
            need(0 <= row["enabled"] <= row["scanned"] <= REQUEST_LIMIT and
                 (row["scan_complete"] == 1 or row["scanned"] == REQUEST_LIMIT),
                 "payload-request-scan-bounds")
            need((row["raw_peak"] != 0 or
                  (row["maximum_dev"] == "-" and row["maximum_tag"] == 0)) and
                 (row["enabled"] != 0 or row["raw_peak"] == 0),
                 "payload-maximum-initial-state")
            pending = {"fields": row, "record": row_id}
            scanned_partial += row["scan_complete"] == 0
            if row["scan_complete"] == 0:
                issues.append({"kind": "partial-request-scan", "call": row["call"], "record": row_id})
            synced_true += row["synced"] == 1
            next_call += 1
            continue
        match = AFTER.fullmatch(wire)
        if match is not None:
            row = {key: int(value) for key, value in zip(AFTER_FIELDS, match.groups())}
            need(-(2**31) <= row["set_rc"] < 2**31 and
                 all(0 <= value <= 0xffffffff for key, value in row.items() if key != "set_rc"),
                 "payload-after-integer-range")
            need(pending is not None and all(row[key] == pending["fields"][key]
                 for key in ("call", "src", "dst")), "payload-after-pair")
            pairs.append({"call": row["call"], "before": pending["fields"], "after": row,
                          "before_record": pending["record"], "after_record": row_id,
                          "aggregate_unchanged_between_records":
                              pending["fields"]["aggregate_peak"] == row["aggregate_peak"]})
            set_errors += row["set_rc"] != 0
            if row["set_rc"] != 0:
                issues.append({"kind": "provider-set-return-nonzero", "call": row["call"],
                               "set_rc": row["set_rc"], "record": row_id})
            pending = None
            continue
        if wire == EXHAUSTED:
            need(pending is None and len(pairs) == PAIR_LIMIT and next_call == PAIR_LIMIT + 1,
                 "payload-budget-order")
            budget = row_id
            issues.append({"kind": "event-budget-exhausted", "record": row_id})
            continue
        raise PayloadError("payload-unknown-or-malformed-format", number, wire)
    if pending is not None:
        issues.append({"kind": "unpaired-tail-before", "call": pending["fields"]["call"],
                       "record": pending["record"]})
    samples = [{**item, "before": before_observation(item["before"])}
               for item in finite_ends(pairs, PAIR_SAMPLE_LIMIT)]
    pending_observation = ({**pending, "fields": before_observation(pending["fields"])}
                           if pending is not None else None)
    issue_samples = finite_ends(issues, ISSUE_SAMPLE_LIMIT)
    return {
        "schema": PAYLOAD_SCHEMA, "record_count": len(rows), "before_count": next_call - 1,
        "paired_count": len(pairs), "after_count": len(pairs),
        "pair_samples": samples, "pair_sample_limit": PAIR_SAMPLE_LIMIT,
        "pair_samples_complete": len(samples) == len(pairs),
        "omitted_pair_count": len(pairs) - len(samples),
        "issue_count": len(issues), "issues": issue_samples, "issue_sample_limit": ISSUE_SAMPLE_LIMIT,
        "issues_complete": len(issue_samples) == len(issues),
        "omitted_issue_count": len(issues) - len(issue_samples),
        "sample_selection": "all if within limit; otherwise equal first and last halves after full validation",
        "unpaired_before": pending_observation, "all_observed_before_records_paired": pending is None,
        "budget_exhausted_record": budget, "event_budget_notice_observed": budget is not None,
        "partial_request_scan_count": scanned_partial, "synced_true_before_count": synced_true,
        "provider_nonzero_return_count": set_errors,
        "capture_failed": snapshot_format["capture_failed"],
        **({"global_synced_at_open": snapshot_format["global_synced_at_open"],
            "global_sync_observation_scope": "the same per-open snapshot header; not a payload-event timestamp",
            "global_sync_at_seq0_inferred": False} if native_venus_v2 else {}),
        "payload_identity": identity(payload), "header_identity": identity(header),
        "limits": {"pairs": PAIR_LIMIT, "records": RECORD_LIMIT, "requests_per_scan": REQUEST_LIMIT,
                   "record_bytes": LINE_LIMIT, "payload_bytes": PAYLOAD_LIMIT},
        "order_scope": "physical LF order inside this one per-open committed snapshot",
        "unit": "kBps", "unknown_device_tokens_emitted": False, "raw_peak_is_full_request_set": False,
        "raw_peak_scope": "per-row scan_complete=1 denotes that req_list walk completed; no blanket full-set claim",
        "snapshot_timestamp_available": False, "serial_emission_time_is_capture_time": False,
        "live_seq0_associated": False, "complete_capture_proven": False,
        "icc_causality_proven": False, "synchronous_console_cause_proven": False,
        "qualified": False, "runtime_qualified": False, "physical_qualified": False,
    }

QEMU_COMMIT = "4409e9e210450043bd01065cbf1c2e7ce7e553c3"
QEMU_TREE = "76e346fc0c97fffb092a4a4701c666de289793f1"
QEMU_PIN = {"bytes": 70185896, "sha256": "a94897b08a8e0097c85261c895ffac904de67a75ef8d6f57aa338ebef89987fe"}

CONTRACT = {
    "schema": "tb371fc-qemu-artifact-contract-v1", "repository": REPOSITORY,
    "source_commit": QEMU_COMMIT, "source_tree": QEMU_TREE,
    "qemu_bytes": QEMU_PIN["bytes"], "qemu_sha256": QEMU_PIN["sha256"],
    "board_sha256": "791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495",
    "model_only_sha256": "3ebd6f1205add14ea031eb678fbe696249ed52f8606e3cf2801d6e67b435621d",
}


NATIVE_VIDEOCC_QEMU = {
    "commit": "39d9bd999c5f126e6cd4b30dad0ec7a556c32c69",
    "tree": "c3938c3b73080e52f644af818f2959f4a8b1da5a",
    "elf": {
        "bytes": 70195368,
        "sha256": "ae90d9ac517f49c168f10d2f6e964f46aa76516366dbd72f73e6b85d791c2182"
    },
    "contract_identity": {
        "bytes": 505,
        "sha256": "be375cb3352d7754febe55cd0e29dbc8ac07dde12f05720eb960ed0a26d0fd93"
    }
}
NATIVE_VIDEOCC_CONTRACT = {
    **CONTRACT, "source_commit": NATIVE_VIDEOCC_QEMU["commit"],
    "source_tree": NATIVE_VIDEOCC_QEMU["tree"],
    "qemu_bytes": NATIVE_VIDEOCC_QEMU["elf"]["bytes"],
    "qemu_sha256": NATIVE_VIDEOCC_QEMU["elf"]["sha256"],
}
NATIVE_VIDEOCC_SOURCE_IDS = {
    "hw/misc/qcom-sm8250-videocc.c": {
        "bytes": 41044,
        "sha256": "ea0067ecdd08add396c9a8c82fff3d0ef26514d41be8175eac020258f01b7fd6"
    },
    "include/hw/misc/qcom-sm8250-videocc.h": {
        "bytes": 2418,
        "sha256": "ab4e3f17321397d76389073a6251be8b57f34a8da9302e0191728b44028022ab"
    },
    "hw/misc/qcom-sm8250-videocc-data.inc": {
        "bytes": 7184,
        "sha256": "7e98e8885f0cca0781063890c7e0011dac370f60c4ebb8e885f31fa1fd84cbc8"
    },
    "hw/misc/qcom-video-gdsc.c": {
        "bytes": 18587,
        "sha256": "409ca13bb78a52265e0248732f9625d7ac48f160afffa0aed0d10892fa51146a"
    },
    "include/hw/misc/qcom-video-gdsc.h": {
        "bytes": 1352,
        "sha256": "257659302af6054dfcc190e5b6badead24a46050b1a66651d325d93b519ba6eb"
    },
    "hw/arm/lenovo-tb371fc.c": {
        "bytes": 274032,
        "sha256": "791f3028fd75894d7f959d5f3f7111aebef5211729b144517f467d2394072495"
    }
}
NATIVE_VIDEOCC_GLOBALS = (
    "qcom-sm8250-videocc.enabled-reference=on",
    "qcom-sm8250-videocc.mainline-lucid=on",
    "qcom-video-gdsc.enabled-reference=on",
)
NATIVE_VIDEOCC_FIELDS = (
    "native_videocc_configuration", "native_videocc_kernel", "native_videocc_dt",
    "native_videocc_sources", "native_videocc_retention",
)
NATIVE_VIDEOCC_FALSE = (
    "native_probe_completed", "native_binding_qualified",
    "driver_symlink_proves_probe_completion", "icc_sync_qualified", "pll_rate_verified",
    "venus_module_loaded", "venus_firmware_executed", "pas_authentication_observed",
    "hfi_completion_observed", "video_decode_observed", "physical_hardware_tested",
)
NATIVE_VIDEOCC_REMAINING_BLACKLIST = (
    "gpu_cc_sm8250_driver_init", "qpnp_tm_driver_init", "sdhci_msm_driver_init",
    "genpd_power_off_unused", "alsa_sound_last_init", "clk_disable_unused",
)

PRODUCER_COMMIT = "08eba2752e1796175a43505d6cd0fbb523856f11"
PRODUCER_TREE = "8fda694fd246eca3d4bc139f513f2b2b67dce16c"
BUNDLE_SOURCE = "920e1db2525283d98831803c4be2ee217c396aa6"
BUNDLE_RELEASE = "6.12.114-tb371fc-icc1"
SOURCE_INVENTORY = "7bb1f74db5b6487f8001aa76a63066439ea6eb7dbaa1cabd6e33aa03f76263ec"
CONFIG_PIN = {"bytes": 297210, "sha256": "f183bc48637d4263b74f0fe05abd6ba757f4f120b02e4d5552442f03f1a23bc3"}
IMAGE_PIN = {"bytes": 38373384, "sha256": "163809e452286e04d4a920894f652aa95860536fc99df7471ef652ab36623257"}
MSM_PLAN_SHA256 = "8d47948ddba086f973b8807213a0e9274023f50ef144b06cdc65f69fa6eda5df"
MSM_LOAD_ORDER = ("drm_panel_orientation_quirks", "drm", "drm_kms_helper", "drm_display_helper",
                  "drm_dp_aux_bus", "drm_exec", "gpu_sched", "mdt_loader", "msm")
PRODUCER_SOURCE_PINS = {
    "scripts/research/build/icc_kernel_bundle.py": {
        "bytes": 118640, "sha256": "65daa9da6b14b3d360a5e99a7b1df3d3eeb280dcf92d20f7c7c8d176ceb48179", "mode": "0644"},
    "scripts/research/build/icc_kernel_bundle.json": {
        "bytes": 40118, "sha256": "cd14865984358a0bd70034af02407713cf8d20ddc61244bc2457914b3865e499", "mode": "0644"},
    PATCH_PATH: {**PATCH_PIN, "mode": "0644"},
}
DEBUGFS_PINS = {
    "lib/Kconfig.debug": {"bytes": 102474, "sha256": "34f3bbb0b347005aa63f04536a3acc61e1c973a2985992de3ee899b3e6744942"},
    "fs/debugfs/inode.c": {"bytes": 28962, "sha256": "f1bd82eac1ef786cfb153db4a41b9cd16a7eaa949a42bd25dfdbf4f7528a255e"},
}
MEMORY_INPUT_FALSE = (
    "consumer_producer_source_bytes_read", "consumer_debugfs_source_bytes_read",
    "consumer_private_baseline_read", "consumer_preflight_receipt_read",
    "consumer_operation_receipts_reverified", "consumer_kernel_source_reverified",
    "runtime_cmdline_checked", "debugfs_mount_checked", "snapshot_capture_observed",
    "consumer_extraction_qualified", "native_l3_diagnostic_observed", "live_seq0_window_associated",
    "synchronous_console_cause_proven", "physical_or_guest_qualification",
)
MEMBER_LIMITS = {
    "prepare.json": 2 * MIB, "inputs/build.json": 2 * MIB,
    "guest/launch.json": 2 * MIB, "guest/run.json": 2 * MIB,
    "guest/serial.log": 64 * MIB, "guest/" + SNAPSHOT_NAME: SNAPSHOT_LIMIT,
    "inputs/icc-bundle/bundle.json": MIB, "inputs/init": MIB,
}


MODULE_FILES = (
    "aux-bridge.ko", "ctn730-wlc.ko", "drm.ko", "drm_display_helper.ko",
    "drm_kms_helper.ko", "drm_panel_orientation_quirks.ko", "gt9772.ko", "hi1339.ko",
    "nt36523_ts.ko", "panel-novatek-nt36523.ko", "ps5169.ko", "s5k4h7.ko",
    "snd-soc-tfa98xx.ko", "tb371fc-ktz8866.ko", "v4l2-cci.ko",
    "aux-hpd-bridge.ko", "phy-qcom-qmp-combo.ko", "phy-qcom-snps-femto-v2.ko",
    "qcom_pmic_tcpm.ko", "qcom_usb_vbus-regulator.ko", "tcpm.ko", "qcrypto.ko",
    "icc-bwmon.ko", "msm.ko", "mdt_loader.ko", "drm_exec.ko", "gpu-sched.ko",
    "drm_dp_aux_bus.ko",
)
PUBLIC_FILES = {"Image", "config", "Module.symvers", "modules.builtin",
                "modules.order", "signing-certificate.der"} | {"modules/" + name for name in MODULE_FILES}



VENUS_V2_MODULE_PROFILE = "usb-qce-hash-bwmon-msm-venus-core-v1"
VENUS_V2_ROOT = "kernel/drivers/media/platform/qcom/venus/venus-core.ko"
VENUS_V2_MODULES = (*MODULE_FILES, "videobuf2-common.ko", "videobuf2-v4l2.ko",
                    "venus-core.ko", "v4l2-mem2mem.ko")
VENUS_V2_PUBLIC_FILES = PUBLIC_FILES | {"modules/" + name for name in VENUS_V2_MODULES[28:]}
VENUS_V2_PRODUCER_COMMIT = "e97922bcabc7478edc4e31586da43faf3c7a7152"
VENUS_V2_PRODUCER_TREE = "c4b7668ff2a3268092c9337701887d3090885b1e"
VENUS_V2_SOURCE_INVENTORY = "23ab1b8932f9878d336ee29384c67d05aba0767f9284c0ad4fcddd6bcf59fff7"
VENUS_V2_IMAGE_PIN = {"bytes": 38373384,
                      "sha256": "611ec8ab398ea8643174c863c983b3be914bb33128c320a4da5f5ea45c5b5f70"}
VENUS_V2_PATCH_PIN = {"bytes": 7937,
                      "sha256": "2a1610734b905e5392bbc272d0490c87fb8f632869b708a41bad8e52eab09707"}
VENUS_V2_PRODUCER_SOURCE_PINS = {
    **PRODUCER_SOURCE_PINS,
    "scripts/research/build/icc_kernel_bundle.py": {
        "bytes": 146426, "sha256": "ea896d251f78f63d15c5d0b9bec797e2d27ebb03cd1fe419bfb5bc58263d091f",
        "mode": "0644"},
    PATCH_PATH: {**VENUS_V2_PATCH_PIN, "mode": "0644"},
}

# These are finite declarations retained in #207, not header/probe bytes opened here.
VENUS_V2_DECLARED_INPUTS = {
    "declared_plan_sha256": "031d3a8635234f451510b3aa7dfbd5d65cfd274caac1625a37272b5dcd114de8",
    "root_plan_sha256": "f23738353c6d8d82a2bfb77b919c1a3504b16d1fc5004d1a521fae0087b5fd18",
    "selection_sha256": "836d61741bf90134efc5096a8d057ad85a9e8dc665a2a324d653b3778455fff3",
    "base_view_sha256": {
        "usb": "1984efacbf9c2100236226b4471aabce84a36d5d243cade991cadf372a81c490",
        "qbw": "24e8a13f06045f82191af91356235460229b5c02b850d041afcc748d0b712770",
        "mdss": "034d84ddc9e8a3b23268e5d1994a81345007f4d116b663a7bd2be61aca7ae1bb",
    },
    "header_identities": {
        "usb-module-plan.h": {"bytes": 1691, "sha256": "5161ff09e9e5e9ac96804ac374139ad4eeb29a607b1082ebf9190d586ab61c59"},
        "native-qce-bwmon-plan.h": {"bytes": 757, "sha256": "001b661c0754ec0e928a489be65005cc68f70bcfb44f9480fc9600122233c879"},
        "native-mdss-plan.h": {"bytes": 1179, "sha256": "abe92d824c8a24d9a3b9e412aa6ab92823d2e7af868cdb02c6d6f649b8e30a22"},
        "native-venus-plan.h": {"bytes": 3541, "sha256": "7599d299b9230408f440811e657e204f1cb08547f0ff0eba99741258ee8b5952"},
    },
    "probe_identity": {"bytes": 68200, "sha256": "96b5ec5651ff73caaa96458e7954089ec50ff10f1b9c4a0a6ea3bf1b7c164f04"},
}

VENUS_V2_FIELDS = (
    "native_venus_configuration", "native_venus_plan", "native_venus_compile_headers",
    "native_venus_header", "native_venus_init", "native_venus_sources",
    "native_venus_input_capture", "native_venus_observation",
)
VENUS_V2_FALSE = (
    "probe_result_available", "native_probe_qualified", "firmware_loading_qualified",
    "pas9_qualified", "hfi_initialization_qualified", "physical_or_guest_qualification",
)


def subset(value, wanted, label):
    require(type(value) is dict and all(key in value and same_json(value[key], item)
                                      for key, item in wanted.items()), label)


def expected_configuration(*, cohort=None, native_venus_v2=False):
    selected = snapshot_cohort() if cohort is None else cohort
    require(type(native_venus_v2) is bool, "venus-v2-configuration-selector")
    decoder_pin = V2_DECODER_PIN if native_venus_v2 else DECODER_PIN
    return {
        "schema": "tb371fc-l3-icc-memory-extract-configuration-v1",
        "profile": PROFILE, "diagnostic_profile": MEMORY_PROFILE,
        "compile_definition": "CONSUMER_L3_ICC_MEMORY_EXTRACT=1",
        "transport_schema": "tb371fc-l3-memory-hex-transport-v1",
        "transport_marker": "TB371FC_L3_ICC_MEMORY_HEX_V1",
        "source_identities": {"mm8013_ktz_consumer_init.c": dict(selected["runtime_linux"]["c_source"]),
                              "l3_icc_memory_transport.py": dict(decoder_pin)},
        "snapshot_name": SNAPSHOT_NAME, "snapshot_bytes_limit": SNAPSHOT_LIMIT,
        "post_complete_transport_only": True, "live_seq0_associated": False,
        "complete_capture_proven": False, "icc_causality_proven": False,
        "physical_or_guest_qualification": False,
    }


def observation(raw):
    return {**identity(raw), "line_count": raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n")),
            "ends_with_newline": raw.endswith(b"\n"), "max_bytes": 64 * MIB}


def original_runtime_fields(run):
    """Retain finite original values without treating record declarations as a rerun."""
    require(type(run) is dict, "original-run-object")
    result = {}
    for key in ("error", "guest_checks_completed", "guest_kernel_boot_observed",
                "guest_pid1_observed", "qemu_launch_attempted", "qemu_exit_code",
                "qemu_binary_unchanged", "host_hardware_forwarding", "physical_hardware_tested"):
        if key not in run:
            result[key] = {"present": False}
            continue
        value = run[key]
        if value is None or type(value) in (bool, int):
            result[key] = {"present": True, "type": type(value).__name__, "value": value}
        elif type(value) is str and len(value.encode("utf-8")) <= 4096:
            result[key] = {"present": True, "type": "str", "value": value}
        else:
            result[key] = {"present": True, "type": type(value).__name__,
                           "unemitted_value_identity": identity(json.dumps(
                               value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))}
    return result


def original_error_binding(run):
    message = run.get("error")
    require(type(message) is str and message.isascii() and 0 < len(message) <= 4096
            and message.startswith(L3_FAILURE_PREFIX), "original-l3-error-prefix")
    declaration = object_json(message[len(L3_FAILURE_PREFIX):].encode("ascii"))
    require(declaration.get("schema") == "tb371fc-cpufreq-l3-failed-window-v1"
            and all(declaration.get(key) is False for key in
                    ("qualified", "sync_floor_cause_proven", "effective_l3_clock_verified")),
            "original-l3-error-scope")
    snapshots = run.get("observation_snapshot_identities")
    require(type(snapshots) is dict and type(snapshots.get("trace")) is dict
            and same_json(declaration.get("trace"), snapshots["trace"]), "original-l3-error-trace-alias")
    return {"message_identity": identity(message.encode("ascii")),
            "schema": declaration["schema"], "qualified": False,
            "trace_member_read": False, "strict_l3_recomputed": False,
            "declared_window_recomputed": False, "legacy184_recomputed": False}


def bundle_binding(before, build, launch, run, manifest, manifest_id, *, native_venus_v2=False):
    """Cross-link public declarations, without reopening Image/config/module bytes."""

    require(type(native_venus_v2) is bool, "venus-v2-bundle-selector")
    module_profile = VENUS_V2_MODULE_PROFILE if native_venus_v2 else MODULE_PROFILE
    public_files = VENUS_V2_PUBLIC_FILES if native_venus_v2 else PUBLIC_FILES
    producer_commit = VENUS_V2_PRODUCER_COMMIT if native_venus_v2 else PRODUCER_COMMIT
    producer_tree = VENUS_V2_PRODUCER_TREE if native_venus_v2 else PRODUCER_TREE
    producer_sources = VENUS_V2_PRODUCER_SOURCE_PINS if native_venus_v2 else PRODUCER_SOURCE_PINS
    source_inventory = VENUS_V2_SOURCE_INVENTORY if native_venus_v2 else SOURCE_INVENTORY
    image_pin = VENUS_V2_IMAGE_PIN if native_venus_v2 else IMAGE_PIN
    patch_pin = VENUS_V2_PATCH_PIN if native_venus_v2 else PATCH_PIN
    module_count = 32 if native_venus_v2 else 28
    subset(manifest, {
        "schema": "tb371fc-icc-kernel-bundle-v1", "qualified_bundle": True,
        "module_profile": module_profile, "diagnostic_profile": MEMORY_PROFILE,
        "source_commit": BUNDLE_SOURCE, "kernel_release": BUNDLE_RELEASE,
        "private_key_removed": True, "physical_or_guest_qualification": False}, "manifest-profile")
    producer = manifest.get("producer")
    subset(producer, {"commit": producer_commit, "tree": producer_tree, "tracked_status": ""},
           "manifest-producer")
    require(type(producer.get("files")) is dict and all(
        same_json(producer["files"].get(path), wanted) for path, wanted in producer_sources.items()),
        "manifest-memory-source-declarations")
    require(manifest.get("source_only_inventory_sha256") == source_inventory, "manifest-source-inventory")
    public = manifest.get("public_files")
    require(type(public) is dict and set(public) == public_files
            and all(type(name) is str and type(item) is dict and
                    set(item) == {"bytes", "sha256", "mode"} and item.get("mode") == "0644"
                    for name, item in public.items()), "manifest-public-inventory")
    for item in public.values():
        pair(item)
    require(same_json(public.get("config"), {**CONFIG_PIN, "mode": "0644"})
            and same_json(public.get("Image"), {**image_pin, "mode": "0644"}),
            "manifest-public-config-image-declarations")
    leaves = before.get("bundle_leaves")
    require(type(leaves) is dict and set(leaves) == set(public) | {"bundle.json"}
            and same_json(leaves["bundle.json"], manifest_id)
            and all(same_json(leaves[name], pair(item)) for name, item in public.items()),
            "prepare-public-leaf-declarations")
    claim = manifest.get("l3_memory_snapshot")
    require(type(claim) is dict and type(claim.get("source_identities")) is dict
            and set(claim["source_identities"]) == set(DEBUGFS_PINS), "manifest-debugfs-sources")
    debugfs = claim["source_identities"]
    for path, wanted in DEBUGFS_PINS.items():
        item = debugfs[path]
        require(type(item) is dict and set(item) == {"bytes", "sha256", "mode"}
                and same_json(pair(item), wanted) and type(item["mode"]) is str
                and re.fullmatch(r"[0-7]{4}", item["mode"]) is not None, "manifest-debugfs-source-identity")
    dependencies = manifest.get("config_dependency_sources")
    require(type(dependencies) is dict and type(dependencies.get("fixed_sources")) is dict
            and same_json(dependencies["fixed_sources"].get("lib/Kconfig.debug"), debugfs["lib/Kconfig.debug"]),
            "manifest-duplicate-kconfig-source")
    config_fields = {"CONFIG_DEBUG_FS": "y", "CONFIG_DEBUG_FS_ALLOW_ALL": "y",
                     "CONFIG_DEBUG_FS_DISALLOW_MOUNT": "n", "CONFIG_DEBUG_FS_ALLOW_NONE": "n"}
    require(type(manifest.get("config_delta")) is dict
            and not set(config_fields) & set(manifest["config_delta"]), "manifest-unrequested-debugfs-config")
    expected_claim = {
        "schema": "tb371fc-l3-memory-snapshot-inputs-v1",
        "diagnostic_profile": MEMORY_PROFILE, "transport": "debugfs-readonly-per-open-committed-prefix",
        "configuration_phase": "effective", "config": dict(CONFIG_PIN),
        "configuration": {key: {"present": True, "value": value} for key, value in config_fields.items()},
        "requested_config_change": False, "source_identities": debugfs,
        "relative_debugfs_path": "interconnect/tb371fc_l3_memory_snapshot", "file_mode": "0400",
        "limits": {"callback_pairs": 128, "records": 257, "request_scan": 64,
                   "payload_bytes": 73728, "record_buffer_bytes": 512,
                   "max_record_payload_bytes": 511, "snapshot_header_bytes": 256},
        "snapshot_semantics": "fixed committed prefix per open; no reset or replay timestamp",
        "consumer_checks_pending": [
            "actual command line permits debugfs API and filesystem registration",
            "debugfs mount and selected regular read endpoint are available",
            "snapshot header, bounds, capture failure and retained input identity"],
        "runtime_cmdline_checked": False, "debugfs_mount_checked": False,
        "snapshot_capture_observed": False, "consumer_extraction_qualified": False,
        "synchronous_console_cause_proven": False, "physical_or_guest_qualification": False,
    }
    require(same_json(claim, expected_claim), "manifest-memory-claim")
    preflight = manifest.get("source_only_preflight")
    require(type(preflight) is dict and set(preflight) == {"bytes", "sha256", "mode"}
            and type(preflight.get("bytes")) is int and 0 < preflight["bytes"] <= 16 * MIB
            and type(preflight.get("mode")) is str and re.fullmatch(r"[0-7]{4}", preflight["mode"]),
            "manifest-preflight-declaration")
    pair(preflight)
    bundle = before.get("icc_kernel_bundle")
    require(type(bundle) is dict and all(same_json(record.get("icc_kernel_bundle"), bundle)
            for record in (build, launch, run)), "four-phase-bundle-declaration")
    subset(bundle, {
        "manifest": manifest_id, "module_profile": module_profile, "new_signed_module_count": module_count,
        "producer_commit": producer_commit, "producer_tree": producer_tree,
        "source_commit": BUNDLE_SOURCE, "kernel_release": BUNDLE_RELEASE,
        "consumer_cryptographic_reverification": False, "consumer_dependency_graph_reverification": False,
        "physical_or_guest_qualification": False}, "consumer-bundle-declaration")
    require("l3_icc_diagnostic_inputs" not in bundle and all(
        "l3_icc_diagnostic_inputs" not in record and "l3_icc_memory_snapshot_inputs" not in record
        for record in (before, build, launch, run)), "orphan-or-mixed-input-selector")
    expected_input = {
        "schema": "tb371fc-l3-icc-memory-snapshot-inputs-v1", "diagnostic_profile": MEMORY_PROFILE,
        "module_profile": module_profile, "producer_memory_snapshot": expected_claim,
        "producer_source_declarations": {path: producer["files"][path] for path in producer_sources},
        "producer_source_only_preflight": preflight, "producer_source_only_inventory_sha256": source_inventory,
        "producer_contract_base_operations": 43, "producer_contract_total_operations": 44,
        "producer_contract_appended_sequence": 44, "consumer_effective_config_reverified": True,
        "consumer_image_ikconfig_reverified": True, **{key: False for key in MEMORY_INPUT_FALSE},
    }
    require(same_json(bundle.get("l3_icc_memory_snapshot_inputs"), expected_input),
            "consumer-memory-input-declaration")
    if native_venus_v2:
        plan_report = venus_v2_declared_plan(manifest, bundle, manifest_id)
    else:
        plan = bundle.get("msm_module_plan")
        require(type(plan) is dict and plan.get("sha256") == MSM_PLAN_SHA256
                and type(plan.get("selected_module_count")) is int and plan["selected_module_count"] == 9
                and type(plan.get("modules")) is list and len(plan["modules"]) == 9
                and same_json(plan.get("load_order"), list(MSM_LOAD_ORDER)), "consumer-msm-plan-declaration")
        plan_report = {"declared_msm_plan_sha256": MSM_PLAN_SHA256}
    return {"manifest": manifest_id, "module_profile": module_profile, "diagnostic_profile": MEMORY_PROFILE,
            "public_leaf_declaration_count": len(public), "consumer_manifest_declarations_equal": True,
            "producer_commit": producer_commit, "producer_tree": producer_tree,
            "memory_patch_declaration": dict(patch_pin), "source_inventory_sha256": source_inventory,
            **plan_report,
            "producer_and_consumer_claims_crosslinked": True,
            "config_and_image_independently_reread": False, "declared_module_dag_recomputed": False,
            "producer_operation_44_independently_replayed": False,
            "private_preflight_read": False, "producer_source_bytes_read": False}


def original_fd_binding(launch, run):
    def roles(record):
        items = record.get("launch_fds")
        require(type(items) is dict and set(items) ==
                {"Image", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"},
                "original-fd-roles")
        values = [record.get("qemu_fd"), *items.values(),
                  record.get("ufs_fixture_fd"), record.get("usb_model_input_fd")]
        require(all(type(value) is int and value >= 3 for value in values)
                and len(set(values)) == len(values) == 7, "original-seven-fd-declarations")
        return {"launch_fds": items, "qemu_fd": values[0],
                "ufs_fixture_fd": values[-2], "usb_model_input_fd": values[-1]}
    require(same_json(roles(launch), roles(run)), "original-fd-declarations-changed")
    return {"declared_count": 7, "launch_run_declarations_equal": True,
            "original_runtime_fd_reopened": False, "runtime_pass_fds_independently_observed": False}


def original_capture_binding(build, launch, run, build_id, init_id, *, cohort=None, native_venus_v2=False):
    selected = snapshot_cohort() if cohort is None else cohort
    commands = build.get("commands")
    require(type(commands) is list, "declared-compile-commands")
    candidates = [item for item in commands if type(item) is dict and item.get("name") == "compile-init"]
    require(len(candidates) == 1 and type(candidates[0].get("exit_code")) is int
            and candidates[0]["exit_code"] == 0, "declared-compile-init-result")
    argv = candidates[0].get("argv")
    require(type(argv) is list and 0 < len(argv) <= 256
            and all(type(word) is str and 0 < len(word) <= 4096 for word in argv),
            "declared-compile-argv")
    macro = "CONSUMER_L3_ICC_MEMORY_EXTRACT"
    require([word for word in argv if macro in word] == ["-D" + macro + "=1"]
            and argv.count("-o") == 1 and argv.index("-o") == len(argv) - 2,
            "declared-compile-macro-output")
    c_paths = [word for word in argv if word.endswith("/" + LINUX_PREFIX + "mm8013_ktz_consumer_init.c")]
    require(len(c_paths) == 1 and argv.count(c_paths[0]) == 1, "declared-compile-source")
    c_path, init_path = PurePosixPath(c_paths[0]), PurePosixPath(argv[-1])
    require(c_path.is_absolute() and init_path.is_absolute()
            and ".." not in c_path.parts and ".." not in init_path.parts
            and init_path.parts[-2:] == ("inputs", "init"), "declared-capture-path-shape")
    expected = {
        str(c_path): selected["runtime_linux"]["c_source"],
        str(c_path.parent / "l3_icc_memory_transport.py"): V2_DECODER_PIN if native_venus_v2 else DECODER_PIN,
        str(init_path): init_id, str(init_path.parent / "build.json"): build_id,
    }
    capture = launch.get(FIELDS[2])
    require(type(capture) is dict and set(capture) == set(expected)
            and same_json(run.get(FIELDS[2]), capture), "original-capture-inventory")
    stat_keys = {"st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns"}
    for path, wanted in expected.items():
        item = capture[path]
        require(type(item) is dict and set(item) == {"identity", "stat"}
                and same_json(item["identity"], wanted) and type(item["stat"]) is dict
                and set(item["stat"]) == stat_keys
                and all(type(value) is int and value >= 0 for value in item["stat"].values())
                and item["stat"]["st_ino"] > 0 and stat.S_ISREG(item["stat"]["st_mode"])
                and item["stat"]["st_size"] == wanted["bytes"], "original-capture-declaration")
    return {"declared_input_count": 4, "launch_run_declarations_equal": True,
            "named_roles": ["consumer_c_source", "transport_source", "init_elf", "build_record"],
            "identities_match_selected_originals_or_fixed_source": True,
            "original_capture_inode_reobserved": False, "original_runtime_source_files_reobserved": False,
            "absolute_original_paths_emitted": False, "init_compilation_reexecuted": False}


def native_videocc_census_binding():
    """Require the third cohort explicitly; never infer it from record contents."""
    pin = NATIVE_VIDEOCC_COHORT_PIN
    require(type(pin) is dict, "native-videocc-cohort-not-pinned")
    bound = census_cohort_binding(cohort=pin)
    require(pin["transport_mode"] == "snapshot"
            and pin["run"] != CENSUS_COHORT_PIN["run"]
            and pin["artifact_id"] != CENSUS_COHORT_PIN["artifact_id"]
            and pin["head"] != CENSUS_COHORT_PIN["head"]
            and pin["runtime_linux"]["commit"] == CENSUS_DECODER_CHECKOUT["commit"]
            and pin["runtime_linux"]["tree"] == CENSUS_DECODER_CHECKOUT["tree"],
            "native-videocc-cohort-selection")
    contract_id = identity((json.dumps(NATIVE_VIDEOCC_CONTRACT, indent=2, sort_keys=True) + "\n").encode("ascii"))
    require(same_json(contract_id, NATIVE_VIDEOCC_QEMU["contract_identity"]),
            "native-videocc-fixed-contract-writer")
    return {
        **bound, "native_videocc_selected": True,
        "runtime_qemu_source_commit": NATIVE_VIDEOCC_QEMU["commit"],
        "runtime_qemu_source_tree": NATIVE_VIDEOCC_QEMU["tree"],
        "runtime_qemu_elf_declaration": dict(NATIVE_VIDEOCC_QEMU["elf"]),
        "native_videocc_execution_independently_verified": False,
    }


def native_videocc_configuration_record():
    return {
        "schema": "tb371fc-native-videocc-v1",
        "software_globals": list(NATIVE_VIDEOCC_GLOBALS),
        "removed_blacklist_entry": "video_cc_sm8250_driver_init",
        "source_commit": NATIVE_VIDEOCC_QEMU["commit"],
        "source_tree": NATIVE_VIDEOCC_QEMU["tree"],
        "source_identities": {name: dict(value) for name, value in NATIVE_VIDEOCC_SOURCE_IDS.items()},
        "source_identity_scope": (
            "fixed reference source declarations; runtime must read and retain these six sources; "
            "the executable and selected checkout still require their explicit artifact contract"),
        "controller_node": "/soc@0/clock-controller@abf0000",
        "required_configuration": {"CONFIG_SM_VIDEOCC_8250": "y"},
        "builtin_path": "drivers/clk/qcom/videocc-sm8250.ko",
        "full_dt_required": True, "outer_qemu_timeout_seconds": 600,
        **{name: False for name in NATIVE_VIDEOCC_FALSE},
    }


def native_videocc_command_binding(launch):
    """Observe the declared selection; do not import or replay the guard."""
    identities = {}
    for key in ("guard_validated_argv", "argv"):
        argv = launch.get(key)
        require(type(argv) is list and 2 <= len(argv) <= 256
                and all(type(word) is str and 0 < len(word) <= 4096 and word.isascii()
                        and all(32 <= ord(char) < 127 for char in word) for word in argv),
                "native-videocc-argv-shape")
        globals_found = []
        for index, word in enumerate(argv):
            if word.startswith(("qcom-sm8250-videocc.", "qcom-video-gdsc.")):
                require(index > 0 and argv[index - 1] == "-global", "native-videocc-global-position")
                globals_found.append(word)
            require(not word.startswith(("-global=qcom-sm8250-videocc.",
                                         "-global=qcom-video-gdsc.")),
                    "native-videocc-global-alias")
        require(globals_found == list(NATIVE_VIDEOCC_GLOBALS), "native-videocc-three-globals")
        require(argv.count("-append") == 1 and argv.index("-append") + 1 < len(argv),
                "native-videocc-append-shape")
        append = argv[argv.index("-append") + 1]
        blacklist = [word for word in append.split(" ") if word.startswith("initcall_blacklist=")]
        require(blacklist == ["initcall_blacklist=" + ",".join(NATIVE_VIDEOCC_REMAINING_BLACKLIST)],
                "native-videocc-single-blacklist-removal")
        identities[key] = identity(json.dumps(argv, separators=(",", ":"), ensure_ascii=True).encode("ascii"))
    return {
        "software_globals": list(NATIVE_VIDEOCC_GLOBALS),
        "remaining_blacklist": list(NATIVE_VIDEOCC_REMAINING_BLACKLIST),
        "declared_argv_identities": identities, "selection_matches_both_declared_commands": True,
        "guard_reexecuted": False, "qemu_argv_executed": False,
    }


def native_videocc_record_binding(before, build, launch, run, manifest):
    """Validate phase-specific declarations; no model, config or DT bytes are read."""
    records = (before, build, launch, run)
    configuration = native_videocc_configuration_record()
    require(all(same_json(record.get("native_videocc_configuration"), configuration)
                for record in records), "native-videocc-four-phase-configuration")
    require("native_videocc_dt" not in before
            and not any(key in build for key in NATIVE_VIDEOCC_FIELDS[3:])
            and "native_videocc_retention" not in launch, "native-videocc-phase-order")
    public = manifest.get("public_files")
    require(type(public) is dict, "native-videocc-public-kernel-declarations")
    kernel = {
        "required": {"CONFIG_SM_VIDEOCC_8250": "y"},
        "builtin_path": "drivers/clk/qcom/videocc-sm8250.ko",
        "config": pair(public.get("config")),
        "modules_builtin": pair(public.get("modules.builtin")),
        "native_probe_completed": False, "native_binding_qualified": False,
    }
    require(all(same_json(record.get("native_videocc_kernel"), kernel)
                for record in records), "native-videocc-four-phase-kernel")
    dt = build.get("native_videocc_dt")
    gcc = "/soc@0/clock-controller@100000"
    rpmhcc = "/soc@0/rsc@18200000/clock-controller"
    rpmhpd = "/soc@0/rsc@18200000/power-controller"
    fixed_dt = {
        "node": "/soc@0/clock-controller@abf0000", "compatible": "qcom,sm8250-videocc",
        "reg": [0, 0xabf0000, 0, 0x10000],
        "clock_names": ["iface", "bi_tcxo", "bi_tcxo_ao"],
        "clock_parents": [gcc, rpmhcc, rpmhcc], "clock_ids": [196, 0, 1],
        "power_domain": {"node": rpmhpd, "id": 6}, "required_opp": rpmhpd + "/opp-table/opp3",
        "native_probe_completed": False, "native_binding_qualified": False,
        "full_dt_qualified": False, "icc_sync_qualified": False,
    }
    require(type(dt) is dict and set(dt) == set(fixed_dt) | {
                "clock_cells", "power_domain_cells", "required_opp_phandle"}
            and all(same_json(dt.get(key), value) for key, value in fixed_dt.items())
            and same_json(launch.get("native_videocc_dt"), dt)
            and same_json(run.get("native_videocc_dt"), dt), "native-videocc-three-phase-dt")
    clocks, power, opp = dt["clock_cells"], dt["power_domain_cells"], dt["required_opp_phandle"]
    require(type(clocks) is list and len(clocks) == 6
            and type(power) is list and len(power) == 2
            and all(type(value) is int and 0 <= value < 2**32 for value in clocks + power)
            and type(opp) is int and 0 < opp < 2**32 - 1
            and clocks[1::2] == [196, 0, 1] and clocks[2] == clocks[4] and power[1] == 6
            and all(0 < value < 2**32 - 1 for value in (clocks[0], clocks[2], power[0]))
            and len({clocks[0], clocks[2], power[0], opp}) == 4,
            "native-videocc-dt-parent-cells")
    for record in (before, launch, run):
        require(same_json(record.get("native_videocc_sources"), NATIVE_VIDEOCC_SOURCE_IDS),
                "native-videocc-six-source-declarations")
    retention = {"verified": True, "source_count": 6}
    require(same_json(before.get("native_videocc_retention"), retention)
            and same_json(run.get("native_videocc_retention"), retention),
            "native-videocc-retention-declarations")
    source_files = before.get("sources", {}).get("qemu", {}).get("files")
    require(type(source_files) is dict and all(same_json(source_files.get(name), value)
            for name, value in NATIVE_VIDEOCC_SOURCE_IDS.items()), "native-videocc-prepared-source-identities")
    return {
        "configuration": configuration, "kernel_declaration": kernel, "dt_declaration": dt,
        "producer_source_count": 6, "producer_retention": retention,
        "phase_declarations_crosschecked": True,
        "command_selection": native_videocc_command_binding(launch),
        "source_files_reread": False, "source_inode_retention_reobserved": False,
        "config_or_builtin_bytes_read": False, "dt_bytes_decoded": False,
        **{name: False for name in NATIVE_VIDEOCC_FALSE},
    }



def native_venus_v2_binding(*, discovery=False):
    """Select one of the two fixed V2 cohorts; provenance is not qualification."""
    require(type(discovery) is bool, "venus-discovery-cohort-selector")
    pin = NATIVE_VENUS_DISCOVERY_COHORT_PIN if discovery else NATIVE_VENUS_V2_COHORT_PIN
    linux = DISCOVERY_LINUX_CHECKOUT if discovery else V2_DECODER_CHECKOUT
    previous = (snapshot_cohort(), CENSUS_COHORT_PIN, NATIVE_VIDEOCC_COHORT_PIN)
    if discovery:
        previous += (NATIVE_VENUS_V2_COHORT_PIN,)
    require(type(pin) is dict, "venus-v2-cohort-not-pinned")
    bound = census_cohort_binding(cohort=pin, native_venus_v2=True, native_venus_discovery=discovery)
    require(pin["transport_mode"] == "snapshot"
            and all(pin["run"] != item["run"] and pin["head"] != item["head"]
                    and pin["artifact_id"] != item["artifact_id"]
                    for item in previous)
            and all(pin["runtime_linux"][key] == linux[key]
                    for key in ("commit", "tree")), "venus-v2-cohort-selection")
    contract = identity((json.dumps(NATIVE_VIDEOCC_CONTRACT, indent=2, sort_keys=True) + "\n").encode("ascii"))
    require(same_json(contract, NATIVE_VIDEOCC_QEMU["contract_identity"]),
            "venus-v2-fixed-contract-writer")
    return {**bound, ("native_venus_discovery_selected" if discovery else "native_venus_v2_selected"): True,
            "runtime_qemu_source_commit": NATIVE_VIDEOCC_QEMU["commit"],
            "runtime_qemu_source_tree": NATIVE_VIDEOCC_QEMU["tree"],
            "runtime_qemu_elf_declaration": dict(NATIVE_VIDEOCC_QEMU["elf"]),
            "transport_source_declaration": dict(V2_DECODER_PIN),
            "runtime_or_firmware_execution_independently_verified": False}


def native_venus_discovery_binding():
    """Select the later fixed run without inferring its census or messages."""
    return native_venus_v2_binding(discovery=True)


def sealed_declaration(value, label):
    """Check a producer's canonical JSON digest, without executing its generator."""
    require(type(value) is dict and type(value.get("sha256")) is str
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]), label)
    raw = json.dumps({key: item for key, item in value.items() if key != "sha256"},
                     sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    require(len(raw) <= 256 * 1024 and identity(raw)["sha256"] == value["sha256"], label)
    return value["sha256"]


def venus_v2_declared_plan(manifest, bundle, manifest_id):
    """Bind canonical declarations only; do not repeat the producer's graph tools."""
    require("msm_module_plan" not in bundle, "venus-v2-no-historical-msm-plan")
    receipt = manifest.get("venus_core_inputs")
    require(type(receipt) is dict and type(receipt.get("selection")) is dict,
            "venus-v2-selection-declaration")
    selection = receipt["selection"]
    raw = json.dumps(selection, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    selection_sha = identity(raw)["sha256"]
    require(selection_sha == VENUS_V2_DECLARED_INPUTS["selection_sha256"],
            "venus-v2-fixed-selection-declaration")
    subset(selection, {"schema": "tb371fc-venus-core-module-selection-v1",
                       "module_profile": VENUS_V2_MODULE_PROFILE, "resolved_module_count": 32,
                       "requested_root": VENUS_V2_ROOT}, "venus-v2-selection-shape")
    names = selection.get("resolved_modules")
    require(type(names) is list and len(names) == 32
            and all(type(name) is str for name in names) and set(names) == set(VENUS_V2_MODULES),
            "venus-v2-selected-name-declaration")
    for key in ("qce_hash_inputs", "bwmon_inputs", "msm_inputs", "venus_core_inputs"):
        subset(manifest.get(key), {"module_profile": VENUS_V2_MODULE_PROFILE,
                                   "requested_module_count": 32,
                                   "requested_modules": names},
               "venus-v2-subreceipt-count")
    plan = bundle.get("venus_core_declared_module_plan")
    plan_sha = sealed_declaration(plan, "venus-v2-declared-plan-digest")
    require(plan_sha == VENUS_V2_DECLARED_INPUTS["declared_plan_sha256"],
            "venus-v2-fixed-declared-plan")
    subset(plan, {
        "schema": "tb371fc-venus-core-declared-module-plan-v1",
        "module_profile": VENUS_V2_MODULE_PROFILE, "manifest_sha256": manifest_id["sha256"],
        "requested_root": VENUS_V2_ROOT, "selected_module_count": 32,
        "consumer_modinfo_or_depmod_executed": False, "modules_loaded": False,
        "native_probe_qualified": False, "physical_or_guest_qualification": False,
    }, "venus-v2-complete-declared-plan")
    require(type(plan.get("modules")) is list and len(plan["modules"]) == 32
            and type(plan.get("load_order")) is list and len(plan["load_order"]) == 32,
            "venus-v2-declared-plan-count")
    return {"declared_venus_plan_sha256": plan_sha, "declared_selection_sha256": selection_sha,
            "declared_selected_module_count": 32, "declared_load_order_count": 32,
            "private_graph_tools_executed": False, "module_rows_independently_qualified": False,
            "graph_reachability_recomputed": False}


def native_venus_v2_record_binding(before, build, launch, run, manifest, build_id, init_id, serial_id,
                                   *, cohort=None):
    """Bind phase declarations, without loading the consumer or parsing Venus wire records."""
    selected = NATIVE_VENUS_V2_COHORT_PIN if cohort is None else cohort
    require(any(same_json(selected, pin) for pin in
                (NATIVE_VENUS_V2_COHORT_PIN, NATIVE_VENUS_DISCOVERY_COHORT_PIN)),
            "venus-v2-record-cohort")
    c_pin = selected["runtime_linux"]["c_source"]
    records = (before, build, launch, run)
    config = {
        "schema": "tb371fc-native-venus-runtime-v1", "module_profile": VENUS_V2_MODULE_PROFILE,
        "compile_definition": "CONSUMER_NATIVE_VENUS=1", "qce_smmu_sid": 0x592,
        "module_count_source": "the complete retained Venus manifest selection",
        "observation_source": "the original normal post-exit serial snapshot only",
        "outer_qemu_timeout_seconds": 600, "additional_launch_fds": 0,
        "external_firmware_input_added": False, **{key: False for key in VENUS_V2_FALSE},
    }
    require(all(same_json(record.get(VENUS_V2_FIELDS[0]), config) for record in records),
            "venus-v2-four-phase-configuration")
    require(all(set(record) & set(VENUS_V2_FIELDS) == set(VENUS_V2_FIELDS[:count])
                for record, count in zip(records, (2, 6, 7, 8))), "venus-v2-phase-field-inventory")
    base_fields = ("usb_reference_configuration", "native_qce_bwmon_configuration", "native_mdss_configuration",
                   "usb_module_plan", "native_qce_bwmon_plan", "native_mdss_plan",
                   "usb_module_header", "native_qce_bwmon_header", "native_mdss_header")
    require(not any(key in before for key in base_fields), "venus-v2-prepare-has-no-compiled-view")
    plan = before["native_venus_plan"]
    plan_sha = sealed_declaration(plan, "venus-v2-root-plan-digest")
    manifest_id = before["icc_kernel_bundle"]["manifest"]
    selection = manifest["venus_core_inputs"]["selection"]
    selection_sha = identity(json.dumps(selection, sort_keys=True, separators=(",", ":")).encode("ascii"))["sha256"]
    subset(plan, {"schema": "tb371fc-native-venus-root-plan-v1", "module_profile": VENUS_V2_MODULE_PROFILE,
                  "manifest_sha256": manifest_id["sha256"], "selected_module_count": 32,
                  "selection_sha256": selection_sha, "requested_root": VENUS_V2_ROOT,
                  "runtime_wired": False, "modules_loaded": False,
                  **{key: False for key in VENUS_V2_FALSE}}, "venus-v2-root-plan-binding")
    require(all(same_json(record.get("native_venus_plan"), plan) for record in records),
            "venus-v2-four-phase-root-plan")
    previous, roots, segments = (plan.get(key) for key in ("previous_modules", "root_modules", "base_segments"))
    require(type(previous) is list and 1 <= len(previous) <= 28 and type(roots) is list
            and 1 <= len(roots) <= 64 and type(segments) is dict and set(segments) == {"usb", "qbw", "mdss"}
            and all(type(rows) is list for rows in segments.values())
            and same_json(previous, [row for name in ("usb", "qbw", "mdss") for row in segments[name]])
            and type(plan.get("root_module_count")) is int and plan["root_module_count"] == len(roots)
            and type(plan.get("new_module_count")) is int, "venus-v2-root-row-shape")
    require(plan_sha == VENUS_V2_DECLARED_INPUTS["root_plan_sha256"]
            and selection_sha == VENUS_V2_DECLARED_INPUTS["selection_sha256"],
            "venus-v2-fixed-plan-declarations")
    require(type(plan.get("required_mask")) is int and 0 <= plan["required_mask"] < 2**64
            and 0 <= plan["new_module_count"] <= len(roots), "venus-v2-root-count-declarations")
    # The fixed canonical plan identity covers slots/masks/module rows.  Repeating
    # its graph construction here would not independently authenticate any module.
    binding = build["native_venus_compile_headers"]
    require(type(binding) is dict and all(same_json(record.get("native_venus_compile_headers"), binding)
            for record in records[1:]) and "headers" not in binding, "venus-v2-compiled-binding-phases")
    common = {"module_profile": VENUS_V2_MODULE_PROFILE, "selected_module_count": 32,
              "manifest_sha256": manifest_id["sha256"], "selection_sha256": selection_sha,
              "native_venus_plan_sha256": plan_sha}
    subset(binding, {"schema": "tb371fc-native-venus-compile-headers-v1", **common,
                     "consumer_payload_bytes_read": False, "probe_bytes_read": False,
                     "compiler_executed": False, "modules_loaded": False, "runtime_wired": False,
                     **{key: False for key in VENUS_V2_FALSE if key != "probe_result_available"}},
           "venus-v2-compiled-binding-scope")
    headers = binding.get("header_identities")
    require(type(headers) is dict and set(headers) == {
        "usb-module-plan.h", "native-qce-bwmon-plan.h", "native-mdss-plan.h", "native-venus-plan.h"},
        "venus-v2-four-header-identities")
    require(same_json(headers, VENUS_V2_DECLARED_INPUTS["header_identities"]),
            "venus-v2-fixed-header-declarations")
    for value in headers.values():
        require(type(value) is dict and set(value) == {"bytes", "sha256"}
                and 0 < pair(value)["bytes"] <= 64 * 1024, "venus-v2-header-identity")
    probe = binding.get("probe_identity")
    require(type(probe) is dict and set(probe) == {"bytes", "sha256"}
            and 64 <= pair(probe)["bytes"] <= MIB
            and same_json(probe, VENUS_V2_DECLARED_INPUTS["probe_identity"]), "venus-v2-probe-declaration")
    views = binding.get("base_plans")
    require(type(views) is dict and set(views) == {"usb", "qbw", "mdss"},
            "venus-v2-three-base-views")
    prior_views = {}
    for segment, plan_key, config_key, schema, count_key in (
            ("usb", "usb_module_plan", "usb_reference_configuration", "usb-reference", "module_cohort_count"),
            ("qbw", "native_qce_bwmon_plan", "native_qce_bwmon_configuration", "qce-bwmon", "module_count"),
            ("mdss", "native_mdss_plan", "native_mdss_configuration", "mdss", "module_count")):
        view = views[segment]
        digest = sealed_declaration(view, "venus-v2-base-view-digest")
        require(digest == VENUS_V2_DECLARED_INPUTS["base_view_sha256"][segment],
                "venus-v2-fixed-base-view-declaration")
        subset(view, {"schema": "tb371fc-native-venus-base-segment-v1", **common,
                      "segment": segment, "preceding_plan_sha256": prior_views}, "venus-v2-base-view-binding")
        require(all(same_json(record.get(plan_key), view) for record in records[1:]),
                "venus-v2-base-view-phases")
        base_config = build.get(config_key)
        subset(base_config, {"schema": "tb371fc-native-venus-" + schema + "-v1",
                             "module_profile": VENUS_V2_MODULE_PROFILE, count_key: 32,
                             "native_venus_plan_sha256": plan_sha, "base_view_sha256": digest},
               "venus-v2-base-configuration")
        require(all(same_json(record.get(config_key), base_config) for record in records[1:]),
                "venus-v2-base-configuration-phases")
        prior_views[segment] = digest
    msm = binding.get("msm_root_plan")
    msm_sha = sealed_declaration(msm, "venus-v2-msm-view-digest")
    subset(msm, {"schema": "tb371fc-native-venus-msm-root-view-v1", **common,
                 "requested_root": "kernel/drivers/gpu/drm/msm/msm.ko"}, "venus-v2-msm-view-binding")
    require(views["mdss"].get("msm_root_plan_sha256") == msm_sha, "venus-v2-msm-view-reference")
    source_ids = {"mm8013_ktz_consumer_init.c": dict(c_pin)}
    for record in records[1:]:
        require(same_json(record.get("native_venus_sources"), source_ids)
                and same_json(record.get("native_venus_init"), init_id)
                and same_json(record.get("native_venus_header"), headers["native-venus-plan.h"])
                and same_json(record.get("native_qce_bwmon_header"), headers["native-qce-bwmon-plan.h"])
                and same_json(record.get("native_mdss_header"), headers["native-mdss-plan.h"])
                and same_json(record.get("native_qce_bwmon_probe"), probe),
                "venus-v2-three-phase-compiled-identities")
    require(same_json(build.get("usb_module_header"), headers["usb-module-plan.h"])
            and all("usb_module_header" not in record for record in (launch, run)),
            "venus-v2-usb-header-phase")
    compile_row = next(row for row in build["commands"] if row.get("name") == "compile-init")
    argv = compile_row["argv"]
    require([word for word in argv if "CONSUMER_NATIVE_VENUS" in word] == ["-DCONSUMER_NATIVE_VENUS=1"],
            "venus-v2-compile-macro")
    c_path = next(word for word in argv if word.endswith("/" + LINUX_PREFIX + "mm8013_ktz_consumer_init.c"))
    directory = PurePosixPath(argv[-1]).parent
    expected_capture = {c_path: c_pin, str(directory / "native-venus-plan.h"): headers["native-venus-plan.h"],
                        str(directory / "init"): init_id, str(directory / "build.json"): build_id}
    capture = launch["native_venus_input_capture"]
    require(type(capture) is dict and set(capture) == set(expected_capture)
            and same_json(run["native_venus_input_capture"], capture), "venus-v2-capture-inventory")
    for path, wanted in expected_capture.items():
        value = capture[path]
        require(type(value) is dict and set(value) == {"identity", "stat"}
                and same_json(value["identity"], wanted) and type(value["stat"]) is dict
                and set(value["stat"]) == {"st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns"}
                and all(type(item) is int and item >= 0 for item in value["stat"].values())
                and value["stat"]["st_ino"] > 0 and stat.S_ISREG(value["stat"]["st_mode"])
                and value["stat"]["st_size"] == wanted["bytes"], "venus-v2-capture-declaration")
    child = run["native_venus_observation"]
    subset(child, {"schema": "tb371fc-native-venus-runtime-observation-v1",
                   "diagnostic_available": True, "verification_completed": True,
                   "retained_inputs_verified": True, "retained_serial_verified": True,
                   "passed": False, "qualified": False, "runtime_qualified": False,
                   "probe_errno": None, "live_seq0_associated": False,
                   **{key: False for key in VENUS_V2_FALSE},
                   "serial_identity": serial_id}, "venus-v2-retained-observation-declaration")
    observed = child.get("observation")
    subset(observed, {"schema": "tb371fc-native-venus-observation-v1",
                      "manifest_sha256": manifest_id["sha256"], "plan_sha256": plan_sha,
                      "serial": pair(serial_id), "probe_errno": None,
                      "driver_probe_succeeded_inferred": False, "video_session_qualified": False,
                      "runtime_wired": False, "sysfs_observations_atomic": False,
                      "managed_flags_observed": False, "seq0_associated": False,
                      **{key: False for key in VENUS_V2_FALSE}},
           "venus-v2-original-parser-scope")
    require(all(type(observed.get(key)) is bool for key in
                ("protocol_complete", "required_module_receipts_zero", "all_module_records_returned"))
            and observed["protocol_complete"] is True and
            type(observed.get("records")) is int and 0 < observed["records"] <= 192,
            "venus-v2-original-parser-completeness")
    return {"configuration": config, "selected_module_count": 32,
            "root_plan_sha256": plan_sha, "root_module_count": len(roots),
            "previous_module_count": len(previous), "new_module_count": plan["new_module_count"],
            "base_view_sha256": {key: value["sha256"] for key, value in views.items()},
            "msm_root_view_sha256": msm_sha, "header_identity_declarations": headers,
            "probe_identity_declaration": probe, "init_identity": init_id,
            "declared_capture_roles": 4, "phase_declarations_crosschecked": True,
            "original_parser_declaration": {
                "identity": identity(json.dumps(observed, sort_keys=True, separators=(",", ":")).encode("ascii")),
                "protocol_complete": observed["protocol_complete"], "record_count": observed["records"],
                "required_module_receipts_zero": observed["required_module_receipts_zero"],
                "all_module_records_returned": observed["all_module_records_returned"],
                "probe_result_available": False, "probe_errno": None},
            "native_venus_serial_reparsed": False, "native_module_loads_reexecuted": False,
            "headers_probe_or_newc_bytes_read": False, "runtime_sources_reread": False,
            "original_capture_inode_reobserved": False, "native_venus_root_plan_regenerated": False,
            **{key: False for key in VENUS_V2_FALSE}}


def original_records(raw, report, *, cohort=None, native_videocc=False, native_venus_v2=False):
    selected = snapshot_cohort() if cohort is None else cohort
    require(type(native_videocc) is bool and type(native_venus_v2) is bool
            and not (native_videocc and native_venus_v2), "native-videocc-record-selector")
    if native_venus_v2:
        require(cohort is not None and any(same_json(selected, pin) for pin in
                (NATIVE_VENUS_V2_COHORT_PIN, NATIVE_VENUS_DISCOVERY_COHORT_PIN)),
                "venus-v2-record-cohort")
    native_qemu = native_videocc or native_venus_v2
    if native_videocc:
        require(cohort is not None and same_json(selected, NATIVE_VIDEOCC_COHORT_PIN),
                "native-videocc-record-cohort")
    qemu_commit = NATIVE_VIDEOCC_QEMU["commit"] if native_qemu else QEMU_COMMIT
    qemu_tree = NATIVE_VIDEOCC_QEMU["tree"] if native_qemu else QEMU_TREE
    qemu_pin = NATIVE_VIDEOCC_QEMU["elf"] if native_qemu else QEMU_PIN
    contract = NATIVE_VIDEOCC_CONTRACT if native_qemu else CONTRACT
    require(type(raw) is dict and set(raw) == set(selected["members"]),
            "selected-eight-member-inventory" if selected["transport_mode"] == "snapshot"
            else "selected-seven-member-inventory")
    before, build, launch, run, manifest = (object_json(raw[name]) for name in (
        "prepare.json", "inputs/build.json", "guest/launch.json", "guest/run.json",
        "inputs/icc-bundle/bundle.json"))
    report["original_runtime_fields"] = original_runtime_fields(run)
    report["original_error_declaration"] = original_error_binding(run)
    config = expected_configuration(cohort=selected, native_venus_v2=native_venus_v2)
    for record in (before, build, launch, run):
        require(same_json(record.get(FIELDS[0]), config), "four-phase-extraction-selection")
    require(not any(key in before for key in FIELDS[1:])
            and not any(key in build for key in FIELDS[2:])
            and FIELDS[3] not in launch, "extraction-phase-order")
    subset(before, {
        "schema": "tb371fc-cpufreq-artifact-runtime-ci-v1", "phase": "prepare", "passed": True,
        "workflow_commit": selected["head"], "workflow_run_id": str(selected["run"]),
        "workflow_run_attempt": "1", "workflow_event": "push",
        "workflow_ref": "refs/heads/" + selected["branch"], "workflow_repository": REPOSITORY,
        "linux_source_commit": selected["runtime_linux"]["commit"], "linux_source_tree": selected["runtime_linux"]["tree"],
        "qemu_source_commit": qemu_commit, "qemu_source_tree": qemu_tree, "qemu": qemu_pin,
        "host_hardware_forwarding": False, "physical_hardware_tested": False}, "original-prepare-binding")
    sources = before.get("sources")
    require(type(sources) is dict and type(sources.get("linux")) is dict,
            "original-linux-source-declaration")
    subset(sources["linux"], {"commit": selected["runtime_linux"]["commit"], "tree": selected["runtime_linux"]["tree"]}, "original-linux-source-version")
    files = sources["linux"].get("files")
    require(type(files) is dict and all(same_json(files.get(LINUX_PREFIX + name), wanted)
            for name, wanted in (
                ("mm8013_ktz_consumer_init.c", selected["runtime_linux"]["c_source"]),
                ("l3_icc_memory_transport.py", V2_DECODER_PIN if native_venus_v2 else DECODER_PIN),
                ("mm8013_ktz_consumer.py", selected["runtime_linux"]["consumer_source"]))), "original-linux-source-identities")
    contract_id = identity((json.dumps(contract, indent=2, sort_keys=True) + "\n").encode("ascii"))
    require(same_json(before.get("contract"), contract_id)
            and same_json(launch.get("qemu_artifact_contract"), {**contract_id, "contract": contract})
            and same_json(run.get("qemu_artifact_contract"), launch["qemu_artifact_contract"]),
            "original-artifact-contract-declarations")
    qemu_sources = sources.get("qemu")
    require(type(qemu_sources) is dict and qemu_sources.get("commit") == qemu_commit
            and qemu_sources.get("tree") == qemu_tree and type(qemu_sources.get("files")) is dict,
            "original-qemu-source-version")
    for name, field, digest in (
            ("hw/arm/lenovo-tb371fc.c", "qemu_board_source", contract["board_sha256"]),
            ("tb371fc/scripts/model_only.py", "model_only_guard", contract["model_only_sha256"])):
        declared = pair(qemu_sources["files"].get(name))
        require(declared["sha256"] == digest and same_json(launch.get(field), declared)
                and same_json(run.get(field), declared), "original-board-guard-declarations")
    subset(build, {"profile": PROFILE, "build_completed": True, "guest_started": False,
                   "kernel_rebuilt": False, "modules_rebuilt": False}, "original-build-binding")
    require(type(build.get("inputs")) is dict and same_json(build["inputs"].get("init_source"), selected["runtime_linux"]["c_source"]),
            "original-build-c-source")
    flags = {"guest_checks_completed", "guest_kernel_boot_observed", "guest_pid1_observed"}
    require("qemu_launch_attempted" not in launch and all(launch.get(key) is False for key in flags),
            "original-launch-flags")
    for key, value in launch.items():
        if key not in flags:
            require(key in run and same_json(run[key], value), "original-launch-run-field-differs")
    subset(run, {
        "profile": PROFILE, "qemu_launch_attempted": True, "qemu_exit_code": 0,
        "qemu_binary_unchanged": True, "guest_checks_completed": False,
        "guest_kernel_boot_observed": True, "guest_pid1_observed": True,
        "qemu": qemu_pin, "qemu_source_commit": qemu_commit, "qemu_source_tree": qemu_tree,
        "host_hardware_forwarding": False}, "original-run-binding")
    if "physical_hardware_tested" in run:
        require(run["physical_hardware_tested"] is False, "original-physical-scope")
    init = raw["inputs/init"]
    require(64 <= len(init) <= MIB and init[:6] == b"\x7fELF\x02\x01"
            and struct.unpack_from("<HH", init, 16) == (2, 183)
            and struct.unpack_from("<Q", init, 24)[0] != 0, "retained-init-elf-format")
    init_id = identity(init)
    artifact_names = {"Image", "init", "initramfs.cpio.gz", "consumer.dtb", "round17-baseline.dtb"}
    artifacts = build.get("artifacts")
    require(type(artifacts) is dict and set(artifacts) == artifact_names
            and same_json(artifacts["init"], init_id)
            and same_json(artifacts["Image"], VENUS_V2_IMAGE_PIN if native_venus_v2 else IMAGE_PIN), "original-built-artifacts")
    for value in artifacts.values():
        require(type(value) is dict and set(value) == {"bytes", "sha256"}, "original-artifact-identity-shape")
        pair(value)
    for record in (build, launch, run):
        require(same_json(record.get(FIELDS[1]), init_id), "three-phase-retained-init")
    require(same_json(launch.get("artifacts"), artifacts) and same_json(run.get("artifacts"), artifacts)
            and type(run.get("launch_artifacts")) is dict
            and same_json(run["launch_artifacts"], {name: artifacts[name] for name in artifact_names - {"init"}}),
            "original-launched-artifacts")
    serial = observation(raw["guest/serial.log"])
    snapshots = run.get("observation_snapshot_identities")
    require(type(snapshots) is dict and same_json(snapshots.get("serial"), serial),
            "original-post-exit-serial-required")
    failure = run.get("failure_observation_artifacts")
    require(type(failure) is dict and same_json(failure.get("serial"), {"qualified": False, **serial})
            and same_json(run.get("serial"), failure["serial"]), "original-failure-serial-alias")
    # The original snapshot above is mandatory. A failure-only alias cannot replace it.
    report["record_bindings"] = {
        "configuration": config,
        "bundle": bundle_binding(before, build, launch, run, manifest,
                                 identity(raw["inputs/icc-bundle/bundle.json"]), native_venus_v2=native_venus_v2),
        "init": {**init_id, "elf_class": 2, "elf_data": 1, "type": 2, "machine": 183,
                 "entry_nonzero": True, "binary_executed": False},
        "capture_declarations": original_capture_binding(
            build, launch, run, identity(raw["inputs/build.json"]), init_id, cohort=selected,
            native_venus_v2=native_venus_v2),
        "fd_declarations": original_fd_binding(launch, run),
        "original_post_exit_serial": serial, "failure_serial_alias_agrees": True,
        "source_declarations_match_fixed_reviewed_sources": True,
        "qemu_contract_declared_identity": contract_id, "qemu_contract_member_read": False,
        "contract_identity_reconstructed_from_fixed_writer_format": True,
        "original_source_files_reread": False, "launch_argv_reexecuted": False,
    }
    if native_qemu:
        report["native_videocc_declarations"] = native_videocc_record_binding(before, build, launch, run, manifest)
    if native_venus_v2:
        report["native_venus_declarations"] = native_venus_v2_record_binding(
            before, build, launch, run, manifest, identity(raw["inputs/build.json"]), init_id, serial,
            cohort=selected)
    return run, serial


def observe_extractor_error(serial, decoder):
    """Scan through EOF, then verify the fixed decoder's first-error details.

    decode_transport() raises as soon as it sees an error. Its exception alone
    cannot rule out a second selected record later in the retained serial.
    This scan reuses that fixed module's physical lines, prefix and ERROR
    grammar; only one selected record is admitted in this explicit mode.
    """
    require(type(serial) is bytes and len(serial) <= decoder.SERIAL_LIMIT,
            "extractor-error-serial-budget")
    selected = scanned = tail_cr = 0
    details = None
    for number, wire in decoder._physical_lines(serial):
        scanned = number
        require(number <= decoder.PHYSICAL_LINE_LIMIT, "extractor-error-physical-line-budget")
        if decoder.MARKER not in wire:
            continue
        selected += 1
        require(selected == 1, "extractor-error-single-record")
        require(len(wire) <= decoder.PHYSICAL_RECORD_LIMIT and wire.endswith(b"\n"),
                "extractor-error-physical-record")
        body = wire[:-1]
        if body.endswith(b"\r"):
            tail_cr += 1
            body = body[:-1]
        require(wire.count(decoder.MARKER) == 1 and all(32 <= byte < 127 for byte in body),
                "extractor-error-record-ascii")
        record = decoder.RECORD.fullmatch(body)
        require(record is not None, "extractor-error-record-prefix")
        fields = record[1]
        require(len(decoder.MARKER) + 1 + len(fields) + 1 <= decoder.WIRE_LIMIT,
                "extractor-error-wire-budget")
        error = decoder.ERROR.fullmatch(fields)
        require(error is not None, "extractor-error-record-format")
        stage, rc = error[1].decode("ascii"), int(error[2])
        require(-(2**63) <= rc < 2**63, "extractor-error-return-range")
        require((stage == "mount" and rc != 0) or (stage == "read_all" and rc < 0)
                or (stage == "empty" and rc == 0), "extractor-error-c-stage-return")
        details = {"code": "extractor-reported-error", "physical_lf": number,
                   "record_identity": identity(wire), "stage": stage, "rc": rc}
    require(selected == 1 and details is not None, "extractor-error-single-record")
    try:
        decoder.decode_transport(serial)
    except decoder.TransportError as error:
        require(same_json(error.details, details), "fixed-extractor-error-details")
    else:
        raise ValueError("fixed-extractor-error-required")
    return {
        "schema": "tb371fc-l3-memory-extractor-error-observation-v1",
        "serial_identity": {**identity(serial), "physical_lines": scanned,
                            "ends_with_newline": serial.endswith(b"\n")},
        "selected_record_count": selected, "full_serial_scanned": True,
        "selected_trailing_cr_count": tail_cr,
        "error": details, "fixed_decoder_exception_matches": True,
        "stage_return_matches_fixed_c_branch": True,
        "transport_complete": False, "diagnostic_available": False,
        "snapshot_available": False, "snapshot_member_selected": False,
        "snapshot_existence_in_archive_inferred": False,
        "underlying_mount_or_read_error_cause_proven": False,
        **{key: False for key in TRANSPORT_FALSE},
    }


def review_extractor_error_members(archive, raw, run, decoder, census_decoder, report):
    """Observe failed extraction and census independently, then reread seven."""
    primary_error = None
    try:
        report["stage"] = "independent-reviewed-transport-error"
        failure = observe_extractor_error(raw["guest/serial.log"], decoder)
        expected_result = {
            "schema": "tb371fc-l3-icc-memory-extract-result-v1",
            "diagnostic_available": False, "retained_inputs_verified": False,
            "retained_serial_verified": False, "retained_snapshot_verified": False,
            **{key: False for key in RESULT_FALSE}, "error": failure["error"],
        }
        require(same_json(run.get(FIELDS[3]), expected_result), "original-extraction-error-result")
        report["transport_failure"] = failure
        report["producer_transport_failure_matches_independent_decode"] = True
        report["memory_diagnostic_available"] = False
        report["retained_snapshot_available"] = False
        report["snapshot_payload_observation_available"] = False
        report["serial_decodes_to_exact_retained_snapshot"] = False
        report["stage"] = "independent-reviewed-census"
        report["census_observation"] = review_census(
            raw["guest/serial.log"], failure, census_decoder, after_error=True)
        report["census_uses_original_retained_serial"] = True
        report["census_report_projected"] = False
        report["census_after_memory_error_record_order"] = True
        report["census_emission_is_snapshot_capture_time"] = False
    except Exception as error:
        primary_error = error
    if primary_error is None:
        report["stage"] = "selected-member-retention"
    try:
        for name, value in raw.items():
            require(member(archive, name, MEMBER_LIMITS[name]) == value, "selected-member-changed")
    except Exception as retention_error:
        if primary_error is not None:
            report["selected_member_retention_error"] = error_summary(retention_error)
            raise primary_error
        raise
    report["selected_member_payloads_reread"] = True
    report["selected_payload_member_count"] = len(raw)
    report["unselected_archive_payloads_read"] = False
    if primary_error is not None:
        raise primary_error


def review_members(archive, decoder, report, *, census_decoder=None, native_videocc_census=False,
                   native_venus_v2=False, native_venus_discovery=False):
    """Read only the selected fixed cohort; keep every original runtime verdict."""
    selectors = (native_videocc_census, native_venus_v2, native_venus_discovery)
    require(all(type(value) is bool for value in selectors) and sum(selectors) <= 1,
            "native-videocc-census-selector")
    v2_transport = native_venus_v2 or native_venus_discovery
    selected = snapshot_cohort()
    if native_venus_discovery:
        require(census_decoder is not None, "venus-v2-requires-census-decoder")
        report["census_input_binding"] = native_venus_discovery_binding()
        selected = NATIVE_VENUS_DISCOVERY_COHORT_PIN
    elif native_venus_v2:
        require(census_decoder is not None, "venus-v2-requires-census-decoder")
        report["census_input_binding"] = native_venus_v2_binding()
        selected = NATIVE_VENUS_V2_COHORT_PIN
    elif native_videocc_census:
        require(census_decoder is not None, "native-videocc-census-requires-decoder")
        report["census_input_binding"] = native_videocc_census_binding()
        selected = NATIVE_VIDEOCC_COHORT_PIN
    elif census_decoder is not None:
        report["census_input_binding"] = census_cohort_binding()
        selected = CENSUS_COHORT_PIN
    expected = set(MEMBER_LIMITS)
    if selected["transport_mode"] == "extractor-error":
        require(census_decoder is not None, "extractor-error-requires-census")
        expected.remove("guest/" + SNAPSHOT_NAME)
    require(type(report) is dict and set(selected["members"]) == expected, "reader-member-contract")
    names = [item.filename for item in archive.infolist()]
    for name in selected["members"]:
        require(names.count(PREFIX + name) == 1, "selected-member-missing-or-duplicate")
    raw = {}
    for name, wanted in selected["members"].items():
        require(type(wanted.get("bytes")) is int and 0 < wanted["bytes"] <= MEMBER_LIMITS[name],
                "selected-member-pin-budget")
        value = member(archive, name, MEMBER_LIMITS[name])
        require(identity(value) == wanted, "selected-member-identity")
        raw[name] = value
    report["selected_members"] = {name: identity(value) for name, value in raw.items()}
    report["stage"] = "original-phase-records"
    run, serial_id = original_records(raw, report, cohort=selected, native_videocc=native_videocc_census,
                                      native_venus_v2=v2_transport)
    if selected["transport_mode"] == "extractor-error":
        return review_extractor_error_members(archive, raw, run, decoder, census_decoder, report)
    report["stage"] = "independent-reviewed-transport"
    transport, decoded = decoder.decode_transport(raw["guest/serial.log"])
    require(type(transport) is dict and transport.get("schema") == "tb371fc-l3-memory-hex-transport-v1"
            and transport.get("transport_complete") is True and transport.get("snapshot_format_valid") is True
            and all(transport.get(key) is False for key in TRANSPORT_FALSE)
            and type(decoded) is bytes and same_json(transport.get("snapshot_identity"), identity(decoded))
            and type(transport.get("serial_identity")) is dict
            and same_json(pair(transport["serial_identity"]), pair(serial_id)), "reviewed-transport-result")
    require(decoded == raw["guest/" + SNAPSHOT_NAME], "serial-snapshot-byte-equivalence")
    expected_result = {
        "schema": "tb371fc-l3-icc-memory-extract-result-v1",
        "diagnostic_available": True, "retained_inputs_verified": True,
        "retained_serial_verified": True, "retained_snapshot_verified": True,
        **{key: False for key in RESULT_FALSE},
        "serial_identity": serial_id, "transport": transport,
        "snapshot": {"name": SNAPSHOT_NAME, **identity(decoded)},
    }
    require(same_json(run.get(FIELDS[3]), expected_result), "original-extraction-result")
    report["transport"] = transport
    report["serial_decodes_to_exact_retained_snapshot"] = True
    report["producer_transport_result_matches_independent_decode"] = True
    report["stage"] = "snapshot-local-record-observation"
    report["payload_observation"] = observe_snapshot_payload(
        decoded, transport["snapshot"], native_venus_v2=v2_transport)
    census_error = None
    if census_decoder is not None:
        report["stage"] = "independent-reviewed-census"
        try:
            report["census_observation"] = review_census(raw["guest/serial.log"], transport, census_decoder)
            report["census_uses_original_retained_serial"] = True
            report["census_report_projected"] = False
            report["census_after_memory_transport_record_order"] = True
            report["census_emission_is_snapshot_capture_time"] = False
        except Exception as error:
            census_error = error
    if census_error is None:
        report["stage"] = "selected-member-retention"
    try:
        for name, value in raw.items():
            require(member(archive, name, MEMBER_LIMITS[name]) == value, "selected-member-changed")
    except Exception as retention_error:
        if census_error is not None:
            report["selected_member_retention_error"] = error_summary(retention_error)
            raise census_error
        raise
    report["selected_member_payloads_reread"] = True
    report["selected_payload_member_count"] = len(raw)
    report["unselected_archive_payloads_read"] = False
    if census_error is not None:
        raise census_error
    if v2_transport:
        report["venus_source_messages"] = observe_venus_source_messages(raw["guest/serial.log"])


def error_summary(error):
    value = {"type": type(error).__name__}
    if isinstance(error, ValueError) and re.fullmatch(r"[a-z0-9-]{1,96}", str(error)):
        value["label"] = str(error)
    details = getattr(error, "details", None)
    if type(details) is dict and set(details) <= {
            "code", "snapshot_physical_lf", "physical_lf", "record_identity", "stage", "rc"}:
        safe = {}
        for key, item in details.items():
            if key == "record_identity":
                safe[key] = pair(item)
            elif key in ("code", "stage"):
                require(type(item) is str and re.fullmatch(r"[a-z0-9-]{1,96}", item),
                        "error-detail-label")
                safe[key] = item
            else:
                require(type(item) is int and -(2**63) <= item < 2**63, "error-detail-number")
                safe[key] = item
        value["details"] = safe
    return value


def bounded_report(report):
    raw = (json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False) + "\n").encode("ascii")
    if len(raw) <= REPORT_LIMIT:
        return raw, False
    reduced = {
        "schema": SCHEMA, "diagnostic_completed": False,
        **{key: False for key in SCOPE_FALSE},
        "original_runtime_fields": report.get("original_runtime_fields"),
        "error": {"label": "finite-report-budget"}, "unemitted_report_identity": identity(raw),
    }
    return (json.dumps(reduced, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                       allow_nan=False) + "\n").encode("ascii"), True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("archive", "artifact-metadata", "run-metadata", "repository-metadata", "linux-repo", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--census", action="store_true",
                       help="select the fixed seven-member #200 extraction-error cohort and decode its independent census")
    modes.add_argument("--native-videocc-census", action="store_true",
                       help="select the fixed eight-member #202 native VIDEOCC snapshot and census cohort")
    modes.add_argument("--native-venus-v2-runtime", action="store_true",
                       help="select fixed #207 N32 Venus declarations, V2 memory snapshot and same-serial census")
    modes.add_argument("--native-venus-discovery-runtime", action="store_true",
                       help="select fixed later #207 discovery inputs; decode only its own snapshot, census and messages")
    args = parser.parse_args()
    v2_transport = args.native_venus_v2_runtime or args.native_venus_discovery_runtime
    with_census = args.census or args.native_videocc_census or v2_transport
    if sys.version_info < (3, 11):
        parser.error("Use Python 3.11 or newer")
    report = {
        "schema": SCHEMA, "diagnostic_completed": False, "stage": "reader-environment",
        **{key: False for key in SCOPE_FALSE},
        "reader_workflow_commit": os.environ.get("GITHUB_SHA"),
        "reader_workflow_run": os.environ.get("GITHUB_RUN_ID"),
        "started_utc": datetime.now(timezone.utc).isoformat(),
    }
    retained, completed = {}, False
    census_decoder = None
    cohort = None
    try:
        require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
                and os.environ.get("GITHUB_EVENT_NAME") == "push"
                and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
                and os.environ.get("GITHUB_REF") == (NATIVE_VENUS_DISCOVERY_READER_BRANCH if args.native_venus_discovery_runtime
                                                     else NATIVE_VENUS_V2_READER_BRANCH if args.native_venus_v2_runtime
                                                    else NATIVE_VIDEOCC_READER_BRANCH if args.native_videocc_census
                                                    else CENSUS_READER_BRANCH if args.census else READER_BRANCH)
                and re.fullmatch(r"[0-9a-f]{40}", os.environ.get("GITHUB_SHA", ""))
                and re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", "")),
                "reader-normal-data-workflow")
        if args.native_venus_discovery_runtime:
            report["stage"] = "native-venus-discovery-input-contract"
            report["census_input_binding"] = native_venus_discovery_binding()
            cohort = NATIVE_VENUS_DISCOVERY_COHORT_PIN
        elif args.native_venus_v2_runtime:
            report["stage"] = "native-venus-v2-input-contract"
            report["census_input_binding"] = native_venus_v2_binding()
            cohort = NATIVE_VENUS_V2_COHORT_PIN
        elif args.native_videocc_census:
            report["stage"] = "native-videocc-census-input-contract"
            report["census_input_binding"] = native_videocc_census_binding()
            cohort = NATIVE_VIDEOCC_COHORT_PIN
        elif args.census:
            report["stage"] = "census-input-contract"
            report["census_input_binding"] = census_cohort_binding()
            cohort = CENSUS_COHORT_PIN
        decoder_path = args.linux_repo / DECODER_PATH
        for name, path, maximum in (
                ("reader_source", Path(__file__), 2 * MIB),
                ("decoder_source", decoder_path, MIB),
                ("repository_api", args.repository_metadata, 2 * MIB),
                ("run_api", args.run_metadata, 2 * MIB),
                ("artifact_api", args.artifact_metadata, 2 * MIB)):
            retained[name] = (path, maximum, file_snapshot(path, maximum))
        if with_census:
            census_path = args.linux_repo / CENSUS_PATH
            retained["census_decoder_source"] = (census_path, MIB, file_snapshot(census_path, MIB))
        report["stage"] = "official-source-metadata"
        run, artifact, repository = (object_json(retained[name][2][0])
                                    for name in ("run_api", "artifact_api", "repository_api"))
        report["source"] = api_binding(run, artifact, repository, cohort=cohort)
        report["stage"] = "fixed-reviewed-decoder"
        decoder_raw = retained["decoder_source"][2][0]
        decoder = load_decoder(decoder_raw, decoder_path, native_venus_v2=v2_transport)
        report["reviewed_decoder"] = {
            "repository": "cyjin-yl/TB371FC-6.12",
            "commit": V2_DECODER_CHECKOUT["commit"] if v2_transport else TRANSPORT_ORIGIN_COMMIT,
            "tree": V2_DECODER_CHECKOUT["tree"] if v2_transport else TRANSPORT_ORIGIN_TREE,
            "path": DECODER_PATH, **identity(decoder_raw), "identity_checked_before_load": True,
            "source_loaded_from_artifact": False, "consumer_or_kernel_code_executed": False,
        }
        if with_census:
            report["stage"] = "fixed-reviewed-census-decoder"
            census_raw = retained["census_decoder_source"][2][0]
            census_decoder = load_census_decoder(census_raw, census_path)
            report["reviewed_census_decoder"] = {
                "repository": "cyjin-yl/TB371FC-6.12",
                "commit": CENSUS_ORIGIN_COMMIT, "tree": CENSUS_ORIGIN_TREE,
                "path": CENSUS_PATH, **identity(census_raw),
                "identity_checked_before_load": True, "source_loaded_from_artifact": False,
                "consumer_or_kernel_code_executed": False,
            }
        report["stage"] = "fixed-public-container"
        zip_pin = ZIP_PIN if cohort is None else cohort["zip"]
        retained["archive"] = (args.archive, zip_pin["bytes"], file_snapshot(args.archive, zip_pin["bytes"]))
        require(len({str(path.absolute()) for path, _, _ in retained.values()}) == len(retained),
                "reader-input-path-alias")
        archive, inventory = open_archive(retained["archive"][2][0], cohort=cohort)
        with archive:
            report["archive"] = {**zip_pin, **inventory}
            if args.native_venus_discovery_runtime:
                review_members(archive, decoder, report, census_decoder=census_decoder,
                               native_venus_discovery=True)
            elif args.native_venus_v2_runtime:
                review_members(archive, decoder, report, census_decoder=census_decoder,
                               native_venus_v2=True)
            elif args.native_videocc_census:
                review_members(archive, decoder, report, census_decoder=census_decoder,
                               native_videocc_census=True)
            elif args.census:
                review_members(archive, decoder, report, census_decoder=census_decoder)
            else:
                review_members(archive, decoder, report)
        completed = True
    except Exception as error:
        report["error"] = error_summary(error)
    finally:
        # These are this reader's current files. They cannot reobserve closed
        # runtime descriptors or the original runner's captured source inodes.
        failures = []
        for name, (path, maximum, captured) in retained.items():
            try:
                require(file_snapshot(path, maximum) == captured, "retained-input-changed")
            except Exception:
                failures.append(name)
        report["retained_inputs"] = {
            name: identity(captured[0]) for name, (_, _, captured) in retained.items()}
        report["reader_current_inputs_unchanged"] = not failures
        if failures:
            completed = False
            report["retention_error_roles"] = failures
            report.setdefault("error", {"label": "retained-input-changed"})
    report["diagnostic_completed"] = completed
    if completed:
        report["stage"] = "complete-data-review"
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    raw, over_budget = bounded_report(report)
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "review.json").open("xb") as stream:
        require(stream.write(raw) == len(raw), "report-short-write")
    print(raw.decode("ascii"), end="")
    return 0 if completed and not over_budget else 1


if __name__ == "__main__":
    raise SystemExit(main())
