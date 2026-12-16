// Two pinned, per-thread PMU groups. T1 enters first and checks stop every lap.
// Protocol follows ../dispatch_duty, with separate target and polling backedges.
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

typedef uint64_t (*kernel)(uint32_t, const atomic_bool *, unsigned);
extern const kernel kernels[];
extern const unsigned nkernels;
_Static_assert(sizeof(atomic_bool) == 1 && ATOMIC_BOOL_LOCK_FREE == 2, "need atomic byte");
static _Alignas(64) atomic_bool ready;
static _Alignas(64) atomic_bool armed;
static _Alignas(64) atomic_bool stop;
static const atomic_bool warm_stop = true;
static uint64_t events[3];

struct record {
    unsigned cpu;
    uint32_t laps;
    unsigned mask;
    kernel fn;
    uint64_t done, cpu_ns, start, end, switches, faults;
    struct {
        uint64_t nr, enabled, running, cycles, instr, a, b, c;
    } pmu;
};

static void check(bool ok, const char *what)
{
    if (!ok) {
        fprintf(stderr, "%s (%s)\n", what, strerror(errno));
        exit(1);
    }
}

static long number(const char *s, long lo, long hi)
{
    char *end;
    errno = 0;
    long v = strtol(s, &end, 0);
    check(!errno && s != end && !*end && v >= lo && v <= hi, s);
    return v;
}

static uint64_t now(clockid_t id)
{
    struct timespec t;
    check(!clock_gettime(id, &t), "clock");
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static int event(unsigned type, uint64_t config, int leader)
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

static void *run(void *arg)
{
    struct record *r = arg;
    bool peer = !r->laps;
    cpu_set_t mask;
    CPU_ZERO(&mask);
    CPU_SET(r->cpu, &mask);
    check(!sched_setaffinity(0, sizeof(mask), &mask) && sched_getcpu() == (int)r->cpu, "pin");
    uint64_t begin = now(CLOCK_THREAD_CPUTIME_ID);
    int fd = event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES, -1);
    event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS, fd);
    for (int i = 0; i < 3; ++i)
        event(PERF_TYPE_RAW, events[i], fd);
    if (peer) {
        // The peer exits only on a set stop byte, also during warmup.
        for (int i = 0; i < 16; ++i)
            r->fn(0, &warm_stop, 0);
        while (!atomic_load_explicit(&armed, memory_order_acquire))
            _mm_pause();
    } else {
        r->fn(256, &stop, r->mask);
        atomic_store_explicit(&armed, true, memory_order_release);
        while (!atomic_load_explicit(&ready, memory_order_acquire))
            _mm_pause();
    }

    struct rusage before, after;
    now(CLOCK_MONOTONIC_RAW);
    check(!getrusage(RUSAGE_THREAD, &before), "rusage");
    r->start = now(CLOCK_MONOTONIC_RAW);
    check(!ioctl(fd, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP), "enable");
    if (peer)
        atomic_store_explicit(&ready, true, memory_order_release);
    r->done = r->fn(r->laps, &stop, r->mask);
    check(!ioctl(fd, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP), "disable");
    r->end = now(CLOCK_MONOTONIC_RAW);
    if (!peer)
        atomic_store_explicit(&stop, true, memory_order_release);
    check(!getrusage(RUSAGE_THREAD, &after), "rusage");
    r->switches = after.ru_nvcsw + after.ru_nivcsw - before.ru_nvcsw - before.ru_nivcsw;
    r->faults = after.ru_minflt + after.ru_majflt - before.ru_minflt - before.ru_majflt;
    check(read(fd, &r->pmu, sizeof(r->pmu)) == sizeof(r->pmu) && r->pmu.nr == 5, "group read");
    r->cpu_ns = now(CLOCK_THREAD_CPUTIME_ID) - begin;
    return NULL;
}

static void show(const struct record *r)
{
    printf("%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu",
           r->done, r->cpu_ns, r->start, r->end, r->switches, r->faults, r->end - r->start,
           r->pmu.enabled, r->pmu.running, r->pmu.cycles, r->pmu.instr,
           r->pmu.a, r->pmu.b, r->pmu.c);
}

int main(int argc, char **argv)
{
    check(argc == 10, "delivery cpu sibling index peer_index_or_-1 laps mask event1 event2 event3");
    struct record target = {.cpu = number(argv[1], 0, CPU_SETSIZE-1),
                            .fn = kernels[number(argv[3], 0, nkernels-1)],
                            .laps = number(argv[5], 1, 1000000000),
                            .mask = number(argv[6], 0, 255)};
    struct record peer = {.cpu = number(argv[2], 0, CPU_SETSIZE-1)};
    int other = number(argv[4], -1, nkernels-1);
    for (int i=0; i<3; ++i)
        events[i] = number(argv[7+i], 0, UINT32_MAX);
    pthread_t child;
    if (other >= 0) {
        check(target.cpu != peer.cpu, "CPU overlap");
        peer.fn = kernels[other];
        int err = pthread_create(&child, NULL, run, &peer);
        if (err)
            errno = err;
        check(!err, "pthread_create");
    } else {
        atomic_store(&ready, true);
    }
    run(&target);
    if (other >= 0)
        check(!pthread_join(child, NULL), "pthread_join");
    show(&target);
    putchar(',');
    show(&peer);
    putchar('\n');
    return 0;
}
