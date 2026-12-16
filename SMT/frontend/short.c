// Reuse the same CPU placement, per-thread PMU setup and peer protocol.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type" // The original main has an implicit return.
#define main full_sweep_main
#include "frontend.c"
#undef main
#pragma GCC diagnostic pop

extern const kernel short_kernels[][2];
extern const unsigned short_count, short_lengths[];

uint64_t hold_32(atomic_bool *r, atomic_bool *s)
{
    (void)r;
    (void)s;
    abort(); // Unused path in the shared peer routine.
}

int main(int argc, char **argv)
{
    if (argc != 10) {
        fprintf(stderr, "usage: short cpu sibling layout case N case_or_idle M 0 iterations\n");
        return 1;
    }
    int cpu = parse(argv[1], 0, CPU_SETSIZE-1);
    peer.cpu = parse(argv[2], 0, CPU_SETSIZE-1);
    int layout = parse(argv[3], 0, 1);
    int kind = parse(argv[4], 0, 2*short_count-1);
    int idx = kind / 2;
    int n = parse(argv[5], 1, 128);
    bool smt = strcmp(argv[6], "idle") != 0;
    check(short_lengths[idx] == (unsigned)n && !strcmp(argv[8], "0"), "bad selection");
    if (smt)
        check(cpu != peer.cpu && !strcmp(argv[6],argv[4]) && !strcmp(argv[5],argv[7]), "peer");
    long laps = parse(argv[9], 1, 1000000000);
    pin(cpu);
    uint64_t begin = now(CLOCK_THREAD_CPUTIME_ID);
    int fd = event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES, -1);
    event(PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS, fd);
    event(PERF_TYPE_RAW, kind%2 ? 0x1aa : 0x2aa, fd);
    event(PERF_TYPE_RAW, 0xc4, fd);
    event(PERF_TYPE_RAW, 0xc3, fd);
    kernel target = short_kernels[idx][layout];
    target(262144 / n, target);
    pthread_t child;
    if (smt) {
        peer.fn = short_kernels[idx][1-layout];
        peer.batch = 4096 / n;
        check(!pthread_create(&child, NULL, pressure, NULL), "pthread_create");
        while (!atomic_load_explicit(&ready, memory_order_acquire))
            _mm_pause();
    }
    long before = switches();
    uint64_t t = now(CLOCK_MONOTONIC_RAW);
    check(ioctl(fd, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP) == 0, "enable");
    target(laps, target);
    check(ioctl(fd, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP) == 0, "disable");
    uint64_t u = now(CLOCK_MONOTONIC_RAW);
    long sw = switches() - before;
    if (smt) {
        atomic_store_explicit(&stop, true, memory_order_release);
        check(!pthread_join(child, NULL), "pthread_join");
        check(peer.start_ns <= t && u <= peer.end_ns && peer.loops > 0, "no overlap");
    }
    struct {
        uint64_t nr, enabled, running;
        uint64_t cycles, instr, source, taken, brmiss;
    } g;
    check(read(fd, &g, sizeof(g)) == sizeof(g) && g.nr == 5, "perf group read");
    uint64_t cpu_ns = now(CLOCK_THREAD_CPUTIME_ID) - begin;
    printf("%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%ld,%ld,%lu,%lu,%lu,%lu\n",
           g.cycles, g.instr, g.source, g.taken, g.brmiss, g.enabled, g.running,
           u-t, sw, peer.switches, cpu_ns, peer.cpu_ns, peer.loops, peer.end_ns-peer.start_ns);
}
