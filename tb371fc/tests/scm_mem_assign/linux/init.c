// SPDX-License-Identifier: GPL-2.0-or-later
/* PID 1 for the manual heap reproduction: use memory until CMA is empty. */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/wait.h>
#include <unistd.h>

static long cma_free_kb(void)
{
	char text[4096];
	int fd = open("/proc/meminfo", O_RDONLY);
	ssize_t size = read(fd, text, sizeof(text) - 1);
	char *line;

	close(fd);
	text[size > 0 ? size : 0] = 0;
	line = strstr(text, "CmaFree:");
	return line ? atol(line + 8) : -1;
}

int main(void)
{
	int status, console = open("/dev/console", O_RDWR);
	pid_t child;

	dup2(console, 0);
	dup2(console, 1);
	dup2(console, 2);
	mount("proc", "/proc", "proc", 0, 0);
	printf("INIT CmaFree=%ld kB\n", cma_free_kb());
	child = fork();
	if (!child) {
		while (cma_free_kb() > 200) {
			void *p = mmap(0, 1 << 20, PROT_READ | PROT_WRITE,
				       MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);

			if (p == MAP_FAILED)
				break;
			memset(p, 0xa5, 1 << 20);
		}
		_exit(0);
	}
	waitpid(child, &status, 0);
	/* The OOM killer may end the child: CMA was used up either way. */
	printf("SURVIVED CmaFree=%ld kB, child status 0x%x\n",
	       cma_free_kb(), status);
	reboot(RB_POWER_OFF);
	for (;;)
		pause();
}
