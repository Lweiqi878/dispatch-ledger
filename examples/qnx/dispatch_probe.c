#if defined(__QNXNTO__)
#define _QNX_SOURCE
#else
#define _GNU_SOURCE
#endif
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#if defined(__QNXNTO__)
#include <sys/neutrino.h>
#include <sys/trace.h>
#endif

#define NS_PER_SEC INT64_C(1000000000)
#define PERIOD_NS INT64_C(5000000)
#define MAX_SAMPLES 1000

static atomic_bool finished = ATOMIC_VAR_INIT(false);

static void *competing_worker(void *unused)
{
    (void)unused;
    while (!atomic_load_explicit(&finished, memory_order_relaxed)) {
        atomic_signal_fence(memory_order_seq_cst);
    }
    return NULL;
}

static bool trace_marker(const char *phase, const char *scenario, int pid, int tid)
{
#if defined(__QNXNTO__)
    char mark[96];
    snprintf(mark, sizeof(mark), "dispatch-ledger %s %s %d:%d", phase, scenario, pid, tid);
    return TraceEvent(_NTO_TRACE_INSERTUSRSTREVENT, 71, mark) >= 0;
#else
    (void)phase;
    (void)scenario;
    (void)pid;
    (void)tid;
    return false;
#endif
}

static int run_periods(long samples)
{
    struct timespec target;
    if (clock_gettime(CLOCK_MONOTONIC, &target) != 0) return errno;
    for (long i = 0; i < samples; ++i) {
        target.tv_nsec += PERIOD_NS;
        if (target.tv_nsec >= NS_PER_SEC) {
            target.tv_nsec -= NS_PER_SEC;
            ++target.tv_sec;
        }
        int result;
        do {
            result = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &target, NULL);
        } while (result == EINTR);
        if (result != 0) return result;
    }
    return 0;
}

int main(int argc, char **argv)
{
    char *end = NULL;
    errno = 0;
    const long samples = argc == 3 ? strtol(argv[2], &end, 10) : 0;
    if (argc != 3 || errno || end == argv[2] || *end != '\0'
        || samples < 1 || samples > MAX_SAMPLES
        || (strcmp(argv[1], "idle") != 0 && strcmp(argv[1], "busy") != 0)) {
        fprintf(stderr, "usage: dispatch-probe idle|busy samples (1-%d)\n", MAX_SAMPLES);
        return 2;
    }

    const bool busy = strcmp(argv[1], "busy") == 0;
    const int pid = (int)getpid();
    const int tid = (int)gettid();
    pthread_t competitor;
    if (busy) {
        const int result = pthread_create(&competitor, NULL, competing_worker, NULL);
        if (result != 0) {
            fprintf(stderr, "could not create competing thread: %s\n", strerror(result));
            return 1;
        }
    }

    const bool begin_marker = trace_marker("begin", argv[1], pid, tid);
    const int result = run_periods(samples);
    const bool end_marker = trace_marker("end", argv[1], pid, tid);
    if (busy) {
        atomic_store_explicit(&finished, true, memory_order_relaxed);
        const int joined = pthread_join(competitor, NULL);
        if (joined != 0) {
            fprintf(stderr, "could not join competing thread: %s\n", strerror(joined));
            return 1;
        }
    }

    if (result != 0) {
        fprintf(stderr, "timer wait failed: %s\n", strerror(result));
        return 1;
    }
    printf("{\"scenario\":\"%s\",\"pid\":%d,\"tid\":%d,\"period_us\":%ld,\"samples\":%ld,"
           "\"begin_marker_emitted\":%s,\"end_marker_emitted\":%s}\n",
           argv[1], pid, tid, (long)(PERIOD_NS / 1000), samples,
           begin_marker ? "true" : "false", end_marker ? "true" : "false");
    return 0;
}
