//! Immutable output identities and Native facts; there are no Python constructors.
use super::*;
use liteplayer_runtime as pw;
use std::sync::mpsc::{Receiver, TryRecvError};

#[pyclass(frozen, module = "liteplayer_native")]
#[derive(Clone)]
pub struct OutputRouteAuthority(pub(crate) pw::OutputRouteAuthority);
#[pymethods]
impl OutputRouteAuthority {
    #[getter]
    fn transaction_id(&self) -> u64 {
        self.0.id
    }
    #[getter]
    fn route_authority_id(&self) -> u64 {
        self.0.id
    }
    #[getter(from_output)]
    fn get_from_output(&self) -> u64 {
        self.0.from
    }
    #[getter]
    fn to_output(&self) -> u64 {
        self.0.to
    }
    #[getter]
    fn output_route_revision(&self) -> u64 {
        self.0.revision
    }
    #[getter]
    fn device_graph_revision(&self) -> u64 {
        self.0.graph
    }
    #[getter]
    fn playback_generation(&self) -> u64 {
        self.0.generation
    }
    #[getter]
    fn media_timeline_epoch(&self) -> u64 {
        self.0.media
    }
    #[getter]
    fn source_revision(&self) -> u64 {
        self.0.source
    }
    #[getter]
    fn native_output_epoch(&self) -> u64 {
        self.0.epoch
    }
    #[getter]
    fn native_stream_identity(&self) -> u64 {
        self.0.stream_serial
    }
    #[getter]
    fn request_id(&self) -> u64 {
        self.0.request_id
    }
    #[getter]
    fn authority_revision(&self) -> u64 {
        self.0.authority_revision
    }
    #[getter]
    fn server_cookie(&self) -> u64 {
        self.0.server_cookie
    }
}
#[pyclass(frozen, get_all, module = "liteplayer_native")]
#[derive(Clone)]
pub struct OutputRouteSnapshot {
    cancelled_request: Option<OutputRouteAuthority>,
    pending: Option<OutputRouteAuthority>,
    committed: Option<OutputRouteAuthority>,
    terminal: Option<OutputRouteAuthority>,
    revision: u64,
    graph_revision: u64,
    effective: Option<u64>,
    requested: Option<u64>,
    publication: u64,
    event_sequence: u64,
    event: &'static str,
    failure: Option<&'static str>,
    lost_output: Option<u64>,
    lost_transaction_id: Option<u64>,
    stale: u64,
    native_stream_identity: u64,
    server_cookie: u64,
    phase: u64,
    switching: bool,
    lost: bool,
    state: &'static str,
    pending_request: u64,
}
impl From<pw::OutputRouteSnapshot> for OutputRouteSnapshot {
    fn from(s: pw::OutputRouteSnapshot) -> Self {
        Self {
            cancelled_request: (s.cancelled_request.request_id != 0)
                .then_some(OutputRouteAuthority(s.cancelled_request)),
            pending: (s.pending.id != 0).then_some(OutputRouteAuthority(s.pending)),
            committed: (s.committed.id != 0).then_some(OutputRouteAuthority(s.committed)),
            terminal: (s.terminal.id != 0 || s.terminal.request_id != 0)
                .then_some(OutputRouteAuthority(s.terminal)),
            revision: s.revision,
            graph_revision: s.graph_revision,
            effective: (s.effective != 0).then_some(s.effective),
            requested: (s.requested != 0).then_some(s.requested),
            publication: s.publication,
            event_sequence: s.event_sequence,
            event: match s.event {
                1 => "OutputRouteRequested",
                2 => "OutputRoutePrepared",
                3 => "OutputRouteCommitted",
                4 => "OutputRouteRevoked",
                5 => "OutputRouteTargetLost",
                6 => "ActiveOutputLost",
                9 => "OutputRouteStopped",
                10 => "OutputRouteRejected",
                _ => "OutputRouteRejected",
            },
            failure: match s.failure {
                0 => None,
                1 => Some("ContextRevoked"),
                2 => Some("TargetLost"),
                3 => Some("RelevantGraphChanged"),
                4 => Some("TransactionTimeout"),
                5 => Some("GraphTransportLost"),
                6 => Some("GraphInterference"),
                7 => Some("InventoryCapacityExceeded"),
                8 => Some("CounterExhausted"),
                9 => Some("ServerMismatch"),
                _ => Some("ActiveOutputLost"),
            },
            lost_output: (s.lost_route != 0).then_some(s.lost_route),
            lost_transaction_id: (s.lost_id != 0).then_some(s.lost_id),
            stale: s.stale,
            native_stream_identity: s.stream_serial,
            server_cookie: s.server_cookie,
            phase: s.phase,
            switching: s.switching(),
            lost: s.lost != 0,
            state: if s.stopped != 0 {
                "Stopped"
            } else if s.failed != 0 {
                "Failed"
            } else if s.lost != 0 {
                "OutputLost"
            } else if s.switching() {
                "Switching"
            } else if s.effective != 0 {
                "Stable"
            } else {
                "Unrouted"
            },
            pending_request: s.pending_request,
        }
    }
}
#[pyclass(frozen, module = "liteplayer_native")]
#[derive(Clone)]
pub struct OutputEndpoint(pw::OutputEndpoint);
#[pymethods]
impl OutputEndpoint {
    #[getter]
    fn serial(&self) -> u64 {
        self.0.serial
    }
    #[getter]
    fn server_cookie(&self) -> u64 {
        self.0.server_cookie
    }
    #[getter]
    fn name(&self) -> &str {
        &self.0.name
    }
    #[getter]
    fn description(&self) -> &str {
        &self.0.description
    }
}
#[pyclass(frozen, module = "liteplayer_native")]
pub struct OutputInventoryReceipt(Mutex<Receiver<Result<Vec<pw::OutputEndpoint>, RuntimeError>>>);
#[pymethods]
impl OutputInventoryReceipt {
    fn poll(&self) -> PyResult<Option<Vec<OutputEndpoint>>> {
        match self
            .0
            .lock()
            .map_err(|_| PyRuntimeError::new_err("NativeControlFailed"))?
            .try_recv()
        {
            Ok(Ok(entries)) => Ok(Some(entries.into_iter().map(OutputEndpoint).collect())),
            Ok(Err(e)) => Err(PyRuntimeError::new_err(error_code(e))),
            Err(TryRecvError::Empty | TryRecvError::Disconnected) => Ok(None),
        }
    }
}
impl NativePlayer {
    pub(super) fn output_routes(&self) -> PyResult<OutputInventoryReceipt> {
        let (reply, receiver) = std::sync::mpsc::sync_channel(1);
        let _receipt = self
            .handle
            .try_command(RuntimeCommand::OutputInventory { reply })
            .map_err(|e| PyRuntimeError::new_err(error_code(e)))?;
        Ok(OutputInventoryReceipt(Mutex::new(receiver)))
    }
    pub(super) fn request_output_route(&self, endpoint: &OutputEndpoint) -> CommandReceipt {
        self.submit(RuntimeCommand::RequestOutputRoute {
            serial: endpoint.0.serial,
            server_cookie: endpoint.0.server_cookie,
        })
    }
    pub(super) fn revoke_output_route(&self, authority: &OutputRouteAuthority) -> CommandReceipt {
        self.submit(RuntimeCommand::RevokeOutputRoute {
            authority: authority.0,
        })
    }
}
