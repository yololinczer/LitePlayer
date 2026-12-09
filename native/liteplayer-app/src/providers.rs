use liteplayer_http::{
    AuthorizedRemoteRequest, HttpFailure, HttpFailureKind, HttpSourceRequest, NetworkPermission,
    NetworkSlot, RemoteAccessPolicy,
};
use liteplayer_library::Cancellation;
use sha2::{Digest, Sha256};

#[derive(Clone, Debug)]
pub struct OnlineSource {
    pub request: AuthorizedRemoteRequest,
    pub identity: [u8; 32],
    /// Stable YouTube identity behind a temporary stream URL; `None` for
    /// direct HTTPS and catalog files, whose URL is the identity.
    pub youtube: Option<YouTubeLink>,
}

/// Stable video ID kept apart from the expiring googlevideo stream URL.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct YouTubeLink {
    pub video_id: String,
    /// Unix seconds from the stream URL's `expire` parameter.
    pub expires: Option<u64>,
}

/// A link is refreshed when it expires within this margin: long enough for
/// a full track, seeks and transport recovery after playback starts.
pub(crate) const LINK_MARGIN_SECS: u64 = 10 * 60;

/// `expire=<unix seconds>` from a stream URL; anything else is unknown.
pub(crate) fn link_expiry(raw: &str) -> Option<u64> {
    let url = url::Url::parse(raw).ok()?;
    let mut values = url.query_pairs().filter(|(key, _)| key == "expire");
    let value = values.next()?.1;
    if values.next().is_some() || value.is_empty() || !value.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    value.parse().ok().filter(|&seconds| seconds > 0)
}

impl YouTubeLink {
    /// Usable without yt-dlp: the expiry is known and beyond the margin.
    /// An unknown expiry is treated as stale.
    pub(crate) fn fresh(&self, now_secs: u64) -> bool {
        self.expires
            .is_some_and(|expires| expires > now_secs.saturating_add(LINK_MARGIN_SECS))
    }
}

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum ProviderError {
    Disabled,
    Cancelled,
    InvalidSource,
}

pub(crate) trait SourceProvider {
    type Candidate;

    fn search(
        &self,
        query: &str,
        cancel: &Cancellation,
    ) -> Result<Vec<Self::Candidate>, ProviderError>;
    fn available(&self) -> bool;
    fn resolve(
        &self,
        candidate: &Self::Candidate,
        cancel: &Cancellation,
    ) -> Result<OnlineSource, ProviderError>;
}

/// One explicitly supplied public HTTPS audio resource. The engine checks
/// remote availability as it opens the stream, avoiding a second transfer.
pub(crate) struct DirectHttps(pub NetworkPermission);

impl SourceProvider for DirectHttps {
    type Candidate = String;

    fn search(&self, query: &str, cancel: &Cancellation) -> Result<Vec<String>, ProviderError> {
        if !self.available() {
            return Err(ProviderError::Disabled);
        }
        if cancel.cancelled() {
            return Err(ProviderError::Cancelled);
        }
        let url = query.trim();
        if !url.starts_with("https://") || url.len() > 2048 {
            return Err(ProviderError::InvalidSource);
        }
        Ok(vec![url.to_owned()])
    }

    fn available(&self) -> bool {
        self.0.allowed()
    }

    fn resolve(
        &self,
        candidate: &String,
        cancel: &Cancellation,
    ) -> Result<OnlineSource, ProviderError> {
        if cancel.cancelled() {
            return Err(ProviderError::Cancelled);
        }
        if !self.available() {
            return Err(ProviderError::Disabled);
        }
        let request = HttpSourceRequest::new(candidate)
            .and_then(|request| {
                AuthorizedRemoteRequest::new(request, RemoteAccessPolicy::TrustedHttpsOrigin)
            })
            .map_err(|_| ProviderError::InvalidSource)?
            .with_permission(self.0.clone())
            .map_err(|_| ProviderError::Disabled)?;
        let identity = Sha256::digest(candidate.as_bytes()).into();
        Ok(OnlineSource { request, identity, youtube: None })
    }
}

pub(crate) fn restore_online_source(raw: &str, slot: NetworkSlot) -> Option<OnlineSource> {
    let url = url::Url::parse(raw).ok()?;
    if url.query().is_some() || url.fragment().is_some() || raw.len() > 2048 {
        return None;
    }
    let request = HttpSourceRequest::new(url.as_str())
        .and_then(|request| {
            AuthorizedRemoteRequest::new(request, RemoteAccessPolicy::TrustedHttpsOrigin)
        })
        .ok()?
        .with_slot(slot);
    Some(OnlineSource {
        request,
        identity: Sha256::digest(url.as_str().as_bytes()).into(),
        youtube: None,
    })
}

pub(crate) fn transport_message(failure: HttpFailure) -> &'static str {
    match (failure.kind, failure.status) {
        (_, Some(451)) => "The server restricts access to this audio (HTTP 451).",
        (HttpFailureKind::Authorization, _) => "Access denied. The link may have expired.",
        (HttpFailureKind::NotFound, _) => "The audio is no longer available at this URL.",
        (HttpFailureKind::ResourceChanged, _) => {
            "The audio source URL or resource changed. Choose it again."
        }
        (
            HttpFailureKind::Connect
            | HttpFailureKind::Timeout
            | HttpFailureKind::Dns
            | HttpFailureKind::Tls,
            _,
        ) => "Could not connect to the audio source. Check the network and URL.",
        (HttpFailureKind::RateLimited, _) => "The server is limiting requests. Try again later.",
        (HttpFailureKind::Cancelled, _) => "Online audio was cancelled.",
        _ => "The online audio source could not be played.",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn link_expiry_is_read_from_the_stream_url_only() {
        let url = |q: &str| format!("https://r1.googlevideo.com/videoplayback?{q}");
        assert_eq!(link_expiry(&url("id=1&expire=1700000000&ip=x")), Some(1_700_000_000));
        // Missing, malformed, signed, zero, duplicated or unparsable: unknown.
        for query in ["id=1", "expire=", "expire=12a", "expire=-5", "expire=0",
            "expire=1&expire=2", "expire=99999999999999999999999"] {
            assert_eq!(link_expiry(&url(query)), None, "{query}");
        }
        assert_eq!(link_expiry("not a url"), None);
    }

    #[test]
    fn link_freshness_keeps_a_margin_before_expiry() {
        let now = 1_000_000;
        let link = |expires| YouTubeLink { video_id: "abcDEF_1234".into(), expires };
        assert!(link(Some(now + LINK_MARGIN_SECS + 1)).fresh(now));
        // Expiring soon, exactly at the margin, already expired, unknown.
        assert!(!link(Some(now + LINK_MARGIN_SECS)).fresh(now));
        assert!(!link(Some(now + 30)).fresh(now));
        assert!(!link(Some(now - 1)).fresh(now));
        assert!(!link(None).fresh(now));
    }

    #[test]
    fn https_source_requires_opt_in_and_revokes_issued_requests() {
        let permission = NetworkPermission::default();
        let provider = DirectHttps(permission.clone());
        let cancel = Cancellation::default();
        let url = "https://example.com/audio.flac";
        let candidate = provider.search(url, &cancel).unwrap().remove(0);
        let source = provider.resolve(&candidate, &cancel).unwrap();
        assert!(source.request.permitted());
        for url in [
            "https://127.0.0.1/audio",
            "https://100.64.0.1/audio",
            "https://user:secret@example.com/audio",
        ] {
            assert!(matches!(
                provider.resolve(&url.into(), &cancel),
                Err(ProviderError::InvalidSource)
            ));
        }
        permission.revoke();
        assert!(!source.request.permitted());
        assert!(matches!(
            provider.search(url, &cancel),
            Err(ProviderError::Disabled)
        ));
    }
}
