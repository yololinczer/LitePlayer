use crate::{HttpFailure, HttpFailureKind};
use reqwest::{
    Url,
    header::{HeaderMap, HeaderName, HeaderValue},
};
use std::fmt;

pub const BUFFER_CAPACITY: usize = 64 * 1024;
pub const STARTUP_BYTES: usize = 4 * 1024;
pub(crate) const HEADER_LIMIT: usize = 16 * 1024;
/// Validated request. Debug deliberately omits URL, headers and trust material.
#[derive(Clone)]
pub struct HttpSourceRequest {
    pub(crate) session: Option<crate::session::SessionPolicy>,
    pub(crate) prepared: Option<crate::prepared::Slot>,
    pub(crate) url: Url,
    pub(crate) headers: HeaderMap,
    pub(crate) ca: Option<Vec<u8>>,
    pub(crate) capacity: usize,
    pub(crate) startup: usize,
    pub(crate) recovery_policy: crate::recovery::Policy,
    pub(crate) observer: crate::HttpObserver,
    pub(crate) wake: Option<std::sync::Arc<dyn Fn() + Send + Sync>>,
}
impl fmt::Debug for HttpSourceRequest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("HttpSourceRequest { credentials/URL: REDACTED }")
    }
}
impl HttpSourceRequest {
    pub fn new(url: &str) -> Result<Self, HttpFailure> {
        if url.len() > HEADER_LIMIT {
            return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
        }
        let url = validate_url(
            Url::parse(url).map_err(|_| HttpFailure::new(HttpFailureKind::InvalidRequest))?,
        )?;
        Ok(Self {
            session: None,
            prepared: None,
            url,
            headers: HeaderMap::new(),
            ca: None,
            capacity: BUFFER_CAPACITY,
            startup: STARTUP_BYTES,
            recovery_policy: Default::default(),
            observer: crate::HttpObserver::default(),
            wake: None,
        })
    }
    /// Coalescible native-control wake. Never called by an audio callback.
    pub fn with_flow_wake(mut self, wake: impl Fn() + Send + Sync + 'static) -> Self {
        self.wake = Some(std::sync::Arc::new(wake));
        self
    }
    #[cfg(any(test, feature = "diagnostics"))]
    pub fn diagnostic_recovery_policy(mut self, attempts: u8, step_ms: u64) -> Self {
        assert!((1..=4).contains(&attempts) && step_ms <= 500);
        self.recovery_policy = crate::recovery::Policy { attempts, step_ms };
        self
    }
    /// Prepared-only payload/cardinality caps; no extra work on normal Open.
    pub fn prepared_resources_bounded(&self) -> bool {
        self.url.as_str().len() <= 2048
            && self.headers.len() <= 8
            && self
                .headers
                .iter()
                .try_fold(0usize, |n, (k, v)| {
                    n.checked_add(k.as_str().len())?
                        .checked_add(v.as_bytes().len())
                })
                .is_some_and(|n| n <= 4096)
            && self.ca.as_ref().is_none_or(|c| c.len() <= 16384)
            && self.capacity == BUFFER_CAPACITY
    }
    pub fn observer(&self) -> crate::HttpObserver {
        self.observer.clone()
    }
    pub fn with_headers(mut self, headers: &[(String, String)]) -> Result<Self, HttpFailure> {
        if headers.len() > 64
            || headers
                .iter()
                .map(|(k, v)| k.len() + v.len())
                .sum::<usize>()
                > HEADER_LIMIT
        {
            return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
        }
        for (k, v) in headers {
            let name = HeaderName::from_bytes(k.as_bytes())
                .map_err(|_| HttpFailure::new(HttpFailureKind::InvalidRequest))?;
            // Transport framing/identity/conditional semantics have one owner.
            if matches!(
                name.as_str(),
                "host"
                    | "range"
                    | "if-range"
                    | "content-length"
                    | "transfer-encoding"
                    | "accept-encoding"
                    | "connection"
                    | "proxy-authorization"
            ) {
                return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
            }
            let mut value = HeaderValue::from_str(v)
                .map_err(|_| HttpFailure::new(HttpFailureKind::InvalidRequest))?;
            value.set_sensitive(true);
            self.headers.insert(name, value);
        }
        if self.headers.len() > 64
            || self
                .headers
                .iter()
                .map(|(k, v)| k.as_str().len() + v.as_bytes().len())
                .sum::<usize>()
                > HEADER_LIMIT
        {
            return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
        }
        Ok(self)
    }
    /// Add a trusted CA, preserving certificate AND hostname validation.
    pub fn with_trusted_ca_pem(mut self, pem: Vec<u8>) -> Result<Self, HttpFailure> {
        if pem.len() > 128 * 1024 {
            return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
        }
        reqwest::Certificate::from_pem(&pem)
            .map_err(|_| HttpFailure::new(HttpFailureKind::InvalidRequest))?;
        // Do not retain caller-controlled spare capacity past admission.
        self.ca = Some(pem.into_boxed_slice().into_vec());
        Ok(self)
    }
    #[cfg(any(test, feature = "diagnostics"))]
    pub fn diagnostic_capacity(mut self, capacity: usize) -> Result<Self, HttpFailure> {
        if !(64 * 1024..=1024 * 1024).contains(&capacity) || !capacity.is_power_of_two() {
            return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
        }
        self.capacity = capacity;
        Ok(self)
    }
    #[cfg(any(test, feature = "diagnostics"))]
    pub fn diagnostic_prebuffer(mut self, bytes: usize) -> Result<Self, HttpFailure> {
        if bytes > 16 * 1024 {
            return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
        }
        self.startup = bytes;
        Ok(self)
    }
}
pub(crate) fn validate_url(mut url: Url) -> Result<Url, HttpFailure> {
    if !matches!(url.scheme(), "http" | "https")
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.as_str().len() > HEADER_LIMIT
    {
        return Err(HttpFailure::new(HttpFailureKind::InvalidRequest));
    }
    url.set_fragment(None);
    Ok(url)
}
