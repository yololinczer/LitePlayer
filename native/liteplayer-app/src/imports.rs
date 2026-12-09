use liteplayer_library::{
    Cancellation, ImportResult, Library, LibraryReader, MatchReview, PlaylistEntryId, PlaylistId,
    PlaylistPreview, preview_playlist,
};
use std::{
    path::PathBuf,
    sync::Arc,
    thread::{self, JoinHandle},
};

pub(crate) enum Update {
    CsvChosen(Result<Option<PathBuf>, String>),
    Preview(Arc<PlaylistPreview>, Option<PlaylistId>),
    Saved(ImportResult),
    Review(Arc<MatchReview>),
    Matched,
}

pub(crate) struct ImportJobs {
    database: PathBuf,
    preview: Option<Arc<PlaylistPreview>>,
    review: Option<Arc<MatchReview>>,
    active: Option<(Cancellation, JoinHandle<Result<Update, String>>)>,
}

impl ImportJobs {
    pub fn new(database: PathBuf) -> Self {
        Self {
            database,
            preview: None,
            review: None,
            active: None,
        }
    }

    fn start(
        &mut self,
        job: impl FnOnce(PathBuf, Cancellation) -> Result<Update, String> + Send + 'static,
    ) -> Result<(), String> {
        if self.active.is_some() {
            return Err("Wait for the current import operation.".into());
        }
        let database = self.database.clone();
        let cancel = Cancellation::default();
        let worker_cancel = cancel.clone();
        let worker = thread::Builder::new()
            .name("playlist-import".into())
            .spawn(move || job(database, worker_cancel))
            .map_err(|e| e.to_string())?;
        self.active = Some((cancel, worker));
        Ok(())
    }

    pub fn choose_csv(
        &mut self,
        picker: impl FnOnce(&Cancellation) -> Result<Option<PathBuf>, String> + Send + 'static,
    ) -> Result<(), String> {
        self.start(move |_, cancel| Ok(Update::CsvChosen(picker(&cancel))))
    }

    pub fn read(&mut self, path: PathBuf) -> Result<(), String> {
        self.preview = None;
        self.start(move |database, cancel| {
            let preview = preview_playlist(&path, &cancel)
                .map_err(|e| format!("Cannot read playlist: {e:?}"))?;
            let existing = LibraryReader::open(database)
                .and_then(|reader| reader.find_playlist_import(&preview))
                .map_err(|e| format!("Cannot check for an existing import: {e:?}"))?;
            Ok(Update::Preview(Arc::new(preview), existing))
        })
    }

    pub fn save(&mut self, title: String, copy: bool) -> Result<(), String> {
        let preview = self
            .preview
            .clone()
            .ok_or("Preview a playlist before importing it.")?;
        self.start(move |database, cancel| {
            let result = Library::open(database)
                .and_then(|mut library| library.import_playlist(&preview, &title, copy, &cancel))
                .map_err(|e| format!("Cannot import playlist: {e:?}"))?;
            Ok(Update::Saved(result))
        })
    }

    pub fn review(&mut self, entry: PlaylistEntryId) -> Result<(), String> {
        self.review = None;
        self.start(move |database, cancel| {
            LibraryReader::open(database)
                .and_then(|reader| reader.review_match(entry, &cancel))
                .map(|review| Update::Review(Arc::new(review)))
                .map_err(|e| format!("Could not review this track: {e:?}"))
        })
    }

    pub fn confirm(&mut self, index: usize) -> Result<(), String> {
        let review = self.review.clone().ok_or("Wait for the local matches.")?;
        let item = review
            .candidates
            .get(index)
            .ok_or("Choose a local track.")?
            .item
            .id;
        self.start(move |database, cancel| {
            Library::open(database)
                .and_then(|mut library| {
                    library.confirm_match(review.entry, item, review.revision, &cancel)
                })
                .map_err(|e| {
                    format!("Could not save match: {e:?}. Reopen review to refresh the list.")
                })?;
            Ok(Update::Matched)
        })
    }

    pub fn close(&mut self) {
        self.preview = None;
        self.review = None;
        if let Some((cancel, _)) = &self.active {
            cancel.cancel();
        }
    }

    pub fn pending(&self) -> bool {
        self.active.is_some()
    }

    pub fn poll(&mut self) -> Option<Result<Update, String>> {
        if !self.active.as_ref()?.1.is_finished() {
            return None;
        }
        let (cancel, worker) = self.active.take()?;
        let result = worker
            .join()
            .unwrap_or_else(|_| Err("Playlist worker stopped unexpectedly.".into()));
        if cancel.cancelled() {
            match result {
                Ok(Update::Saved(result)) => return Some(Ok(Update::Saved(result))),
                _ => return None,
            }
        }
        if let Ok(Update::Preview(preview, _)) = &result {
            self.preview = Some(preview.clone());
        }
        if let Ok(Update::Review(review)) = &result {
            self.review = Some(review.clone());
        }
        Some(result)
    }
}

impl Drop for ImportJobs {
    fn drop(&mut self) {
        self.close();
        if let Some((_, worker)) = self.active.take() {
            let _ = worker.join();
        }
    }
}
