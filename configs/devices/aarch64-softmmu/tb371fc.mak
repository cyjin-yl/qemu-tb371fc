# Minimal TB371FC development build; deliberately excludes virt.
CONFIG_LENOVO_TB371FC=y
# QEMU's edu test device: tb371fc-paravirt-pcie-test raises an MSI and INTx
# from it on the paravirt-pcie=on lane.
CONFIG_EDU=y
