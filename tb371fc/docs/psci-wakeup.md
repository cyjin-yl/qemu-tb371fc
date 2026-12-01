# GIC WakeRequest for retained PSCI standby

The existing `-M tb371fc,psci-cpuidle-reference=on` policy now connects each
emulated GIC Redistributor's `wake-request` output to its CPU's separate
`psci-wake-request` input. This is a digital platform power-controller
reference. It does not emulate Qualcomm power firmware, context loss,
physical residency, or power savings. The option remains off by default.

## Source contract and observed failure

Arm IHI 0069F section 10.1 specifies that, while `ProcessorSleep` is set,
interrupts eligible for the sleeping PE remain at the Redistributor and
request wakeup instead of being forwarded to its CPU interface. CPU-interface
group enables must be disabled before entering that state. Thus IRQ/FIQ
delivery alone cannot implement the power-controller wake path:

https://documentation-service.arm.com/static/6012f0024ccc190e5e68124f

The fixed Lenovo Linux source disables Group 1 and sets `ProcessorSleep` in
its CPU PM enter notifier; on exit it clears sleep and restores the CPU
interface. The production Image has the same sequence. Its synchronous
cross-CPU call waits for the receiving CPU to service a real SGI; waking the
CPU must not clear that SGI or complete the caller's software lock:

- [CPU PM notifier, Lenovo 9d8abebf](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/drivers/irqchip/irq-gic-v3.c).
- [Synchronous SMP calls, same commit](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/kernel/smp.c).
- [Instruction-cache synchronization, same commit](https://github.com/tem423/android_kernel_lenovo_tb371fc/blob/9d8abebf4ac4d45cf4cc11b5b6bc5e4483d10fd1/arch/arm64/include/asm/cacheflush.h).

The prior full16 candidate reproduced the missing wake in an independent
two-CPU normal guest: CPU7 remained asleep with SGI1 enabled and pending,
not active. Read-only original-input observation independently found the
same sleeping Redistributor and pending SGI1 while another CPU waited for
a synchronous call. These observations do not establish Android boot
completion. Candidate-specific runtime results are recorded separately.

## Signal and CPU behavior

The opt-in GIC property `wakeup-reference` checks eligible Distributor and
Redistributor pending bits independently of the CPU-interface priority
sentinel, including interrupts at priority 0xff. Individual interrupt enable,
Distributor group enable, active state, security and target routing remain
authoritative. The wake decision does not use CPU-interface IGRPEN, PMR or
running priority. While `ProcessorSleep` is set, this profile suppresses
ordinary physical IRQ/FIQ/NMI forwarding and asserts WakeRequest for an
eligible pending interrupt. It never changes guest interrupt-enable or
pending bits. Once asserted, the request remains latched until the guest
clears `ProcessorSleep`, even if the original pending interrupt is withdrawn.
The wake reference covers enabled SGIs, PPIs and directly routed SPIs;
1-of-N SPIs and LPIs are outside this bounded wake contract.

The CPU input is a separately named GPIO. It sets no `CPU_INTERRUPT_*` bit
and does not inject an architectural exception. A high input kicks the vCPU
thread so it reevaluates work. Only a CPU currently in this policy's retained
PSCI standby treats the level as work. `PSCI_OFF` is checked first and remains
off until a successful explicit `CPU_ON` operation.

The retained-wait marker is set before checking for work, covering a wake
already pending at entry. A later signal also wakes the halted thread.
Both marker and input use atomic accesses across vCPUs. Immediate return,
normal departure from halt, CPU_OFF and CPU reset clear the marker. A
firmware standby call is not a guest WFI instruction and does not acquire a
guest WFI trap from HCR/SCTLR. Accepted state IDs, SMC32/64 negotiation and
the documented standby downgrade remain unchanged.

The caller resumes after its SMC with retained context. Guest code clears
`ProcessorSleep`, restores group enables, and acknowledges and retires the
actual SGI normally. No wake path clears a guest CSD lock or manufactures a
successful SMP call.

## Reset and migration

GIC reset clears architectural pending/enable state and drives all wake
outputs low. A CPU-only reset clears its retained-wait marker but preserves
the GIC-owned input level; resetting one PE does not reset its Redistributor.
After loading the GIC, routing and pending caches are rebuilt and the wake
outputs are driven from the migrated sticky latch. The CPU input level is
never a second independent migration field.

The integrated board policy identity is 3. Earlier enabled identities 1
and 2 are rejected because they do not contain the complete combined sticky
latch and retained-wait contract. Both directions of an enabled/disabled
policy mismatch are rejected; old enabled streams cannot silently acquire
different wake behavior. Default-off identity 0 and existing main
CPU/GIC wire fields are unchanged. With the option enabled, the GIC has a
four-byte immutable configuration subsection (profile 2), each Redistributor
has a one-byte sticky-latch subsection, and each CPU has a one-byte
retained-wait subsection. A set latch with `ProcessorSleep` clear is rejected. A retained wait must belong to an on, halted CPU;
its WFI halt reason is restored after the generic power-state field. Missing
or unexpected opt-in subsections are rejected. No new guest register is
introduced.

`test_psci_wakeup.py` uses normal executed AArch64 instructions on CPUs0/7,
real SGI1 generation, the two documented suspend states and both SMC widths.
The existing `test_psci_cpuidle.py` additionally exercises timer wakeup,
normal saved-state continuation, reset and configuration mismatch. Runtime
pass counts are published only after execution against the frozen candidate.


## Frozen full17 validation

The following receipts describe the historical full17 candidate and its
identity-2 contract, before the integration changes described above.

Full17 was built by normal Ninja dependency tracking, including the changed
ARM CPU and GIC headers; no foreign object overlay was used. The candidate
SHA-256 is
`8efddd05861a5b548f3fab4b6322d88df4b8148d6d0a2061099a0f00da360e4b`,
from source tree `ea41023731010c40cc827ec39a6c511c12d1762e`.
The integrated paused-machine smoke test confirmed the enabled GIC profile
and all eight distinct CPU wake inputs, then exited normally.

The independent real-SGI guest passed all four state/timing combinations:
both documented standby states with SGI1 already pending and arriving after
entry. The guest observed unchanged disabled CPU-interface group state and
pending SGI1 when the SMC returned, then restored its interface and
acknowledged/retired interrupt 1 itself. Its CPU_OFF control stayed off under
SGI1 until explicit CPU_ON; its feature-off control preserved the old
blocked behavior. These are executed TCG guest observations, not physical
power-residency or context-loss measurements.

The existing PSCI suite also passed all six checks: default-format timer
behavior, eight-CPU feature negotiation, the two states and SMC widths,
machine reset, ordinary saved-state continuation and timer wake, and both
configuration-mismatch directions. Its three normal child processes exited
0; the two incompatible receivers exited 1 before continuation. All were
waited and reaped without forced termination. The first run of this suite
stopped because its assertion only recognized the older board diagnostic:
the new GIC configuration subsection had already correctly rejected the
mismatch. The test-only correction recognizes the exact GIC configuration
reasons and retains the exit/no-continuation requirements. The failed run
and the frozen model were preserved.

See [the PSCI regression receipt](../evidence/psci-cpuidle-full17-runtime.json)
for hashes and cleanup details. Android original-input progress is reported
separately and is not inferred from these component checks.

## Original-input full17 observation

The frozen full17 candidate also ran the unchanged captured kernel, ramdisk,
full device tree and bootargs with the same six LUNs and explicit reference
profiles. In `native-full028`, Android second-stage init started at guest
60.291129 seconds. The previously waiting `msm_11ad_proxy` modprobe exited 0
at 81.330679 seconds, followed by the audio module loader exiting 0. The log
then records starts for `logd`, the service managers, `vold` and `keystore2`.
These are observed progress markers, not service-health or boot-completion
checks.

This attempt ended in a new kernel failure: at 127.837321 seconds the guest
reported a synchronous external abort in `spcom_local_powerup+0x34/0x110`.
QEMU recorded a rejected four-byte read at unmapped physical address
`0x0188103c`; a kernel panic followed at 127.866255 seconds. The observer's
normal QMP shutdown and process exit 0 describe cleanup, not a successful
Android boot. No boot-complete property or interactive display was verified.
Missing MM8013 measurement words continued to report errors; no physical
battery samples were supplied or inferred.

See [the executed SGI evidence](../evidence/psci-wakeup-runtime.json) for
the exact same-ELF baseline comparison and the host v1/v2 qualification,
[the full17 runtime record](../evidence/docbulk-full17-runtime.json) for the
build, component receipts and this failure, and
[the unchanged-input history](../evidence/docbulk-original-input-observation.json)
for native028 as observation 21. The earlier 20 observations are retained
unchanged. Prior public full16 CI results remain attributed to full16.
