# Native A650 compute on a physical Vulkan device

**Retired historical material.** Host graphics and all other hardware
forwarding are prohibited for TB371FC. A650 now rejects the backend/socket
properties below before connecting, and the old diagnostic refuses execution.
Do not build, deploy or activate this historical helper as an emulation path.
See [the current execution contract](../../tb371fc/docs/model-only.md).

The default `sp-backend=cpu` retains the native IR3 interpreter. The explicit
`vulkan` choice translates supported 32-bit integer compute ALU prefixes to
SPIR-V and executes them on a selected physical GPU. It does not substitute a
guest driver or HAL. Raster VS/FS still use the native CPU interpreter.

This initial backend supports one invocation per workgroup and bounded
MOV/COV, integer ADD, and XOR forms. Memory and control instructions retain
the existing IR3 and SMMU callbacks. A failed store retains the actual written
prefix. Unknown ALU instructions never fall back to CPU execution. Supported
instructions before a fault commit only after the GPU fence and visibility
barrier succeed; other architectural registers remain unchanged.

Build the worker **inside the development container**:

```sh
cc -std=c11 -O2 -Wall -Wextra -Werror -Iinclude \
  hw/display/qcom-adreno-ir3-spirv.c \
  contrib/adreno/qcom-adreno-vulkan-worker.c -lvulkan -o adreno-vulkan-worker
```

Deploy that binary to the GPU host, then run it in the task's observable pane
with a fresh private Unix socket and explicit hardware IDs, for example:

```sh
VK_DRIVER_FILES=/usr/share/vulkan/icd.d/intel_icd.x86_64.json \
  ./adreno-vulkan-worker --socket /PRIVATE/PATH/worker.sock \
  --vendor 0x8086 --device 0x56a5
```

The worker rejects software/CPU Vulkan devices. It does not map guest memory.
A private SSH Unix-socket forward may connect a QEMU container to a separate
GPU host. Add these properties to the same TB371FC machine:

```text
-global qcom-adreno-a650.sp-backend=vulkan
-global qcom-adreno-a650.vulkan-socket=/PRIVATE/PATH/forward.sock
```

For an existing SSH service that supports shell sessions but not Unix-socket
forwarding, `ssh-socket-stdio.py` carries the same byte stream over `ssh -T`.
Run the script on the GPU host and connect its stdin/stdout to a task-private
local Unix listener, for example with an already installed `socat`:

```sh
socat UNIX-LISTEN:/PRIVATE/PATH/forward.sock,fork,mode=0600,unlink-close=0 \
  'EXEC:ssh -T GPU_HOST python3 /PATH/ssh-socket-stdio.py --socket /PRIVATE/PATH/worker.sock'
```

Use directory ownership and narrowly scoped permissions appropriate to the
QEMU process; do not change global service settings. The relay preserves
message bytes, applies backpressure and propagates EOF; diagnostics use
stderr. The four integrated A380 cases used this stdio transport. Its
capability round trip took 0.204 seconds within the unchanged 5-second
client deadline.

An unavailable worker fails realization. A broken connection, timeout, or lost
device faults the active native dispatch; no completion or fallback is emitted.
External Vulkan sessions cannot migrate. Stop the task-owned worker and SSH
forward after verification; do not reuse another task's socket.

`sp-vulkan-instructions` counts confirmed native ALU-prefix instructions;
`sp-vulkan-blocks` counts successful GPU submissions. The memory-instruction
counter counts successful native memory instructions, while existing byte
counters retain failed-store prefixes. Vendor/device/type properties report
the worker's actual physical device. These counters do not establish faster
execution, working Android graphics, raster acceleration, or full A650 support.
