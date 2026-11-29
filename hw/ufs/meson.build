system_ss.add(when: 'CONFIG_UFS', if_true: files('ufs.c', 'lu.c', 'crypto.c', 'sg.c',
                                                  'transform.c', 'transfer.c'))
system_ss.add(when: 'CONFIG_UFS_PCI', if_true: files('ufs-pci.c'))
system_ss.add(when: 'CONFIG_UFS_SYSBUS', if_true: files('ufs-sysbus.c'))
system_ss.add(when: 'CONFIG_QCOM_SM8250_UFS', if_true: files('qcom-sm8250-ufs.c'))
