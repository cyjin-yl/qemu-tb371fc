/* Minimal dynamic-C entry using the public AOSP Android 14 __libc_init ABI.
 * The program has no executable preinit/init/fini constructors or C++ objects.
 * See the preserved aosp-crtbegin.c and aosp-libc_init_common.h for provenance.
 */
typedef void init_func_t(int,char **,char **);
typedef void fini_func_t(void);
typedef struct { init_func_t **preinit_array,**init_array; fini_func_t **fini_array; } structors_array_t;
extern int main(int,char **,char **);
extern void __libc_init(void *,void (*)(void),int (*)(int,char **,char **),const structors_array_t *) __attribute__((noreturn));
__attribute__((used)) static void _start_main(void *args)
{
    const structors_array_t array={0,0,0};
    __libc_init(args,0,main,&array);
}
__asm__(".text; .global _start; .type _start,%function; _start: mov x29,#0; mov x30,#0; mov x0,sp; b _start_main; .size _start, .-_start");
