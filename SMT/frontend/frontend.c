#define _GNU_SOURCE
#include <errno.h>
#include <linux/perf_event.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
#include <x86intrin.h>

enum test { RAS, FLAT, ITLB, COMPACT, JMP, JCC, MIX, TESTCC, PAIR32, PAIR64, NT,
            ALU, PAUSE, HOLD, IDLE };
static const char *const names[] = {"ras", "flat", "itlb", "compact", "jmp", "jcc",
    "mix", "testcc", "pair32", "pair64", "nt", "alu", "pause", "hold", "idle"};
typedef void (*kernel)(uint64_t, const void *);
extern const kernel kernels[2][PAUSE][128];
extern uint64_t hold_32(atomic_bool *ready, atomic_bool *stop);
_Static_assert(sizeof(atomic_bool) == 1 && ATOMIC_BOOL_LOCK_FREE == 2, "need atomic byte");
extern char a_itlb_origin[], b_itlb_origin[], a_itlb_end[], b_itlb_end[];
extern char a_compact_origin[], b_compact_origin[], a_compact_end[], b_compact_end[];

static _Alignas(64) atomic_bool ready;
static _Alignas(64) atomic_bool stop;
static _Alignas(64) struct peer {
    int cpu;
    kernel fn;
    bool held;
    int batch;
    uint64_t loops, cpu_ns, start_ns, end_ns;
    long switches;
} peer;

static void check(bool ok, const char *what)
{
    if (!ok) {
        fprintf(stderr, "%s (%s)\n", what, strerror(errno));
        exit(1);
    }
}

static long parse(const char *s, long lo, long hi)
{
    char *end;
    long v = strtol(s, &end, 10);
    if (*end || s == end || v < lo || v > hi) {
        fprintf(stderr, "invalid argument %s\n", s);
        exit(1);
    }
    return v;
}

static enum test mode(const char *s)
{
    for (int i = 0; i <= IDLE; i++)
        if (!strcmp(s, names[i]))
            return i;
    fprintf(stderr, "unknown test %s\n", s);
    exit(1);
}

static uint64_t now(clockid_t clk)
{
    struct timespec t;
    check(clock_gettime(clk, &t) == 0, "clock_gettime");
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static long switches(void)
{
    struct rusage ru;
    check(getrusage(RUSAGE_THREAD, &ru) == 0, "getrusage");
    return ru.ru_nivcsw + ru.ru_nvcsw;
}

static void pin(int cpu)
{
    cpu_set_t mask;
    CPU_ZERO(&mask);
    CPU_SET(cpu, &mask);
    check(sched_setaffinity(0, sizeof(mask), &mask) == 0, "pin");
    check(sched_getcpu() == cpu, "pin verification");
}

static void *pressure(void *unused)
{
    (void)unused;
    pin(peer.cpu);
    uint64_t t = now(CLOCK_THREAD_CPUTIME_ID);
    uint64_t loops = 0;
    if (peer.fn)
        peer.fn(peer.batch, peer.fn);
    long before = switches();
    peer.start_ns = now(CLOCK_MONOTONIC_RAW);
    if (peer.held) {
        loops = hold_32(&ready, &stop);
    } else if (peer.fn) {
        atomic_store_explicit(&ready, true, memory_order_release);
        do {
            peer.fn(peer.batch, peer.fn);
            loops += peer.batch;
        } while (!atomic_load_explicit(&stop, memory_order_acquire));
    } else {
        atomic_store_explicit(&ready, true, memory_order_release);
        do {
            _mm_pause();
            loops++;
        } while (!atomic_load_explicit(&stop, memory_order_acquire));
    }
    peer.end_ns = now(CLOCK_MONOTONIC_RAW);
    peer.switches = switches() - before;
    peer.loops = loops;
    peer.cpu_ns = now(CLOCK_THREAD_CPUTIME_ID) - t;
    return NULL;
}

static int event(uint32_t type, uint64_t config, int leader)
{
    struct perf_event_attr attr = {
        .type = type, .size = sizeof(attr), .config = config,
        .exclude_kernel = 1, .exclude_hv = 1,
        .disabled = leader == -1, .pinned = leader == -1,
        .read_format = PERF_FORMAT_GROUP | PERF_FORMAT_TOTAL_TIME_ENABLED |
                       PERF_FORMAT_TOTAL_TIME_RUNNING
    };
    int fd = syscall(SYS_perf_event_open, &attr, 0, -1, leader, 0);
    check(fd >= 0, "perf_event_open");
    return fd;
}

static void small_pages(char *begin, char *end)
{
    check(madvise(begin, (uintptr_t)end - (uintptr_t)begin, MADV_NOHUGEPAGE) == 0,
          "MADV_NOHUGEPAGE");
}

int main(int argc, char **argv)
{
    if (argc != 10) {
        fprintf(stderr, "usage: frontend cpu peer_cpu layout test N peer_test M same_va iters\n");
        return 1;
    }
    int cpu = parse(argv[1], 0, CPU_SETSIZE-1);
    peer.cpu = parse(argv[2], 0, CPU_SETSIZE-1);
    int layout = parse(argv[3], 0, 1);
    enum test kind = mode(argv[4]), other = mode(argv[6]);
    check(kind < PAUSE && (peer.cpu != cpu || other == IDLE), "test or placement");
    int n = parse(argv[5], 1, kind < ITLB ? 64 : 128);
    int m = parse(argv[7], 1, other < ITLB ? 64 : 128);
    int same = parse(argv[8], 0, 1);
    long iters = parse(argv[9], 1, 1000000000);
    pin(cpu);
    uint64_t begin = now(CLOCK_THREAD_CPUTIME_ID);
    check(sysconf(_SC_PAGESIZE) == 4096, "need 4K pages");
    small_pages(a_itlb_origin, a_itlb_end);
    small_pages(b_itlb_origin, b_itlb_end);
    small_pages(a_compact_origin, a_compact_end);
    small_pages(b_compact_origin, b_compact_end);
    kernel target = kernels[layout][kind][n-1];
    check(target != NULL, "unsupported N for test");
    bool ras = kind == RAS || kind == FLAT;
    bool branches = kind >= JMP;
    int fd = event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES, -1);
    event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS, fd);
    event(PERF_TYPE_RAW, ras ? 0xc8 : branches ? 0xc2 : 0x84, fd);
    event(PERF_TYPE_RAW, ras ? 0xc9 : branches ? 0xc4 : 0x0f85, fd);
    event(PERF_TYPE_RAW, 0xc3, fd);
    pthread_t child;
    // For branch throughput we also estimate aggregate useful body visits.
    // Warm the target before the peer so both timed windows are nearly equal.
    if (branches)
        target(2048, target);
    if (other != IDLE) {
        peer.held = other == HOLD;
        check(!peer.held || m == 32, "hold requires M=32");
        peer.fn = other >= PAUSE ? NULL : kernels[layout ^ !same][other][m-1];
        check(other >= PAUSE || peer.fn != NULL, "unsupported peer M");
        peer.batch = (other >= JMP && other < PAUSE) ? 32 : 4096 / m;
        int ret = pthread_create(&child, NULL, pressure, NULL);
        if (ret)
            errno = ret;
        check(ret == 0, "pthread_create");
        while (!atomic_load_explicit(&ready, memory_order_acquire))
            _mm_pause();
    }
    if (!branches)
        target(262144 / n, target);
    long before = switches();
    uint64_t t = now(CLOCK_MONOTONIC_RAW);
    check(ioctl(fd, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP) == 0, "enable");
    target(iters, target);
    check(ioctl(fd, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP) == 0, "disable");
    uint64_t u = now(CLOCK_MONOTONIC_RAW);
    long sw = switches() - before;
    if (other != IDLE) {
        atomic_store_explicit(&stop, true, memory_order_release);
        check(pthread_join(child, NULL) == 0, "pthread_join");
        check(peer.start_ns <= t && u <= peer.end_ns && peer.loops > 0, "no overlap");
    }
    struct {
        uint64_t nr, enabled, running;
        uint64_t cycles, instr, ev1, ev2, brmiss;
    } g;
    check(read(fd, &g, sizeof(g)) == sizeof(g) && g.nr == 5, "perf group read");
    uint64_t user_ns = now(CLOCK_THREAD_CPUTIME_ID) - begin;
    printf("%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%ld,%ld,%lu,%lu,%lu,%lu\n",
           g.cycles, g.instr, g.ev1, g.ev2, g.brmiss, g.enabled, g.running,
           u - t, sw, peer.switches, user_ns, peer.cpu_ns,
           peer.loops, peer.end_ns - peer.start_ns);
}
