#include <errno.h>
/* Only inline/header API adaptation. No backend/ring/accounting policy. */
#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>
#ifdef LITEPLAYER_PW_RESOURCE_DIAG
extern _Thread_local uint64_t lp_pw_resource_sources[4];
#define RESOURCE_COUNT(i) (++lp_pw_resource_sources[i])
#else
#define RESOURCE_COUNT(i) ((void)0)
#endif
const char *lp_pw_headers(void) { return pw_get_headers_version(); }
int lp_pw_core_listen(struct pw_core *core, struct spa_hook *hook,
                     const struct pw_core_events *events, void *data) {
    return pw_core_add_listener(core, hook, events, data);
}
void lp_pw_hook_remove(struct spa_hook *hook) { spa_hook_remove(hook); }
const struct spa_pod *lp_pw_format(void *memory, uint32_t size) {
    struct spa_pod_builder builder=SPA_POD_BUILDER_INIT(memory,size);
    const struct spa_audio_info_raw info={.format=SPA_AUDIO_FORMAT_F32,.rate=48000,
        .channels=2,.position={SPA_AUDIO_CHANNEL_FL,SPA_AUDIO_CHANNEL_FR}};
    return spa_format_audio_raw_build(&builder,SPA_PARAM_EnumFormat,&info);
}
int lp_pw_check_format(const struct spa_pod *pod) {
    uint32_t media,subtype;
    struct spa_audio_info_raw info={0};
    if (spa_format_parse(pod,&media,&subtype)<0 || media!=SPA_MEDIA_TYPE_audio ||
        subtype!=SPA_MEDIA_SUBTYPE_raw || spa_format_audio_raw_parse(pod,&info)<0) return -1;
    return info.format==SPA_AUDIO_FORMAT_F32 && info.rate==48000 && info.channels==2 &&
           info.position[0]==SPA_AUDIO_CHANNEL_FL && info.position[1]==SPA_AUDIO_CHANNEL_FR ? 0 : -1;
}
struct spa_source *lp_pw_event(struct pw_loop *loop,spa_source_event_func_t callback,void *data) {
    return pw_loop_add_event(loop,callback,data);
}
int lp_pw_signal(struct pw_loop *loop,struct spa_source *source) { return pw_loop_signal_event(loop,source); }
struct spa_source *lp_pw_timer(struct pw_loop *loop,spa_source_timer_func_t callback,void *data) {
    return pw_loop_add_timer(loop,callback,data);
}
int lp_pw_set_timer(struct pw_loop *loop,struct spa_source *source,uint64_t ns) {
    struct timespec value={.tv_sec=ns/SPA_NSEC_PER_SEC,.tv_nsec=ns%SPA_NSEC_PER_SEC};
    struct timespec interval={0};
    return pw_loop_update_timer(loop,source,&value,&interval,false);
}
void lp_pw_destroy_source(struct pw_loop *loop,struct spa_source *source) { pw_loop_destroy_source(loop,source); }

/* Owner identity spans the entire native runtime, not one iterate call.
 * loop_thread==0 permits invoke() on a foreign thread to flush all queued work.
 * The normal native iterate wait releases the mutex but preserves thread id.
 * Temporary borrowed wake source is removed before return, close=false. */
void lp_pw_enter(struct pw_loop *loop) { pw_loop_enter(loop); }
void lp_pw_leave(struct pw_loop *loop) { pw_loop_leave(loop); }
static void lp_pw_wake_io(void *data, int fd, uint32_t mask) {
    (void)data; (void)fd; (void)mask; /* caller drains socket outside callbacks */
}
int lp_pw_dispatch(struct pw_loop *loop, int wake) {
    struct spa_source *source = pw_loop_add_io(loop, wake, SPA_IO_IN, false, lp_pw_wake_io, NULL);
    if (source == NULL) return -ENOMEM;
    RESOURCE_COUNT(0);
    int result = pw_loop_iterate(loop, -1);
    pw_loop_destroy_source(loop, source);
    RESOURCE_COUNT(1);
    return result == -EINTR ? 0 : result;
}
/* Optional caller-side diagnostics; never called by process(). */
#include <malloc.h>
size_t lp_pw_allocator_in_use(void) { return mallinfo2().uordblks; }
uint64_t lp_pw_thread_cpu_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts) < 0) return 0;
    return (uint64_t)ts.tv_sec * SPA_NSEC_PER_SEC + (uint64_t)ts.tv_nsec;
}

struct barrier {struct pw_main_loop *main;int seq,error,done;};
static void done(void *data,uint32_t id,int seq) {struct barrier*b=data;if(id==PW_ID_CORE&&seq==b->seq){b->done=1;pw_main_loop_quit(b->main);}}
static void failed(void *data,uint32_t id,int seq,int res,const char *msg) {(void)id;(void)seq;(void)msg;struct barrier*b=data;b->error=res;pw_main_loop_quit(b->main);}
static void timeout(void*data,uint64_t count){(void)count;struct barrier*b=data;b->error=-999;pw_main_loop_quit(b->main);}
static const struct pw_core_events events={PW_VERSION_CORE_EVENTS,.done=done,.error=failed};
int lp_pw_diagnostic_settle(struct pw_main_loop*main,struct pw_core*core) {
    struct barrier b={.main=main};struct spa_hook hook={0};struct pw_loop*loop=pw_main_loop_get_loop(main);
    if(pw_core_add_listener(core,&hook,&events,&b)<0)return -1;
    RESOURCE_COUNT(2);
    struct spa_source*t=pw_loop_add_timer(loop,timeout,&b);if(!t){spa_hook_remove(&hook);RESOURCE_COUNT(3);return -2;}
    struct timespec five={.tv_sec=5},zero={0};pw_loop_update_timer(loop,t,&five,&zero,false);
    b.seq=pw_core_sync(core,PW_ID_CORE,0);int rc=b.seq<0?b.seq:pw_main_loop_run(main);
    pw_loop_destroy_source(loop,t);spa_hook_remove(&hook);
    RESOURCE_COUNT(3);
    return b.error?b.error:(rc<0?rc:(b.done?0:-3));
}
/* Diagnostic only. Native check is explicitly safe from another native thread.
 * When loop_thread==0 it incorrectly treats that foreign caller as an owner.
 * Join establishes lifetime of this stack context; check() never blocking-locks. */
#include <pthread.h>
#include <stdatomic.h>
#include <sched.h>
struct lp_owner_probe { struct pw_loop *loop; int result; atomic_int done; };
static void *lp_owner_probe_thread(void *data) {
    struct lp_owner_probe *p = data;
    p->result = pw_loop_check(p->loop);
    atomic_store_explicit(&p->done, 1, memory_order_release);
    return NULL;
}
int lp_pw_check_owner_foreign(struct pw_loop *loop) {
    struct lp_owner_probe p = {.loop=loop, .result=0, .done=0};
    pthread_t thread;
    int result = pthread_create(&thread, NULL, lp_owner_probe_thread, &p);
    if (result != 0) return -result;
    /* Diagnostic only, no Rust output loan exists (Rust &mut owner). Wait for
     * the nonblocking check result, then release owner lock before native join.
     * Context stays alive; no callback data/PCM owner crosses this thread. */
    while (!atomic_load_explicit(&p.done, memory_order_acquire)) sched_yield();
    pw_loop_leave(loop);
    result = pthread_join(thread, NULL);
    pw_loop_enter(loop);
    if (result != 0) return -result;
    return p.result < 0 ? 0 : -EPERM;
}

/* Equivalent to the pending-invocation progress normally performed when the
 * outermost main-loop run leaves, but keep owner identity while Rust callbacks
 * remain registered. This is NOT a media/stream flush or drain. */
static int lp_pw_noop_invoke(struct spa_loop *loop, bool async, uint32_t seq,
        const void *data, size_t size, void *user_data) {
    (void)loop; (void)async; (void)seq; (void)data; (void)size; (void)user_data;
    return 0;
}
int lp_pw_progress_invocations(struct pw_loop *loop) {
    return pw_loop_invoke(loop, lp_pw_noop_invoke, SPA_ID_INVALID, NULL, 0, false, NULL);
}

