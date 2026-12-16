// SPDX-License-Identifier: Apache-2.0
// Linux x86-64. Exactly one selected CPU per worker. No system-wide events.
#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <linux/perf_event.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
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

struct endpoints { uintptr_t *a, *b; };
typedef struct endpoints kernel_fn(uintptr_t *, uintptr_t *, void *, uint64_t);
struct kernel {
    const char *kind;
    int n;
    int insns;
    enum { CAPACITY, HOLD, RATE } family;
    kernel_fn *run;
};
#include "kernels.h"

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define EVENTS 5
#define STRIDE 256
#define DISP 0x07aa
#define CMASK(n) (DISP | ((uint64_t)(n) << 24))
#define EDGE(x) ((x) | (1ULL << 18))

// Linux perf list --details, Family 19h model 11h. Read in one group so
// different stall counts describe exactly the same dynamic instructions.
struct group {
    const char *name;
    const char *key[3];
    uint64_t config[3];
};
static const struct group groups[] = {
    {"rob", {"rob", "int", "fp"}, {0x20af, 0x01ae, 0x20ae}},
    {"ld", {"rob", "ld", "int"}, {0x20af, 0x02ae, 0x01ae}},
    {"st", {"rob", "st", "ld"}, {0x20af, 0x04ae, 0x02ae}},
    {"iq", {"rob", "iq", "int"}, {0x20af, 0x0faf, 0x01ae}},
    {"fpiq", {"rob", "fpiq", "fp"}, {0x20af, 0x40ae, 0x20ae}},
    {"check", {"rob", "ops", "dram"}, {0x20af, 0xc1, 0x4843}},
    {"disp", {"disp", "ge1", "ge6"}, {DISP, CMASK(1), CMASK(6)}},
    {"mid", {"ge2", "ge3", "ge4"}, {CMASK(2), CMASK(3), CMASK(4)}},
    {"tail", {"ge5", "ge6", "ge7"}, {CMASK(5), CMASK(6), CMASK(7)}},
    {"edge", {"ge1", "rise1", "rise6"}, {CMASK(1), EDGE(CMASK(1)), EDGE(CMASK(6))}},
    {"mixcheck", {"retired", "intdisp", "fpdisp"}, {0xc1, 0x08ab, 0x04ab}},
    {"iqdetail", {"sch0", "sch1", "sch2"}, {0x01af, 0x02af, 0x04af}},
    {"iqtail", {"sch3", "ld", "st"}, {0x08af, 0x02ae, 0x04ae}},
    {"mem", {"ld", "st", "dram"}, {0x02ae, 0x04ae, 0x4843}},
    {"reg", {"int", "fp", "dram"}, {0x01ae, 0x20ae, 0x4843}},
    {"slots", {"smt", "opcache", "decoder"}, {0x1000060a0ULL, 0x02aa, 0x01aa}},
};

struct counts {
    uint64_t nr, enabled, running, v[EVENTS];
};
struct worker {
    int cpu;
    const struct kernel *k;
    const struct group *g;
    int leader;
    uint32_t seed;
    uint64_t iters, start, end, cpu_ns, roi_cpu, switches, faults;
    struct counts pmu;
    uintptr_t *a, *b;
    void *scratch;
    uint64_t ring_len;
    bool hold;
} __attribute__((aligned(128)));

static struct worker jobs[2];
static _Atomic int ready, finished;
static pthread_barrier_t barrier;
static uint64_t duration_ns, warm_ns;
static int pairs;
static bool cold, paired;

static void fail(const char *s)
{
    perror(s);
    exit(1);
}

static uint64_t now(clockid_t clock)
{
    struct timespec t;
    if (clock_gettime(clock, &t))
        fail("clock_gettime");
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void bind_cpu(int cpu)
{
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (sched_setaffinity(0, sizeof(set), &set) || sched_getcpu() != cpu)
        fail("affinity");
}

static void open_pmu(struct worker *w)
{
    for (int i = 0; i < EVENTS; ++i) {
        struct perf_event_attr a = {
            .type = i < 2 ? PERF_TYPE_HARDWARE : PERF_TYPE_RAW,
            .size = sizeof(a),
            .config = i == 0 ? PERF_COUNT_HW_CPU_CYCLES :
                      i == 1 ? PERF_COUNT_HW_INSTRUCTIONS : w->g->config[i - 2],
            .exclude_kernel = 1, .exclude_hv = 1,
            .disabled = i == 0, .pinned = i == 0,
            .read_format = PERF_FORMAT_GROUP | PERF_FORMAT_TOTAL_TIME_ENABLED |
                           PERF_FORMAT_TOTAL_TIME_RUNNING,
        };
        int fd = syscall(SYS_perf_event_open, &a, 0, -1, i ? w->leader : -1, 0);
        if (fd < 0)
            fail("perf_event_open");
        if (!i)
            w->leader = fd;
    }
}

static void *allocate(size_t size)
{
    void *mem = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_ANONYMOUS | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED)
        fail("mmap");
    return mem;
}

// One random permutation. Two starting points half a turn apart visit every
// node exactly once in the measured interval, and must exchange endpoints.
// The peer uses a private, longer chain to avoid recycling hot nodes.
static void init_chain(struct worker *w)
{
    size_t n = w->ring_len;
    size_t size = n * STRIDE;
    char *mem = allocate(size);
    madvise(mem, size, MADV_HUGEPAGE);
    uintptr_t **perm = allocate(sizeof(*perm) * n);
    for (size_t i = 0; i < n; ++i) {
        size_t j = rand_r(&w->seed) % (i + 1);
        if (i != j)
            perm[i] = perm[j];
        perm[j] = (uintptr_t *)(mem + i * STRIDE);
    }
    for (size_t i = 0; i < n; ++i)
        *perm[i] = (uintptr_t)perm[(i + 1) % n];
    w->a = perm[0];
    w->b = perm[n / 2];
    for (size_t i = 0; i < n; ++i)
        _mm_clflushopt(mem + i * STRIDE);
    _mm_mfence();
}

static void measure(struct worker *w, bool peer)
{
    struct rusage before, after;
    uint64_t n = 0;
    struct endpoints final = {0};
    const struct kernel *k = w->k;
    int chunk = w->hold || k->n == 16 ? 8 : k->n > 192 ? 1 : 64;
    getrusage(RUSAGE_THREAD, &before);
    uint64_t cpu_start = now(CLOCK_THREAD_CPUTIME_ID);
    if (ioctl(w->leader, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP))
        fail("PMU enable");
    w->start = now(CLOCK_MONOTONIC_RAW);
    if (!peer && !duration_ns) {
        n = pairs;
        final = k->run(w->a, w->b, w->scratch, n);
    } else {
        // Use the same loop on both threads for symmetric rate measurements.
        // T1 brackets T0. In capacity mode no clock reads enter T0's kernel.
        uintptr_t *cursor = w->a;
        uint64_t time;
        do {
            struct endpoints v = k->run(cursor, w->b, w->scratch, chunk);
            if (w->hold)
                cursor = v.a;
            n += chunk;
            if (peer && n == (uint64_t)chunk)
                atomic_store_explicit(&ready, 1, memory_order_release);
            time = now(CLOCK_MONOTONIC_RAW);
        } while (peer ? !atomic_load_explicit(&finished, memory_order_acquire)
                      : time - w->start < duration_ns);
    }
    w->end = now(CLOCK_MONOTONIC_RAW);
    if (!peer)
        atomic_store_explicit(&finished, 1, memory_order_release);
    if (ioctl(w->leader, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP))
        fail("PMU disable");
    w->roi_cpu = now(CLOCK_THREAD_CPUTIME_ID) - cpu_start;
    getrusage(RUSAGE_THREAD, &after);
    w->iters = n;
    w->switches = after.ru_nivcsw - before.ru_nivcsw + after.ru_nvcsw - before.ru_nvcsw;
    w->faults = after.ru_minflt - before.ru_minflt + after.ru_majflt - before.ru_majflt;
    if (!peer && !duration_ns &&
        (final.a != (cold ? w->b : w->a) || final.b != (cold ? w->a : w->b))) {
        fprintf(stderr, "Broken chain endpoints\n");
        exit(1);
    }
    if (read(w->leader, &w->pmu, sizeof(w->pmu)) != sizeof(w->pmu) ||
        w->pmu.nr != EVENTS || !w->pmu.running) {
        fprintf(stderr, "Cannot schedule the pinned PMU group on CPU %d\n", w->cpu);
        exit(1);
    }
}

static void *worker_main(void *arg)
{
    struct worker *w = arg;
    bool peer = w == jobs + 1;
    bind_cpu(w->cpu);
    uint64_t start = now(CLOCK_THREAD_CPUTIME_ID);
    open_pmu(w);
    // First touch all data after pinning, including the peer's own scratch.
    uintptr_t *hot = allocate(4096);
    hot[0] = (uintptr_t)hot;
    hot[128] = (uintptr_t)&hot[128];
    w->scratch = hot + 256;
    w->a = hot;
    w->b = hot + 128;
    w->hold = w->k->family == HOLD;
    if (w->hold || (!peer && cold)) {
        w->ring_len = (uint64_t)pairs * (w->hold ? 8 : 2);
        init_chain(w);
    }
    // Warm the same code and touch vDSO, stack and scratch outside counters.
    uint64_t stop = now(CLOCK_MONOTONIC_RAW) + warm_ns;
    do {
        w->k->run(hot, hot + 128, w->scratch, 128);
    } while (now(CLOCK_MONOTONIC_RAW) < stop);
    if (paired) {
        pthread_barrier_wait(&barrier);
        if (!peer)
            while (!atomic_load_explicit(&ready, memory_order_acquire))
                _mm_pause();
    }
    measure(w, peer);
    w->cpu_ns = now(CLOCK_THREAD_CPUTIME_ID) - start;
    return NULL;
}

static void report(const struct worker *w)
{
    printf("{\"cpu\":%d,\"kind\":\"%s\",\"n\":%d,\"body_insns\":%d,"
           "\"iters\":%lu,\"start_ns\":%lu,\"end_ns\":%lu,\"cpu_ns\":%lu,"
           "\"roi_cpu_ns\":%lu,\"switches\":%lu,\"faults\":%lu,\"ring_len\":%lu,"
           "\"enabled\":%lu,\"running\":%lu,\"cycles\":%lu,\"insns\":%lu",
           w->cpu, w->k->kind, w->k->n, w->k->insns, w->iters, w->start,
           w->end, w->cpu_ns, w->roi_cpu, w->switches, w->faults, w->ring_len,
           w->pmu.enabled, w->pmu.running, w->pmu.v[0], w->pmu.v[1]);
    for (int i = 0; i < 3; ++i)
        printf(",\"%s\":%lu", w->g->key[i], w->pmu.v[i + 2]);
    printf("}");
}

static int number(const char *s, int max)
{
    char *end;
    long val = strtol(s, &end, 10);
    if (end == s || *end || val < 0 || val > max) {
        fprintf(stderr, "Invalid number %s\n", s);
        exit(2);
    }
    return val;
}

int main(int argc, char **argv)
{
    if (argc != 11 && argc != 12) {
        fprintf(stderr, "%s T0 kind n T1 peer n_peer pmu cold|hot|rate pairs|us seed [warm_ms]\n", argv[0]);
        return 2;
    }
    int size = number(argv[9], 1000000);
    bool rate = !strcmp(argv[8], "rate");
    cold = !strcmp(argv[8], "cold");
    if (!size || (!cold && !rate && strcmp(argv[8], "hot")))
        return 2;
    duration_ns = rate ? (uint64_t)size * 1000 : 0;
    warm_ns = (uint64_t)(argc == 12 ? number(argv[11], 1000) : 60) * 1000000;
    pairs = rate ? 0 : size;
    paired = strcmp(argv[5], "idle") != 0;
    if (!__builtin_cpu_supports("clflushopt") || !__builtin_cpu_supports("avx2") ||
        (!paired && number(argv[6], 10000))) {
        fprintf(stderr, "Requires AVX2, CLFLUSHOPT and n_peer=0 for idle\n");
        return 2;
    }
    for (int i = 0; i <= (int)paired; ++i) {
        struct worker *w = &jobs[i];
        w->cpu = number(argv[i * 3 + 1], CPU_SETSIZE - 1);
        w->seed = number(argv[10], 2147483647) + 12347u * i;
        const char *kind = argv[i * 3 + 2];
        int n = number(argv[i * 3 + 3], 65536);
        for (size_t j = 0; j < ARRAY_SIZE(kernels); ++j)
            if (!strcmp(kernels[j].kind, kind) && kernels[j].n == n)
                w->k = kernels + j;
        for (size_t j = 0; j < ARRAY_SIZE(groups); ++j)
            if (!strcmp(groups[j].name, argv[7]))
                w->g = groups + j;
        if (!w->k || !w->g ||
            (!i && w->k->family != (rate ? RATE : CAPACITY)) ||
            (i && w->k->family != RATE && (!cold || w->k->family != HOLD)) ||
            (i && jobs[0].cpu == w->cpu) ||
            ((strstr(kind, "mask") || !strcmp(kind, "kor") || !strcmp(kind, "kmov")) &&
             !__builtin_cpu_supports("avx512dq"))) {
            fprintf(stderr, "Invalid kernel, CPU or PMU group for %s %d\n", kind, n);
            return 2;
        }
    }
    pthread_t other;
    if (paired) {
        if (pthread_barrier_init(&barrier, NULL, 2) ||
            pthread_create(&other, NULL, worker_main, jobs + 1))
            return 1;
    }
    worker_main(jobs);
    if (paired)
        pthread_join(other, NULL);
    printf("{\"a\":");
    report(jobs);
    if (paired) {
        printf(",\"b\":");
        report(jobs + 1);
    }
    puts("}");
}
