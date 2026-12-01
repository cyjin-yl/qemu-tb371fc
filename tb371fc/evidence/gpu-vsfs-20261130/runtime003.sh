#!/bin/bash
set -eu
export PYTHONPATH=/work/qemu-native-adreno-cf805-001/tb371fc/tests
python3 /work/dbd0-vsfs-20261130/repo/tb371fc/tests/test_adreno_driver_vsfs.py --qemu /work/dbd0-vsfs-20261130/build003/qemu-system-aarch64 --sqe /work/stock-android-frontier-cf805-20261129/native-a650-firmware/a650_sqe.fw --out /work/vsfs-r003 > /work/dbd0-vsfs-20261130/runtime003.log 2>&1
