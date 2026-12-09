//! Read-only diagnostics survive native context destruction. No graph authority.
use crate::{OutputError, OutputRouteAuthority};
use std::sync::{Arc, OnceLock};

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CoreErrorFact {
    pub monotonic_ns: u64,
    pub wall_ns: u64,
    pub core_connection: u64,
    pub server_cookie: u64,
    pub connection_generation: u64,
    /// 1 = audio core; 2 = graph-control core. Both run on the existing owner.
    pub callback_source: u64,
    pub object_id: u64,
    pub sequence: i64,
    pub res: i64,
    pub stream_state: i64,
    pub generation: u64,
    pub media: u64,
    pub source: u64,
    pub epoch: u64,
    pub stream_serial: u64,
    pub effective: u64,
    pub requested: u64,
    pub pending: OutputRouteAuthority,
    pub committed: OutputRouteAuthority,
    pub message: [u8; 256],
    pub stream_error: [u8; 256],
    pub message_truncated: u64,
    pub stream_error_truncated: u64,
}
const _: () = assert!(std::mem::size_of::<CoreErrorFact>() == 872);

#[derive(Default)]
struct CoreErrors {
    first: OnceLock<CoreErrorFact>,
    server_loss: OnceLock<CoreErrorFact>,
}

/// Callers can read immutable facts; only the Native dispatch owner can publish.
#[derive(Clone, Default)]
pub struct CoreErrorObserver(Arc<CoreErrors>);
impl CoreErrorObserver {
    pub(crate) fn has_first(&self) -> bool {
        self.0.first.get().is_some()
    }
    pub(crate) fn has_loss(&self) -> bool {
        self.0.server_loss.get().is_some()
    }
    pub fn first_error(&self) -> Option<CoreErrorFact> {
        self.0.first.get().copied()
    }
    pub fn server_loss(&self) -> Option<CoreErrorFact> {
        self.0.server_loss.get().copied()
    }
    pub fn server_loss_error(&self) -> Option<OutputError> {
        self.0
            .server_loss
            .get()
            .map(|e| OutputError::PipeWireServerLost {
                server_cookie: e.server_cookie,
                connection_generation: e.connection_generation,
            })
    }
    pub(crate) fn capture_first(&self, e: CoreErrorFact) {
        let _ = self.0.first.set(e);
    }
    pub(crate) fn capture_loss(&self, e: CoreErrorFact) {
        if e.object_id == 0 && e.res == -32 {
            let _ = self.0.server_loss.set(e);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fact(id: u64, res: i64, seq: i64) -> CoreErrorFact {
        CoreErrorFact {
            monotonic_ns: 123,
            wall_ns: 456,
            core_connection: 789,
            server_cookie: 42,
            connection_generation: 9,
            callback_source: 2,
            object_id: id,
            sequence: seq,
            res,
            stream_state: 3,
            generation: 1,
            media: 2,
            source: 3,
            epoch: 4,
            stream_serial: 5,
            effective: 6,
            requested: 7,
            pending: OutputRouteAuthority::default(),
            committed: OutputRouteAuthority::default(),
            message: [0; 256],
            stream_error: [0; 256],
            message_truncated: 0,
            stream_error_truncated: 0,
        }
    }
    #[test]
    fn object_epipe_and_core_enoent_never_prove_server_loss() {
        let observer = CoreErrorObserver::default();
        observer.capture_loss(fact(77, -32, 1));
        observer.capture_loss(fact(0, -2, 2));
        assert!(observer.server_loss_error().is_none());
    }
    #[test]
    fn first_object_error_and_later_transport_loss_are_independent_sticky_facts() {
        let observer = CoreErrorObserver::default();
        let first = fact(77, -2, 11);
        let loss = fact(0, -32, 22);
        observer.capture_first(first);
        observer.capture_first(loss);
        observer.capture_loss(loss);
        observer.capture_loss(fact(0, -32, 99));
        assert_eq!(observer.first_error(), Some(first));
        assert_eq!(observer.server_loss(), Some(loss));
        assert_eq!(
            observer.server_loss_error(),
            Some(OutputError::PipeWireServerLost {
                server_cookie: 42,
                connection_generation: 9,
            })
        );
        let retained = observer.clone();
        drop(observer);
        assert_eq!(retained.server_loss(), Some(loss));
    }
}
