//! Finite native output, independent of engine, decoding and Python.
//! Acceptance and terminal drain never advance an OutputFrameClock.
#![deny(unsafe_code)]
#![deny(unsafe_op_in_unsafe_fn)]
#![deny(clippy::undocumented_unsafe_blocks)]
mod backend;
mod config;
mod error;
#[allow(unsafe_code)]
mod ffi;
mod gain;
mod route;
mod runtime;
mod server_loss;
pub use route::{OutputEndpoint, OutputRouteAuthority, OutputRouteSnapshot};
pub use server_loss::{CoreErrorFact, CoreErrorObserver};
mod stats;
mod timing;
pub use backend::PipeWireOutput;
pub use config::{BatchSpec, OutputConfig};
pub use error::OutputError;
pub use runtime::PipeWireRuntime;
pub use stats::{
    BackendState, BatchResult, OutputStats, TerminalBatch, TerminalDrain, TerminalState,
};
pub use timing::{
    NativeOutputEpoch, NativeTimingSnapshot, NativeTimingState, TimingDiagnosticError,
    TimingObservation, TimingObservationGuard,
};

/// Optional measurement only; absent from default builds and the callback policy.
#[cfg(feature = "diagnostics")]
pub mod diagnostics {
    pub use crate::ffi::accepted_trace::{
        AcceptedSpan, AcceptedTrace, accepted_handoffs, begin_accepted_trace, take_accepted_trace,
    };
    pub use crate::ffi::diagnostics::{
        Snapshot, callback_active, expect_pattern, expect_sequence, input_ready,
        malloc_info_diagnostic, memory, resource_observer, resource_phase, resource_phases,
        resource_trace, snapshot, source_counts, thread_cpu_ns, trim_diagnostic,
    };
}
