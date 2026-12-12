# Minimal TB371FC development build; deliberately excludes virt.
CONFIG_LENOVO_TB371FC=y
# This board is a software hardware model, never a host-device forwarding VM.
CONFIG_REIMS_GRAPHICS_PCI=n
# QEMU's edu test device: tb371fc-paravirt-pcie-test raises an MSI and INTx
# from it on the paravirt-pcie=on lane.
CONFIG_EDU=y
