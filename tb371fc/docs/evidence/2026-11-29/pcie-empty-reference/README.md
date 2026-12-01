# PCIe empty-port compiled validation

The seven functional groups passed on full06 (SHA256
`5b5374d57a1950dac59ca24008f84e20659fdec582d9bb2d54fad0d98e2f70b1`).
They cover default-off absence, both exact captured PHY programs and finite
empty-link behavior, missing/wrong program rejection, distinct clock roles,
invalid MMIO and AHB gating, physical reset/power inputs, and normal migration.

The unchanged migration-negative test then saved an actual QEMU migration
stream, successfully restored its untouched copy, and changed documented
bytes in the PCIe instance 0 state. Full06 accepted all five unreachable
states; the power-off case could requalify without new PHY programming.
Those results are a recorded defect reproduction, not a successful fix.

Full07 (SHA256
`246dd021536f3543e42da78330b2b7dd82ace5c2887cc67af42878253e633769`)
restored the normal snapshot and rejected each identical mutation category:
power-off with calibration, PHY reset with calibration, nonzero unwritten
word, core reset with controller state, and qualified state with neither
ready nor a pending deadline. Each rejection came specifically from the
PCIe VMState post-load hook with `-EINVAL`; unrelated process failure is not
a passing result. Every child was reaped. The binary and test hashes were
unchanged across each execution.

The test source SHA256 for both before and after runs is
`6ebfb2c3dbdeef0e48c56714cca7875c82e982faa1a5012950d344f067cb66d5`.
The public test uses the same code with its import adapted to the public
functional-test filename. These are compiled QTest MMIO/clock/reset and
migration results; no guest CPU execution, physical PCIe device or real
PCIe endpoint enumeration is claimed. Native guest progression is recorded
separately.
