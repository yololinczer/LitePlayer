//! Application-owned local bytes. Only the I/O worker owns the descriptor.
//! There is no FFmpeg/Python/Qt/output pointer on that worker, and no disk I/O
//! while holding the byte-window mutex. All allocations have fixed capacities.
#![forbid(unsafe_code)]
use crate::{
    MediaByteSource, SourceCapabilities, SourceError, SourceErrorKind, SourceOperation, SourceRead,
    SourceSeek,
};
use std::{
    fs::File,
    marker::PhantomData,
    os::unix::fs::FileExt,
    rc::Rc,
    sync::{
        Arc, Condvar, Mutex, MutexGuard, Weak,
        atomic::{AtomicBool, AtomicU8, Ordering},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

// Smallest capacity passing the LT2 72 kB/s, 250..1000 ms byte-path study.
// Playback certification is separately tied to the installed binary/profile.
pub const LOCAL_BYTE_CAPACITY: usize = 128 * 1024;
pub const LOCAL_READ_CHUNK: usize = 16 * 1024;
pub const LOCAL_LOW_WATERMARK: usize = LOCAL_BYTE_CAPACITY - 2 * LOCAL_READ_CHUNK;
pub const LOCAL_IO_STACK: usize = 128 * 1024;
/// One second studied storage stall plus 300 ms independent scheduling reserve.
/// The 96 KiB low watermark supports 1301.333 ms at the study's explicit
/// 1536-byte, 1024-sample, 48-kHz bound, after three packet exclusions.
pub const LOCAL_REQUIRED_MEDIA_LEAD_NS: u64 = 1_300_000_000;
const POLL: Duration = Duration::from_millis(5);
const RETIRE_WAIT: Duration = Duration::from_millis(1200);

/// Shared by every generation of ONE runtime. A blocked retired read retains
/// its reservation; replacing the source cannot accumulate detached workers.
#[derive(Clone, Default)]
pub struct LocalIoBudget(Arc<Budget>);
#[derive(Default)]
struct Budget {
    occupied: AtomicU8,
    active_low: AtomicU8,
}
struct Reservation {
    budget: LocalIoBudget,
    bit: u8,
}
impl LocalIoBudget {
    pub fn workers(&self) -> u32 {
        self.0.occupied.load(Ordering::Acquire).count_ones()
    }
    fn reserve(&self) -> Result<Reservation, SourceError> {
        for bit in [1, 2] {
            if self.0.occupied.fetch_or(bit, Ordering::AcqRel) & bit == 0 {
                return Ok(Reservation {
                    budget: self.clone(),
                    bit,
                });
            }
        }
        Err(error(
            SourceOperation::Open,
            SourceErrorKind::Io(std::io::ErrorKind::WouldBlock),
        ))
    }
}
impl Drop for Reservation {
    fn drop(&mut self) {
        self.budget
            .0
            .active_low
            .fetch_and(!self.bit, Ordering::AcqRel);
        self.budget
            .0
            .occupied
            .fetch_and(!self.bit, Ordering::AcqRel);
    }
}

/// Scalar evidence, issued by the bounded MOV inspector. Subtracting ALL layout
/// gaps, a partial packet, terminal trim and initial AAC overlap is conservative even across chunk boundaries.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct EncodedLeadModel {
    pub payload_start: u64,
    pub payload_end: u64,
    pub max_packet_bytes: u64,
    pub min_packet_samples: u64,
    pub sample_rate: u64,
    pub total_gap_bytes: u64,
}
impl EncodedLeadModel {
    pub fn lead_ns(self, position: u64, end: u64) -> u64 {
        if self.max_packet_bytes == 0
            || !matches!(self.sample_rate, 44100 | 48000)
            || !(1..=1024).contains(&self.min_packet_samples)
        {
            return 0;
        }
        let bytes = end
            .min(self.payload_end)
            .saturating_sub(position.max(self.payload_start))
            .saturating_sub(self.total_gap_bytes);
        let packets = (bytes / self.max_packet_bytes).saturating_sub(3);
        ((u128::from(packets) * u128::from(self.min_packet_samples) * 1_000_000_000)
            / u128::from(self.sample_rate))
        .min(u128::from(u64::MAX)) as u64
    }
}

#[derive(Clone, Copy, Debug, Default)]
pub struct LocalByteStatistics {
    pub generation: u64,
    pub position: u64,
    pub window_start: u64,
    pub window_end: u64,
    pub length: u64,
    pub buffered_bytes: usize,
    pub capacity: usize,
    pub file_bytes: u64,
    pub delivered_bytes: u64,
    pub read_calls: u64,
    pub read_ns: u64,
    pub max_read_ns: u64,
    pub consumer_wait_ns: u64,
    pub stale_discarded_bytes: u64,
    pub seeks: u64,
    pub local_seeks: u64,
    pub wraps: u64,
    pub prefetched_media_ns: u64,
    pub worker_exited: bool,
    pub failure: Option<SourceError>,
}
#[derive(Clone)]
pub struct LocalByteMonitor(Weak<Shared>);
impl LocalByteMonitor {
    /// Owner/control thread only, after Source Shift commitment. Protection and
    /// prefilling already existed before Ready; this changes scheduling priority.
    pub fn activate(&self) {
        if let Some(shared) = self.0.upgrade() {
            shared.active.store(true, Ordering::Release);
            shared.priority(&shared.lock());
            shared.changed.notify_all();
        }
    }

    pub fn statistics(&self) -> Option<LocalByteStatistics> {
        let owner = self.0.upgrade()?;
        let s = owner.lock();
        Some(LocalByteStatistics {
            generation: s.generation,
            position: s.position,
            window_start: s.start,
            window_end: s.end,
            length: s.length,
            buffered_bytes: (s.end - s.position) as usize,
            capacity: s.bytes.len(),
            prefetched_media_ns: s.lead.lead_ns(s.position, s.end),
            worker_exited: s.exited,
            failure: s.failure,
            ..s.stats
        })
    }
}
struct State {
    bytes: Box<[u8]>,
    start: u64,
    end: u64,
    position: u64,
    generation: u64,
    length: u64,
    cancelled: bool,
    exited: bool,
    failure: Option<SourceError>,
    filling: bool,
    lead: EncodedLeadModel,
    stats: LocalByteStatistics,
}
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
    active: AtomicBool,
    budget: LocalIoBudget,
    bit: u8,
    // Last field: release the reservation only AFTER the byte storage and all
    // owner/worker/temporary monitor references have been destroyed. A worker
    // panic must not leave an uncharged retained facade/window behind.
    _reservation: Reservation,
}
const _: () = assert!(size_of::<Shared>() + size_of::<AsyncLocalByteSource>() < 4096);
impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|p| p.into_inner())
    }
    fn priority(&self, s: &State) {
        if !s.cancelled
            && s.end < s.length
            && self.active.load(Ordering::Acquire)
            && s.end - s.position < (s.bytes.len() - 2 * LOCAL_READ_CHUNK) as u64
        {
            self.budget
                .0
                .active_low
                .fetch_or(self.bit, Ordering::AcqRel);
        } else {
            self.budget
                .0
                .active_low
                .fetch_and(!self.bit, Ordering::AcqRel);
        }
    }
}
fn error(operation: SourceOperation, kind: SourceErrorKind) -> SourceError {
    SourceError::new(operation, kind)
}
fn elapsed_ns(started: Instant) -> u64 {
    started.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64
}

/// Media-thread confined facade. No raw file handle is reachable from AVIO.
pub struct AsyncLocalByteSource {
    file: Option<Arc<LocalFile>>,
    shared: Arc<Shared>,
    worker: Option<JoinHandle<()>>,
    cancel: Box<dyn Fn() -> bool>,
    interrupt: Box<dyn Fn() -> bool>,
    prefill: bool,
    _confined: PhantomData<Rc<()>>,
}
struct LocalFile(File);
impl Drop for LocalFile {
    fn drop(&mut self) {
        crate::source_event(1, 1);
    }
}
impl StorageReader for Arc<LocalFile> {
    fn read_at(&mut self, bytes: &mut [u8], offset: u64) -> std::io::Result<usize> {
        FileExt::read_at(&self.0, bytes, offset)
    }
}
impl AsyncLocalByteSource {
    /// Fresh fstat of the SAME descriptor for pre-construction authority checks.
    /// The media facade exposes no regular-file read operation.
    pub fn metadata(&self) -> Result<std::fs::Metadata, SourceError> {
        self.check(SourceOperation::Size)?;
        self.file
            .as_ref()
            .ok_or_else(|| error(SourceOperation::Size, SourceErrorKind::Unsupported))?
            .0
            .metadata()
            .map_err(|e| SourceError::io(SourceOperation::Size, e))
    }

    pub(crate) fn from_file(
        file: File,
        length: u64,
        position: u64,
        cancel: Box<dyn Fn() -> bool>,
        budget: LocalIoBudget,
        active: bool,
    ) -> Result<Self, SourceError> {
        let file = Arc::new(LocalFile(file));
        let mut owner = Self::start(
            file.clone(),
            length,
            position,
            cancel,
            budget,
            active,
            LOCAL_BYTE_CAPACITY,
        )?;
        owner.file = Some(file);
        Ok(owner)
    }

    fn start(
        reader: impl StorageReader,
        length: u64,
        position: u64,
        cancel: Box<dyn Fn() -> bool>,
        budget: LocalIoBudget,
        active: bool,
        capacity: usize,
    ) -> Result<Self, SourceError> {
        let reservation = budget.reserve()?;
        let shared = Arc::new(Shared {
            state: Mutex::new(State {
                bytes: vec![0; capacity].into_boxed_slice(),
                start: position,
                end: position,
                position,
                generation: 1,
                length,
                cancelled: false,
                exited: false,
                failure: None,
                filling: true,
                lead: EncodedLeadModel::default(),
                stats: LocalByteStatistics::default(),
            }),
            changed: Condvar::new(),
            active: AtomicBool::new(active),
            budget,
            bit: reservation.bit,
            _reservation: reservation,
        });
        let owner = shared.clone();
        let worker = thread::Builder::new()
            .name("liteplayer-file".into())
            .stack_size(LOCAL_IO_STACK)
            .spawn(move || {
                // Panic also releases the reservation and wakes a byte consumer.
                struct Exit(Arc<Shared>);
                impl Drop for Exit {
                    fn drop(&mut self) {
                        let mut s = self.0.lock();
                        s.exited = true;
                        if !s.cancelled && s.end < s.length && s.failure.is_none() {
                            s.failure =
                                Some(error(SourceOperation::Read, SourceErrorKind::Panicked));
                        }
                        self.0.priority(&s);
                        self.0.changed.notify_all();
                    }
                }
                let _exit = Exit(owner.clone());
                fill(&owner, reader);
            })
            .map_err(|e| SourceError::io(SourceOperation::Open, e))?;
        Ok(Self {
            file: None,
            shared,
            worker: Some(worker),
            cancel,
            interrupt: Box::new(|| false),
            prefill: true,
            _confined: PhantomData,
        })
    }
    pub fn monitor(&self) -> LocalByteMonitor {
        LocalByteMonitor(Arc::downgrade(&self.shared))
    }
    pub fn set_lead_model(&mut self, lead: EncodedLeadModel) {
        self.shared.lock().lead = lead;
    }
    pub fn set_interrupt(&mut self, interrupt: impl Fn() -> bool + 'static) {
        self.interrupt = Box::new(interrupt);
    }
    fn check(&self, op: SourceOperation) -> Result<(), SourceError> {
        if self.cancelled() {
            Err(error(op, SourceErrorKind::Cancelled))
        } else if (self.interrupt)() {
            Err(error(op, SourceErrorKind::Superseded))
        } else {
            Ok(())
        }
    }
}

// Private/test-substitutable storage boundary. Production has only File::read_at.
trait StorageReader: Send + 'static {
    fn read_at(&mut self, bytes: &mut [u8], offset: u64) -> std::io::Result<usize>;
}
impl StorageReader for File {
    fn read_at(&mut self, bytes: &mut [u8], offset: u64) -> std::io::Result<usize> {
        FileExt::read_at(self, bytes, offset)
    }
}
fn fill(shared: &Shared, mut reader: impl StorageReader) {
    let mut scratch = [0u8; LOCAL_READ_CHUNK];
    loop {
        let mut s = shared.lock();
        shared.priority(&s);
        // Retain consumed bytes for local backwards AVIO seeks until space is
        // needed. Absolute modulo offsets make wrap independent of seek history.
        if s.end - s.start + LOCAL_READ_CHUNK as u64 > s.bytes.len() as u64 {
            s.start = s.position;
        }
        let free = s.bytes.len() - (s.end - s.start) as usize;
        if s.cancelled {
            return;
        }
        if free == 0 {
            s.filling = false;
        }
        if s.end - s.position <= (s.bytes.len() - 2 * LOCAL_READ_CHUNK) as u64 {
            s.filling = true;
        }
        if s.failure.is_some() || s.end >= s.length || free == 0 || !s.filling {
            drop(shared.changed.wait(s).unwrap_or_else(|p| p.into_inner()));
            continue;
        }
        if !shared.active.load(Ordering::Acquire)
            && shared.budget.0.active_low.load(Ordering::Acquire) != 0
        {
            drop(
                shared
                    .changed
                    .wait_timeout(s, POLL)
                    .unwrap_or_else(|p| p.into_inner()),
            );
            continue;
        }
        let generation = s.generation;
        let offset = s.end;
        let n = ((s.length - offset)
            .min(LOCAL_READ_CHUNK as u64)
            .min(free as u64)) as usize;
        drop(s);
        let started = Instant::now();
        let result = reader.read_at(&mut scratch[..n], offset);
        let duration = elapsed_ns(started);
        let mut s = shared.lock();
        s.stats.read_calls += 1;
        s.stats.read_ns = s.stats.read_ns.saturating_add(duration);
        s.stats.max_read_ns = s.stats.max_read_ns.max(duration);
        let count = result.as_ref().copied().unwrap_or(0);
        s.stats.file_bytes = s.stats.file_bytes.saturating_add(count as u64);
        if s.cancelled {
            return;
        }
        if s.generation != generation {
            s.stats.stale_discarded_bytes += count as u64;
            continue;
        }
        match result {
            Ok(count) if count > 0 && count <= n => {
                let at = (offset % s.bytes.len() as u64) as usize;
                let first = count.min(s.bytes.len() - at);
                s.bytes[at..at + first].copy_from_slice(&scratch[..first]);
                s.bytes[..count - first].copy_from_slice(&scratch[first..count]);
                if count > first {
                    s.stats.wraps += 1;
                }
                s.end += count as u64;
            }
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            Err(e) => s.failure = Some(SourceError::io(SourceOperation::Read, e)),
            _ => {
                s.failure = Some(error(
                    SourceOperation::Read,
                    SourceErrorKind::Io(std::io::ErrorKind::UnexpectedEof),
                ))
            }
        }
        shared.priority(&s);
        shared.changed.notify_all();
    }
}
impl MediaByteSource for AsyncLocalByteSource {
    fn capabilities(&self) -> SourceCapabilities {
        SourceCapabilities {
            seekable: true,
            known_length: true,
        }
    }
    fn cancelled(&self) -> bool {
        (self.cancel)()
    }
    fn failure(&self) -> Option<SourceError> {
        self.shared.lock().failure
    }
    fn position(&self) -> u64 {
        self.shared.lock().position
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        self.check(SourceOperation::Size)?;
        Ok(Some(self.shared.lock().length))
    }
    fn read(&mut self, destination: &mut [u8]) -> SourceRead {
        if destination.is_empty() {
            return SourceRead::Failure(error(SourceOperation::Read, SourceErrorKind::EmptyBuffer));
        }
        let started = Instant::now();
        let mut waiting = false;
        loop {
            if let Err(e) = self.check(SourceOperation::Read) {
                return if e.kind == SourceErrorKind::Cancelled {
                    SourceRead::Cancelled
                } else {
                    SourceRead::Failure(e)
                };
            }
            let mut s = self.shared.lock();
            if let Some(e) = s.failure {
                return SourceRead::Failure(e);
            }
            if s.position >= s.length {
                return SourceRead::Eof;
            }
            let available = (s.end - s.position) as usize;
            if available > 0 && (!self.prefill || available == s.bytes.len() || s.end == s.length) {
                self.prefill = false;
                let count = available.min(destination.len()).min(LOCAL_READ_CHUNK);
                let at = (s.position % s.bytes.len() as u64) as usize;
                let first = count.min(s.bytes.len() - at);
                destination[..first].copy_from_slice(&s.bytes[at..at + first]);
                destination[first..count].copy_from_slice(&s.bytes[..count - first]);
                s.position += count as u64;
                s.stats.delivered_bytes += count as u64;
                if waiting {
                    s.stats.consumer_wait_ns =
                        s.stats.consumer_wait_ns.saturating_add(elapsed_ns(started));
                }
                self.shared.priority(&s);
                self.shared.changed.notify_all();
                return SourceRead::Data(count);
            }
            waiting = true;
            drop(
                self.shared
                    .changed
                    .wait_timeout(s, POLL)
                    .unwrap_or_else(|p| p.into_inner()),
            );
        }
    }
    fn seek(&mut self, target: SourceSeek) -> Result<u64, SourceError> {
        self.check(SourceOperation::Seek)?;
        let mut s = self.shared.lock();
        let value = match target {
            SourceSeek::Start(n) => Some(n),
            SourceSeek::Current(n) => s.position.checked_add_signed(n),
            SourceSeek::End(n) => s.length.checked_add_signed(n),
        }
        .filter(|n| *n <= s.length)
        .ok_or_else(|| error(SourceOperation::Seek, SourceErrorKind::InvalidSeek))?;
        s.stats.seeks += 1;
        if value >= s.start && value <= s.end {
            s.stats.local_seeks += 1;
        } else {
            s.generation = s
                .generation
                .checked_add(1)
                .ok_or_else(|| error(SourceOperation::Seek, SourceErrorKind::Overflow))?;
            s.start = value;
            s.end = value;
            s.filling = true;
            self.prefill = true;
        }
        s.position = value;
        self.shared.priority(&s);
        self.shared.changed.notify_all();
        Ok(value)
    }
}
impl Drop for AsyncLocalByteSource {
    fn drop(&mut self) {
        let deadline = Instant::now() + RETIRE_WAIT;
        let mut s = self.shared.lock();
        s.cancelled = true;
        s.generation = s.generation.saturating_add(1);
        self.shared.priority(&s);
        self.shared.changed.notify_all();
        while !s.exited && Instant::now() < deadline {
            s = self
                .shared
                .changed
                .wait_timeout(s, deadline.saturating_duration_since(Instant::now()))
                .unwrap_or_else(|p| p.into_inner())
                .0;
        }
        let exited = s.exited;
        drop(s);
        if exited && let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
        // Beyond the supported envelope the thread retains the descriptor,
        // window and reservation, never an AVIO/decoder pointer. The budget
        // prevents unbounded replacement. OS read completion releases them.
    }
}

#[cfg(test)]
mod tests;
