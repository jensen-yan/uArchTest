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
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
#include <x86intrin.h>


typedef uint64_t (*kernel)(uint64_t count, atomic_bool *stop);
extern const kernel kernels[];
_Static_assert(sizeof(atomic_bool) == 1 && ATOMIC_BOOL_LOCK_FREE == 2, "need atomic byte");
static uint64_t extra;
static _Alignas(64) atomic_bool ready;
static _Alignas(64) atomic_bool armed;
static _Alignas(64) atomic_bool stop;

struct counts {
    uint64_t nr, enabled, running, cycles, instructions, decoder, oc, extra;
};
struct worker {
    int cpu;
    kernel fn;
    uint64_t iters, cpu_ns, start, end, switches, done;
    struct counts pmu;
};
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

static void *measure(void *arg)
{
    struct worker *w = arg;
    bool peer = !w->iters;
    uint64_t count = peer ? 1000000000 : w->iters;
    pin(w->cpu);
    uint64_t begin = now(CLOCK_THREAD_CPUTIME_ID);
    int fd = event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES, -1);
    event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS, fd);
    event(PERF_TYPE_RAW, 0x1aa, fd);          // de_src_op_disp.decoder
    event(PERF_TYPE_RAW, 0x2aa, fd);          // de_src_op_disp.op_cache
    event(PERF_TYPE_RAW, extra, fd);
    w->fn(256, &stop);
    if (peer) {
        while (!atomic_load_explicit(&armed, memory_order_acquire))
            _mm_pause();
    } else {
        atomic_store_explicit(&armed, true, memory_order_release);
        while (!atomic_load_explicit(&ready, memory_order_acquire))
            _mm_pause();
    }
    long sw = switches();
    w->start = now(CLOCK_MONOTONIC_RAW);
    check(ioctl(fd, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP) == 0, "enable");
    if (peer)
        atomic_store_explicit(&ready, true, memory_order_release);
    w->done = count - w->fn(count, &stop);
    check(ioctl(fd, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP) == 0, "disable");
    w->end = now(CLOCK_MONOTONIC_RAW);
    w->switches = switches() - sw;
    if (!peer)
        atomic_store_explicit(&stop, true, memory_order_release);
    check(read(fd, &w->pmu, sizeof(w->pmu)) == sizeof(w->pmu) && w->pmu.nr == 5, "perf read");
    w->cpu_ns = now(CLOCK_THREAD_CPUTIME_ID) - begin;
    return NULL;
}

static void show(struct worker *w)
{
    struct counts *p = &w->pmu;
    printf("%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu",
           w->done, w->cpu_ns, w->end - w->start, w->switches, p->enabled,
           p->running, p->cycles, p->instructions, p->decoder, p->oc, p->extra);
}

int main(int argc, char **argv)
{
    if (argc != 7) {
        fprintf(stderr, "usage: decode cpu peer_cpu index peer_index_or_-1 iters cmask_or_zero_for_ic\n");
        return 1;
    }
    struct worker target = {.cpu = parse(argv[1], 0, CPU_SETSIZE-1),
        .fn = kernels[parse(argv[3], 0, 2*KERNELS-1)],
        .iters = parse(argv[5], 1, 1000000000)};
    struct worker peer = {.cpu = parse(argv[2], 0, CPU_SETSIZE-1)};
    int other = parse(argv[4], -1, 2*KERNELS-1);
    uint64_t cmask = parse(argv[6], 0, 8);
    extra = cmask ? (cmask << 24) | 0x3aa : 0x10000188e;
    pthread_t child;
    if (other >= 0) {
        peer.fn = kernels[other];
        check(target.cpu != peer.cpu, "CPU overlap");
        int ret = pthread_create(&child, NULL, measure, &peer);
        if (ret)
            errno = ret;
        check(ret == 0, "pthread_create");
    } else {
        atomic_store(&ready, true);
    }
    measure(&target);
    check(target.done == target.iters, "short target");
    if (other >= 0) {
        check(pthread_join(child, NULL) == 0, "pthread_join");
        check(peer.start <= target.start && target.end <= peer.end && peer.done, "peer coverage");
    }
    show(&target);
    putchar(',');
    show(&peer);
    putchar('\n');
}
