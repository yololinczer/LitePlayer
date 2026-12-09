//! FFmpeg 8.1.3 custom-I/O boundary. See the frozen exact-source ownership audit.
use super::sys;
use crate::{
    FfmpegError, MediaByteSource, SourceError, SourceErrorKind, SourceOperation, SourceRead,
    SourceSeek,
};
use std::{
    cell::Cell,
    ffi::c_void,
    panic::{AssertUnwindSafe, catch_unwind},
    ptr::NonNull,
};

const BUFFER_SIZE: i32 = 32 * 1024;

struct State {
    source: Box<dyn MediaByteSource>,
    failure: Option<SourceError>,
    interrupted: Cell<bool>,
    panic_payload: Option<Box<dyn std::any::Any + Send>>,
}

impl State {
    fn error(&mut self, error: SourceError) -> i32 {
        // Unsupported size/seek and rejected offsets are normal capability
        // responses. Actual source failures remain sticky even if a demuxer
        // swallows the callback error during probing or reports EOF instead.
        let capability_reply = matches!(
            error.operation,
            SourceOperation::Seek | SourceOperation::Size
        ) && matches!(
            error.kind,
            SourceErrorKind::Unsupported | SourceErrorKind::InvalidSeek | SourceErrorKind::Overflow
        );
        if !capability_reply && error.kind != SourceErrorKind::Superseded {
            self.failure.get_or_insert(error);
        }
        crate::source_event(9, 1);
        match error.kind {
            SourceErrorKind::Cancelled => sys::AVERROR_EXIT,
            SourceErrorKind::Superseded => {
                // n8.1.3 fill_buffer stores every negative error EXCEPT EOF
                // permanently in pb->error. Quiesce this superseded C call
                // with EOF, but expose typed Superseded to Rust below. No
                // demux EOF can escape to a current media epoch.
                self.interrupted.set(true);
                sys::AVERROR_EOF
            }
            SourceErrorKind::Panicked => sys::AVERROR_BUG,
            SourceErrorKind::Unsupported => sys::AVERROR(sys::ENOSYS),
            SourceErrorKind::InvalidSeek
            | SourceErrorKind::Overflow
            | SourceErrorKind::EmptyBuffer
            | SourceErrorKind::InvalidRead => sys::AVERROR(sys::EINVAL),
            _ => sys::AVERROR(error.raw_os_error.filter(|n| *n > 0).unwrap_or(sys::EIO)),
        }
    }
    fn check(&mut self, operation: SourceOperation) -> Result<(), SourceError> {
        if let Some(error) = self.failure {
            return Err(error);
        }
        if self.interrupted.get() {
            return Err(SourceError::new(operation, SourceErrorKind::Superseded));
        }
        if let Some(error) = self.source.failure() {
            return Err(error);
        }
        if self.source.cancelled() {
            return Err(SourceError::new(operation, SourceErrorKind::Cancelled));
        }
        Ok(())
    }
    fn boundary(&mut self, operation: SourceOperation, f: impl FnOnce(&mut Self) -> i64) -> i64 {
        match catch_unwind(AssertUnwindSafe(|| f(self))) {
            Ok(result) => result,
            Err(payload) => {
                // Even the panic payload's destructor must run outside C.
                // Keep it in this terminally failed owner, then drop it after
                // native teardown/source on the ordinary Rust destruction path.
                self.panic_payload = Some(payload);
                i64::from(self.error(SourceError::new(operation, SourceErrorKind::Panicked)))
            }
        }
    }
}

// Keep allocation ownership without moving/reborrowing a Box after its pointer
// has escaped to C. Rust's Box aliasing rules forbid retaining that earlier
// pointer across Box moves; into_raw/from_raw is the explicit FFI ownership pair.
struct StateOwner {
    raw: NonNull<State>,
}
impl StateOwner {
    fn new(source: Box<dyn MediaByteSource>) -> Self {
        let state = Box::new(State {
            source,
            failure: None,
            interrupted: Cell::new(false),
            panic_payload: None,
        });
        Self {
            raw: NonNull::new(Box::into_raw(state)).expect("Box allocation is non-null"),
        }
    }
    fn opaque(&self) -> *mut c_void {
        self.raw.as_ptr().cast()
    }
    fn get(&self) -> &State {
        // SAFETY: this sole owner keeps the into_raw allocation alive. Reads
        // occur only outside synchronous FFmpeg calls, never during a callback.
        unsafe { self.raw.as_ref() }
    }
}
impl Drop for StateOwner {
    fn drop(&mut self) {
        // SAFETY: unique matching into_raw allocation; AVFormatContext and AVIO
        // have already been destroyed (or never created on construction failure).
        // No callback can access opaque again. Reconstruct exactly once to drop
        // source/FD and then panic payload, outside C.
        unsafe { drop(Box::from_raw(self.raw.as_ptr())) };
    }
}

pub(super) struct CustomAvio {
    raw: NonNull<sys::AVIOContext>,
    state: StateOwner,
}

impl CustomAvio {
    pub(super) fn new(source: Box<dyn MediaByteSource>) -> Result<Self, FfmpegError> {
        let seekable = source.capabilities().seekable;
        let state = StateOwner::new(source);
        // SAFETY: positive bounded size; ownership transfers to this AVIO owner.
        let buffer = unsafe { sys::av_malloc(BUFFER_SIZE as usize) }.cast::<u8>();
        if buffer.is_null() {
            return Err(FfmpegError::AvioAllocation);
        }
        // SAFETY: av_malloc buffer has BUFFER_SIZE writable bytes. The stable
        // Box address remains alive until after format/context and AVIO teardown.
        // Callbacks execute synchronously on this sole input's owner thread.
        let raw = unsafe {
            sys::avio_alloc_context(
                buffer,
                BUFFER_SIZE,
                0,
                state.opaque(),
                Some(read),
                None,
                Some(seek),
            )
        };
        let Some(mut raw) = NonNull::new(raw) else {
            // SAFETY: allocation failed, so no AVIO context took buffer ownership.
            unsafe { sys::av_free(buffer.cast()) };
            return Err(FfmpegError::AvioAllocation);
        };
        // SAFETY: exclusively owned initialized context; callback presence alone
        // must not incorrectly advertise seeking for a non-seekable source.
        unsafe {
            raw.as_mut().seekable = if seekable {
                sys::AVIO_SEEKABLE_NORMAL
            } else {
                0
            }
        };
        crate::source_event(2, 1);
        Ok(Self { raw, state })
    }
    pub(super) fn raw(&self) -> *mut sys::AVIOContext {
        self.raw.as_ptr()
    }
    pub(super) fn clear_interrupt_for_seek(&self) {
        // Only a new explicit demux Seek consumes this nonterminal handoff.
        // Source terminal failures and cancellation remain independently sticky.
        self.state.get().interrupted.set(false);
    }
    pub(super) fn check(&self) -> Result<(), FfmpegError> {
        if let Some(error) = self.state.get().failure {
            return Err(FfmpegError::Source(error));
        }
        if self.state.get().interrupted.get() {
            return Err(FfmpegError::Source(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::Superseded,
            )));
        }
        if let Some(error) = self.state.get().source.failure() {
            return Err(FfmpegError::Source(error));
        }
        if self.state.get().source.cancelled() {
            return Err(FfmpegError::Source(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::Cancelled,
            )));
        }
        Ok(())
    }
}

impl Drop for CustomAvio {
    fn drop(&mut self) {
        let mut raw = self.raw.as_ptr();
        // SAFETY: format is already closed. FFmpeg may replace/free the original
        // buffer, so free the CURRENT buffer exactly once. In n8.1.3
        // avio_context_free frees the context, not that buffer. State/source/FD
        // remain alive through both frees and are dropped afterwards by Rust.
        unsafe {
            sys::av_free((*raw).buffer.cast());
            (*raw).buffer = std::ptr::null_mut();
            sys::avio_context_free(&mut raw);
        }
        crate::source_event(3, 1);
    }
}

unsafe extern "C" fn read(opaque: *mut c_void, buffer: *mut u8, length: i32) -> i32 {
    if opaque.is_null() || buffer.is_null() || length <= 0 {
        return sys::AVERROR(sys::EINVAL);
    }
    // SAFETY: only our live AVIO invokes this callback; opaque is the stable
    // exclusively borrowed State and buffer is FFmpeg's writable length slice.
    let state = unsafe { &mut *opaque.cast::<State>() };
    state.boundary(SourceOperation::Read, |state| {
        if let Err(error) = state.check(SourceOperation::Read) {
            return i64::from(state.error(error));
        }
        // SAFETY: FFmpeg's callback contract supplies length writable bytes for
        // this call only. The source cannot retain the borrowed slice safely.
        let destination = unsafe { std::slice::from_raw_parts_mut(buffer, length as usize) };
        crate::source_event(4, 1);
        let result = state.source.read(destination);
        if let Err(error) = state.check(SourceOperation::Read) {
            return i64::from(state.error(error));
        }
        i64::from(match result {
            SourceRead::Data(n) if n > 0 && n <= length as usize => {
                crate::source_event(5, n as u64);
                n as i32
            }
            SourceRead::Data(_) => state.error(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::InvalidRead,
            )),
            SourceRead::Eof => {
                crate::source_event(8, 1);
                sys::AVERROR_EOF
            }
            SourceRead::Cancelled => state.error(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::Cancelled,
            )),
            SourceRead::Failure(error) => {
                // Capability refusals during read are terminal. Explicit media
                // supersession is the sole nonterminal exception.
                if error.kind != SourceErrorKind::Superseded {
                    state.failure.get_or_insert(error);
                }
                state.error(error)
            }
        })
    }) as i32
}

unsafe extern "C" fn seek(opaque: *mut c_void, offset: i64, whence: i32) -> i64 {
    if opaque.is_null() {
        return i64::from(sys::AVERROR(sys::EINVAL));
    }
    // SAFETY: same stable exclusive State contract as read; no native alias or
    // source borrow escapes the synchronous callback.
    let state = unsafe { &mut *opaque.cast::<State>() };
    state.boundary(SourceOperation::Seek, |state| {
        if let Err(error) = state.check(SourceOperation::Seek) {
            return i64::from(state.error(error));
        }
        let base = whence & !sys::AVSEEK_FORCE;
        crate::source_event(if base == sys::AVSEEK_SIZE { 7 } else { 6 }, 1);
        let result = if base == sys::AVSEEK_SIZE {
            state.source.length().and_then(|n| {
                n.ok_or(SourceError::new(
                    SourceOperation::Size,
                    SourceErrorKind::Unsupported,
                ))
            })
        } else if !state.source.capabilities().seekable {
            Err(SourceError::new(
                SourceOperation::Seek,
                SourceErrorKind::Unsupported,
            ))
        } else {
            match base {
                sys::SEEK_SET if offset >= 0 => state.source.seek(SourceSeek::Start(offset as u64)),
                sys::SEEK_CUR => state.source.seek(SourceSeek::Current(offset)),
                sys::SEEK_END => state.source.seek(SourceSeek::End(offset)),
                _ => Err(SourceError::new(
                    SourceOperation::Seek,
                    SourceErrorKind::InvalidSeek,
                )),
            }
        };
        if let Err(error) = state.check(SourceOperation::Seek) {
            return i64::from(state.error(error));
        }
        match result {
            Ok(n) => i64::try_from(n).unwrap_or_else(|_| {
                i64::from(state.error(SourceError::new(
                    SourceOperation::Seek,
                    SourceErrorKind::Overflow,
                )))
            }),
            Err(error) => i64::from(state.error(error)),
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn opaque_allocation_remains_owned_across_rust_owner_moves() {
        let _guard = crate::ffi::INPUT_TEST_LOCK.lock().unwrap();
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/audio.m4a");
        let source = crate::FileByteSource::open(&path).unwrap();
        let owner = StateOwner::new(Box::new(source));
        let opaque = owner.opaque();
        let mut owners = vec![owner];
        let owner = owners.pop().unwrap();
        assert_eq!(opaque, owner.opaque());
        let mut bytes = [0_u8; 4];
        // SAFETY: owned into_raw allocation survives the owner moves. No native
        // AVIO/context exists in this test; callback borrow ends before get().
        assert_eq!(unsafe { read(opaque, bytes.as_mut_ptr(), 4) }, 4);
        assert_eq!(owner.get().source.position(), 4);
        drop(owner); // matching from_raw once, no retained callback afterwards.
    }

    #[test]
    fn force_and_size_query_preserve_position_and_use_binding_constants() {
        let _guard = crate::ffi::INPUT_TEST_LOCK.lock().unwrap();
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/audio.m4a");
        let source = crate::FileByteSource::open(&path).unwrap();
        let size = path.metadata().unwrap().len() as i64;
        let owner = CustomAvio::new(Box::new(source)).unwrap();
        let opaque = owner.state.opaque();
        // SAFETY: test calls our private callbacks with this live owner's stable
        // opaque and documented whence flags; no aliases are accessed concurrently.
        unsafe {
            assert_eq!(seek(opaque, 10, sys::SEEK_SET | sys::AVSEEK_FORCE), 10);
            assert_eq!(seek(opaque, 0, sys::AVSEEK_SIZE | sys::AVSEEK_FORCE), size);
            assert_eq!(owner.state.get().source.position(), 10);
            assert_eq!(
                seek(opaque, -11, sys::SEEK_CUR),
                i64::from(sys::AVERROR(sys::EINVAL))
            );
            assert_eq!(owner.state.get().source.position(), 10);
            assert_eq!(
                seek(opaque, i64::MAX, sys::SEEK_END),
                i64::from(sys::AVERROR(sys::EINVAL))
            );
            assert_eq!(seek(opaque, -1, sys::SEEK_END), size - 1);
        }
    }
}
