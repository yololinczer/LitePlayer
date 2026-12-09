//! One bounded inspection result and a single-use admission linearization point.
use super::*;
use liteplayer_engine::{CancellationToken, prepared::PreparationAuthority};
use std::sync::{
    Mutex, OnceLock,
    atomic::{AtomicU8, Ordering},
};
pub(crate) const WAITING: u8 = 0;
pub(crate) const ADMITTED: u8 = 1;
pub(crate) const OPENING: u8 = 2;
pub(crate) const CANCELLED: u8 = 3;
pub(crate) struct Inspection {
    pub result: Mutex<Option<Result<(PreparedInspectionCertificate, super::Policy), Error>>>,
    pub completed: OnceLock<PreparedInspectionCertificate>,
    pub permit: AtomicU8,
    pub authority: PreparationAuthority,
    pub revision: u64,
    pub token: CancellationToken,
    pub observer: Option<liteplayer_http::HttpObserver>,
}
impl Inspection {
    pub fn cancel(&self) {
        self.permit.store(CANCELLED, Ordering::Release);
        self.token
            .cancel(liteplayer_engine::CancellationReason::Stop);
    }
    pub fn admit(
        &self,
        cert: PreparedInspectionCertificate,
        a: PreparationAuthority,
    ) -> Result<(), Error> {
        cert.check_authority(a, self.revision)?;
        if self.completed.get() != Some(&cert) {
            return Err(Error::StalePreparation);
        }
        if self.authority != a || self.token.checkpoint().is_err() {
            return Err(Error::StalePreparation);
        }
        self.permit
            .compare_exchange(WAITING, ADMITTED, Ordering::AcqRel, Ordering::Acquire)
            .map_err(|_| Error::StalePreparation)?;
        Ok(())
    }
    pub fn opening(&self) -> Result<(), Error> {
        if self.token.checkpoint().is_err() {
            return Err(Error::PreparedAdmissionCancelled);
        }
        self.permit
            .compare_exchange(ADMITTED, OPENING, Ordering::AcqRel, Ordering::Acquire)
            .map_err(|_| Error::StalePreparation)?;
        Ok(())
    }
}
