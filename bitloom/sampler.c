// Finds out which functions a program spends its time in, without special permission.
//
// This is loaded into the program being measured (through LD_PRELOAD). About every
// millisecond of processor time, or less often on some systems, Linux interrupts the
// program. Each time, this code notes the address being run and the addresses of the
// functions that led there. When the program ends, the notes are written to a file that
// profile.py reads. Works on 64-bit Intel and AMD processors only.

#define _GNU_SOURCE
#include <errno.h>
#include <link.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/time.h>
#include <sys/uio.h>
#include <ucontext.h>
#include <unistd.h>

#define DEPTH 48       // how many callers to follow at most
#define SAMPLES 60000  // room for about a minute; later interruptions are ignored

static uintptr_t (*notes)[DEPTH];  // one row per interruption, ended by a zero
static unsigned used;              // how many rows have been handed out

// Runs at each interruption. Takes the processor's state, fills in one row of notes.
static void interrupted(int number, siginfo_t *info, void *state) {
    (void)number; (void)info;
    int kept_errno = errno;  // the program must not notice that this ran
    unsigned row = __atomic_fetch_add(&used, 1, __ATOMIC_RELAXED);
    if (row < SAMPLES) {
        greg_t *registers = ((ucontext_t *)state)->uc_mcontext.gregs;
        uintptr_t frame = registers[REG_RBP], floor = registers[REG_RSP];
        notes[row][0] = registers[REG_RIP];
        // Small library functions, such as the one comparing memory, leave no frame, so the
        // chain below would miss whoever called them. Their return address is the top value
        // on the stack. In other functions that value means nothing; profile.py sorts it out.
        uintptr_t top = 0;
        struct iovec into = {&top, sizeof top}, stack = {(void *)floor, sizeof top};
        process_vm_readv(getpid(), &into, 1, &stack, 1, 0);
        notes[row][1] = top > 4096 ? top - 1 : 1;
        // Each function's frame holds the address of its caller's frame and the place to
        // return to. Follow that chain. Code built without it leaves any value in RBP, so
        // memory is read through the kernel, which reports a bad address instead of crashing.
        for (int depth = 2; depth < DEPTH - 1; depth++) {
            uintptr_t pair[2];
            struct iovec here = {pair, sizeof pair}, there = {(void *)frame, sizeof pair};
            if (frame < floor || frame % 8
                || process_vm_readv(getpid(), &here, 1, &there, 1, 0) != sizeof pair || pair[1] < 4096)
                break;
            notes[row][depth] = pair[1] - 1;  // step back into the calling instruction
            floor = frame + 16;               // callers are always further up the stack
            frame = pair[0];
        }
    }
    errno = kept_errno;
}

// Writes one loaded file (the program or a library): how far it was moved in memory, the
// address range its code covers, and its path.
static int write_module(struct dl_phdr_info *module, size_t size, void *out) {
    (void)size;
    char self[4096];
    const char *name = module->dlpi_name;
    if (!name[0]) {  // the program itself is listed without a name
        ssize_t length = readlink("/proc/self/exe", self, sizeof self - 1);
        if (length < 0) return 0;
        self[length] = 0;
        name = self;
    }
    for (int i = 0; i < module->dlpi_phnum; i++) {
        const ElfW(Phdr) *part = &module->dlpi_phdr[i];
        if (part->p_type == PT_LOAD && part->p_flags & PF_X) {
            uintptr_t start = module->dlpi_addr + part->p_vaddr;
            fprintf(out, "module %lx %lx %lx %s\n", (long)module->dlpi_addr, (long)start,
                    (long)(start + part->p_memsz), name);
        }
    }
    return 0;
}

// Runs before the program starts: makes room for notes and switches the timer on.
__attribute__((constructor)) static void begin(void) {
    notes = mmap(0, sizeof(uintptr_t[DEPTH]) * SAMPLES, PROT_READ | PROT_WRITE,
                 MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (notes == MAP_FAILED) return;
    struct sigaction action = {.sa_sigaction = interrupted, .sa_flags = SA_SIGINFO | SA_RESTART | SA_ONSTACK};
    sigaction(SIGPROF, &action, 0);
    struct itimerval every = {{0, 1000}, {0, 1000}};
    setitimer(ITIMER_PROF, &every, 0);
}

// Runs as the program ends: switches the timer off and writes everything to a file named
// after the process, in the folder given by BITLOOM_SAMPLES.
__attribute__((destructor)) static void finish(void) {
    struct itimerval never = {{0, 0}, {0, 0}};
    setitimer(ITIMER_PROF, &never, 0);
    const char *folder = getenv("BITLOOM_SAMPLES");
    char path[4096];
    if (!folder || notes == MAP_FAILED) return;
    snprintf(path, sizeof path, "%s/%d", folder, getpid());
    FILE *out = fopen(path, "w");
    if (!out) return;
    dl_iterate_phdr(write_module, out);
    for (unsigned row = 0; row < used && row < SAMPLES; row++) {
        for (int depth = 0; notes[row][depth]; depth++)
            fprintf(out, "%lx ", (long)notes[row][depth]);
        fputc('\n', out);
    }
    fclose(out);
}
