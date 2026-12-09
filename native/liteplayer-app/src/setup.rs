//! One cancellable import/dialog worker; scanner and registration remain Library APIs.
use liteplayer_library::{Cancellation, Library};
use std::{
    path::PathBuf,
    process::{Command, Stdio},
    sync::{Arc, Mutex, mpsc::{self, SyncSender}},
    thread::{self, JoinHandle},
    time::Duration,
};
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SetupState {
    pub roots: Vec<PathBuf>,
    pub busy: bool,
    pub message: String,
}
enum FolderRequest {
    Scan(Option<PathBuf>),
    Remove(PathBuf),
}
#[derive(Clone)]
pub struct SetupHandle {
    tx: SyncSender<FolderRequest>,
    state: Arc<Mutex<SetupState>>,
}
impl SetupHandle {
    pub fn state(&self) -> SetupState { self.state.lock().unwrap().clone() }
    pub fn request(&self, path: Option<PathBuf>) {
        self.send(FolderRequest::Scan(path), "Checking music folder…");
    }
    pub fn remove(&self, path: PathBuf) {
        self.send(FolderRequest::Remove(path), "Removing music folder…");
    }
    fn send(&self, request: FolderRequest, message: &str) {
        let mut state = self.state.lock().unwrap();
        if state.busy { return; }
        state.busy = true;
        state.message = message.into();
        if self.tx.try_send(request).is_err() {
            state.busy = false;
            state.message = "SCAN_ERROR: Import worker unavailable".into();
        }
    }
}
pub struct Setup {
    pub handle: SetupHandle,
    cancel: Cancellation,
    worker: Option<JoinHandle<()>>,
}
impl Setup {
    pub fn start(database: PathBuf) -> std::io::Result<Self> {
        let (tx, rx) = mpsc::sync_channel(1);
        let state = Arc::new(Mutex::new(SetupState { roots: vec![], busy: false,
            message: "Add a music folder to your library. Registered folders are kept automatically.".into() }));
        let cancel = Cancellation::default();
        let done = cancel.clone();
        let status = state.clone();
        let worker = thread::Builder::new().name("liteplayer-app-import".into()).spawn(move || {
            match Library::open(&database) {
                Ok(mut library) => {
                    if let Ok(roots) = library.unavailable_roots() {
                        for (root, path) in roots {
                            if done.cancelled() { break; }
                            if path.is_dir() {
                                let _ = library.scan(root, &done, false, |_| {});
                            }
                        }
                    }
                    let restored = crate::source_discovery::downloads::restore_saved_downloads(&database, &mut library, &done);
                    let mut state = status.lock().unwrap();
                    if let Ok(roots) = library.roots() { state.roots = roots; }
                    if let Err(error) = restored
                        && !done.cancelled()
                    {
                        state.message = format!("Could not restore some playlist downloads: {error:?}");
                    }
                }
                Err(e) => status.lock().unwrap().message = format!("DATABASE_ERROR: Cannot load music folders: {e:?}"),
            }
            while !done.cancelled() {
                let request = match rx.recv_timeout(Duration::from_millis(100)) {
                    Ok(request) => request,
                    Err(mpsc::RecvTimeoutError::Timeout) => continue,
                    Err(_) => break,
                };
                let result = (|| -> Result<String, String> {
                    let path = match request {
                        FolderRequest::Scan(path) => path,
                        FolderRequest::Remove(path) => {
                            let mut library = Library::open(&database).map_err(|e| format!("DATABASE_ERROR: {e:?}"))?;
                            library.remove_root(&path).map_err(|e| format!("Cannot remove folder: {e:?}"))?;
                            status.lock().unwrap().roots = library.roots().map_err(|e| format!("Folders: {e:?}"))?;
                            return Ok("Folder removed from the library. Files were kept.".into());
                        }
                    };
                    let path = match path {
                        Some(p) => p,
                        None => {
                            // Optional native chooser, no shell and no new runtime/library dependency.
                            // The always-available path entry covers desktops without zenity.
                            let mut child = Command::new("zenity").args(["--file-selection", "--directory", "--title=Choose music folder"])
                                .stdout(Stdio::piped()).stderr(Stdio::null()).spawn()
                                .map_err(|_| "Folder chooser unavailable. Enter a folder path and choose Add folder.".to_string())?;
                            loop {
                                if done.cancelled() {
                                    let _ = child.kill();
                                    let _ = child.wait();
                                    return Err("Scan cancelled".into());
                                }
                                if child.try_wait().map_err(|e| e.to_string())?.is_some() { break; }
                                thread::sleep(Duration::from_millis(50));
                            }
                            let output = child.wait_with_output().map_err(|e| e.to_string())?;
                            if !output.status.success() { return Ok("No folder selected. You can add one at any time.".into()); }
                            use std::os::unix::ffi::OsStringExt;
                            let mut bytes = output.stdout;
                            if bytes.last() == Some(&b'\n') { bytes.pop(); }
                            PathBuf::from(std::ffi::OsString::from_vec(bytes))
                        }
                    };
                    if done.cancelled() { return Err("Scan cancelled".into()); }
                    status.lock().unwrap().message = "Checking music folder…".into();
                    let mut library = Library::open(&database).map_err(|e| format!("DATABASE_ERROR: {e:?}"))?;
                    let root = match library.registered_root(&path).map_err(|e| format!("DATABASE_ERROR: {e:?}"))? {
                        Some(root) => root,
                        None => {
                            std::fs::read_dir(&path).map_err(|e| match e.kind() {
                                std::io::ErrorKind::PermissionDenied =>
                                    "PERMISSION_ERROR: LitePlayer cannot read this folder.".to_string(),
                                std::io::ErrorKind::NotFound =>
                                    "SCAN_ERROR: Folder not found. Check the path and try again.".to_string(),
                                _ => format!("SCAN_ERROR: Cannot open the folder: {e}"),
                            })?;
                            library.add_root(&path).map_err(|e| format!("SCAN_ERROR: Cannot register the folder: {e:?}"))?
                        }
                    };
                    status.lock().unwrap().roots = library.roots().map_err(|e| format!("Folders: {e:?}"))?;
                    let mut last_progress: Option<std::time::Instant> = None;
                    let progress = library.scan(root, &done, false, |p| {
                        if last_progress.is_none_or(|last| last.elapsed() >= Duration::from_millis(100)) {
                            status.lock().unwrap().message = format!("SCANNING: {} files visited · {} read", p.visited, p.parsed);
                            last_progress = Some(std::time::Instant::now());
                        }
                    }).map_err(|e| match e {
                        liteplayer_library::Error::Unavailable | liteplayer_library::Error::SourceChanged =>
                            "SCAN_ERROR: The registered folder is unavailable. Reconnect its drive and choose Rescan / Retry.".to_string(),
                        liteplayer_library::Error::Busy =>
                            "SCAN_ERROR: The library is busy. Choose Rescan / Retry in a moment.".to_string(),
                        _ => format!("SCAN_ERROR: Cannot finish the scan: {e:?}"),
                    })?;
                    // Retain the developer workflow's completion marker.
                    eprintln!("Native library scan: Ok({progress:?})");
                    if progress.cancelled { return Err("SCAN_ERROR: Scan cancelled. Add the folder again to resume.".into()); }
                    if !progress.completed || progress.errors > 0 {
                        return Err(format!("SCAN_ERROR: {} files read, {} errors. Add the folder again to retry.", progress.parsed, progress.errors));
                    }
                    Ok(format!("READY: Scan complete · {} files read · {} unchanged", progress.parsed, progress.unchanged))
                })();
                let mut state = status.lock().unwrap();
                state.busy = false;
                state.message = result.unwrap_or_else(|e| e);
            }
        })?;
        Ok(Self { handle: SetupHandle { tx, state }, cancel, worker: Some(worker) })
    }
}
impl Drop for Setup {
    fn drop(&mut self) {
        self.cancel.cancel();
        if let Some(worker) = self.worker.take() { let _ = worker.join(); }
    }
}
