//! Prepared-only bounded entity attestation; not used by normal Open.
use crate::{HttpFailure, HttpFailureKind};
use reqwest::header::{HeaderName, HeaderValue, LAST_MODIFIED};
use std::sync::{Arc, Mutex};
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct PreparedEntityCertificate {
    pub(crate) validator: [u8; 512],
    pub(crate) validator_len: u16,
    pub(crate) kind: u8,
    pub(crate) length: u64,
}
impl std::fmt::Debug for PreparedEntityCertificate {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("PreparedEntityCertificate { REDACTED }")
    }
}
#[derive(Clone, Default)]
pub(crate) struct Slot(Arc<Mutex<Option<PreparedEntityCertificate>>>);
impl Slot {
    pub(crate) fn get(&self) -> Option<PreparedEntityCertificate> {
        *self.0.lock().unwrap_or_else(|p| p.into_inner())
    }
    pub(crate) fn publish(
        &self,
        validator: Option<&(HeaderName, HeaderValue)>,
        length: Option<u64>,
    ) -> Result<(), HttpFailure> {
        let fail = || HttpFailure::new(HttpFailureKind::RecoveryIdentityUnavailable);
        let (name, value) = validator.ok_or_else(fail)?;
        let bytes = value.as_bytes();
        if bytes.is_empty() || bytes.len() > 512 {
            return Err(fail());
        }
        let mut certificate = PreparedEntityCertificate {
            validator: [0; 512],
            validator_len: bytes.len() as u16,
            kind: u8::from(*name == LAST_MODIFIED),
            length: length.ok_or_else(fail)?,
        };
        certificate.validator[..bytes.len()].copy_from_slice(bytes);
        let mut slot = self.0.lock().unwrap_or_else(|p| p.into_inner());
        if slot.is_some_and(|old| old != certificate) {
            return Err(HttpFailure::new(HttpFailureKind::ResourceChanged));
        }
        *slot = Some(certificate);
        Ok(())
    }
}
