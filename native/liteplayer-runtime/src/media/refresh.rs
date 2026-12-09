//! Refresh-only media path. Reuses the certified epoch decoder/preroll/crop.
//! Every native owner is constructed and destroyed on liteplayer-media.
use super::*;
use crate::{RefreshFailure, refresh::RESPONSE_TIMEOUT};
mod witness;
use std::{cell::RefCell, rc::Rc};
use witness::{Prefix, WitnessSource};

struct Input {
    context: InputContext,
    decoder: AudioDecoder,
    packet: Packet,
    frame: DecodedAudioFrame,
    index: StreamIndex,
    armed: Arc<AtomicU64>,
    encoded_length: u64,
    prefix: Rc<RefCell<Prefix>>,
}
struct Profile {
    media: MediaInfo,
    decoder: DecoderInfo,
    encoded_length: u64,
    prefix: Rc<RefCell<Prefix>>,
}
impl Profile {
    fn compatible(&self, new: &Self) -> bool {
        let expected = self.prefix.borrow();
        let actual = new.prefix.borrow();
        self.media == new.media
            && self.decoder == new.decoder
            && self.encoded_length == new.encoded_length
            && !expected.invalid
            && !actual.invalid
            && !expected.bytes.is_empty()
            && actual.bytes.starts_with(&expected.bytes)
    }
}
fn open(
    request: liteplayer_http::HttpSourceRequest,
    t: &Transfer,
    expected: Option<&Profile>,
) -> Result<Input, RuntimeError> {
    let opened = Instant::now();
    let prepare_deadline = opened + RESPONSE_TIMEOUT;
    *t.signals
        .refresh
        .deadline
        .lock()
        .unwrap_or_else(|p| p.into_inner()) = Some(prepare_deadline);
    t.signals
        .refresh
        .preparing_io
        .store(true, Ordering::Release);
    let prepare_signals = t.signals.clone();
    let prepare_error = || {
        if Instant::now() >= prepare_deadline {
            RuntimeError::Refresh(RefreshFailure::Timeout)
        } else {
            RuntimeError::Refresh(RefreshFailure::PreparationFailed)
        }
    };
    let wake = t.signals.wake.clone();
    let request = request.with_flow_wake(move || wake.notify());
    *t.signals.http.lock().unwrap_or_else(|p| p.into_inner()) = Some(request.observer());
    let token = t.token.clone();
    let signals = t.signals.clone();
    let armed = Arc::new(AtomicU64::new(t.signals.seek.epoch.load(Ordering::Acquire)));
    let authority = armed.clone();
    t.signals.refresh.interrupt.store(false, Ordering::Release);
    let mut source = liteplayer_http::HttpByteSource::open_interruptible(
        request,
        move || {
            token.checkpoint().is_err()
                || (prepare_signals.refresh.preparing_io.load(Ordering::Acquire)
                    && Instant::now() >= prepare_deadline)
        },
        move || {
            signals.seek.epoch.load(Ordering::Acquire) != authority.load(Ordering::Acquire)
                || signals.refresh.interrupt.load(Ordering::Acquire)
                || signals.refresh.explicit_expiry.load(Ordering::Acquire)
        },
    )
    .map_err(|_| prepare_error())?;
    let http_ready = opened.elapsed().as_nanos().min(u64::MAX as u128) as u64;
    let encoded_length = source
        .length()
        .map_err(|_| prepare_error())?
        .filter(|n| *n > 0)
        .ok_or(RuntimeError::Refresh(
            RefreshFailure::RepresentationMismatch,
        ))?;
    let prefix = Prefix::new(encoded_length);
    let mut source = WitnessSource {
        source,
        prefix: prefix.clone(),
    };
    if let Some(expected) = expected {
        let n = expected.prefix.borrow().bytes.len();
        if n == 0 || encoded_length != expected.encoded_length {
            return Err(RuntimeError::Refresh(
                RefreshFailure::RepresentationMismatch,
            ));
        }
        let mut scratch = [0u8; 4096];
        while prefix.borrow().bytes.len() < n {
            let count = (n - prefix.borrow().bytes.len()).min(scratch.len());
            match source.read(&mut scratch[..count]) {
                SourceRead::Data(_) => {}
                _ => return Err(prepare_error()),
            }
        }
        if !prefix
            .borrow()
            .bytes
            .starts_with(&expected.prefix.borrow().bytes)
        {
            return Err(RuntimeError::Refresh(
                RefreshFailure::RepresentationMismatch,
            ));
        }
        source
            .seek(SourceSeek::Start(0))
            .map_err(|_| prepare_error())?;
    }
    let probing = Instant::now();
    let context = InputContext::open_source(source).map_err(|_| prepare_error())?;
    t.signals.refresh.open_times[0].store(http_ready, Ordering::Release);
    t.signals.refresh.open_times[1].store(
        probing.elapsed().as_nanos().min(u64::MAX as u128) as u64,
        Ordering::Release,
    );
    t.signals.refresh.open_times[2].store(
        (probing
            .duration_since(opened)
            .as_nanos()
            .min(u64::MAX as u128) as u64)
            .saturating_sub(http_ready),
        Ordering::Release,
    );
    let headers = t
        .signals
        .http
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .as_ref()
        .and_then(|h| h.snapshot())
        .map_or(0, |h| h.headers_ns.saturating_sub(h.request_start_ns));
    t.signals.refresh.open_times[3].store(headers, Ordering::Release);
    let index = context.select_audio().map_err(|_| prepare_error())?;
    let decoder = AudioDecoder::from_stream(&context, index)
        .map_err(|_| RuntimeError::Refresh(RefreshFailure::RepresentationMismatch))?;
    if t.signals.prepare_deadline.is_some() {
        crate::remote_scope(context.media_info(), decoder.info(), index).map_err(|_| {
            RuntimeError::Preparation(liteplayer_engine::prepared::PreparationError::InvalidSource)
        })?;
    }
    t.signals.facts[4].fetch_add(1, Ordering::Relaxed);
    t.signals.facts[5].fetch_add(1, Ordering::Relaxed);
    Ok(Input {
        context,
        decoder,
        index,
        armed,
        encoded_length,
        prefix,
        packet: Packet::new().map_err(|_| RuntimeError::WorkerFailed)?,
        frame: DecodedAudioFrame::new().map_err(|_| RuntimeError::WorkerFailed)?,
    })
}
fn reason(s: &Signals) -> Option<u64> {
    let failure = s
        .http
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .as_ref()?
        .snapshot()?
        .failure?;
    match (failure.kind, failure.status) {
        (liteplayer_http::HttpFailureKind::Authorization, Some(status @ (401 | 403))) => {
            Some(u64::from(status))
        }
        _ => None,
    }
}
fn candidate(
    t: &Transfer,
    status: u64,
) -> Result<liteplayer_http::HttpSourceRequest, RuntimeError> {
    let s = &t.signals;
    *s.refresh.deadline.lock().unwrap_or_else(|p| p.into_inner()) =
        Some(Instant::now() + RESPONSE_TIMEOUT);
    s.refresh.reason.store(status, Ordering::Release);
    s.wake.notify();
    loop {
        if t.cancelled() {
            return Err(RuntimeError::Superseded);
        }
        if let Some(request) = s
            .refresh
            .candidate
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .take()
        {
            return Ok(request);
        }
        let deadline = s
            .refresh
            .deadline
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .expect("refresh deadline");
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(RuntimeError::Refresh(RefreshFailure::Timeout));
        }
        thread::park_timeout(remaining);
    }
}
fn committed_job(epoch: u64, current: u64, after: Option<u64>) -> bool {
    epoch == current && after.is_none_or(|old| epoch > old)
}
fn next(t: &Transfer, after: Option<u64>) -> Result<EpochJob, RuntimeError> {
    loop {
        if t.cancelled() {
            return Err(RuntimeError::Superseded);
        }
        if let Some(job) = t
            .signals
            .seek
            .pending
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .take()
        {
            if committed_job(
                job.id.epoch.get(),
                t.signals.seek.epoch.load(Ordering::Acquire),
                after,
            ) {
                return Ok(job);
            }
            continue;
        }
        if after.is_some() {
            let deadline = t
                .signals
                .refresh
                .deadline
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .ok_or(RuntimeError::Protocol)?;
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err(RuntimeError::Refresh(RefreshFailure::Timeout));
            }
            thread::park_timeout(remaining);
        } else {
            thread::park();
        }
    }
}
fn open_prepared(mut source: crate::cre::Opened, t: &Transfer) -> Result<Input, RuntimeError> {
    let encoded_length = source
        .length()
        .map_err(|_| RuntimeError::WorkerFailed)?
        .ok_or(RuntimeError::Protocol)?;
    let armed = Arc::new(AtomicU64::new(t.epoch.get()));
    let authority = armed.clone();
    let signals = t.signals.clone();
    source.interrupt(move || {
        signals.seek.epoch.load(Ordering::Acquire) != authority.load(Ordering::Acquire)
            || signals.refresh.interrupt.load(Ordering::Acquire)
            || signals.refresh.explicit_expiry.load(Ordering::Acquire)
    });
    let prefix = Prefix::new(encoded_length);
    t.signals.facts[4].fetch_add(1, Ordering::Relaxed);
    let context = InputContext::open_source(WitnessSource {
        source,
        prefix: prefix.clone(),
    })
    .map_err(|_| RuntimeError::WorkerFailed)?;
    let index = context
        .select_audio()
        .map_err(|_| RuntimeError::WorkerFailed)?;
    let decoder =
        AudioDecoder::from_stream(&context, index).map_err(|_| RuntimeError::WorkerFailed)?;
    crate::remote_scope(context.media_info(), decoder.info(), index)
        .map_err(|_| RuntimeError::Protocol)?;
    t.signals.facts[5].fetch_add(1, Ordering::Relaxed);
    Ok(Input {
        context,
        decoder,
        index,
        armed,
        encoded_length,
        prefix,
        packet: Packet::new().map_err(|_| RuntimeError::WorkerFailed)?,
        frame: DecodedAudioFrame::new().map_err(|_| RuntimeError::WorkerFailed)?,
    })
}
pub(super) fn produce(
    request: liteplayer_http::HttpSourceRequest,
    t: Transfer,
) -> Result<MediaReport, RuntimeError> {
    produce_inner(Some(request), None, t)
}
pub(super) fn produce_prepared(
    source: crate::cre::Opened,
    t: Transfer,
) -> Result<MediaReport, RuntimeError> {
    produce_inner(None, Some(source), t)
}
fn produce_inner(
    mut request: Option<liteplayer_http::HttpSourceRequest>,
    mut initial: Option<crate::cre::Opened>,
    mut t: Transfer,
) -> Result<MediaReport, RuntimeError> {
    struct PendingCleanup(Arc<Signals>);
    impl Drop for PendingCleanup {
        fn drop(&mut self) {
            self.0
                .seek
                .pending
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .take();
            self.0
                .refresh
                .candidate
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .take();
        }
    }
    let _cleanup = PendingCleanup(t.signals.clone());
    let mut baseline = None;
    let mut mapping = None;
    let mut input = None;
    let mut plan = None;
    let mut refreshing = false;
    loop {
        if t.cancelled() {
            t.report.cancelled = true;
            return Ok(t.report);
        }
        if input.is_none() {
            let opened = if let Some(source) = initial.take() {
                open_prepared(source, &t)
            } else {
                open(
                    request.as_ref().ok_or(RuntimeError::Protocol)?.clone(),
                    &t,
                    baseline.as_ref(),
                )
            };
            match opened {
                Ok(fresh) => {
                    let profile = Profile {
                        media: fresh.context.media_info().clone(),
                        decoder: fresh.decoder.info().clone(),
                        encoded_length: fresh.encoded_length,
                        prefix: fresh.prefix.clone(),
                    };
                    if crate::remote_scope(&profile.media, &profile.decoder, fresh.index).is_err() {
                        return Err(RuntimeError::Refresh(
                            RefreshFailure::RepresentationMismatch,
                        ));
                    }
                    if baseline
                        .as_ref()
                        .is_some_and(|old| !old.compatible(&profile))
                    {
                        return Err(RuntimeError::Refresh(
                            RefreshFailure::RepresentationMismatch,
                        ));
                    }
                    if baseline.is_none() {
                        baseline = Some(profile);
                    }
                    input = Some(fresh);
                    if refreshing {
                        let before_commit = t.signals.seek.epoch.load(Ordering::Acquire);
                        t.signals.refresh.prepared.store(true, Ordering::Release);
                        t.signals.wake.notify();
                        // Initial expiry has no output/media mapping yet. Control advances
                        // its constructing epoch, then acknowledges through prepared=false.
                        if !t.signals.constructed.load(Ordering::Acquire) {
                            while t.signals.refresh.prepared.load(Ordering::Acquire)
                                && !t.cancelled()
                            {
                                thread::park();
                            }
                            t.epoch = MediaTimelineEpoch::new(
                                t.signals.seek.epoch.load(Ordering::Acquire),
                            )
                            .ok_or(RuntimeError::Protocol)?;
                        } else {
                            let job = next(&t, Some(before_commit))?;
                            t.signals.primed.store(false, Ordering::Release);
                            t.epoch = job.id.epoch;
                            t.producer = job.producer;
                            t.started = job.applied;
                            plan = Some(job.plan);
                            t.report = MediaReport {
                                min_ring: crate::RING_FRAMES,
                                thread: Some(thread::current().id()),
                                ..Default::default()
                            };
                        }
                        refreshing = false;
                    }
                    t.signals.constructed();
                }
                Err(error) => {
                    let expired = t
                        .signals
                        .refresh
                        .explicit_expiry
                        .swap(false, Ordering::AcqRel);
                    if let Some(status) = reason(&t.signals).or_else(|| expired.then_some(1)) {
                        request = Some(candidate(&t, status)?);
                        refreshing = true;
                        continue;
                    }
                    return Err(error);
                }
            }
        }
        // A byte-source read interrupt is armed per media epoch, including Seek.
        let i = input.as_mut().expect("opened input");
        i.armed.store(t.epoch.get(), Ordering::Release);
        let result = seek::run_epoch(
            &mut i.context,
            &mut i.decoder,
            &mut i.packet,
            &mut i.frame,
            i.index,
            mapping,
            plan,
            &mut t,
            true,
        );
        if mapping.is_none() {
            mapping = t
                .signals
                .timeline
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .map(|d| d.mapping);
        }
        t.signals
            .seek
            .quiesced_epoch
            .store(t.epoch.get(), Ordering::Release);
        t.signals.wake.notify();
        if t.cancelled() {
            t.report.cancelled = true;
            return Ok(t.report);
        }
        if baseline.as_ref().is_some_and(|p| p.prefix.borrow().invalid) {
            return Err(RuntimeError::Refresh(
                RefreshFailure::RepresentationMismatch,
            ));
        }
        let expired = t
            .signals
            .refresh
            .explicit_expiry
            .swap(false, Ordering::AcqRel);
        if result.is_err() || expired || t.signals.refresh.interrupt.load(Ordering::Acquire) {
            if let Some(status) = reason(&t.signals).or_else(|| expired.then_some(1)) {
                drop(input.take());
                request = Some(candidate(&t, status)?);
                refreshing = true;
                continue;
            }
            if t.signals.seek.epoch.load(Ordering::Acquire) == t.epoch.get() {
                let expired = t.signals.refresh.preparing_io.load(Ordering::Acquire)
                    && t.signals
                        .refresh
                        .deadline
                        .lock()
                        .unwrap_or_else(|p| p.into_inner())
                        .is_some_and(|d| Instant::now() >= d);
                return Err(if expired {
                    RuntimeError::Refresh(RefreshFailure::Timeout)
                } else {
                    RuntimeError::SeekFailed
                });
            }
        }
        while t.signals.seek.epoch.load(Ordering::Acquire) == t.epoch.get() {
            if t.cancelled() {
                t.report.cancelled = true;
                return Ok(t.report);
            }
            if t.signals.finite.retire.load(Ordering::Acquire) == t.epoch.get() {
                t.report.sealed = true;
                return Ok(t.report);
            }
            if t.signals.refresh.explicit_expiry.load(Ordering::Acquire)
                || reason(&t.signals).is_some()
            {
                break;
            }
            let word = t.signals.gate.word();
            if word & 1 != 0 && t.signals.gate.acknowledge(word) {
                t.signals.wake.notify();
            }
            thread::park();
        }
        let expired = t
            .signals
            .refresh
            .explicit_expiry
            .swap(false, Ordering::AcqRel);
        if let Some(status) = reason(&t.signals).or_else(|| expired.then_some(1)) {
            drop(input.take());
            request = Some(candidate(&t, status)?);
            refreshing = true;
            continue;
        }
        let job = next(&t, None)?;
        t.epoch = job.id.epoch;
        t.producer = job.producer;
        t.started = job.applied;
        plan = Some(job.plan);
        t.signals.primed.store(false, Ordering::Release);
        t.report = MediaReport {
            min_ring: crate::RING_FRAMES,
            thread: Some(thread::current().id()),
            ..Default::default()
        };
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn profile(name: &str) -> Profile {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/ae2.19")
            .join(name);
        let bytes = std::fs::read(&path).unwrap();
        let input = InputContext::open_local(&path).unwrap();
        let index = input.select_audio().unwrap();
        let decoder = AudioDecoder::from_stream(&input, index).unwrap();
        Profile {
            media: input.media_info().clone(),
            decoder: decoder.info().clone(),
            encoded_length: bytes.len() as u64,
            prefix: {
                let p = Prefix::new(bytes.len() as u64);
                p.borrow_mut()
                    .bytes
                    .extend_from_slice(&bytes[..bytes.len().min(65536)]);
                p
            },
        }
    }
    #[test]
    fn fresh_source_cannot_consume_an_already_pending_old_source_seek_job() {
        assert!(!committed_job(2, 2, Some(2)));
        assert!(!committed_job(2, 3, Some(2)));
        assert!(committed_job(3, 3, Some(2)));
        assert!(committed_job(4, 4, Some(2)));
        assert!(!committed_job(3, 4, Some(2)));
        assert!(committed_job(2, 2, None));
    }
    #[test]
    fn codec_and_timeline_equality_alone_do_not_certify_same_representation() {
        let a = profile("a.m4a");
        let b = profile("b.m4a");
        assert_eq!(a.media, b.media);
        assert_eq!(a.decoder, b.decoder);
        assert!(a.prefix.borrow().bytes != b.prefix.borrow().bytes);
        assert!(!a.compatible(&b));
    }
    #[test]
    fn reopened_exact_representation_has_identical_bounded_witness() {
        let a = profile("a.m4a");
        let b = profile("a.m4a");
        assert!(a.compatible(&b));
        assert!(a.prefix.borrow().bytes.len() <= 65536);
    }
}
