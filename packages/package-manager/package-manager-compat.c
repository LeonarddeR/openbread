/* Package Manager only: the distribution headers bind fcntl to the
 * GLIBC_2.28 fcntl64 entry. The reader's glibc 2.26 exports fcntl@GLIBC_2.4,
 * which passes 64-bit lock commands (F_GETLK64 and so on) to the kernel's
 * fcntl64 syscall, matching the flock64 layout compat.h asserts. */
#include <stdarg.h>

extern int old_fcntl(int, int, ...);
__asm__(".symver old_fcntl,fcntl@GLIBC_2.4");

int __wrap_fcntl(int fd, int command, ...)
{
    va_list arguments;
    va_start(arguments, command);
    void *argument = va_arg(arguments, void *);
    va_end(arguments);
    return old_fcntl(fd, command, argument);
}
