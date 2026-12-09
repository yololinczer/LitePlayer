/* Diagnostic feature only: scalar allocator samples, never called in process. */
#include <stdint.h>
#include <malloc.h>
#include <stdio.h>
#include <poll.h>
int lp_pw_diagnostic_input_ready(void) {
    struct pollfd p={.fd=0,.events=POLLIN};
    int r=poll(&p,1,0);
    return r>0 && (p.revents & POLLIN);
}
_Thread_local uint64_t lp_pw_resource_sources[4];
void lp_pw_resource_source_counts(uint64_t out[4]) {
    for(int i=0;i<4;i++) out[i]=lp_pw_resource_sources[i];
}
void lp_pw_memory(uint64_t out[10]) {
    struct mallinfo2 m = mallinfo2();
    out[0]=m.arena; out[1]=m.ordblks; out[2]=m.smblks; out[3]=m.hblks;
    out[4]=m.hblkhd; out[5]=m.usmblks; out[6]=m.fsmblks;
    out[7]=m.uordblks; out[8]=m.fordblks; out[9]=m.keepcost;
}
int lp_pw_trim_diagnostic(void) { return malloc_trim(0); }
int lp_pw_malloc_info_diagnostic(const char *path) {
    FILE *f=fopen(path,"w");
    if (!f) return -1;
    int r=malloc_info(0,f);
    if (fclose(f)!=0) return -2;
    return r;
}
