//! Off-RT descriptor authorization. Resolution DTOs alone cannot authorize playback.
use crate::*;
use liteplayer_ffmpeg::PinnedLocalFile;
use liteplayer_queue::{CanonicalId, QueueEntry, QueueEntryId, SelectedSourceId};
#[derive(Clone, Debug)]
pub struct AuthorizedLibrarySource {
    candidate: ResolvedPlayableCandidate,
    file: PinnedLocalFile,
}
impl AuthorizedLibrarySource {
    pub fn candidate(&self) -> &ResolvedPlayableCandidate {
        &self.candidate
    }
    /// Occurrence identity is allocated by the application, never by the library.
    pub fn queue_source(&self, occurrence: QueueEntryId) -> Result<(QueueEntry, PinnedLocalFile)> {
        let c = &self.candidate;
        let entry = QueueEntry::new(
            occurrence,
            CanonicalId::new(c.canonical).map_err(|_| Error::Corrupt)?,
            SelectedSourceId::new(c.selected).map_err(|_| Error::Corrupt)?,
            liteplayer_queue::RepresentationId::new(c.digest).map_err(|_| Error::Corrupt)?,
            c.path.clone(),
        )
        .map_err(|_| Error::Invalid("queue source"))?;
        Ok((entry, self.file.clone()))
    }
}
impl LibraryReader {
    pub fn authorize(
        &mut self,
        id: ItemId,
        expected: LibraryRevision,
        cancel: &Cancellation,
    ) -> Result<AuthorizedLibrarySource> {
        self.choose_source(id, expected, cancel, true, |candidate, root, relative, anchor| {
            #[cfg(test)]
            crate::root_authority_tests::checkpoint("before_pathname_check", None)?;
            if crate::scanner::root_anchor(&std::fs::symlink_metadata(root)?) != anchor {
                return Err(Error::SourceChanged);
            }
            #[cfg(test)]
            crate::root_authority_tests::checkpoint("after_pathname_check", None)?;
            let file = crate::scanner::open_authorized_beneath(root, relative, anchor)?;
            if Stamp::read(&file.metadata()?) != candidate.stamp {
                return Err(Error::SourceChanged);
            }
            let pinned = PinnedLocalFile::verify(file, candidate.path.clone(), candidate.digest, || {
                cancel.cancelled()
            });
            cancel.check()?;
            let file = pinned.map_err(|_| Error::SourceChanged)?;
            #[cfg(test)]
            crate::root_authority_tests::checkpoint("before_publish", None)?;
            Ok(AuthorizedLibrarySource { candidate, file })
        })
    }
}
