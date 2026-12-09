//! Diagnostic values have no constructor and cannot authorize a route.
use super::*;

#[pyclass(frozen, get_all, module = "liteplayer_native")]
#[derive(Clone)]
pub struct PipeWireCoreError {
    monotonic_timestamp_ns: u64,
    wall_timestamp_ns: u64,
    core_connection_identity: u64,
    server_cookie: u64,
    connection_generation: u64,
    error_callback_source: &'static str,
    domain: &'static str,
    object_id: u64,
    sequence: i64,
    res: i64,
    stream_state: i64,
    playback_generation: u64,
    media_timeline_epoch: u64,
    source_revision: u64,
    native_output_epoch: u64,
    native_stream_identity: u64,
    effective_route: Option<u64>,
    requested_route: Option<u64>,
    pending: Option<route::OutputRouteAuthority>,
    committed: Option<route::OutputRouteAuthority>,
    message: String,
    stream_error: String,
    message_truncated: bool,
    stream_error_truncated: bool,
}
impl From<liteplayer_runtime::CoreErrorFact> for PipeWireCoreError {
    fn from(e: liteplayer_runtime::CoreErrorFact) -> Self {
        fn text(bytes: &[u8]) -> String {
            String::from_utf8_lossy(
                &bytes[..bytes.iter().position(|b| *b == 0).unwrap_or(bytes.len())],
            )
            .into_owned()
        }
        Self {
            monotonic_timestamp_ns: e.monotonic_ns,
            wall_timestamp_ns: e.wall_ns,
            core_connection_identity: e.core_connection,
            server_cookie: e.server_cookie,
            connection_generation: e.connection_generation,
            error_callback_source: if e.callback_source == 1 {
                "AUDIO_CORE"
            } else {
                "GRAPH_CONTROL_CORE"
            },
            domain: if e.object_id == 0 && e.res == -32 {
                "CORE_TRANSPORT_ERROR"
            } else if e.callback_source == 1 {
                "OBJECT_ERROR"
            } else {
                "GRAPH_CONTROL_ERROR"
            },
            object_id: e.object_id,
            sequence: e.sequence,
            res: e.res,
            stream_state: e.stream_state,
            playback_generation: e.generation,
            media_timeline_epoch: e.media,
            source_revision: e.source,
            native_output_epoch: e.epoch,
            native_stream_identity: e.stream_serial,
            effective_route: (e.effective != 0).then_some(e.effective),
            requested_route: (e.requested != 0).then_some(e.requested),
            pending: (e.pending.id != 0).then_some(route::OutputRouteAuthority(e.pending)),
            committed: (e.committed.id != 0).then_some(route::OutputRouteAuthority(e.committed)),
            message: text(&e.message),
            stream_error: text(&e.stream_error),
            message_truncated: e.message_truncated != 0,
            stream_error_truncated: e.stream_error_truncated != 0,
        }
    }
}
