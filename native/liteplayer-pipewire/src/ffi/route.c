/* Production Native graph o-> Extracted from the certified A1 dual-core
 * protocol. All entry points and listeners run on the existing control loop.
 * No process callback, transport overlay, global controller or Python context. */
#define _GNU_SOURCE
#include "route.h"
_Static_assert(sizeof(struct lp_core_error)==872,"core-error diagnostic ABI");
#include <pipewire/extensions/metadata.h>
#include <spa/utils/json.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <errno.h>
#define ENTRIES 768
#define SLOTS 4
#define BOOTSTRAP_GRACE_NS 2000000000ull
#define BOOTSTRAP_RETRIES 3u
enum kind {NODE=1,PORT=2,LINK=3};
enum phase {IDLE,QUIESCE,STAGING,PREPARED,REMOVING,COMMIT_BARRIER,REVOKE_BARRIER,RESTORE_BARRIER,LOST};
struct entry { bool used,sink,output,foreign;enum kind kind;uint32_t id,node;uint64_t serial,node_serial;char channel[8],name[256],description[256]; };
struct slot {
    struct lp_route *controller;
    struct pw_proxy *proxy;struct spa_hook proxy_hook,link_hook;
    uint32_t id,out,in,outnode,innode;
    uint64_t token;bool info,bound,error;int state;
};
struct transaction {
    uint64_t id,rev,graph,from,to,generation,media,source,epoch,stream_serial,
             request_id,authority_revision,server_cookie;
    bool cancelled,automatic;enum phase phase;uint64_t began;
};
struct lp_route {
    struct pw_loop *loop;struct pw_core *core,*audio_core;struct pw_registry *registry;
    struct spa_hook registry_hook,core_hook,audio_hook,metadata_hook;
    struct pw_metadata *metadata;uint32_t metadata_id;
    struct spa_source *timer;struct pw_stream *stream;
    struct entry entries[ENTRIES];struct slot links[SLOTS];
    struct transaction tx,last_binding,active_binding,cancelled_desired;
    uint64_t lost_route,lost_id,requested_route;
    unsigned bank;bool last_committed;
    uint32_t audio_cookie,control_cookie;bool have_audio_info,have_control_info;
    uint64_t next_id,revision,graph_rev,publication,effective,last_id,last_rev,last_target,last_stream;
    uint64_t generation,media,source,epoch,stream_serial,stale;
    uint32_t stream_id;int seq,audio_seq;long tid;
    bool gate,want_active,stopped,failed,wait_core,wait_audio,output_lost,bootstrap;
    uint64_t event_sequence,event,failure,desired,desired_cookie,desired_request,desired_revision;
    char terminal[32],scope[64],default_name[256];
    uint64_t connection_generation;
    /* 0 = unarmed; CLOCK_MONOTONIC ns after which an unbound bootstrap
     * reports output loss instead of waiting silently behind a gate. */
    uint64_t bootstrap_deadline;
    unsigned bootstrap_retries;
    bool have_first_error,have_server_loss;
    struct lp_core_error first_error,server_loss;
};
static void advance(struct lp_route *o);
static void cancel(struct lp_route *o,const char *reason);
static void lost(struct lp_route *o,const char *reason);
static void fail_closed(struct lp_route *o,const char *reason);
static void abandon_desired(struct lp_route *o);
static struct lp_route_authority binding(const struct transaction *t);
static uint64_t now_ns(struct lp_route *o){(void)o;struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static void check_thread(struct lp_route *o){if(o->tid!=syscall(SYS_gettid))abort();}
static void disarm(struct lp_route *o){struct timespec zero={0};if(o->timer)pw_loop_update_timer(o->loop,o->timer,&zero,&zero,false);}
static void emit(struct lp_route *o,const char *event,uint64_t id){
    (void)id;
    if(o->event_sequence!=UINT64_MAX)++o->event_sequence;
    o->event=!strcmp(event,"Requested")?1:!strcmp(event,"Prepared")?2:!strcmp(event,"Committed")?3:
        !strcmp(event,"RevokeAck") || !strcmp(event,"RevokedContext")?4:
        !strcmp(event,"TargetLost") || !strcmp(event,"GraphChanged") || !strcmp(event,"SourceOutputLost")?5:
        !strcmp(event,"ActiveOutputLost")?6:!strcmp(event,"SourceStopped")?9:
        !strcmp(event,"TransactionTimeout")?10:7;
    o->failure=!strcmp(event,"RevokedContext")?1:!strcmp(event,"TargetLost")?2:
        !strcmp(event,"GraphChanged")?3:!strcmp(event,"TransactionTimeout")?4:
        !strcmp(event,"TransportLost")?5:!strcmp(event,"GraphInterference")?6:
        !strcmp(event,"CapacityExceeded")?7:!strcmp(event,"CounterOverflow")?8:
        !strcmp(event,"ServerMismatch")?9:!strcmp(event,"SourceOutputLost")?10:0;
}
static int metadata_property(void *data,uint32_t subject,const char *key,const char *type,const char *v){
    struct lp_route *o=data;(void)type;
    if(subject!=PW_ID_CORE || (key && strcmp(key,"default.audio.sink")))return 0;
    o->default_name[0]=0;
    if(v){
        if(spa_json_str_object_find(v,strlen(v),"name",o->default_name,sizeof o->default_name)<0)o->default_name[0]=0;
    }lp_route_progress(o);return 0;
}
static const struct pw_metadata_events metadata_events={.version=PW_VERSION_METADATA_EVENTS,.property=metadata_property};
static bool increment(struct lp_route *o,uint64_t *counter){
    if(*counter==UINT64_MAX){
        fail_closed(o,"CounterOverflow");return false;
    }
    ++*counter;return true;
}
static struct entry *by_serial(struct lp_route *o,uint64_t serial,enum kind kind){
    for(unsigned i=0;i<ENTRIES;i++)if(o->entries[i].used && o->entries[i].kind==kind && o->entries[i].serial==serial)return &o->entries[i];
    return NULL;
}
static struct entry *by_id(struct lp_route *o,uint32_t id){for(unsigned i=0;i<ENTRIES;i++)if(o->entries[i].used && o->entries[i].id==id)return &o->entries[i];return NULL;}
static uint64_t value(const struct spa_dict *p,const char *key){const char *s=p?spa_dict_lookup(p,key):NULL;return s?strtoull(s,NULL,10):0;}
static bool mapping(struct lp_route *o,uint64_t target,uint32_t out[2],uint32_t input[2]){
    struct entry *sink=by_serial(o,target,NODE);if(!sink || !sink->sink || o->stream_id==PW_ID_ANY)return false;
    unsigned counts[4]={0};
    for(unsigned i=0;i<ENTRIES;i++){
        struct entry *e=&o->entries[i];if(!e->used || e->kind!=PORT)continue;
        int c=!strcmp(e->channel,"FL")?0:!strcmp(e->channel,"FR")?1:-1;if(c<0)continue;
        if(e->node==o->stream_id && e->node_serial==o->stream_serial && e->output){out[c]=e->id;counts[c]++;}
        if(e->node==sink->id && e->node_serial==sink->serial && !e->output){input[c]=e->id;counts[c+2]++;}
    }
    return counts[0]==1 && counts[1]==1 && counts[2]==1 && counts[3]==1;
}
static void retire(struct lp_route *o,struct slot *s){
    check_thread(o);
    if(!s->proxy)return;
    struct pw_proxy *p=s->proxy;s->proxy=NULL;
    spa_hook_remove(&s->proxy_hook);spa_hook_remove(&s->link_hook);pw_proxy_destroy(p);
    s->bound=false;s->info=false;
}
static void retired_range(struct lp_route *o,unsigned first){retire(o,&o->links[first]);retire(o,&o->links[first+1]);}
static void bound(void *data,uint32_t id){struct slot*s=data;if(s->proxy){s->id=id;s->bound=true;}}
static void removed(void *data){struct lp_route *o=((struct slot*)data)->controller;
    struct slot*s=data;s->bound=false;s->info=false;
    if(s==&o->links[o->bank] || s==&o->links[o->bank+1]){
        if(o->effective)lost(o,"ActiveOutputLost");
    }else if(o->tx.id)cancel(o,"TargetLost");
}
static void slot_failed(struct lp_route *o,struct slot*s){
    s->error=true;
    if((s==&o->links[o->bank] || s==&o->links[o->bank+1]) && o->effective)lost(o,"ActiveOutputLost");
    else if(o->tx.id)cancel(o,"TargetLost");
}
static void proxy_error(void *data,int seq,int res,const char *message){struct lp_route *o=((struct slot*)data)->controller;(void)seq;(void)res;(void)message;slot_failed(o,data);}
static void link_info(void *data,const struct pw_link_info *i){struct lp_route *o=((struct slot*)data)->controller;
    struct slot *s=data;if(!s->proxy)return;
    s->info=true;s->out=i->output_port_id;s->in=i->input_port_id;s->outnode=i->output_node_id;s->innode=i->input_node_id;s->state=i->state;
    if(i->state==PW_LINK_STATE_ERROR || i->state==PW_LINK_STATE_UNLINKED)slot_failed(o,s);
}
static const struct pw_proxy_events proxy_events={.version=PW_VERSION_PROXY_EVENTS,.bound=bound,.removed=removed,.error=proxy_error};
static const struct pw_link_events link_events={.version=PW_VERSION_LINK_EVENTS,.info=link_info};
static bool create_pair(struct lp_route *o,unsigned first,uint64_t target,uint64_t token){
    check_thread(o);
    uint32_t out[2],in[2];if(!mapping(o,target,out,in))return false;
    for(unsigned c=0;c<2;c++){
        struct slot*s=&o->links[first+c];if(s->proxy)return false;
        memset(s,0,sizeof *s);s->controller=o;s->id=PW_ID_ANY;s->token=token;
        struct pw_properties *p=pw_properties_new(NULL,NULL);if(!p)return false;
        pw_properties_setf(p,PW_KEY_LINK_OUTPUT_PORT,"%u",out[c]);pw_properties_setf(p,PW_KEY_LINK_INPUT_PORT,"%u",in[c]);
        pw_properties_set(p,PW_KEY_OBJECT_LINGER,"false");pw_properties_set(p,"liteplayer.route.scope",o->scope);
        pw_properties_setf(p,"liteplayer.transaction.id","%"PRIu64,token);
        s->proxy=pw_core_create_object(o->core,"link-factory",PW_TYPE_INTERFACE_Link,PW_VERSION_LINK,&p->dict,0);
        pw_properties_free(p);if(!s->proxy)return false;
        pw_proxy_add_listener(s->proxy,&s->proxy_hook,&proxy_events,s);
        pw_link_add_listener((struct pw_link*)s->proxy,&s->link_hook,&link_events,s);
    }
    return true;
}
static bool complete(struct lp_route *o,unsigned first,uint64_t target){
    uint32_t out[2],in[2];if(!mapping(o,target,out,in))return false;
    struct entry*n=by_serial(o,target,NODE);
    for(unsigned c=0;c<2;c++){
        struct slot*s=&o->links[first+c];
        if(!s->proxy || !s->bound || !s->info || s->error || s->out!=out[c] || s->in!=in[c] ||
           s->outnode!=o->stream_id || s->innode!=n->id)return false;
    }
    return true;
}
static bool context_valid(struct lp_route *o){struct transaction*t=&o->tx;return o->stream && !o->stopped && !o->failed &&
    t->generation==o->generation && t->media==o->media && t->source==o->source && t->epoch==o->epoch &&
    t->stream_serial==o->stream_serial && t->rev==o->revision && t->graph==o->graph_rev;}
static void fence(struct lp_route *o,enum phase p){
    check_thread(o);
    o->tx.phase=p;
    o->wait_audio=p==QUIESCE;o->wait_core=p!=QUIESCE;
    if(p==QUIESCE)o->audio_seq=pw_core_sync(o->audio_core,PW_ID_CORE,0);
    else o->seq=pw_core_sync(o->core,PW_ID_CORE,0);
    if((p==QUIESCE?o->audio_seq:o->seq)<0)fail_closed(o,"TransportLost");
}
static void ungate(struct lp_route *o){o->gate=o->effective==0 || o->failed || o->stopped;if(o->stream)pw_stream_set_active(o->stream,!o->gate && o->want_active);}
static void terminal(struct lp_route *o){
    uint64_t id=o->tx.id;char result[32];snprintf(result,sizeof result,"%s",o->terminal);
    o->last_id=id;o->last_rev=o->tx.rev;o->last_target=o->tx.to;o->last_stream=o->tx.stream_serial;
    o->last_binding=o->tx;o->last_committed=false;
    bool automatic=o->tx.automatic && !o->tx.request_id;
    memset(&o->tx,0,sizeof o->tx);if(!o->effective)o->tx.phase=LOST;
    /* An initial route that failed has no usable output to restore. Report
     * controlled loss rather than leaving a gated stream in ordinary Playing. */
    bool retry=false;
    if(!o->effective && !o->desired && !o->stopped){
        o->output_lost=true;
        /* A default-following attempt can be cancelled by late errors from
         * the objects of a sink that just disappeared. Retry a few times. */
        if(automatic && o->bootstrap_retries<BOOTSTRAP_RETRIES){
            ++o->bootstrap_retries;o->bootstrap=true;retry=true;
        }
    }
    disarm(o);ungate(o);emit(o,result,id);
    if(retry && o->timer){
        struct timespec later={.tv_nsec=300000000},zero={0};
        pw_loop_update_timer(o->loop,o->timer,&later,&zero,false);
    }
}
static void cancel(struct lp_route *o,const char *reason){
    if(!o->tx.id || o->tx.cancelled)return;
    o->tx.cancelled=true;if(!increment(o,&o->revision))return;o->gate=true;
    if(o->stream)pw_stream_set_active(o->stream,false);
    snprintf(o->terminal,sizeof o->terminal,"%s",reason);
    retired_range(o,o->bank^2);fence(o,REVOKE_BARRIER);
}
static void lost(struct lp_route *o,const char *reason){
    if(!o->effective)return;
    o->output_lost=true;o->desired=0;
    if(!increment(o,&o->revision) || !increment(o,&o->graph_rev))return;
    o->lost_route=o->effective;o->lost_id=o->active_binding.id;
    o->effective=0;o->gate=true;
    /* Follow the current default again: when the session manager selects a
     * usable sink, an ordinary automatic transaction binds it. */
    o->bootstrap=true;o->bootstrap_deadline=0;
    if(!o->tx.id && o->timer){
        /* The new default may already be published: look again shortly,
         * outside this registry/graph callback. */
        struct timespec soon={.tv_nsec=100000000},zero={0};
        pw_loop_update_timer(o->loop,o->timer,&soon,&zero,false);
    }
    o->tx.phase=o->tx.id?o->tx.phase:LOST;
    if(o->stream)pw_stream_set_active(o->stream,false);
    emit(o,reason,o->tx.id);retired_range(o,o->bank);
    if(o->tx.id)cancel(o,"SourceOutputLost");
}
static void advance(struct lp_route *o){
    check_thread(o);
    struct transaction*t=&o->tx;if(!t->id)return;
    switch(t->phase){
    case QUIESCE:
        if(!context_valid(o)){cancel(o,"RevokedContext");break;}
        if(!create_pair(o,o->bank^2,t->to,t->id)){cancel(o,"TargetLost");break;}
        fence(o,STAGING);break;
    case STAGING:
        if(!context_valid(o)){cancel(o,"RevokedContext");break;}
        if(!complete(o,o->bank^2,t->to)){cancel(o,"TargetLost");break;}
        t->phase=PREPARED;emit(o,"Prepared",t->id);
        if(t->automatic){retired_range(o,o->bank);fence(o,COMMIT_BARRIER);}break;
    case COMMIT_BARRIER:
        if(!context_valid(o) || !complete(o,o->bank^2,t->to)){cancel(o,"TargetLost");break;}
        if(o->links[o->bank].proxy || o->links[o->bank+1].proxy){fail_closed(o,"InvariantFailed");break;}
        o->effective=t->to;o->output_lost=false;o->bootstrap_retries=0;if(!increment(o,&o->publication))break;
        o->active_binding=*t;
        o->last_id=t->id;o->last_rev=t->rev;o->last_target=t->to;o->last_stream=t->stream_serial;
        o->last_binding=*t;o->last_committed=true;o->bank^=2;
        {uint64_t id=t->id;memset(t,0,sizeof *t);disarm(o);ungate(o);emit(o,"Committed",id);}break;
    case REVOKE_BARRIER:
        if(o->effective && by_serial(o,o->effective,NODE)){
            if(!complete(o,o->bank,o->effective)){
                retired_range(o,o->bank);
                if(!create_pair(o,o->bank,o->effective,0)){lost(o,"ActiveOutputLost");terminal(o);break;}
                fence(o,RESTORE_BARRIER);break;
            }
        }else o->effective=0;
        terminal(o);break;
    case RESTORE_BARRIER:
        if(!complete(o,o->bank,o->effective))lost(o,"ActiveOutputLost");
        terminal(o);break;
    default:break;
    }
}
/* Slots cannot be memmoved because hooks carry their addresses. Instead there
 * are two fixed banks. bank selects stable; the opposite bank stages. */
static void done(void *data,uint32_t id,int seq){struct lp_route *o=data;
    (void)data;
    if(o->wait_core && id==PW_ID_CORE && seq==o->seq){o->wait_core=false;advance(o);}
    lp_route_progress(o);
}
static void server_info(struct lp_route *o,bool audio,const struct pw_core_info *i){
    if(audio){o->audio_cookie=i->cookie;o->have_audio_info=true;}
    else{o->control_cookie=i->cookie;o->have_control_info=true;}
    if(o->have_audio_info && o->have_control_info && o->audio_cookie!=o->control_cookie){
        fail_closed(o,"ServerMismatch");
    }
    lp_route_progress(o);
}
static void audio_info(void *data,const struct pw_core_info*i){struct lp_route *o=data;(void)data;server_info(o,true,i);}
static void control_info(void *data,const struct pw_core_info*i){struct lp_route *o=data;(void)data;server_info(o,false,i);}
static void audio_done(void *data,uint32_t id,int seq){struct lp_route *o=data;
    (void)data;
    if(o->wait_audio && id==PW_ID_CORE && seq==o->audio_seq && o->tx.phase==QUIESCE){o->wait_audio=false;advance(o);}
}
static void diagnostic_text(char out[256],uint64_t *truncated,const char *text){
    if(!text)return;
    size_t n=strnlen(text,256);*truncated=n==256;
    if(n>255)n=255;
    memcpy(out,text,n);out[n]=0;
}
static void record_core_error(struct lp_route *o,bool audio,uint32_t id,int seq,int res,const char *message){
    bool server=id==PW_ID_CORE && res==-EPIPE;
    if(o->have_first_error && (!server || o->have_server_loss))return;
    struct lp_core_error e={0};struct timespec wall={0};clock_gettime(CLOCK_REALTIME,&wall);
    e.monotonic_ns=now_ns(o);e.wall_ns=(uint64_t)wall.tv_sec*1000000000+wall.tv_nsec;
    e.core_connection=(uintptr_t)(audio?o->audio_core:o->core);
    e.server_cookie=audio?o->audio_cookie:o->control_cookie;e.connection_generation=o->connection_generation;
    e.callback_source=audio?1:2;e.object_id=id;e.sequence=seq;e.res=res;
    e.generation=o->generation;e.media=o->media;e.source=o->source;e.epoch=o->epoch;
    e.stream_serial=o->stream_serial;e.effective=o->effective;e.requested=o->requested_route;
    e.pending=binding(&o->tx);e.committed=binding(&o->active_binding);
    const char *stream_error=NULL;
    e.stream_state=o->stream?pw_stream_get_state(o->stream,&stream_error):PW_STREAM_STATE_UNCONNECTED;
    diagnostic_text(e.message,&e.message_truncated,message);
    diagnostic_text(e.stream_error,&e.stream_error_truncated,stream_error);
    if(!o->have_first_error){o->first_error=e;o->have_first_error=true;}
    if(server && !o->have_server_loss){o->server_loss=e;o->have_server_loss=true;}
}
static void audio_error(void *data,uint32_t id,int seq,int res,const char *message){
    /* Existing Rust audio-core listener remains responsible for failure policy. */
    record_core_error(data,true,id,seq,res,message);
}
static void core_error(void *data,uint32_t id,int seq,int res,const char *message){struct lp_route *o=data;
    record_core_error(o,false,id,seq,res,message);
    (void)data;(void)seq;(void)res;(void)message;
    if(id!=PW_ID_CORE || res==-ENOENT){
        /* Per-object graph failures belong to this isolated control connection.
         * They cannot poison the accepted audio core's fatal-error listener. */
        if(o->tx.id)cancel(o,"TargetLost");
        return;
    }
    fail_closed(o,"TransportLost");
}
static const struct pw_core_events core_events={.version=PW_VERSION_CORE_EVENTS,.info=control_info,.done=done,.error=core_error};
static const struct pw_core_events audio_events={.version=PW_VERSION_CORE_EVENTS,.info=audio_info,.done=audio_done,.error=audio_error};
static bool relevant(struct lp_route *o,const struct entry *e){
    if(e->kind==NODE)return (e->id==o->stream_id && e->serial==o->stream_serial) || (o->effective && e->serial==o->effective) || (o->desired && e->serial==o->desired) ||
        (o->tx.id && (e->serial==o->tx.to || e->serial==o->tx.from));
    if(e->node==o->stream_id && e->node_serial==o->stream_serial)return true;
    struct entry *node=by_id(o,e->node);
    return node && node->kind==NODE && node->serial==e->node_serial && ((o->effective && node->serial==o->effective) || (o->desired && node->serial==o->desired) ||
        (o->tx.id && (node->serial==o->tx.to || node->serial==o->tx.from)));
}
static void global(void *data,uint32_t id,uint32_t permissions,const char *type,uint32_t version,const struct spa_dict *p){struct lp_route *o=data;
    check_thread(o);
    (void)data;(void)permissions;(void)version;
    if(!strcmp(type,PW_TYPE_INTERFACE_Metadata)){
        const char *name=spa_dict_lookup(p,PW_KEY_METADATA_NAME);
        if(!o->metadata && name && !strcmp(name,"default")){
            o->metadata=pw_registry_bind(o->registry,id,PW_TYPE_INTERFACE_Metadata,PW_VERSION_METADATA,0);
            if(o->metadata){o->metadata_id=id;pw_metadata_add_listener(o->metadata,&o->metadata_hook,&metadata_events,o);}
        }return;
    }
    enum kind kind;if(!strcmp(type,PW_TYPE_INTERFACE_Node))kind=NODE;
    else if(!strcmp(type,PW_TYPE_INTERFACE_Port))kind=PORT;
    else if(!strcmp(type,PW_TYPE_INTERFACE_Link))kind=LINK;else return;
    struct entry *e=by_id(o,id);
    if(!e)for(unsigned i=0;i<ENTRIES;i++)if(!o->entries[i].used){e=&o->entries[i];break;}
    if(!e){fail_closed(o,"CapacityExceeded");return;}
    memset(e,0,sizeof *e);e->used=true;e->id=id;e->kind=kind;e->serial=value(p,PW_KEY_OBJECT_SERIAL);
    if(kind==NODE){
        const char *mc=spa_dict_lookup(p,PW_KEY_MEDIA_CLASS);e->sink=mc && !strcmp(mc,"Audio/Sink");
        const char *name=spa_dict_lookup(p,PW_KEY_NODE_NAME);
        const char *description=spa_dict_lookup(p,PW_KEY_NODE_DESCRIPTION);
        snprintf(e->name,sizeof e->name,"%s",name?name:"");
        snprintf(e->description,sizeof e->description,"%s",description?description:e->name);
    }else if(kind==PORT){
        e->node=(uint32_t)value(p,PW_KEY_NODE_ID);const char *dir=spa_dict_lookup(p,PW_KEY_PORT_DIRECTION);
        struct entry *parent=by_id(o,e->node);e->node_serial=parent && parent->kind==NODE?parent->serial:0;
        e->output=dir && !strcmp(dir,"out");const char *c=spa_dict_lookup(p,PW_KEY_AUDIO_CHANNEL);
        snprintf(e->channel,sizeof e->channel,"%s",c?c:"");
    }else{
        e->node=(uint32_t)value(p,PW_KEY_LINK_OUTPUT_NODE);
        struct entry *parent=by_id(o,e->node);e->node_serial=parent && parent->kind==NODE?parent->serial:0;
        e->foreign=value(p,PW_KEY_CLIENT_ID)!=pw_proxy_get_bound_id((struct pw_proxy*)pw_core_get_client(o->core));
        if(e->foreign && e->node==o->stream_id && e->node_serial==o->stream_serial)lost(o,"ActiveOutputLost");
        return;
    }
    if(relevant(o,e)){
        if(!increment(o,&o->graph_rev))return;
        if(o->tx.id)cancel(o,"GraphChanged");
    }
    lp_route_progress(o);
}
static void global_remove(void *data,uint32_t id){struct lp_route *o=data;
    check_thread(o);
    (void)data;
    if(o->metadata && id==o->metadata_id){spa_hook_remove(&o->metadata_hook);pw_proxy_destroy((struct pw_proxy*)o->metadata);o->metadata=NULL;o->default_name[0]=0;}
    struct entry *e=by_id(o,id);if(!e)return;
    if(e->kind==LINK){e->used=false;return;}
    uint64_t serial=e->serial;bool node=e->kind==NODE;bool affects=relevant(o,e);
    bool active_port=e->kind==PORT && o->effective && e->node_serial==o->effective;
    e->used=false;if(!affects)return;if(!increment(o,&o->graph_rev))return;
    if((node && serial==o->effective) || active_port){
        lost(o,"ActiveOutputLost");
    }else if(node && o->tx.id && serial==o->tx.to)cancel(o,"TargetLost");
    else if(o->tx.id && o->tx.phase!=REVOKE_BARRIER && o->tx.phase!=RESTORE_BARRIER)cancel(o,"GraphChanged");
}
static const struct pw_registry_events registry_events={.version=PW_VERSION_REGISTRY_EVENTS,.global=global,.global_remove=global_remove};

static struct lp_route_authority binding(const struct transaction *t){
    return (struct lp_route_authority){t->id,t->rev,t->graph,t->from,t->to,t->generation,t->media,t->source,t->epoch,
        t->stream_serial,t->request_id,t->authority_revision,t->server_cookie};
}
static void fail_closed(struct lp_route *o,const char *reason){
    o->failed=true;o->gate=true;o->desired=0;o->effective=0;
    if(o->stream)pw_stream_set_active(o->stream,false);
    retired_range(o,0);retired_range(o,2);
    if(o->tx.id){o->last_binding=o->tx;o->last_id=o->tx.id;o->last_committed=false;}
    uint64_t id=o->tx.id;memset(&o->tx,0,sizeof o->tx);
    o->wait_core=false;o->wait_audio=false;disarm(o);emit(o,reason,id);
}
static void deadline(void *data,uint64_t count){
    struct lp_route *o=data;(void)count;check_thread(o);
    if(o->tx.id)fail_closed(o,"TransactionTimeout");
    else if(o->bootstrap && !o->effective)lp_route_progress(o);
}
struct lp_route *lp_route_new(struct pw_context *context,struct pw_core *audio,struct pw_loop *loop){
    struct lp_route *o=calloc(1,sizeof *o);if(!o)return NULL;
    o->loop=loop;o->audio_core=audio;o->tid=syscall(SYS_gettid);
    o->stream_id=PW_ID_ANY;o->graph_rev=1;o->stopped=true;
    o->core=pw_context_connect(context,pw_properties_new(PW_KEY_APP_NAME,"LitePlayer route control",NULL),0);
    if(!o->core){free(o);return NULL;}
    pw_core_add_listener(o->core,&o->core_hook,&core_events,o);
    pw_core_add_listener(audio,&o->audio_hook,&audio_events,o);
    o->registry=pw_core_get_registry(o->core,PW_VERSION_REGISTRY,0);
    if(!o->registry){lp_route_destroy(o);return NULL;}
    pw_registry_add_listener(o->registry,&o->registry_hook,&registry_events,o);
    o->timer=pw_loop_add_timer(loop,deadline,o);
    if(!o->timer){lp_route_destroy(o);return NULL;}
    return o;
}
void lp_route_properties(struct pw_properties *p,uint64_t epoch){
    pw_properties_setf(p,"liteplayer.route.scope","native-output-%"PRIu64,epoch);
    pw_properties_set(p,"node.autoconnect","false");pw_properties_set(p,"node.dont-move","true");
    pw_properties_set(p,"node.dont-fallback","true");pw_properties_set(p,"node.linger","true");
    pw_properties_set(p,"node.stream.restore-target","false");pw_properties_set(p,"node.stream.restore-props","false");
}
void lp_route_attach(struct lp_route *o,struct pw_stream *stream,uint64_t epoch){
    check_thread(o);if(o->stream)abort();
    o->stream=stream;o->epoch=epoch;o->generation=o->media=o->source=0;
    o->stopped=false;o->gate=true;o->want_active=false;o->output_lost=false;o->bootstrap=true;
    o->stream_id=PW_ID_ANY;o->stream_serial=0;o->lost_route=o->lost_id=0;
    o->desired=o->desired_request=o->requested_route=0;o->event=o->failure=0;o->bootstrap_deadline=0;o->bootstrap_retries=0;
    memset(&o->active_binding,0,sizeof o->active_binding);
    snprintf(o->scope,sizeof o->scope,"native-output-%"PRIu64,epoch);
    increment(o,&o->revision);increment(o,&o->graph_rev);
}
void lp_route_detach(struct lp_route *o){
    check_thread(o);if(!o->stream)return;
    abandon_desired(o);
    o->stopped=true;o->gate=true;o->desired=0;increment(o,&o->revision);
    pw_stream_set_active(o->stream,false);retired_range(o,0);retired_range(o,2);
    if(o->tx.id){o->last_binding=o->tx;o->last_id=o->tx.id;o->last_committed=false;}
    memset(&o->tx,0,sizeof o->tx);o->effective=0;o->stream=NULL;
    o->stream_id=PW_ID_ANY;o->wait_core=o->wait_audio=false;disarm(o);
    emit(o,"SourceStopped",o->last_id);
}
void lp_route_destroy(struct lp_route *o){
    if(!o)return;
    check_thread(o);lp_route_detach(o);
    if(o->timer)pw_loop_destroy_source(o->loop,o->timer);
    if(o->metadata){spa_hook_remove(&o->metadata_hook);pw_proxy_destroy((struct pw_proxy*)o->metadata);}
    if(o->registry){spa_hook_remove(&o->registry_hook);pw_proxy_destroy((struct pw_proxy*)o->registry);}
    spa_hook_remove(&o->core_hook);spa_hook_remove(&o->audio_hook);
    pw_core_disconnect(o->core);free(o);
}
void lp_route_bind(struct lp_route *o,uint64_t generation,uint64_t media,uint64_t source){
    check_thread(o);
    if(o->generation!=generation || o->media!=media || o->source!=source){
        abandon_desired(o);
        if(o->tx.id){
            /* Standalone PipeWire clients have no SessionController. If the
             * real runtime first binds a session during their initial route,
             * preserve only that exact target after the irrevocable revoke.
             * Never retry graph/target loss or re-resolve a changed default. */
            if(!o->tx.cancelled && !o->tx.request_id && !o->tx.from && !o->tx.generation &&
               !o->effective && !o->desired && !o->output_lost && generation && media && source){
                o->desired=o->tx.to;o->desired_cookie=o->tx.server_cookie;
                o->desired_request=0;o->desired_revision=o->revision;
            }
            cancel(o,"RevokedContext");
            if(o->desired)o->desired_revision=o->revision;
        }
        else increment(o,&o->revision);
        o->generation=generation;o->media=media;o->source=source;
    }
}
int lp_route_active(struct lp_route *o,bool active){
    check_thread(o);if(!o->stream)return -EPIPE;
    o->want_active=active;return pw_stream_set_active(o->stream,active && !o->gate && !o->failed);
}
static bool graph_ready(struct lp_route *o){
    return o->have_audio_info && o->have_control_info && o->audio_cookie==o->control_cookie;
}
static bool interference(struct lp_route *o){
    for(unsigned i=0;i<ENTRIES;i++){
        struct entry *e=&o->entries[i];
        if(e->used && e->kind==LINK && e->foreign && e->node==o->stream_id && e->node_serial==o->stream_serial)return true;
    }return false;
}
static void abandon_desired(struct lp_route *o){
    if(!o->desired)return;
    o->cancelled_desired=(struct transaction){.rev=o->desired_revision,.graph=o->graph_rev,
        .from=o->effective,.to=o->desired,.generation=o->generation,.media=o->media,.source=o->source,
        .epoch=o->epoch,.stream_serial=o->stream_serial,.request_id=o->desired_request,
        .authority_revision=o->desired_revision,.server_cookie=o->desired_cookie};
    o->desired=0;
}
int lp_route_request(struct lp_route *o,uint64_t serial,uint64_t cookie,uint64_t request){
    check_thread(o);lp_route_progress(o);
    uint32_t out[2],in[2];
    if(o->failed || !o->stream || o->stopped || !o->generation || !o->media || !o->source)return -1;
    if(!graph_ready(o) || cookie!=o->control_cookie || !mapping(o,serial,out,in) || interference(o))return -1;
    if(!o->tx.id && !o->desired && serial==o->effective && complete(o,o->bank,serial))return 1;
    if(!increment(o,&o->revision))return -1;
    abandon_desired(o);
    if(o->tx.id)cancel(o,"RevokeAck");
    o->desired=serial;o->requested_route=serial;o->desired_cookie=cookie;o->desired_request=request;
    o->desired_revision=o->revision;o->bootstrap=false;
    lp_route_progress(o);return 0;
}
int lp_route_revoke(struct lp_route *o,const struct lp_route_authority *authority){
    check_thread(o);
    struct lp_route_authority current=binding(&o->tx);
    if(o->tx.id && !memcmp(&current,authority,sizeof current)){
        abandon_desired(o);cancel(o,"RevokeAck");return 0;
    }
    current=binding(&o->active_binding);
    if(o->effective && !o->stopped && !memcmp(&current,authority,sizeof current))return 1;
    if(o->stale!=UINT64_MAX)++o->stale;
    return -1;
}
void lp_route_progress(struct lp_route *o){
    check_thread(o);if(!o->stream || o->stopped || o->failed)return;
    uint32_t id=pw_stream_get_node_id(o->stream);struct entry *e=by_id(o,id);
    /* The audio core can bind a new stream while the graph core still caches
     * the retired node at the same recycled global ID. bound_props supplies
     * the server's serial on the actual stream; numeric ID alone is never
     * authority. Wait for both independent observations to identify one node. */
    const struct pw_properties *props=pw_stream_get_properties(o->stream);
    uint64_t serial=props?value(&props->dict,PW_KEY_OBJECT_SERIAL):0;
    if(e && e->kind==NODE && serial && e->serial==serial){o->stream_id=id;o->stream_serial=serial;}
    else return;
    if(o->tx.id || !graph_ready(o) || o->stream_id==PW_ID_ANY || interference(o))return;
    if(o->bootstrap && !o->effective && !o->desired){
        uint64_t serial=0;unsigned matches=0;
        for(unsigned i=0;o->default_name[0] && i<ENTRIES;i++){
            e=&o->entries[i];if(e->used && e->kind==NODE && e->sink && !strcmp(e->name,o->default_name)){
                serial=e->serial;matches++;
            }
        }
        uint32_t out[2],in[2];
        if(matches==1 && mapping(o,serial,out,in)){
            o->desired=serial;o->requested_route=serial;o->desired_cookie=o->control_cookie;o->desired_request=0;
            o->desired_revision=o->revision;o->bootstrap=false;o->bootstrap_deadline=0;
        }else{
            /* No default, an unknown/ambiguous one, or a sink without FL/FR
             * ports (mono headset profile, pro-audio AUX): after a grace
             * period for ports to appear, report loss so the runtime pauses
             * visibly. Bootstrap stays armed for a later usable default. */
            uint64_t now=now_ns(o);
            if(!o->bootstrap_deadline){
                o->bootstrap_deadline=now+BOOTSTRAP_GRACE_NS;
                struct timespec grace={.tv_sec=BOOTSTRAP_GRACE_NS/1000000000},zero={0};
                pw_loop_update_timer(o->loop,o->timer,&grace,&zero,false);
            }else if(now>=o->bootstrap_deadline && !o->output_lost){
                o->output_lost=true;emit(o,"TargetLost",0);
            }
        }
    }
    if(!o->desired)return;
    /* A superseding request can select A again while B is being revoked.
     * Once the revoke/restore fence has finished, a verified A needs no new
     * transaction or effective-route publication. */
    if(o->desired==o->effective && complete(o,o->bank,o->effective)){
        o->desired=0;return;
    }
    uint64_t target=o->desired;o->desired=0;
    uint32_t out[2],in[2];
    if(o->desired_cookie!=o->control_cookie || !mapping(o,target,out,in)){
        o->last_binding=(struct transaction){.from=o->effective,.to=target,.generation=o->generation,
            .media=o->media,.source=o->source,.epoch=o->epoch,.stream_serial=o->stream_serial,
            .request_id=o->desired_request,.rev=o->revision,.graph=o->graph_rev,
            .authority_revision=o->desired_revision,.server_cookie=o->desired_cookie};
        o->last_target=target;o->last_committed=false;
        if(!o->effective)o->output_lost=true;
        emit(o,"TargetLost",0);return;
    }
    if(!increment(o,&o->next_id))return;
    o->tx=(struct transaction){.id=o->next_id,.rev=o->revision,.graph=o->graph_rev,
        .from=o->effective,.to=target,.generation=o->generation,.media=o->media,.source=o->source,
        .epoch=o->epoch,.stream_serial=o->stream_serial,.automatic=true,.began=now_ns(o),
        .request_id=o->desired_request,.authority_revision=o->desired_revision,.server_cookie=o->control_cookie};
    o->gate=true;pw_stream_set_active(o->stream,false);
    struct timespec five={.tv_sec=5},zero={0};pw_loop_update_timer(o->loop,o->timer,&five,&zero,false);
    emit(o,"Requested",o->tx.id);fence(o,QUIESCE);
}
void lp_route_snapshot(struct lp_route *o,struct lp_route_snapshot *s){
    check_thread(o);
    *s=(struct lp_route_snapshot){.pending=binding(&o->tx),.committed=binding(&o->active_binding),
        .terminal=binding(&o->last_binding),.revision=o->revision,.graph_revision=o->graph_rev,
        .effective=o->effective,.requested=o->requested_route,
        .publication=o->publication,.event_sequence=o->event_sequence,.event=o->event,.failure=o->failure,
        .lost_route=o->lost_route,.lost_id=o->lost_id,.stale=o->stale,.stream_serial=o->stream_serial,
        .server_cookie=o->control_cookie,.phase=o->tx.phase,.gated=o->gate,.lost=o->output_lost,
        .failed=o->failed,.stopped=o->stopped,.pending_request=o->desired?o->desired_request:0,.cancelled_request=binding(&o->cancelled_desired)};
}
void lp_route_connection_generation(struct lp_route *o,uint64_t generation){check_thread(o);o->connection_generation=generation;}
unsigned lp_route_error_flags(struct lp_route *o){check_thread(o);return (o->have_first_error?1u:0u)|(o->have_server_loss?2u:0u);}
int lp_route_error(struct lp_route *o,unsigned kind,struct lp_core_error *error){
    check_thread(o);
    if(kind==1 && o->have_first_error){*error=o->first_error;return 1;}
    if(kind==2 && o->have_server_loss){*error=o->server_loss;return 1;}
    return 0;
}
unsigned lp_route_endpoints(struct lp_route *o,struct lp_route_endpoint *out,unsigned capacity){
    check_thread(o);unsigned n=0;
    if(!graph_ready(o))return 0;
    for(unsigned i=0;i<ENTRIES && n<capacity;i++){
        struct entry *e=&o->entries[i];if(!e->used || e->kind!=NODE || !e->sink)continue;
        uint32_t outputs[2],inputs[2];if(!mapping(o,e->serial,outputs,inputs))continue;
        out[n]=(struct lp_route_endpoint){.serial=e->serial,.server_cookie=o->control_cookie};
        memcpy(out[n].name,e->name,sizeof e->name);memcpy(out[n].description,e->description,sizeof e->description);n++;
    }return n;
}
