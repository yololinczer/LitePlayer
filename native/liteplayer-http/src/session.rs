//! Additive ordinary-session admission. This is never a Prepared certificate.
use crate::{HttpFailure, HttpFailureKind, HttpSourceRequest};
use reqwest::header::{HeaderMap, HeaderValue};
use std::{
    net::IpAddr,
    sync::{Arc, Mutex},
};
use tokio::sync::watch;

/// A grant for one explicit opt-in. Revocation also interrupts active transfers.
#[derive(Clone, Debug)]
pub struct NetworkPermission(Arc<watch::Sender<bool>>);

impl Default for NetworkPermission {
    fn default() -> Self {
        Self(Arc::new(watch::channel(false).0))
    }
}

impl NetworkPermission {
    pub fn revoke(&self) {
        self.0.send_replace(true);
    }
    pub fn allowed(&self) -> bool {
        !*self.0.borrow()
    }
    pub(crate) async fn revoked(&self) {
        let _ = self.0.subscribe().wait_for(|revoked| *revoked).await;
    }
}

/// Each start captures a fresh grant. Revoking cannot resurrect an in-flight request.
#[derive(Clone, Debug, Default)]
pub struct NetworkSlot(Arc<Mutex<Option<NetworkPermission>>>);

impl NetworkSlot {
    pub fn set(&self, grant: Option<NetworkPermission>) {
        let mut current = self.0.lock().unwrap();
        if let Some(previous) = &*current
            && grant
                .as_ref()
                .is_none_or(|next| !Arc::ptr_eq(&previous.0, &next.0))
        {
            previous.revoke();
        }
        *current = grant;
    }

    fn current(&self) -> Option<NetworkPermission> {
        self.0
            .lock()
            .unwrap()
            .clone()
            .filter(NetworkPermission::allowed)
    }

    /// The live grant, if the provider is still enabled and online. A caller
    /// that starts its own network work (a resolver refresh) uses this; the
    /// grant stays revocable through the slot.
    pub fn permission(&self) -> Option<NetworkPermission> {
        self.current()
    }

    pub fn same(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.0, &other.0)
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RemoteAccessPolicy {
    /// Resolver-authorized public HTTPS origin. IP literals must be public;
    /// domain/DNS authorization belongs to the trusted resolver port.
    TrustedHttpsOrigin,
    /// Public Archive.org file with redirects limited to Archive.org hosts.
    InternetArchive,
    /// Explicit owned loopback origin; no implicit desktop/network fallback.
    OwnedLoopback,
}
#[derive(Clone, PartialEq, Eq)]
pub struct RemoteEntityEvidence {
    pub strong_etag: String,
    pub length: u64,
}
impl std::fmt::Debug for RemoteEntityEvidence {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("RemoteEntityEvidence { validator: REDACTED }")
    }
}
#[derive(Clone)]
pub(crate) struct SessionPolicy {
    pub evidence: Option<RemoteEntityEvidence>,
    pub refresh_headers: Option<HeaderMap>,
    pub access: RemoteAccessPolicy,
    pub permission: Option<NetworkPermission>,
}
/// Resolved, already authorized representation request; no provider or queue
/// decisions can be performed by the HTTP worker. Credentials are owned/redacted.
#[derive(Clone, Debug)]
pub struct AuthorizedRemoteRequest {
    request: HttpSourceRequest,
    slot: Option<NetworkSlot>,
}
fn invalid() -> HttpFailure {
    HttpFailure::new(HttpFailureKind::InvalidRequest)
}
pub(crate) fn public_address(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v) => {
            let [a, b, c, _] = v.octets();
            !(v.is_private()
                || v.is_link_local()
                || v.is_documentation()
                || a == 0
                || a == 127
                || a >= 224
                || (a == 100 && (64..=127).contains(&b))
                || (a == 198 && matches!(b, 18 | 19))
                || (a == 192 && b == 0 && c == 0))
        }
        IpAddr::V6(v) => {
            let s = v.segments();
            // Global-unicast allocation, excluding documentation and transition ranges.
            s[0] & 0xe000 == 0x2000
                && s[0] != 0x2002
                && !(s[0] == 0x2001 && (s[1] <= 0x01ff || s[1] == 0x0db8))
                && s[0] != 0x3fff
        }
    }
}

pub(crate) fn allowed(url: &reqwest::Url, policy: &RemoteAccessPolicy) -> bool {
    let host = url.host_str().unwrap_or("").trim_matches(['[', ']']);
    let ip = host.parse::<IpAddr>().ok();
    match policy {
        RemoteAccessPolicy::InternetArchive => {
            url.scheme() == "https" && url.port_or_known_default() == Some(443)
                && (host == "archive.org" || host.ends_with(".archive.org"))
        }
        RemoteAccessPolicy::OwnedLoopback => ip.is_some_and(|v| v.is_loopback()),
        RemoteAccessPolicy::TrustedHttpsOrigin => {
            url.scheme() == "https"
                && ip.map_or_else(
                    || host.contains('.') && !host.trim_end_matches('.').ends_with(".local"),
                    public_address,
                )
        }
    }
}

pub(crate) fn redirect_allowed(source: &reqwest::Url, target: &reqwest::Url, policy: &RemoteAccessPolicy) -> bool {
    allowed(target, policy)
        && (source.origin() == target.origin() || *policy == RemoteAccessPolicy::InternetArchive)
}

impl AuthorizedRemoteRequest {
    pub fn new(
        mut request: HttpSourceRequest,
        access: RemoteAccessPolicy,
    ) -> Result<Self, HttpFailure> {
        if !request.prepared_resources_bounded() || !allowed(&request.url, &access) {
            return Err(invalid());
        }
        request.session = Some(SessionPolicy {
            evidence: None,
            refresh_headers: None,
            access,
            permission: None,
        });
        request.observer = crate::HttpObserver::default();
        // The session installs its own bounded control wake; resolver results
        // carry data rather than caller callbacks/retained closure resources.
        request.wake = None;
        Ok(Self {
            request,
            slot: None,
        })
    }
    pub fn with_permission(mut self, permission: NetworkPermission) -> Result<Self, HttpFailure> {
        if !permission.allowed() {
            return Err(HttpFailure::new(HttpFailureKind::Cancelled));
        }
        self.slot = None;
        self.request.session.as_mut().unwrap().permission = Some(permission);
        Ok(self)
    }

    pub fn with_slot(mut self, slot: NetworkSlot) -> Self {
        self.request.session.as_mut().unwrap().permission = None;
        self.slot = Some(slot);
        self
    }

    pub fn bookmark(&self) -> Option<(&str, &NetworkSlot)> {
        let session = self.request.session.as_ref()?;
        let url = &self.request.url;
        (session.access == RemoteAccessPolicy::TrustedHttpsOrigin
            && self.request.headers.is_empty()
            && self.request.ca.is_none()
            && session.refresh_headers.is_none()
            && session.evidence.is_none()
            && url.query().is_none()
            && url.fragment().is_none())
        .then_some((url.as_str(), self.slot.as_ref()?))
    }

    pub fn permitted(&self) -> bool {
        if let Some(slot) = &self.slot {
            return slot.current().is_some();
        }
        self.request
            .session
            .as_ref()
            .and_then(|session| session.permission.as_ref())
            .is_none_or(NetworkPermission::allowed)
    }
    pub fn with_entity(mut self, evidence: RemoteEntityEvidence) -> Result<Self, HttpFailure> {
        let value = HeaderValue::from_str(&evidence.strong_etag).map_err(|_| invalid())?;
        if !super::worker::strong_etag(&value)
            || evidence.strong_etag.len() > 512
            || evidence.length == 0
            || evidence.length > i64::MAX as u64
        {
            return Err(invalid());
        }
        let evidence = RemoteEntityEvidence {
            strong_etag: evidence.strong_etag.into_boxed_str().into_string(),
            length: evidence.length,
        };
        self.request.session.as_mut().unwrap().evidence = Some(evidence);
        Ok(self)
    }
    /// One preauthorized credential renewal for the exact same resource URL.
    /// ETag equality at another URL is insufficient: reject it before enqueue.
    pub fn with_refresh(mut self, candidate: HttpSourceRequest) -> Result<Self, HttpFailure> {
        if candidate.url != self.request.url || candidate.ca != self.request.ca {
            return Err(HttpFailure::new(HttpFailureKind::ResourceChanged));
        }
        if !candidate.prepared_resources_bounded() {
            return Err(invalid());
        }
        self.request.session.as_mut().unwrap().refresh_headers = Some(candidate.headers);
        Ok(self)
    }
    /// Owned request payload charged before session command enqueue.
    pub fn resource_bytes(&self) -> usize {
        let headers = |h: &reqwest::header::HeaderMap| {
            h.iter()
                .map(|(k, v)| k.as_str().len() + v.as_bytes().len())
                .sum::<usize>()
        };
        self.request.url.as_str().len()
            + headers(&self.request.headers)
            + self.request.ca.as_ref().map_or(0, Vec::len)
            + self.request.session.as_ref().map_or(0, |p| {
                p.refresh_headers.as_ref().map_or(0, headers)
                    + p.evidence.as_ref().map_or(0, |e| e.strong_etag.len())
            })
    }
    pub fn equivalent(&self, other: &Self) -> bool {
        match (&self.slot, &other.slot) {
            (Some(left), Some(right)) if left.same(right) => {}
            (None, None) => {}
            _ => return false,
        }
        self.request.url == other.request.url
            && self.request.headers == other.request.headers
            && self.request.ca == other.request.ca
            && self
                .request
                .session
                .as_ref()
                .zip(other.request.session.as_ref())
                .is_some_and(|(a, b)| {
                    a.evidence == b.evidence
                        && a.access == b.access
                        && match (&a.permission, &b.permission) {
                            (Some(a), Some(b)) => Arc::ptr_eq(&a.0, &b.0),
                            (None, None) => true,
                            _ => false,
                        }
                        && a.refresh_headers == b.refresh_headers
                })
    }
    pub fn transport(&self) -> HttpSourceRequest {
        let mut request = self.request.clone();
        if let Some(slot) = &self.slot {
            let permit = slot.current().unwrap_or_else(|| {
                let disabled = NetworkPermission::default();
                disabled.revoke();
                disabled
            });
            request.session.as_mut().unwrap().permission = Some(permit);
        }
        request.observer = crate::HttpObserver::default();
        request
    }
}
impl HttpSourceRequest {
    pub fn is_session_scoped(&self) -> bool {
        self.session.is_some()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restored_request_uses_a_new_opt_in_without_reviving_previous_transfers() {
        let slot = NetworkSlot::default();
        let request = AuthorizedRemoteRequest::new(
            HttpSourceRequest::new("https://example.com/song.flac").unwrap(),
            RemoteAccessPolicy::TrustedHttpsOrigin,
        )
        .unwrap()
        .with_slot(slot.clone());
        assert!(!request.permitted());
        let disabled = request.transport().session.unwrap().permission.unwrap();
        assert!(!disabled.allowed());
        assert_eq!(
            request.bookmark().unwrap().0,
            "https://example.com/song.flac"
        );

        slot.set(Some(NetworkPermission::default()));
        let running = request.transport().session.unwrap().permission.unwrap();
        assert!(running.allowed());
        slot.set(None);
        slot.set(Some(NetworkPermission::default()));
        assert!(!disabled.allowed());
        assert!(!running.allowed());
        assert!(request.permitted());
    }
}
