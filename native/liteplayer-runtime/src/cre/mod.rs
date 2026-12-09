//! Prepared CRE and shared bounded scalar metadata inspection. Ordinary Open
//! uses no prepared admission authority.
//!
//! A validated pinned runtime profile and a retained inspection owner are both
//! required before a candidate ring or native input may be constructed.
//! The hybrid envelope is not a total-memory or RSS guarantee.
#![forbid(unsafe_code)]
mod admission;
mod digest;
mod inspector;
mod profile;
pub use profile::build_fingerprint;
mod policy;
pub(crate) use admission::Inspection;
pub(crate) use policy::{Charge, Policy};
mod owner;
pub(crate) use owner::{Opened, Owner};
mod local;
mod model;
mod remote;
pub use local::LocalInspectedSource;
pub use remote::RemoteInspectedSource;
mod replay;
pub use inspector::{InspectedSource, PreparedInspectionCertificate, inspect};
pub use liteplayer_engine::prepared::PreparationError as Error;
pub use model::{HardEstimate, Layout, estimate};
pub use replay::MetadataReplay;
pub const MODEL_REVISION: u64 = 2;
pub(crate) use inspector::playback_lead;
pub const IMAGE_LIMIT: usize = 2 * 1024 * 1024;
pub const ATOM_LIMIT: usize = 64;
pub const DEPTH_LIMIT: usize = 8;
pub const REPLAY_LIMIT: usize = 8;
pub const SCRATCH_LIMIT: usize = 16 * 1024;

/// No caller-provided numeric allowance or environment override. A sidecar must
/// match the compiled reviewed policy, current binary, libraries and platform.
pub(crate) fn require_certified_admission() -> Result<Policy, Error> {
    policy::validate()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn absent_certificate_fails_closed_repeatedly() {
        for _ in 0..10_000 {
            assert_eq!(
                require_certified_admission(),
                Err(Error::PreparedRuntimeProfileUncertified)
            );
        }
    }
}

#[cfg(test)]
mod model_tests;

#[cfg(test)]
mod inspector_tests;
