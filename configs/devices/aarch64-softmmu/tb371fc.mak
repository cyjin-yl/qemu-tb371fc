# Minimal TB371FC development build; deliberately excludes virt.
CONFIG_LENOVO_TB371FC=y
# This board is a software hardware model, never a host-device forwarding VM.
CONFIG_REIMS_GRAPHICS_PCI=n
# Only the in-process TPM is permitted on the dedicated build.
CONFIG_TPM_PASSTHROUGH=n
CONFIG_TPM_EMULATOR=n
# QEMU's edu test device: tb371fc-paravirt-pcie-test raises an MSI and INTx
# from it on the paravirt-pcie=on lane.
CONFIG_EDU=y
# Emulated peripherals for the opt-in DWC3 host on the minimal build.
CONFIG_USB_HID=y
CONFIG_USB_HUB=y
CONFIG_USB_STORAGE_CLASSIC=y
