//! Owned, synchronous byte input. Implementations must use bounded operations or
//! cooperate with cancellation; this contract does not interrupt kernel file I/O.
#![forbid(unsafe_code)]

use std::{
    fs::File,
    io::{Read, Seek, SeekFrom},
    marker::PhantomData,
    path::Path,
    rc::Rc,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SourceCapabilities {
    pub seekable: bool,
    pub known_length: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SourceSeek {
    Start(u64),
    Current(i64),
    End(i64),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SourceOperation {
    Open,
    Read,
    Seek,
    Size,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SourceErrorKind {
    Io(std::io::ErrorKind),
    NotRegularFile,
    EmptyBuffer,
    InvalidRead,
    InvalidSeek,
    Overflow,
    Unsupported,
    Cancelled,
    /// Cooperative media-epoch interruption, not a terminal source failure.
    Superseded,
    Panicked,
    /// Source-defined typed failure code, without transport fields in this API.
    External(u32),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SourceError {
    pub operation: SourceOperation,
    pub kind: SourceErrorKind,
    pub raw_os_error: Option<i32>,
}

impl SourceError {
    pub const fn new(operation: SourceOperation, kind: SourceErrorKind) -> Self {
        Self {
            operation,
            kind,
            raw_os_error: None,
        }
    }
    pub(crate) fn io(operation: SourceOperation, error: std::io::Error) -> Self {
        Self {
            operation,
            kind: SourceErrorKind::Io(error.kind()),
            raw_os_error: error.raw_os_error(),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SourceRead {
    Data(usize),
    Eof,
    Cancelled,
    Failure(SourceError),
}

/// A source is exclusively owned by one input on its constructing thread.
/// A nonempty destination returns Data(1..=len), EOF, cancellation or failure.
/// Short reads are data, not EOF. Empty destinations must be rejected explicitly.
/// Cancellation must be observable before/after I/O; future blocking transports
/// must additionally provide cooperative interruption or a bounded wait.
/// No native, Python, Qt or FFmpeg pointer forms part of this contract.
pub trait MediaByteSource {
    fn capabilities(&self) -> SourceCapabilities;
    fn read(&mut self, destination: &mut [u8]) -> SourceRead;
    fn seek(&mut self, target: SourceSeek) -> Result<u64, SourceError>;
    fn position(&self) -> u64;
    fn length(&mut self) -> Result<Option<u64>, SourceError>;
    fn cancelled(&self) -> bool {
        false
    }
    /// A terminal failure may arrive independently of a read (e.g. a producer
    /// worker). This generic health check prevents buffered demux EOF from
    /// hiding an already observed source failure. No transport fields escape.
    fn failure(&self) -> Option<SourceError> {
        None
    }
}

/// An open regular-file descriptor, never a path-based reopen. Neither Send nor
/// Sync: create and consume this owner on the media worker (passive probes own
/// independent instances on their existing preparation worker).
/// ```compile_fail
/// fn send<T: Send>() {}
/// send::<liteplayer_ffmpeg::FileByteSource>();
/// ```
pub struct FileByteSource {
    file: Option<File>,
    position: u64,
    cancel: Box<dyn Fn() -> bool>,
    _confined: PhantomData<Rc<()>>,
}

impl FileByteSource {
    /// Consume an already authorized descriptor. Runtime converts this to pread
    /// windows before reading, so cloned descriptor seek cursors are not shared.
    pub fn from_authorized_file(
        file: File,
        cancel: impl Fn() -> bool + 'static,
    ) -> Result<Self, SourceError> {
        if !file
            .metadata()
            .map_err(|e| SourceError::io(SourceOperation::Open, e))?
            .is_file()
        {
            return Err(SourceError::new(
                SourceOperation::Open,
                SourceErrorKind::NotRegularFile,
            ));
        }
        crate::source_event(0, 1);
        let source = Self {
            file: Some(file),
            position: 0,
            cancel: Box::new(cancel),
            _confined: PhantomData,
        };
        source.check(SourceOperation::Open)?;
        Ok(source)
    }

    pub fn open(path: &Path) -> Result<Self, SourceError> {
        Self::open_cancellable(path, || false)
    }
    pub fn open_cancellable(
        path: &Path,
        cancel: impl Fn() -> bool + 'static,
    ) -> Result<Self, SourceError> {
        if cancel() {
            return Err(SourceError::new(
                SourceOperation::Open,
                SourceErrorKind::Cancelled,
            ));
        }
        // Reject directories/devices/FIFOs before open; fstat validates the owned
        // descriptor again. Renaming or unlinking after open cannot change it.
        let metadata = path
            .metadata()
            .map_err(|e| SourceError::io(SourceOperation::Open, e))?;
        if !metadata.is_file() {
            return Err(SourceError::new(
                SourceOperation::Open,
                SourceErrorKind::NotRegularFile,
            ));
        }
        let file = File::open(path).map_err(|e| SourceError::io(SourceOperation::Open, e))?;
        if !file
            .metadata()
            .map_err(|e| SourceError::io(SourceOperation::Open, e))?
            .is_file()
        {
            return Err(SourceError::new(
                SourceOperation::Open,
                SourceErrorKind::NotRegularFile,
            ));
        }
        crate::source_event(0, 1);
        let source = Self {
            file: Some(file),
            position: 0,
            cancel: Box::new(cancel),
            _confined: PhantomData,
        };
        source.check(SourceOperation::Open)?;
        Ok(source)
    }
    /// Descriptor metadata for prepared-source identity checks. No path reopen.
    pub fn metadata(&self) -> Result<std::fs::Metadata, SourceError> {
        self.check(SourceOperation::Size)?;
        self.file
            .as_ref()
            .expect("owned descriptor")
            .metadata()
            .map_err(|e| SourceError::io(SourceOperation::Size, e))
    }
    fn check(&self, operation: SourceOperation) -> Result<(), SourceError> {
        if self.cancelled() {
            Err(SourceError::new(operation, SourceErrorKind::Cancelled))
        } else {
            Ok(())
        }
    }
    /// Transfer the actual inspected descriptor, not a reopened path or a cloned
    /// cursor. Cancellation remains on the constructing media thread.
    pub fn into_async(
        mut self,
        budget: crate::LocalIoBudget,
        active: bool,
    ) -> Result<crate::AsyncLocalByteSource, SourceError> {
        self.check(SourceOperation::Open)?;
        let length = self.metadata()?.len();
        crate::AsyncLocalByteSource::from_file(
            self.file.take().expect("owned descriptor"),
            length,
            self.position,
            std::mem::replace(&mut self.cancel, Box::new(|| true)),
            budget,
            active,
        )
    }
}

impl MediaByteSource for FileByteSource {
    fn capabilities(&self) -> SourceCapabilities {
        SourceCapabilities {
            seekable: true,
            known_length: true,
        }
    }
    fn cancelled(&self) -> bool {
        (self.cancel)()
    }
    fn position(&self) -> u64 {
        self.position
    }
    fn read(&mut self, destination: &mut [u8]) -> SourceRead {
        if self.cancelled() {
            return SourceRead::Cancelled;
        }
        if destination.is_empty() {
            return SourceRead::Failure(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::EmptyBuffer,
            ));
        }
        loop {
            match self
                .file
                .as_mut()
                .expect("owned descriptor")
                .read(destination)
            {
                Ok(count) => {
                    let Some(position) = self.position.checked_add(count as u64) else {
                        return SourceRead::Failure(SourceError::new(
                            SourceOperation::Read,
                            SourceErrorKind::Overflow,
                        ));
                    };
                    self.position = position;
                    if self.cancelled() {
                        return SourceRead::Cancelled;
                    }
                    return if count == 0 {
                        SourceRead::Eof
                    } else {
                        SourceRead::Data(count)
                    };
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {
                    if self.cancelled() {
                        return SourceRead::Cancelled;
                    }
                }
                Err(e) => return SourceRead::Failure(SourceError::io(SourceOperation::Read, e)),
            }
        }
    }
    fn seek(&mut self, target: SourceSeek) -> Result<u64, SourceError> {
        self.check(SourceOperation::Seek)?;
        let value = match target {
            SourceSeek::Start(n) => i128::from(n),
            SourceSeek::Current(n) => i128::from(self.position) + i128::from(n),
            SourceSeek::End(n) => {
                i128::from(self.length()?.ok_or(SourceError::new(
                    SourceOperation::Seek,
                    SourceErrorKind::Unsupported,
                ))?) + i128::from(n)
            }
        };
        if value < 0 {
            return Err(SourceError::new(
                SourceOperation::Seek,
                SourceErrorKind::InvalidSeek,
            ));
        }
        let value = i64::try_from(value)
            .map_err(|_| SourceError::new(SourceOperation::Seek, SourceErrorKind::Overflow))?
            as u64;
        self.position = self
            .file
            .as_mut()
            .expect("owned descriptor")
            .seek(SeekFrom::Start(value))
            .map_err(|e| SourceError::io(SourceOperation::Seek, e))?;
        self.check(SourceOperation::Seek)?;
        Ok(self.position)
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        self.check(SourceOperation::Size)?;
        let length = self
            .file
            .as_ref()
            .expect("owned descriptor")
            .metadata()
            .map_err(|e| SourceError::io(SourceOperation::Size, e))?
            .len();
        self.check(SourceOperation::Size)?;
        Ok(Some(length))
    }
}

impl Drop for FileByteSource {
    fn drop(&mut self) {
        if self.file.is_some() {
            crate::source_event(1, 1);
        }
    }
}
