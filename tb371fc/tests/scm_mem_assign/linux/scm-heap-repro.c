// SPDX-License-Identifier: GPL-2.0-only
/* What fastrpc_rpmsg_probe() of 7.3.9 does with its memory-region, no rpmsg. */
#include <linux/init.h>
#include <linux/of.h>
#include <linux/of_reserved_mem.h>
#include <linux/ioport.h>
#include <linux/firmware/qcom/qcom_scm.h>
static int __init heap_repro(void)
{
	struct device_node *np = of_find_node_by_path("/reserved-memory/adsp-rpc-remote-heap");
	struct reserved_mem *rmem = np ? of_reserved_mem_lookup(np) : NULL;
	struct qcom_scm_vmperm perms[2] = {
		{ QCOM_SCM_VMID_LPASS, QCOM_SCM_PERM_RWX },
		{ QCOM_SCM_VMID_ADSP_HEAP, QCOM_SCM_PERM_RWX },
	};
	u64 src = BIT(QCOM_SCM_VMID_HLOS);
	int ret;

	if (!rmem)
		return 0;
	ret = qcom_scm_assign_mem(rmem->base, rmem->size, &src, perms, 2);
	pr_info("heap-repro: %pa+%pa assigned to the ADSP: %d\n", &rmem->base, &rmem->size, ret);
	return 0;
}
late_initcall(heap_repro);
