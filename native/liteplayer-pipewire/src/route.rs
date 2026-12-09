//! Immutable copies of owner-thread route facts. None is a device preference.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct OutputRouteAuthority {
    pub id: u64,
    pub revision: u64,
    pub graph: u64,
    pub from: u64,
    pub to: u64,
    pub generation: u64,
    pub media: u64,
    pub source: u64,
    pub epoch: u64,
    pub stream_serial: u64,
    pub request_id: u64,
    pub authority_revision: u64,
    pub server_cookie: u64,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct OutputRouteSnapshot {
    pub pending: OutputRouteAuthority,
    pub committed: OutputRouteAuthority,
    pub terminal: OutputRouteAuthority,
    pub revision: u64,
    pub graph_revision: u64,
    pub effective: u64,
    pub requested: u64,
    pub publication: u64,
    pub event_sequence: u64,
    pub event: u64,
    pub failure: u64,
    pub lost_route: u64,
    pub lost_id: u64,
    pub stale: u64,
    pub stream_serial: u64,
    pub server_cookie: u64,
    pub phase: u64,
    pub gated: u64,
    pub lost: u64,
    pub failed: u64,
    pub stopped: u64,
    pub pending_request: u64,
    pub cancelled_request: OutputRouteAuthority,
}
impl OutputRouteSnapshot {
    pub fn switching(self) -> bool {
        self.pending.id != 0 || self.pending_request != 0
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OutputEndpoint {
    pub serial: u64,
    pub server_cookie: u64,
    pub name: String,
    pub description: String,
}
