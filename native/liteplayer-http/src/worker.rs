use crate::{
    HttpFailure, HttpFailureKind as Kind, HttpSourceRequest, SourceFlowState,
    recovery::{self, Budget},
    request::validate_url,
    shared::{Command, Metadata, Shared},
};
use reqwest::{
    Client, Response, Url,
    header::{self, HeaderMap, HeaderValue},
};
use std::{
    future::Future,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::sync::watch;

// Connect includes asynchronous DNS and TLS. A separate deadline bounds all
// headers/redirects together. Body timeout is read-idle, not total track time.
const CONNECT: Duration = Duration::from_secs(5);
const HEADERS: Duration = Duration::from_secs(10);
const BODY_IDLE: Duration = Duration::from_secs(10);
const MAX_REDIRECTS: u64 = 5;
// Hyper's 417792-byte HTTP/1 adaptive read target is NOT a strict allocation
// bound: BytesMut can expose spare capacity after growth. Allow one bounded
// client frame with conservative headroom; never queue multiple body frames.
const MAX_BODY_CHUNK: usize = 1024 * 1024;
enum Flow {
    Changed,
    Failure(HttpFailure),
}
impl From<HttpFailure> for Flow {
    fn from(e: HttpFailure) -> Self {
        Self::Failure(e)
    }
}
struct Entity {
    validator: Option<(header::HeaderName, HeaderValue)>,
    // Weak ETags are not legal If-Range validators, but a changed weak tag is
    // still positive evidence of a changed representation. Never ignore it.
    etag: Option<HeaderValue>,
    last_modified: Option<HeaderValue>,
    length: Option<u64>,
    url: Url,
}

#[derive(Debug)]
pub(crate) struct PublicDns;

impl reqwest::dns::Resolve for PublicDns {
    fn resolve(&self, name: reqwest::dns::Name) -> reqwest::dns::Resolving {
        Box::pin(async move {
            let addresses = tokio::net::lookup_host((name.as_str(), 0))
                .await?
                .filter(|address| crate::session::public_address(address.ip()))
                .take(16)
                .collect::<Vec<_>>();
            if addresses.is_empty() {
                return Err(std::io::Error::other("host has no supported public address").into());
            }
            Ok(Box::new(addresses.into_iter()) as reqwest::dns::Addrs)
        })
    }
}

pub(super) fn run(request: HttpSourceRequest, shared: &Arc<Shared>, rx: watch::Receiver<Command>) {
    let runtime = match tokio::runtime::Builder::new_current_thread()
        .enable_io()
        .enable_time()
        .build()
    {
        Ok(v) => v,
        Err(_) => {
            shared.fail(1, HttpFailure::new(Kind::Spawn));
            return;
        }
    };
    runtime.block_on(async {
        let revoke = async {
            if let Some(permission) = request.session.as_ref().and_then(|s| s.permission.as_ref()) {
                permission.revoked().await;
            } else {
                std::future::pending::<()>().await;
            }
        };
        tokio::select! {
            biased;
            _ = revoke => shared.revoke(),
            _ = transfer_session(&request, shared, rx) => {}
        }
    });
    // Client, async resolver, connection tasks and the current-thread executor
    // are destroyed here before this single worker exits and its owner joins.
}
async fn transfer_session(
    request: &HttpSourceRequest,
    shared: &Arc<Shared>,
    mut rx: watch::Receiver<Command>,
) {
    let mut builder = Client::builder()
        .http1_only()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .referer(false)
        .connect_timeout(CONNECT)
        // An untrusted redirect target must not grow an origin-keyed idle
        // pool across arbitrary seeks. HTTP/1 idle reuse is deliberately
        // disabled for this foundation; at most one body is authoritative.
        .pool_max_idle_per_host(0)
        .no_gzip()
        .no_brotli()
        .no_deflate()
        .no_zstd()
        .hickory_dns(true);
    if request.session.is_some() {
        builder = builder.no_proxy();
        if request
            .session
            .as_ref()
            .is_some_and(|s| s.access != crate::RemoteAccessPolicy::OwnedLoopback)
        {
            builder = builder.dns_resolver(Arc::new(PublicDns));
        }
    }
    if let Some(pem) = &request.ca {
        match reqwest::Certificate::from_pem(pem) {
            Ok(c) => builder = builder.add_root_certificate(c),
            Err(_) => {
                shared.fail(1, HttpFailure::new(Kind::Tls));
                return;
            }
        }
    }
    let client = match builder.build() {
        Ok(c) => c,
        Err(e) => {
            shared.fail(1, classify(e));
            return;
        }
    };
    let mut entity = None;
    let mut authorization_refreshed = false;
    let mut budget = Budget::new(request.recovery_policy);
    loop {
        let mut command = *rx.borrow_and_update();
        if command.cancel {
            break;
        }
        budget.seek();
        let mut recovering = false;
        loop {
            let attempt = {
                let mut s = shared.lock();
                s.stats.request_attempt = match s.stats.request_attempt.checked_add(1) {
                    Some(n) => n,
                    None => {
                        drop(s);
                        shared.fail(command.epoch, HttpFailure::new(Kind::Protocol));
                        return;
                    }
                };
                s.stats.request_attempt
            };
            let result = transfer(
                &client,
                request,
                shared,
                &mut rx,
                command,
                &mut entity,
                attempt,
                recovering,
                authorization_refreshed,
            )
            .await;
            match result {
                Err(Flow::Changed) => break,
                Ok(()) => {
                    let _ = rx.changed().await;
                    break;
                }
                Err(Flow::Failure(f)) => {
                    let renew = request
                        .session
                        .as_ref()
                        .is_some_and(|p| p.refresh_headers.is_some())
                        && f.kind == Kind::Authorization
                        && !authorization_refreshed;
                    let server_retry = request.session.is_some() && f.kind == Kind::Server;
                    if !renew
                        && !server_retry
                        && (f.status.is_some() || !recovery::recoverable(f.kind))
                    {
                        shared.fail(command.epoch, f);
                        let _ = rx.changed().await;
                        break;
                    }
                    if renew {
                        authorization_refreshed = true;
                        shared.lock().stats.authorization_refreshes += 1;
                    }
                    let next = {
                        let mut s = shared.lock();
                        if s.epoch != command.epoch
                            || s.stats.request_attempt != attempt
                            || s.cancelled
                        {
                            Ok(None)
                        } else {
                            let continuity = recovery::continuity(
                                s.stats.consumer_position,
                                s.stats.delivered_bytes,
                                s.metadata,
                                entity.as_ref().is_some_and(|e| e.validator.is_some()),
                            );
                            let next = continuity.and_then(|()| {
                                budget.begin(s.stats.delivered_bytes, Instant::now())
                            });
                            match next {
                                Err(kind) => Err(HttpFailure::new(kind)),
                                Ok((new, delay)) => {
                                    if s.stats.recovery_started_ns <= s.stats.recovery_finished_ns {
                                        s.stats.recovery_started_ns = shared
                                            .started
                                            .elapsed()
                                            .as_nanos()
                                            .min(u128::from(u64::MAX))
                                            as u64;
                                    }
                                    s.stats.recovery_episodes += u64::from(new);
                                    s.stats.recovery_attempts += 1;
                                    s.recovery_active = true;
                                    s.recovery_progress_at = s.stats.delivered_bytes;
                                    s.stats.recovery_discarded_bytes += s.len as u64;
                                    s.overlap_end = s.received_end;
                                    s.head = 0;
                                    s.len = 0;
                                    s.eof = false;
                                    command.offset = s.stats.consumer_position;
                                    s.stats.last_recovery_offset = command.offset;
                                    s.stats.flow = SourceFlowState::Recovering;
                                    s.recovered_pending = false;
                                    Ok(Some(delay))
                                }
                            }
                        }
                    };
                    shared.notify_flow();
                    shared.data.notify_all();
                    let delay = match next {
                        Ok(Some(delay)) => delay,
                        Ok(None) => break,
                        Err(error) => {
                            shared.fail(command.epoch, error);
                            let _ = rx.changed().await;
                            break;
                        }
                    };
                    match interrupt(&mut rx, tokio::time::sleep(delay), budget.remaining()).await {
                        Ok(()) => {}
                        Err(Flow::Changed) => break,
                        Err(Flow::Failure(_)) => {
                            shared.fail(command.epoch, HttpFailure::new(Kind::RecoveryExhausted));
                            let _ = rx.changed().await;
                            break;
                        }
                    }
                    recovering = true;
                }
            }
        }
    }
}

async fn interrupt<F: Future>(
    rx: &mut watch::Receiver<Command>,
    f: F,
    duration: Duration,
) -> Result<F::Output, Flow> {
    tokio::select! {biased;
        _=rx.changed()=>Err(Flow::Changed),
        result=tokio::time::timeout(duration,f)=>result.map_err(|_|Flow::Failure(HttpFailure::new(Kind::Timeout))),
    }
}
#[allow(clippy::too_many_arguments)]
async fn transfer(
    client: &Client,
    request: &HttpSourceRequest,
    shared: &Shared,
    rx: &mut watch::Receiver<Command>,
    command: Command,
    entity: &mut Option<Entity>,
    attempt: u64,
    recovering: bool,
    authorization_refreshed: bool,
) -> Result<(), Flow> {
    if entity
        .as_ref()
        .and_then(|e| e.length)
        .is_some_and(|n| command.offset >= n)
    {
        let mut s = shared.lock();
        if s.epoch != command.epoch || s.stats.request_attempt != attempt {
            return Err(Flow::Changed);
        }
        s.ready = command.epoch;
        s.eof = true;
        s.stats.flow = SourceFlowState::Eof;
        shared.data.notify_all();
        return Ok(());
    }
    if request.session.is_some()
        && entity
            .as_ref()
            .is_some_and(|e| e.validator.as_ref().is_none_or(|(n, _)| *n != header::ETAG))
    {
        return Err(HttpFailure::new(Kind::RecoveryIdentityUnavailable).into());
    }
    let start = Instant::now();
    let mut url = entity
        .as_ref()
        .map(|e| e.url.clone())
        .unwrap_or_else(|| request.url.clone());
    let mut headers = if authorization_refreshed {
        request
            .session
            .as_ref()
            .and_then(|p| p.refresh_headers.clone())
            .unwrap_or_else(|| request.headers.clone())
    } else {
        request.headers.clone()
    };
    // Custom headers were supplied for the original origin, not any final CDN.
    if url.origin() != request.url.origin() {
        headers.clear();
    }
    headers.insert(
        header::ACCEPT_ENCODING,
        HeaderValue::from_static("identity"),
    );
    headers.insert(
        header::RANGE,
        HeaderValue::from_str(&format!("bytes={}-", command.offset))
            .map_err(|_| HttpFailure::new(Kind::InvalidRequest))?,
    );
    if command.offset > 0
        && let Some((_, value)) = entity.as_ref().and_then(|e| e.validator.as_ref())
    {
        headers.insert(header::IF_RANGE, value.clone());
    }
    let mut redirects = 0;
    let mut response: Response;
    loop {
        if rx.has_changed().unwrap_or(true) {
            return Err(Flow::Changed);
        }
        {
            let mut s = shared.lock();
            s.stats.requests += 1;
            if s.stats.request_start_ns == 0 {
                s.stats.request_start_ns = shared
                    .started
                    .elapsed()
                    .as_nanos()
                    .min(u128::from(u64::MAX)) as u64;
            }
            s.stats.range_requests += 1;
        }
        let remaining = HEADERS
            .checked_sub(start.elapsed())
            .ok_or(HttpFailure::new(Kind::Timeout))?;
        response = interrupt(
            rx,
            client.get(url.clone()).headers(headers.clone()).send(),
            remaining,
        )
        .await?
        .map_err(classify)?;
        if response
            .headers()
            .iter()
            .map(|(k, v)| k.as_str().len() + v.as_bytes().len())
            .sum::<usize>()
            > crate::request::HEADER_LIMIT
        {
            return Err(HttpFailure::new(Kind::Protocol).into());
        }
        if matches!(response.status().as_u16(), 301 | 302 | 303 | 307 | 308) {
            if redirects == MAX_REDIRECTS {
                return Err(HttpFailure::new(Kind::Protocol).into());
            }
            let location = response
                .headers()
                .get(header::LOCATION)
                .and_then(|v| v.to_str().ok())
                .ok_or(HttpFailure::new(Kind::Protocol))?;
            let next = validate_url(
                url.join(location)
                    .map_err(|_| HttpFailure::new(Kind::Protocol))?,
            )?;
            if request.session.is_some()
                && (entity.as_ref().is_some_and(|old| next != old.url)
                    || request
                        .session
                        .as_ref()
                        .is_some_and(|p| p.evidence.is_some() && next != request.url))
            {
                return Err(HttpFailure::new(Kind::ResourceChanged).into());
            }
            if request.session.as_ref().is_some_and(|p| {
                !crate::session::redirect_allowed(&request.url, &next, &p.access)
            }) {
                return Err(HttpFailure::new(Kind::InvalidRequest).into());
            }
            if url.scheme() == "https" && next.scheme() != "https" {
                return Err(HttpFailure::new(Kind::Protocol).into());
            }
            if url.origin() != next.origin() {
                // Drop ALL resolver-supplied headers on cross-origin redirects,
                // not just known Authorization/Cookie names. Transport framing
                // Range/If-Range stays owned here and carries no credentials.
                headers.clear();
                headers.insert(
                    header::ACCEPT_ENCODING,
                    HeaderValue::from_static("identity"),
                );
                headers.insert(
                    header::RANGE,
                    HeaderValue::from_str(&format!("bytes={}-", command.offset))
                        .map_err(|_| HttpFailure::new(Kind::Protocol))?,
                );
                if command.offset > 0
                    && let Some((_, value)) = entity.as_ref().and_then(|e| e.validator.as_ref())
                {
                    headers.insert(header::IF_RANGE, value.clone());
                }
            }
            redirects += 1;
            shared.lock().stats.redirects += 1;
            url = next;
            drop(response);
            continue;
        }
        break;
    }
    if request.session.is_some() && entity.as_ref().is_some_and(|old| old.url != url) {
        return Err(HttpFailure::new(Kind::ResourceChanged).into());
    }
    let status = response.status().as_u16();
    if !matches!(status, 200 | 206) {
        let kind = match status {
            401 | 403 => Kind::Authorization,
            404 => Kind::NotFound,
            408 => Kind::Timeout,
            416 => Kind::RangeUnsatisfiable,
            429 => Kind::RateLimited,
            500..=599 => Kind::Server,
            _ => Kind::HttpStatus,
        };
        return Err(HttpFailure {
            kind,
            status: Some(status),
        }
        .into());
    }
    if unique(response.headers(), header::CONTENT_ENCODING)?
        .is_some_and(|v| v.as_bytes() != b"identity")
    {
        return Err(HttpFailure::new(Kind::Protocol).into());
    }
    let validator = validator(response.headers())?
        .filter(|(name, _)| request.session.is_none() || *name == header::ETAG);
    let etag = unique(response.headers(), header::ETAG)?.cloned();
    let last_modified = unique(response.headers(), header::LAST_MODIFIED)?.cloned();
    if response.headers().contains_key(header::TRANSFER_ENCODING)
        && response.headers().contains_key(header::CONTENT_LENGTH)
    {
        return Err(HttpFailure::new(Kind::Protocol).into());
    }
    if let Some(old) = entity.as_ref()
        && (old.validator != validator || old.etag != etag || old.last_modified != last_modified)
    {
        return Err(HttpFailure::new(Kind::ResourceChanged).into());
    }
    if command.offset > 0 && status == 200 {
        return Err(HttpFailure::new(Kind::RangeNotHonored).into());
    }
    let content_length = number(response.headers(), header::CONTENT_LENGTH)?;
    if content_length.is_some_and(|n| n > i64::MAX as u64) {
        return Err(HttpFailure::new(Kind::Protocol).into());
    }
    let (metadata, expected) = if status == 206 {
        let value = unique(response.headers(), header::CONTENT_RANGE)?
            .ok_or(HttpFailure::new(Kind::InvalidRange))?;
        let (start, end, total) = content_range(value)?;
        if start != command.offset
            || end.checked_add(1) != Some(total)
            || content_length.is_some_and(|n| n != end - start + 1)
        {
            return Err(HttpFailure::new(Kind::InvalidRange).into());
        }
        (
            Metadata {
                length: Some(total),
                seekable: true,
            },
            Some(end - start + 1),
        )
    } else {
        if response.headers().contains_key(header::CONTENT_RANGE) {
            return Err(HttpFailure::new(Kind::InvalidRange).into());
        }
        (
            Metadata {
                length: content_length,
                seekable: false,
            },
            content_length,
        )
    };
    if entity.as_ref().is_some_and(|e| e.length != metadata.length) {
        return Err(HttpFailure::new(Kind::ResourceChanged).into());
    }
    if let Some(e) = request.session.as_ref().and_then(|p| p.evidence.as_ref()) {
        if etag
            .as_ref()
            .is_none_or(|v| v.as_bytes() != e.strong_etag.as_bytes())
            || metadata.length != Some(e.length)
        {
            return Err(HttpFailure::new(Kind::ResourceChanged).into());
        }
    }
    let mut metadata = metadata;
    if request.session.is_some() && validator.as_ref().is_none_or(|(n, _)| *n != header::ETAG) {
        metadata.seekable = false;
    }
    if let Some(slot) = request.prepared.as_ref() {
        if !metadata.seekable {
            return Err(HttpFailure::new(Kind::RecoveryRangeUnavailable).into());
        }
        slot.publish(validator.as_ref(), metadata.length)?;
    }
    if entity.is_none() {
        *entity = Some(Entity {
            validator,
            etag,
            last_modified,
            length: metadata.length,
            url,
        });
    }
    let prebuffer = expected.map_or(request.startup, |n| n.min(request.startup as u64) as usize);
    {
        let mut s = shared.lock();
        if s.epoch != command.epoch || s.stats.request_attempt != attempt {
            return Err(Flow::Changed);
        }
        s.metadata = metadata;
        s.stats.entity_length = metadata.length;
        s.stats.strong_entity = entity.as_ref().is_some_and(|e| {
            e.validator
                .as_ref()
                .is_some_and(|(n, _)| *n == header::ETAG)
        });
        // A small measured startup reserve is independent of total ring
        // capacity. Never wait for the entire byte buffer before opening.
        if prebuffer == 0 {
            s.ready = command.epoch;
        }
        if s.stats.headers_ns == 0 {
            s.stats.headers_ns = shared
                .started
                .elapsed()
                .as_nanos()
                .min(u128::from(u64::MAX)) as u64;
        }
        shared.data.notify_all();
    }
    let mut received = 0_u64;
    loop {
        {
            let mut s = shared.lock();
            if !recovering {
                s.stats.flow = SourceFlowState::WaitingForBytes;
            }
        }
        let next = interrupt(rx, response.chunk(), BODY_IDLE).await?;
        let chunk = match next {
            Ok(Some(chunk)) => chunk,
            Ok(None) => {
                if expected.is_some_and(|n| received != n) {
                    return Err(HttpFailure::new(Kind::Truncated).into());
                }
                let mut s = shared.lock();
                if s.epoch != command.epoch || s.stats.request_attempt != attempt {
                    return Err(Flow::Changed);
                }
                s.eof = true;
                s.stats.flow = SourceFlowState::Eof;
                s.ready = command.epoch;
                shared.data.notify_all();
                return Ok(());
            }
            Err(e) => {
                return Err(if expected.is_some_and(|n| received < n) {
                    HttpFailure::new(Kind::Truncated)
                } else {
                    classify(e)
                }
                .into());
            }
        };
        if chunk.len() > MAX_BODY_CHUNK {
            return Err(HttpFailure::new(Kind::Protocol).into());
        }
        received = received
            .checked_add(chunk.len() as u64)
            .ok_or(HttpFailure::new(Kind::Protocol))?;
        if expected.is_some_and(|n| received > n) {
            return Err(HttpFailure::new(Kind::Protocol).into());
        }
        {
            let mut s = shared.lock();
            if s.epoch != command.epoch || s.stats.request_attempt != attempt {
                s.stats.stale_rejected += 1;
                return Err(Flow::Changed);
            }
            let end = command.offset + received;
            let start = end - chunk.len() as u64;
            if recovering {
                s.stats.bytes_redownloaded += end.min(s.overlap_end).saturating_sub(start);
            }
            s.received_end = s.received_end.max(end);
            s.stats.bytes_received += chunk.len() as u64;
            s.stats.max_body_frame = s.stats.max_body_frame.max(chunk.len());
            if s.stats.first_byte_ns == 0 {
                s.stats.first_byte_ns = shared
                    .started
                    .elapsed()
                    .as_nanos()
                    .min(u128::from(u64::MAX)) as u64;
            }
        }
        let mut offset = 0;
        while offset < chunk.len() {
            let notified = shared.space.notified();
            let wait = {
                let mut s = shared.lock();
                if s.epoch != command.epoch || s.stats.request_attempt != attempt || s.cancelled {
                    s.stats.stale_rejected += 1;
                    return Err(Flow::Changed);
                }
                let count = (s.buffer.len() - s.len).min(chunk.len() - offset);
                if count > 0 {
                    let cap = s.buffer.len();
                    let tail = (s.head + s.len) % cap;
                    let first = count.min(cap - tail);
                    s.buffer[tail..tail + first].copy_from_slice(&chunk[offset..offset + first]);
                    s.buffer[..count - first]
                        .copy_from_slice(&chunk[offset + first..offset + count]);
                    s.len += count;
                    s.stats.flow = SourceFlowState::Flowing;
                    if recovering {
                        s.recovered_pending = true;
                    }
                    if s.len >= prebuffer {
                        s.ready = command.epoch;
                    }
                    s.stats.max_occupancy = s.stats.max_occupancy.max(s.len);
                    offset += count;
                    shared.data.notify_all();
                    false
                } else {
                    s.stats.producer_waits += 1;
                    true
                }
            };
            if wait {
                let started = Instant::now();
                tokio::select! {biased;_=rx.changed()=>return Err(Flow::Changed),_=notified=>{}}
                let mut s = shared.lock();
                s.stats.producer_wait_ns = s
                    .stats
                    .producer_wait_ns
                    .saturating_add(started.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64);
            }
        }
    }
}
fn unique(
    headers: &HeaderMap,
    name: header::HeaderName,
) -> Result<Option<&HeaderValue>, HttpFailure> {
    let mut all = headers.get_all(name).iter();
    let first = all.next();
    if all.next().is_some() {
        return Err(HttpFailure::new(Kind::Protocol));
    }
    Ok(first)
}
fn number(headers: &HeaderMap, name: header::HeaderName) -> Result<Option<u64>, HttpFailure> {
    unique(headers, name)?
        .map(|v| {
            v.to_str()
                .ok()
                .and_then(|s| s.parse().ok())
                .ok_or(HttpFailure::new(Kind::Protocol))
        })
        .transpose()
}
fn content_range(value: &HeaderValue) -> Result<(u64, u64, u64), HttpFailure> {
    let bad = || HttpFailure::new(Kind::InvalidRange);
    let value = value
        .to_str()
        .map_err(|_| bad())?
        .strip_prefix("bytes ")
        .ok_or_else(bad)?;
    let (range, total) = value.split_once('/').ok_or_else(bad)?;
    let (start, end) = range.split_once('-').ok_or_else(bad)?;
    let (start, end, total) = (
        start.parse::<u64>().map_err(|_| bad())?,
        end.parse::<u64>().map_err(|_| bad())?,
        total.parse::<u64>().map_err(|_| bad())?,
    );
    if start > end || end >= total || total > i64::MAX as u64 {
        return Err(bad());
    }
    Ok((start, end, total))
}
fn validator(
    headers: &HeaderMap,
) -> Result<Option<(header::HeaderName, HeaderValue)>, HttpFailure> {
    if let Some(v) = unique(headers, header::ETAG)?
        && strong_etag(v)
    {
        return Ok(Some((header::ETAG, v.clone())));
    }
    Ok(unique(headers, header::LAST_MODIFIED)?
        .filter(|v| http_date(v.as_bytes()))
        .map(|v| (header::LAST_MODIFIED, v.clone())))
}
pub(crate) fn strong_etag(v: &HeaderValue) -> bool {
    let b = v.as_bytes();
    b.len() >= 2
        && b.starts_with(b"\"")
        && b.ends_with(b"\"")
        && b[1..b.len() - 1]
            .iter()
            .all(|c| *c >= 0x21 && *c != b'"' && *c != 0x7f)
}

fn classify(error: reqwest::Error) -> HttpFailure {
    if error.is_timeout() {
        return HttpFailure::new(Kind::Timeout);
    }
    let connect = error.is_connect();
    let body = error.is_body();
    // Inspect a redacted error chain only to classify; no raw URL/error text is
    // retained, returned, formatted into diagnostics or written to logs.
    let error = error.without_url();
    let mut source = std::error::Error::source(&error);
    let mut dns = false;
    let mut tls = false;
    while let Some(e) = source {
        let text = e.to_string().to_ascii_lowercase();
        dns |= text.contains("dns") || text.contains("resolve");
        tls |= text.contains("tls") || text.contains("certificate");
        source = e.source();
    }
    HttpFailure::new(if tls {
        Kind::Tls
    } else if dns {
        Kind::Dns
    } else if connect {
        Kind::Connect
    } else if body {
        Kind::BodyRead
    } else {
        Kind::Protocol
    })
}

// Certified date validator profile: IMF-fixdate only, with bounded parsing.
// Obsolete RFC850/asctime formats conservatively have no usable validator.
fn http_date(b: &[u8]) -> bool {
    if b.len() != 29
        || &b[3..5] != b", "
        || b[7] != b' '
        || b[11] != b' '
        || b[16] != b' '
        || b[19] != b':'
        || b[22] != b':'
        || &b[25..] != b" GMT"
    {
        return false;
    }
    if ![b"Mon", b"Tue", b"Wed", b"Thu", b"Fri", b"Sat", b"Sun"]
        .iter()
        .any(|d| d.as_slice() == &b[..3])
    {
        return false;
    }
    let months: [&[u8]; 12] = [
        b"Jan", b"Feb", b"Mar", b"Apr", b"May", b"Jun", b"Jul", b"Aug", b"Sep", b"Oct", b"Nov",
        b"Dec",
    ];
    let Some(month) = months.iter().position(|m| *m == &b[8..11]) else {
        return false;
    };
    let number = |s: &[u8]| -> Option<u32> {
        s.iter().try_fold(0u32, |n, d| {
            d.is_ascii_digit().then(|| n * 10 + u32::from(*d - b'0'))
        })
    };
    let (Some(day), Some(year), Some(hour), Some(minute), Some(second)) = (
        number(&b[5..7]),
        number(&b[12..16]),
        number(&b[17..19]),
        number(&b[20..22]),
        number(&b[23..25]),
    ) else {
        return false;
    };
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = [
        31,
        if leap { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ][month];
    year >= 1601 && day >= 1 && day <= days && hour < 24 && minute < 60 && second <= 60
}
#[cfg(test)]
mod validator_tests {
    use super::*;
    #[test]
    fn dates_are_validated_before_becoming_identity() {
        assert!(http_date(b"Wed, 21 Oct 2015 07:28:00 GMT"));
        for d in [
            b"Wed, 99 Oct 2015 07:28:00 GMT".as_slice(),
            b"not-a-date",
            b"Wed, 29 Feb 2015 07:28:00 GMT",
        ] {
            assert!(!http_date(d));
        }
    }
}
