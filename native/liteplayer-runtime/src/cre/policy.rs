//! Runtime-policy capability; only validated manifests may issue this value.
use super::{Error, PreparedInspectionCertificate};
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Policy {
    pub revision: u64,
    pub budget_revision: u64,
    pub allowance: u64,
    pub budget: u64,
}
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Charge {
    pub hard: u64,
    pub opaque: u64,
    pub predicted: u64,
    pub budget: u64,
}
impl Policy {
    /// Numeric proposal only; never a runtime certificate. Control and the
    /// inspector use the same revisions, avoiding a stale pre-admission copy.
    pub(crate) const fn proposed() -> Self {
        Self {
            revision: REVISION,
            budget_revision: 2,
            allowance: OPAQUE,
            budget: BUDGET,
        }
    }
    pub fn charge(
        self,
        cert: PreparedInspectionCertificate,
        remote: bool,
    ) -> Result<Charge, Error> {
        let m = cert.hard_estimate();
        // 32 ingress commands + inspector + current/retiring authority. Source
        // bounds are enforced before Prepare enqueue; ordinary Open is separate.
        let allocation = |n: u64| -> Result<u64, Error> {
            n.checked_add(4239)
                .map(|n| n / 4096 * 4096)
                .ok_or(Error::PreparedResourceBudgetExceeded)
        };
        let request = allocation(2048)?
            .checked_add(allocation(16384)?)
            .and_then(|n| n.checked_add(8 * 8192 + 4096))
            .ok_or(Error::PreparedResourceBudgetExceeded)?;
        let project = request
            .checked_mul(34)
            .and_then(|n| n.checked_add(69632 + 16 * 4096))
            .ok_or(Error::PreparedResourceBudgetExceeded)?;
        // Model v2 explicitly charges the local byte owner. No hidden use of
        // opaque allowance or budget headroom: payload allocator rounding,
        // 128 KiB worker stack (including 16 KiB read scratch), and 96 KiB for
        // shared state/closure/thread/TLS/guard categories. Active A is separate.
        let transport = if remote {
            69632
        } else {
            allocation(liteplayer_ffmpeg::LOCAL_BYTE_CAPACITY as u64)?
                + liteplayer_ffmpeg::LOCAL_IO_STACK as u64
                + 96 * 1024
        };
        let packet = 2 * allocation(1048576 + 64)?;
        let streaming = m
            .mov_retained
            .checked_add(m.swr_peak)
            .and_then(|n| n.checked_add(m.pcm_peak))
            .and_then(|n| n.checked_add(packet))
            .ok_or(Error::PreparedResourceBudgetExceeded)?;
        let native = m
            .mov_peak
            .checked_add(73728)
            .ok_or(Error::PreparedResourceBudgetExceeded)?
            .max(streaming);
        let preparing = native
            .checked_add(m.replay_design_retained)
            .and_then(|n| n.checked_add(project))
            .and_then(|n| n.checked_add(transport))
            .ok_or(Error::PreparedResourceBudgetExceeded)?;
        let inspecting = m
            .inspector_design_peak
            .checked_add(project)
            .and_then(|n| n.checked_add(transport))
            .ok_or(Error::PreparedResourceBudgetExceeded)?;
        let hard = preparing.max(inspecting);
        let predicted = hard
            .checked_add(self.allowance)
            .ok_or(Error::PreparedResourceBudgetExceeded)?;
        Ok(Charge {
            hard,
            opaque: self.allowance,
            predicted,
            budget: self.budget,
        })
    }
}
// Remains unissued until a current-build reviewed profile is installed. These
// proposed values are NOT an allowance certificate by their presence in code.
const REVISION: u64 = 2;
const OPAQUE: u64 = 5 * 1024 * 1024;
const BUDGET: u64 = 16 * 1024 * 1024;
pub(crate) fn validate() -> Result<Policy, Error> {
    super::profile::allocator_environment()?;
    let identity = super::profile::current()?;
    let manifest = super::profile::manifest()?;
    let mut seen = [false; 9];
    let expected = [
        ("status", "issued".to_owned()),
        ("revision", REVISION.to_string()),
        ("model_revision", super::MODEL_REVISION.to_string()),
        ("build", super::profile::build_fingerprint().to_owned()),
        ("binary", identity.binary.clone()),
        ("libraries", identity.libraries.clone()),
        ("platform", identity.platform.clone()),
        ("opaque", OPAQUE.to_string()),
        ("budget", BUDGET.to_string()),
    ];
    for line in manifest.lines() {
        let (key, value) = line
            .split_once('=')
            .ok_or(Error::PreparedRuntimeProfileUncertified)?;
        let index = expected
            .iter()
            .position(|(k, _)| *k == key)
            .ok_or(Error::PreparedRuntimeProfileUncertified)?;
        if seen[index] || value != expected[index].1 {
            return Err(Error::PreparedRuntimeProfileUncertified);
        }
        seen[index] = true;
    }
    if seen.iter().any(|s| !*s) {
        return Err(Error::PreparedRuntimeProfileUncertified);
    }
    Ok(Policy::proposed())
}
