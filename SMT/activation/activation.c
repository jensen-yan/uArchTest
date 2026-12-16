// SPDX-License-Identifier: Apache-2.0
// Reuse the native probe's exact kernel ABI, PMU, pointer ring, timing and endpoint check.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type" // main may fall through in native/probe.c
#define main native_probe_main
#include "../native/probe.c"
#undef main
#pragma GCC diagnostic pop
#include <linux/futex.h>

#define RAW CLOCK_MONOTONIC_RAW

enum { QUIT = -1, SLEEP = 0, ACTIVE = 1 };
static _Alignas(64) _Atomic int command = ACTIVE;
static _Alignas(64) _Atomic int peer_tid;
static _Alignas(64) _Atomic uint64_t progress;
static int peer_cpu, sleep_count;
static uint64_t peer_ns;
static clockid_t peer_clock;
static char status_file[96];

static void *peer_main(void *unused)
{
    (void)unused;
    bind_cpu(peer_cpu);
    uint64_t start = now(CLOCK_THREAD_CPUTIME_ID), blocks = 0;
    atomic_store(&peer_tid, (int)syscall(SYS_gettid));
    for (;;) {
        int cmd = atomic_load(&command);
        if (cmd == QUIT)
            break;
        if (cmd == SLEEP) {
            if (syscall(SYS_futex, &command, FUTEX_WAIT_PRIVATE, SLEEP, NULL, NULL, 0))
                fail("futex wait");
            ++sleep_count;
        } else {
            for (int i = 0; i < 256; ++i)
                _mm_pause();
            atomic_store_explicit(&progress, ++blocks, memory_order_relaxed);
        }
    }
    peer_ns = now(CLOCK_THREAD_CPUTIME_ID) - start;
    return NULL;
}

static int request(int cmd)
{
    int old = atomic_exchange(&command, cmd);
    if (old != SLEEP)
        return 0;
    int woke = syscall(SYS_futex, &command, FUTEX_WAKE_PRIVATE, 1, NULL, NULL, 0);
    if (woke < 0)
        fail("futex wake");
    return woke;
}

struct observation {
    char state;
    long voluntary, forced;
    uint64_t blocks, cpu_ns, time_ns;
};

static struct observation observe(void)
{
    struct observation o = {.voluntary=-1, .forced=-1};
    FILE *f = fopen(status_file, "r");
    if (!f)
        fail("peer status");
    char line[512];
    while (fgets(line, sizeof(line), f)) {
        if (!sscanf(line, "State: %c", &o.state) &&
            !sscanf(line, "voluntary_ctxt_switches: %ld", &o.voluntary))
            sscanf(line, "nonvoluntary_ctxt_switches: %ld", &o.forced);
    }
    fclose(f);
    if (!o.state || o.voluntary < 0 || o.forced < 0)
        fail("invalid peer status");
    o.time_ns = now(RAW);
    o.cpu_ns = now(peer_clock);
    o.blocks = atomic_load_explicit(&progress, memory_order_relaxed);
    return o;
}

// Reject even background work on the sibling while the peer sleeps.
// A CPU's cumulative run time can lag for active tasks; also check busy ticks.
struct usage_snapshot { uint64_t ns, ticks; };
static struct usage_snapshot sibling_usage(void)
{
    struct usage_snapshot u = {0};
    char line[1024], prefix[32];
    int n = snprintf(prefix, sizeof(prefix), "cpu%d ", peer_cpu);
    for (int i = 0; i < 2; ++i) {
        FILE *f = fopen(i ? "/proc/stat" : "/proc/schedstat", "r");
        if (!f)
            fail("/proc/stat or /proc/schedstat");
        do {
            if (!fgets(line, sizeof(line), f))
                fail("missing sibling CPU");
        } while (strncmp(line, prefix, n));
        fclose(f);
        char *p = line + n;
        for (int j = 1; j <= (i ? 8 : 7); ++j) {
            char *end;
            uint64_t v = strtoull(p, &end, 10);
            if (end == p)
                fail("bad CPU counters");
            p = end;
            if (i && (j <= 3 || j >= 6))
                u.ticks += v;
            if (!i && j == 7)
                u.ns = v;
        }
    }
    return u;
}

static void print_peer(struct observation o)
{
    printf("{\"state\":\"%c\",\"voluntary\":%ld,\"forced\":%ld,"
           "\"blocks\":%lu,\"cpu_ns\":%lu,\"time_ns\":%lu}",
           o.state, o.voluntary, o.forced, o.blocks, o.cpu_ns, o.time_ns);
}

static void warm(const struct worker *w, uintptr_t *hot, int ms)
{
    uint64_t until = now(RAW) + ms * 1000000ul;
    do {
        w->k->run(hot, hot + 128, w->scratch, 128);
    } while (now(RAW) < until);
}

// Discover the base from the complete permutation once, before any phase.
// Every phase can then flush identical lines in identical linear order.
static char *ring_base(const struct worker *w)
{
    uintptr_t *p = w->a;
    uintptr_t lo = (uintptr_t)p, hi = lo;
    for (size_t i = 0; i < w->ring_len; ++i) {
        if ((i && p == w->a) || (i == w->ring_len/2 && p != w->b))
            fail("invalid ring midpoint or length");
        if ((uintptr_t)p < lo) lo = (uintptr_t)p;
        if ((uintptr_t)p > hi) hi = (uintptr_t)p;
        p = (uintptr_t *)*p;
    }
    if (p != w->a || hi - lo != STRIDE * (w->ring_len - 1))
        fail("invalid ring span");
    return (char *)lo;
}

int main(int argc, char **argv)
{
    if (argc != 7 || (strcmp(argv[4], "ASA") && strcmp(argv[4], "SAS")) ||
        (strcmp(argv[5], "check") && strcmp(argv[5], "rob"))) {
        fprintf(stderr, "%s cpu sibling n ASA|SAS check|rob seed\n", argv[0]);
        return 2;
    }
    struct worker *w = jobs;
    w->cpu = number(argv[1], CPU_SETSIZE-1);
    peer_cpu = number(argv[2], CPU_SETSIZE-1);
    int n = number(argv[3], 384);
    w->seed = number(argv[6], 2147483647);
    for (size_t j = 0; j < ARRAY_SIZE(kernels); ++j)
        if (kernels[j].n == n && !strcmp(kernels[j].kind, "rob"))
            w->k = kernels + j;
    for (size_t j = 0; j < ARRAY_SIZE(groups); ++j)
        if (!strcmp(groups[j].name, argv[5]))
            w->g = groups+j;
    if (!w->k || !w->g || w->cpu == peer_cpu || !__builtin_cpu_supports("clflushopt") ||
        !__builtin_cpu_supports("avx2"))
        return 2;
    bind_cpu(w->cpu);
    uint64_t start = now(CLOCK_THREAD_CPUTIME_ID);
    pairs = 32768;
    cold = true;
    w->ring_len = pairs*2;
    open_pmu(w);
    init_chain(w);
    char *base = ring_base(w);
    uintptr_t *hot = allocate(4096);
    hot[0] = (uintptr_t)hot;
    hot[128] = (uintptr_t)(hot + 128);
    w->scratch = hot + 256;
    warm(w, hot, 56);
    pthread_t other;
    if (pthread_create(&other, NULL, peer_main, NULL) ||
        pthread_getcpuclockid(other, &peer_clock))
        fail("peer creation");
    while (!atomic_load(&progress))
        _mm_pause();
    snprintf(status_file, sizeof(status_file), "/proc/self/task/%d/status", atomic_load(&peer_tid));
    struct counts previous = {0};
    printf("{\"cpu\":%d,\"sibling\":%d,\"peer_tid\":%d,\"phases\":[",
           w->cpu, peer_cpu, atomic_load(&peer_tid));
    for (int i = 0; i < 3; ++i) {
        char mode = argv[4][i];
        uint64_t t0 = now(RAW), before = atomic_load(&progress);
        int woke = request(mode == 'A' ? ACTIVE : SLEEP);
        while (mode == 'A' ? atomic_load(&progress) == before : observe().state != 'S') {
            _mm_pause();
            if (now(RAW) - t0 > 1000000000)
                fail("peer did not settle");
        }
        uint64_t settled = now(RAW);
        for (size_t j = 0; j < w->ring_len; ++j)
            _mm_clflushopt(base + j*STRIDE);
        _mm_mfence();
        warm(w, hot, 2);
        struct usage_snapshot pre = sibling_usage();
        struct observation a = observe();
        measure(w, false);
        struct observation b = observe();
        struct usage_snapshot post = sibling_usage();
        // The native group stays open. Its event counts and scheduling times
        // are cumulative; log the delta of all fields for the current phase.
        struct counts total = w->pmu;
        w->pmu.enabled -= previous.enabled;
        w->pmu.running -= previous.running;
        for (int j = 0; j < EVENTS; ++j)
            w->pmu.v[j] -= previous.v[j];
        previous = total;
        printf("%s{\"mode\":\"%c\",\"woke\":%d,\"request_ns\":%lu,\"settled_ns\":%lu,"
               "\"peer_busy_ns\":%lu,\"peer_busy_ticks\":%lu,\"before\":",
               i ? "," : "", mode, woke, t0, settled, post.ns-pre.ns, post.ticks-pre.ticks);
        print_peer(a);
        printf(",\"after\":");
        print_peer(b);
        printf(",\"target\":");
        w->cpu_ns = now(CLOCK_THREAD_CPUTIME_ID) - start;
        report(w);
        printf("}");
    }
    int woke = request(QUIT);
    if (pthread_join(other, NULL))
        fail("join");
    printf("],\"last_woke\":%d,\"sleeps\":%d,\"cpu_ns\":%lu,\"peer_ns\":%lu}\n",
           woke, sleep_count, now(CLOCK_THREAD_CPUTIME_ID) - start, peer_ns);
    return 0;
}
