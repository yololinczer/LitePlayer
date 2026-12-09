/* Owner-thread ABI. Values are copies; no pointers cross the safe public API. */
#ifndef LP_OUTPUT_ROUTE_H
#define LP_OUTPUT_ROUTE_H
#include <pipewire/pipewire.h>
struct lp_route;
struct lp_route_authority {
    uint64_t id, revision, graph, from, to, generation, media, source, epoch,
             stream_serial, request_id, authority_revision, server_cookie;
};
/* Bounded diagnostic copies only. Never a route authorization capability. */
struct lp_core_error {
    uint64_t monotonic_ns,wall_ns,core_connection,server_cookie,connection_generation,callback_source,object_id;
    int64_t sequence,res,stream_state;
    uint64_t generation,media,source,epoch,stream_serial,effective,requested;
    struct lp_route_authority pending,committed;
    char message[256],stream_error[256];
    uint64_t message_truncated,stream_error_truncated;
};
struct lp_route_snapshot {
    struct lp_route_authority pending, committed, terminal;
    uint64_t revision, graph_revision, effective, requested, publication,
             event_sequence, event, failure, lost_route, lost_id, stale, stream_serial,
             server_cookie, phase, gated, lost, failed, stopped, pending_request;
    struct lp_route_authority cancelled_request;
};
struct lp_route_endpoint {
    uint64_t serial, server_cookie;
    char name[256], description[256];
};
struct lp_route *lp_route_new(struct pw_context *, struct pw_core *, struct pw_loop *);
void lp_route_destroy(struct lp_route *);
void lp_route_properties(struct pw_properties *, uint64_t);
void lp_route_attach(struct lp_route *, struct pw_stream *, uint64_t);
void lp_route_detach(struct lp_route *);
void lp_route_bind(struct lp_route *, uint64_t, uint64_t, uint64_t);
void lp_route_progress(struct lp_route *);
int lp_route_active(struct lp_route *, bool);
int lp_route_request(struct lp_route *, uint64_t, uint64_t, uint64_t);
int lp_route_revoke(struct lp_route *, const struct lp_route_authority *);
void lp_route_snapshot(struct lp_route *, struct lp_route_snapshot *);
unsigned lp_route_endpoints(struct lp_route *, struct lp_route_endpoint *, unsigned);
void lp_route_connection_generation(struct lp_route *, uint64_t);
unsigned lp_route_error_flags(struct lp_route *);
int lp_route_error(struct lp_route *, unsigned, struct lp_core_error *);
#endif
