//! Local identity includes descriptor and selected path plus immutable replay.
use super::{Error, InspectedSource, MetadataReplay, PreparedInspectionCertificate, inspect};
use liteplayer_engine::prepared::PreparationAuthority;
use liteplayer_ffmpeg::{AsyncLocalByteSource, FileByteSource, LocalIoBudget};
use std::{
    fs::Metadata,
    path::{Path, PathBuf},
    time::Instant,
};
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Stamp {
    device: u64,
    inode: u64,
    length: u64,
    mtime: i64,
    mtime_ns: i64,
    ctime: i64,
    ctime_ns: i64,
}
#[cfg(unix)]
fn stamp(m: Metadata) -> Result<Stamp, Error> {
    use std::os::unix::fs::MetadataExt;
    if !m.is_file() {
        return Err(Error::PreparedMetadataIdentityUnavailable);
    }
    Ok(Stamp {
        device: m.dev(),
        inode: m.ino(),
        length: m.len(),
        mtime: m.mtime(),
        mtime_ns: m.mtime_nsec(),
        ctime: m.ctime(),
        ctime_ns: m.ctime_nsec(),
    })
}
#[cfg(not(unix))]
fn stamp(_: Metadata) -> Result<Stamp, Error> {
    Err(Error::PreparedMetadataIdentityUnavailable)
}
/// Bounded path owner is outside the fixed certificate record. Local inspection
/// never opens a second descriptor or later reopens the selected pathname.
pub struct LocalInspectedSource {
    path: PathBuf,
    stamp: Stamp,
    inspected: InspectedSource<AsyncLocalByteSource>,
}
impl LocalInspectedSource {
    pub fn inspect(
        path: &Path,
        authority: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
        cancel: impl Fn() -> bool + 'static,
    ) -> Result<Self, Error> {
        Self::inspect_with_budget(
            path,
            authority,
            runtime_revision,
            deadline,
            cancel,
            LocalIoBudget::default(),
        )
    }
    pub(crate) fn inspect_with_budget(
        path: &Path,
        authority: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
        cancel: impl Fn() -> bool + 'static,
        budget: LocalIoBudget,
    ) -> Result<Self, Error> {
        if path.as_os_str().len() > 1024 {
            return Err(Error::PreparedMetadataIdentityUnavailable);
        }
        let before = stamp(
            path.metadata()
                .map_err(|_| Error::PreparedMetadataIdentityUnavailable)?,
        )?;
        let source = FileByteSource::open_cancellable(path, cancel)
            .and_then(|s| s.into_async(budget, false))
            .map_err(|_| Error::PreparedInspectionFailed)?;
        Self::inspect_source(path, before, source, authority, runtime_revision, deadline)
    }

    pub(crate) fn inspect_pinned(
        file: liteplayer_ffmpeg::PinnedLocalFile,
        authority: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
        cancel: impl Fn() -> bool + 'static,
        budget: LocalIoBudget,
    ) -> Result<Self, Error> {
        let descriptor = file.descriptor().map_err(|_| Error::PreparedMetadataChanged)?;
        let before = stamp(descriptor.metadata().map_err(|_| Error::PreparedMetadataChanged)?)?;
        let source = FileByteSource::from_authorized_file(descriptor, cancel)
            .and_then(|source| source.into_async(budget, false))
            .map_err(|_| Error::PreparedInspectionFailed)?;
        let result = Self::inspect_source(file.path(), before, source, authority, runtime_revision, deadline)?;
        file.check().map_err(|_| Error::PreparedMetadataChanged)?;
        Ok(result)
    }

    fn inspect_source(
        path: &Path,
        before: Stamp,
        source: AsyncLocalByteSource,
        authority: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
    ) -> Result<Self, Error> {
        if stamp(
            source
                .metadata()
                .map_err(|_| Error::PreparedMetadataIdentityUnavailable)?,
        )? != before
        {
            return Err(Error::PreparedMetadataChanged);
        }
        let inspected = inspect(source, authority, runtime_revision, deadline)?;
        let owner = Self {
            path: path.to_owned(),
            stamp: before,
            inspected,
        };
        owner.check_identity()?;
        Ok(owner)
    }
    fn check_identity(&self) -> Result<(), Error> {
        let source = &self.inspected.replay.source;
        if stamp(
            source
                .metadata()
                .map_err(|_| Error::PreparedMetadataChanged)?,
        )? != self.stamp
            || stamp(
                self.path
                    .metadata()
                    .map_err(|_| Error::PreparedMetadataChanged)?,
            )? != self.stamp
        {
            return Err(Error::PreparedMetadataChanged);
        }
        Ok(())
    }
    pub fn certificate(&self) -> PreparedInspectionCertificate {
        self.inspected.certificate()
    }
    pub fn verify(
        &mut self,
        authority: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
    ) -> Result<(), Error> {
        self.check_identity()?;
        self.inspected
            .verify(authority, runtime_revision, deadline)?;
        self.check_identity()
    }
    pub fn into_replay(self) -> MetadataReplay<AsyncLocalByteSource> {
        self.inspected.into_replay()
    }
}

const _: () =
    assert!(1024 + size_of::<Stamp>() + size_of::<PreparedInspectionCertificate>() <= 2048);
