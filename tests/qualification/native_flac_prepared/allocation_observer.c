/* Diagnostic only: glibc/Fedora-specific allocation observation, not product code. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <execinfo.h>
#include <inttypes.h>
#include <malloc.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern void *__libc_malloc(size_t);
extern void *__libc_calloc(size_t, size_t);
extern void *__libc_realloc(void *, size_t);
extern void __libc_free(void *);
extern void *__libc_memalign(size_t, size_t);

struct stage { size_t peak, last, largest_request; unsigned long allocations, frees; };
static struct stage stages[16];
static unsigned current;
static _Thread_local unsigned observing;
static struct { size_t bytes; unsigned stage; int depth; void *stack[12]; } events[32];
static unsigned event_count;

static void observe(size_t requested, int allocating, int freeing) {
    if (!current || observing) return;
    observing = 1;
    struct mallinfo2 m = mallinfo2();
    size_t live = m.uordblks + m.hblkhd;
    struct stage *s = &stages[current];
    s->last = live;
    if (live > s->peak) s->peak = live;
    s->allocations += allocating;
    s->frees += freeing;
    if (requested > s->largest_request) s->largest_request = requested;
    if (requested >= 65536 && event_count < 32) {
        unsigned i = event_count++;
        events[i].bytes = requested;
        events[i].stage = current;
        events[i].depth = 0; /* no unwinder allocation in accounting measurements */
    }
    observing = 0;
}
void *malloc(size_t n) { void *p = __libc_malloc(n); observe(n, 1, 0); return p; }
void *calloc(size_t n, size_t s) { void *p = __libc_calloc(n,s); observe(n && s > SIZE_MAX/n ? SIZE_MAX : n*s, 1, 0); return p; }
void *realloc(void *p,size_t n) { void *q = __libc_realloc(p,n); observe(n, 1, p && (!n || q)); return q; }
void free(void *p) { int had = p != NULL; __libc_free(p); observe(0, 0, had); }
void *memalign(size_t a,size_t n) { void *p = __libc_memalign(a,n); observe(n,1,0); return p; }
void *aligned_alloc(size_t a,size_t n) { return memalign(a,n); }
int posix_memalign(void **p,size_t a,size_t n) {
    if (a < sizeof(void *) || (a & (a-1))) return EINVAL;
    int saved = errno;
    void *q = __libc_memalign(a,n);
    int result = q ? 0 : ENOMEM;
    if (q) *p = q;
    observe(n,1,0); errno = saved; return result;
}
void r1_phase(unsigned n) { current = n; observe(0,0,0); }
void r1_report(void) {
    current = 0;
    printf("\"allocator_stages\":[");
    for (unsigned i=1;i<16;i++) printf("%s{\"id\":%u,\"peak\":%zu,\"last\":%zu,\"largest_request\":%zu,\"allocations\":%lu,\"frees\":%lu}",i==1?"":",",i,stages[i].peak,stages[i].last,stages[i].largest_request,stages[i].allocations,stages[i].frees);
    printf("],\"large_allocation_stacks\":[");
    for (unsigned i=0;i<event_count;i++) {
        printf("%s{\"bytes\":%zu,\"phase\":%u,\"symbols\":[",i?",":"",events[i].bytes,events[i].stage);
        for (int j=0;j<events[i].depth;j++) {
            Dl_info d={0}; dladdr(events[i].stack[j],&d);
            printf("%s\"%s+0x%zx\"",j?",":"",d.dli_sname ? d.dli_sname : (d.dli_fname ? d.dli_fname : "unknown"),d.dli_saddr ? (size_t)((uintptr_t)events[i].stack[j]-(uintptr_t)d.dli_saddr) : (size_t)((uintptr_t)events[i].stack[j]-(uintptr_t)d.dli_fbase));
        }
        printf("]}");
    }
    printf("]");
}
