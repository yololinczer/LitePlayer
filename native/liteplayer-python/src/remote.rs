//! Bounded, independently cancellable preparation. No PipeWire host or Python callbacks.
use super::*;
use liteplayer_ffmpeg::*;
use liteplayer_http::{HttpByteSource, HttpObserver};
use std::{
    cell::Cell,
    rc::Rc,
    sync::{Arc, atomic::AtomicBool},
    time::{Duration, Instant},
};
const BYTE_LIMIT: u64 = 2 * 1024 * 1024;
#[pyclass(frozen)]
#[derive(Default)]
pub struct ProbeCancellation(Arc<AtomicBool>);
#[pymethods]
impl ProbeCancellation {
    #[new]
    fn new() -> Self {
        Self::default()
    }
    fn cancel(&self) {
        self.0.store(true, Ordering::Release);
    }
}
#[pyclass(frozen, get_all)]
#[derive(Default)]
pub struct NativeRemoteCapability {
    can_play: bool,
    can_seek: bool,
    reason: String,
    container: String,
    codec: String,
    profile: i32,
    sample_rate: Option<u32>,
    channels: Option<u32>,
    duration_ns: Option<u64>,
    length: Option<u64>,
    range_validated: bool,
    bytes_read: u64,
    network_bytes: u64,
    requests: u64,
    elapsed_ns: u64,
}
struct Limited {
    inner: HttpByteSource,
    observer: HttpObserver,
    read: Rc<Cell<u64>>,
    seeks: u8,
    exhausted: Rc<Cell<bool>>,
}
impl Limited {
    fn over(&self) -> bool {
        self.exhausted.get()
            || self
                .observer
                .snapshot()
                .is_some_and(|s| s.bytes_received > BYTE_LIMIT)
    }
    fn error(&self) -> SourceError {
        self.exhausted.set(true);
        SourceError::new(SourceOperation::Read, SourceErrorKind::InvalidRead)
    }
}
impl MediaByteSource for Limited {
    fn capabilities(&self) -> SourceCapabilities {
        self.inner.capabilities()
    }
    fn position(&self) -> u64 {
        self.inner.position()
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        self.inner.length()
    }
    fn cancelled(&self) -> bool {
        self.exhausted.get() || self.inner.cancelled()
    }
    fn failure(&self) -> Option<SourceError> {
        if self.over() {
            Some(self.error())
        } else {
            self.inner.failure()
        }
    }
    fn read(&mut self, dst: &mut [u8]) -> SourceRead {
        if self.over() || self.read.get() >= BYTE_LIMIT {
            return SourceRead::Failure(self.error());
        }
        let n = dst.len().min((BYTE_LIMIT - self.read.get()) as usize);
        let result = self.inner.read(&mut dst[..n]);
        if let SourceRead::Data(n) = result {
            self.read.set(self.read.get() + n as u64);
        }
        if self.over() {
            SourceRead::Failure(self.error())
        } else {
            result
        }
    }
    fn seek(&mut self, to: SourceSeek) -> Result<u64, SourceError> {
        if self.over() || self.seeks >= 16 {
            return Err(self.error());
        }
        self.seeks += 1;
        self.inner.seek(to)
    }
}
fn probe(
    request: liteplayer_http::HttpSourceRequest,
    cancel: Arc<AtomicBool>,
) -> NativeRemoteCapability {
    let start = Instant::now();
    let deadline = start + Duration::from_secs(8);
    let observer = request.observer();
    let consumed = Rc::new(Cell::new(0));
    let exhausted = Rc::new(Cell::new(false));
    let mut result = NativeRemoteCapability {
        reason: "ProbeFailed".into(),
        ..Default::default()
    };
    let flag = cancel.clone();
    if let Ok(mut source) = HttpByteSource::open_cancellable(request, move || {
        flag.load(Ordering::Acquire) || Instant::now() >= deadline
    }) {
        result.length = source.length().ok().flatten();
        let length = result.length.unwrap_or(0);
        // Prove a nonzero206 Range before granting seek eligibility. Do not
        // interpret Accept-Ranges or a filename as a capability certificate.
        result.range_validated = length > 1
            && source.capabilities().seekable
            && source.seek(SourceSeek::Start(length / 2)).is_ok()
            && source.seek(SourceSeek::Start((length / 4).max(1))).is_ok()
            && observer.snapshot().is_some_and(|s| s.range_requests > 0)
            && source.seek(SourceSeek::Start(0)).is_ok();
        if result.range_validated {
            let limited = Limited {
                inner: source,
                observer: observer.clone(),
                read: consumed.clone(),
                seeks: 0,
                exhausted: exhausted.clone(),
            };
            if let Ok(input) = InputContext::open_source(limited) {
                result.container = input.media_info().container_name.clone();
                if let Ok(index) = input.select_audio() {
                    let stream = &input.media_info().streams[index.as_usize()];
                    result.codec = stream.codec_name.clone();
                    result.profile = stream.codec_profile;
                    result.reason = if result.container.split(',').any(|n| n == "mov") {
                        "UnsupportedCodec"
                    } else {
                        "UnsupportedContainer"
                    }
                    .into();
                    if let Ok(decoder) = AudioDecoder::from_stream(&input, index) {
                        result.sample_rate = decoder.info().sample_rate;
                        result.channels = decoder.info().channels;
                        match liteplayer_runtime::remote_scope(
                            input.media_info(),
                            decoder.info(),
                            index,
                        ) {
                            Ok((rate, samples)) => {
                                result.duration_ns = u64::try_from(
                                    u128::from(samples) * 1_000_000_000 / u128::from(rate),
                                )
                                .ok();
                                result.can_play = true;
                                result.can_seek = true;
                                result.reason = "Eligible".into();
                            }
                            Err(reason) => result.reason = reason.into(),
                        }
                    }
                }
            }
        } else {
            result.reason = "SeekCapabilityInsufficient".into();
        }
    }
    // Input/AVIO/source have all dropped; observer has fixed facts only.
    if let Some(stats) = observer.snapshot() {
        result.network_bytes = stats.bytes_received;
        result.requests = stats.requests;
        if stats
            .failure
            .is_some_and(|f| matches!(f.status, Some(401 | 403)))
        {
            result.reason = "AuthorizationExpired".into();
            result.can_play = false;
            result.can_seek = false;
        }
    }
    result.bytes_read = consumed.get();
    result.elapsed_ns = start.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64;
    if exhausted.get() || result.network_bytes > BYTE_LIMIT {
        result.reason = "ProbeBudgetExceeded".into();
        result.can_play = false;
        result.can_seek = false;
    }
    if cancel.load(Ordering::Acquire) || Instant::now() >= deadline {
        result.reason = "ProbeCancelledOrTimeout".into();
        result.can_play = false;
        result.can_seek = false;
    }
    result
}
#[pyfunction]
#[pyo3(signature=(url, headers=Vec::new(), ca_pem=None, cancellation=None))]
pub fn inspect_remote(
    py: Python<'_>,
    url: &str,
    headers: Vec<(String, String)>,
    ca_pem: Option<Vec<u8>>,
    cancellation: Option<PyRef<'_, ProbeCancellation>>,
) -> PyResult<NativeRemoteCapability> {
    let request = super::http_request(url, headers, ca_pem)?;
    let cancel = cancellation.map_or_else(|| Arc::new(AtomicBool::new(false)), |c| c.0.clone());
    py.detach(move || {
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| probe(request, cancel)))
    })
    .map_err(|_| PyRuntimeError::new_err("NativeProbeFailed"))
}
