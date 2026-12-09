use crate::{
    store::{blob_path, bump, path_blob, put_item},
    *,
};
use rusqlite::{OptionalExtension, params};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Seek, SeekFrom},
    os::{
        fd::AsRawFd,
        unix::{
            ffi::OsStrExt,
            fs::{FileExt, OpenOptionsExt},
        },
    },
    path::{Component, Path},
};
pub(crate) fn root_anchor(m: &std::fs::Metadata) -> String {
    let s = Stamp::read(m);
    format!("{}:{}:{:?}", s.dev, s.ino, s.birth_ns)
}
fn flags() -> i32 {
    libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC
}
pub fn open_beneath(root: &Path, relative: &Path) -> Result<File> {
    open_relative(open_root(root)?, relative)
}
/// Library authorization must verify the opened root before traversing it.
/// Consume that same descriptor: reopening the pathname would lose authority.
pub(crate) fn open_authorized_beneath(
    root: &Path,
    relative: &Path,
    expected_anchor: &str,
) -> Result<File> {
    let file = open_root(root)?;
    #[cfg(test)]
    crate::root_authority_tests::checkpoint("root_open", Some(&file))?;
    verify_root_anchor(&file, expected_anchor)?;
    open_relative(file, relative)
}
fn open_root(root: &Path) -> Result<File> {
    Ok(OpenOptions::new()
        .read(true)
        .custom_flags(flags() | libc::O_DIRECTORY)
        .open(root)?)
}
fn verify_root_anchor(file: &File, expected_anchor: &str) -> Result<()> {
    #[cfg(test)]
    crate::root_authority_tests::checkpoint("before_root_validation", Some(file))?;
    if root_anchor(&file.metadata()?) != expected_anchor {
        #[cfg(test)]
        crate::root_authority_tests::checkpoint("root_mismatch", Some(file))?;
        return Err(Error::SourceChanged);
    }
    #[cfg(test)]
    crate::root_authority_tests::checkpoint("root_validated", Some(file))?;
    Ok(())
}
fn open_relative(mut file: File, relative: &Path) -> Result<File> {
    let parts: Vec<_> = relative.components().collect();
    if parts.is_empty() || parts.len() > 64 {
        return Err(Error::Invalid("path depth"));
    }
    for (i, p) in parts.iter().enumerate() {
        let Component::Normal(name) = p else {
            return Err(Error::Invalid("relative path"));
        };
        #[cfg(test)]
        crate::root_authority_tests::checkpoint("before_component", Some(&file))?;
        let path = Path::new("/proc/self/fd")
            .join(file.as_raw_fd().to_string())
            .join(name);
        file = OpenOptions::new()
            .read(true)
            .custom_flags(
                flags()
                    | if i + 1 < parts.len() {
                        libc::O_DIRECTORY
                    } else {
                        0
                    },
            )
            .open(path)?;
        #[cfg(test)]
        crate::root_authority_tests::checkpoint("after_component", Some(&file))?;
    }
    if !file.metadata()?.is_file() {
        return Err(Error::Invalid("not regular"));
    }
    Ok(file)
}
pub fn hash_file(file: &File, cancel: &Cancellation) -> Result<[u8; 32]> {
    let before = Stamp::read(&file.metadata()?);
    let mut sha = Sha256::new();
    let mut bytes = [0; 65536];
    let mut at = 0;
    loop {
        cancel.check()?;
        let n = file.read_at(&mut bytes, at)?;
        if n == 0 {
            break;
        }
        sha.update(&bytes[..n]);
        at += n as u64;
    }
    if Stamp::read(&file.metadata()?) != before {
        return Err(Error::SourceChanged);
    }
    Ok(sha.finalize().into())
}
#[derive(Clone, Debug)]
pub struct Observation {
    pub stamp: Stamp,
    pub digest: [u8; 32],
    pub audio_digest: [u8; 32],
    pub metadata: Metadata,
    pub isrc: Option<String>,
    pub eligible: bool,
}
/// Inspect encoded packets/tags without constructing a decoder or PCM frame.
pub fn inspect(file: File, cancel: &Cancellation) -> Result<Observation> {
    let stamp = Stamp::read(&file.metadata()?);
    let monitor = file.try_clone()?;
    let digest = hash_file(&file, cancel)?;
    let info = liteplayer_ffmpeg::inspect_library_file(file, cancel.clone().into_check());
    cancel.check()?;
    let info = info.map_err(|_| Error::Unsupported)?;
    if cancel.cancelled() {
        return Err(Error::Cancelled);
    }
    if Stamp::read(&monitor.metadata()?) != stamp {
        return Err(Error::SourceChanged);
    }
    let mut audio = Sha256::new();
    audio.update(&info.audio_fingerprint);
    let metadata = Metadata {
        title: info.title,
        title_computed: false,
        artists: info.artists,
        album: info.album,
        album_artist: info.album_artist,
        disc: info.disc,
        track: info.track,
        duration_ms: info.duration_ms,
        year: info.year,
        genre: info.genre,
        codec: info.codec,
        container: info.container,
        sample_rate: info.sample_rate as i64,
        channels: info.channels as i64,
        artwork: info.artwork,
    };
    let eligible = matches!(metadata.codec.as_str(), "aac" | "mp3" | "flac")
        && matches!(metadata.sample_rate, 44100 | 48000)
        && matches!(metadata.channels, 1 | 2);
    metadata.validate()?;
    Ok(Observation {
        stamp,
        digest,
        audio_digest: audio.finalize().into(),
        metadata,
        isrc: crate::playlist_import::normalize_isrc(&info.isrc),
        eligible,
    })
}
impl Cancellation {
    fn into_check(self) -> impl Fn() -> bool + Send + Sync + 'static {
        move || self.cancelled()
    }
}
pub(crate) const REMOVED_ROOT: i64 = 4;
pub(crate) const RETIRED_LOCATION: i64 = 4;

impl Library {
    fn lock_scan(&self, root: RootId) -> Result<File> {
        let lock = OpenOptions::new().read(true).write(true).create(true).truncate(false)
            .mode(0o600).custom_flags(flags())
            .open(self.path.with_extension(format!("nl-scan-{}.lock", root.0)))?;
        lock.try_lock().map_err(|_| Error::Busy)?;
        Ok(lock)
    }

    /// Detach the folder without deleting files, catalog identities or playlist entries.
    pub fn remove_root(&mut self, path: &Path) -> Result<()> {
        let root = self.registered_root(path)?.ok_or(Error::Unavailable)?;
        let _lock = self.lock_scan(root)?;
        let tx = self.conn.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        if tx.execute("UPDATE nl_roots SET status=? WHERE id=? AND status<>?",
            params![REMOVED_ROOT, root.0, REMOVED_ROOT])? != 1
        {
            return Err(Error::Unavailable);
        }
        bump(&tx, None, "root removed")?;
        tx.commit()?;
        Ok(())
    }

    /// All registered import paths for the source management panel.
    pub fn roots(&self) -> Result<Vec<std::path::PathBuf>> {
        use std::os::unix::ffi::OsStringExt;
        let mut statement = self.conn.prepare("SELECT path FROM nl_roots WHERE status<>? ORDER BY id")?;
        Ok(statement.query_map([REMOVED_ROOT], |r| r.get::<_, Vec<u8>>(0))?
            .map(|r| r.map(|bytes| std::path::PathBuf::from(std::ffi::OsString::from_vec(bytes))))
            .collect::<rusqlite::Result<_>>()?)
    }
    /// Registered folders which can only become active after a successful rescan.
    pub fn unavailable_roots(&self) -> Result<Vec<(RootId, std::path::PathBuf)>> {
        let mut statement = self.conn.prepare(
            "SELECT id,path FROM nl_roots WHERE status IN (2,3) ORDER BY id"
        )?;
        let roots = statement.query_map([], |row| Ok((RootId(row.get(0)?), blob_path(row.get(1)?))))?;
        Ok(roots.collect::<rusqlite::Result<_>>()?)
    }
    pub fn registered_root(&self, path: &Path) -> Result<Option<RootId>> {
        Ok(self
            .conn
            .query_row(
                "SELECT id FROM nl_roots WHERE path=? AND status<>?",
                params![path_blob(path), REMOVED_ROOT],
                |row| row.get::<_, i64>(0).map(RootId),
            )
            .optional()?)
    }
    pub fn add_root(&mut self, path: impl AsRef<Path>) -> Result<RootId> {
        let path = path.as_ref().canonicalize()?;
        let m = fs::symlink_metadata(&path)?;
        if !m.is_dir() {
            return Err(Error::Invalid("root"));
        }
        let anchor = root_anchor(&m);
        let t = self
            .conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        t.execute(
            "INSERT OR IGNORE INTO nl_roots(path,anchor) VALUES(?,?)",
            params![path_blob(&path), anchor],
        )?;
        let (id, old, status): (i64, String, i64) = t.query_row(
            "SELECT id,anchor,status FROM nl_roots WHERE path=?",
            [path_blob(&path)],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )?;
        if status == REMOVED_ROOT {
            // Explicitly adding a removed path can authorize a new directory.
            // Old locations must be observed again before they can come back.
            if old != anchor {
                t.execute(
                    "UPDATE nl_locations SET state=? WHERE root_id=?",
                    params![RETIRED_LOCATION, id],
                )?;
            }
            t.execute("UPDATE nl_roots SET anchor=?,status=2 WHERE id=?", params![anchor, id])?;
        } else if old != anchor {
            return Err(Error::SourceChanged);
        }
        bump(&t, None, "root")?;
        t.commit()?;
        Ok(RootId(id))
    }
    pub(crate) fn observe(
        &mut self,
        root: RootId,
        relative: &Path,
        scan: i64,
        ob: &Observation,
    ) -> Result<ItemId> {
        ob.metadata.validate()?;
        let t = self
            .conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let anchor = ob.stamp.physical_anchor();
        let existing: Option<(i64, i64, Vec<u8>)> = if let Some(a) = &anchor {
            t.query_row("SELECT r.item_id,r.id,r.digest FROM nl_representations r WHERE r.anchor=? AND r.audio_digest=? AND EXISTS(SELECT 1 FROM nl_locations l WHERE l.rep_id=r.id) ORDER BY r.id DESC LIMIT 1",params![a,&ob.audio_digest[..]],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?
        } else {
            t.query_row("SELECT r.item_id,r.id,r.digest FROM nl_locations l JOIN nl_representations r ON r.id=l.rep_id WHERE l.root_id=? AND l.relative=? AND r.digest=? AND l.stamp=?",params![root.0,path_blob(relative),&ob.digest[..],format!("{:?}",ob.stamp)],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?
        };
        let duplicate: Option<i64> = t
            .query_row(
                "SELECT item_id FROM nl_representations WHERE digest=? LIMIT 1",
                [&ob.digest[..]],
                |r| r.get(0),
            )
            .optional()?;
        let id = put_item(
            &t,
            &ob.metadata,
            existing.as_ref().map(|x| x.0),
            "file",
            if existing.is_none() { duplicate } else { None },
        )?;
        if let Some(code) = &ob.isrc {
            t.execute("INSERT INTO nl_item_isrc VALUES(?,?) ON CONFLICT(item_id) DO UPDATE SET code=excluded.code",
                params![id.0, code])?;
        } else {
            t.execute("DELETE FROM nl_item_isrc WHERE item_id=?", [id.0])?;
        }
        let rep = if let Some((_, rep, _digest)) = existing.filter(|x| x.2 == ob.digest) {
            rep
        } else {
            t.execute("INSERT INTO nl_representations(item_id,digest,audio_digest,anchor,codec,container,sample_rate,channels,artwork,eligible) VALUES(?,?,?,?,?,?,?,?,?,?)",params![id.0,&ob.digest[..],&ob.audio_digest[..],anchor,ob.metadata.codec,ob.metadata.container,ob.metadata.sample_rate,ob.metadata.channels,ob.metadata.artwork,ob.eligible])?;
            t.last_insert_rowid()
        };
        t.execute("INSERT INTO nl_locations(root_id,relative,rep_id,stamp,state,seen_scan) VALUES(?,?,?,?,0,?) ON CONFLICT(root_id,relative) DO UPDATE SET rep_id=excluded.rep_id,stamp=excluded.stamp,state=0,seen_scan=excluded.seen_scan",params![root.0,path_blob(relative),rep,format!("{:?}",ob.stamp),scan])?;
        bump(&t, Some(id.0), "observation")?;
        t.commit()?;
        Ok(id)
    }
    /// Index a completed file under a registered download root.
    pub fn index_audio(
        &mut self,
        root: RootId,
        relative: &Path,
        cancel: &Cancellation,
    ) -> Result<ItemId> {
        cancel.check()?;
        let _scan_lock = self.lock_scan(root)?;
        let (path, anchor): (Vec<u8>, String) = self.conn.query_row(
            "SELECT path,anchor FROM nl_roots WHERE id=? AND status<>?",
            params![root.0, REMOVED_ROOT],
            |r| Ok((r.get(0)?, r.get(1)?)),
        ).optional()?.ok_or(Error::Unavailable)?;
        let path = blob_path(path);
        let file = open_authorized_beneath(&path, relative, &anchor)?;
        let mut observation = inspect(file, cancel)?;
        if !observation.eligible {
            return Err(Error::Unsupported);
        }
        if observation.metadata.title.is_empty() {
            observation.metadata.title = relative.file_stem().unwrap_or_default().to_string_lossy().into_owned();
            observation.metadata.title_computed = true;
        }
        self.observe(root, relative, 0, &observation)
    }
    pub fn scan(
        &mut self,
        root: RootId,
        cancel: &Cancellation,
        verify_all: bool,
        mut progress: impl FnMut(&ScanProgress),
    ) -> Result<ScanProgress> {
        cancel.check()?;
        // Stable per-root advisory lock survives neither panic nor process death.
        // It prevents two scanner owners from invalidating each other's seen epochs.
        let _scan_lock = self.lock_scan(root)?;
        let (path, anchor): (Vec<u8>, String) = self.conn.query_row(
            "SELECT path,anchor FROM nl_roots WHERE id=? AND status<>?",
            params![root.0, REMOVED_ROOT],
            |r| Ok((r.get(0)?, r.get(1)?)),
        ).optional()?.ok_or(Error::Unavailable)?;
        let path = blob_path(path);
        self.conn.execute(
            "UPDATE nl_scans SET state='interrupted' WHERE root_id=? AND state='running'",
            [root.0],
        )?;
        self.conn.execute(
            "INSERT INTO nl_scans(root_id,state) VALUES(?,'running')",
            [root.0],
        )?;
        let mut result = ScanProgress {
            scan: self.conn.last_insert_rowid(),
            ..ScanProgress::default()
        };
        let initial = fs::symlink_metadata(&path);
        if initial
            .as_ref()
            .map_or(true, |m| !m.is_dir() || root_anchor(m) != anchor)
        {
            let t = self
                .conn
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
            t.execute("UPDATE nl_roots SET status=2 WHERE id=?", [root.0])?;
            t.execute(
                "UPDATE nl_scans SET state='unavailable' WHERE id=?",
                [result.scan],
            )?;
            bump(&t, None, "root unavailable")?;
            t.commit()?;
            return Err(Error::Unavailable);
        }
        let root_file = match OpenOptions::new()
            .read(true)
            .custom_flags(flags() | libc::O_DIRECTORY)
            .open(&path)
        {
            Ok(file) => file,
            Err(error) => {
                let status = if error.kind() == std::io::ErrorKind::PermissionDenied {
                    3
                } else {
                    2
                };
                let t = self
                    .conn
                    .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
                t.execute(
                    "UPDATE nl_roots SET status=? WHERE id=?",
                    params![status, root.0],
                )?;
                t.execute(
                    "UPDATE nl_scans SET state='unavailable' WHERE id=?",
                    [result.scan],
                )?;
                bump(&t, None, "root access denied")?;
                t.commit()?;
                return Err(Error::Unavailable);
            }
        };
        verify_root_anchor(&root_file, &anchor)?;
        let mut incomplete = false;
        self.walk(
            root,
            &path,
            Path::new(""),
            &root_file,
            &mut Vec::new(),
            cancel,
            verify_all,
            &mut result,
            &mut incomplete,
            &mut progress,
        )?;
        if cancel.cancelled() {
            result.cancelled = true;
            self.conn.execute(
                "UPDATE nl_scans SET state='cancelled' WHERE id=?",
                [result.scan],
            )?;
        } else if incomplete {
            self.conn.execute(
                "UPDATE nl_scans SET state='partial' WHERE id=?",
                [result.scan],
            )?;
        } else {
            let t = self
                .conn
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
            result.missing = t.execute(
                "UPDATE nl_locations SET state=1 WHERE root_id=? AND seen_scan!=? AND state NOT IN (1,?)",
                params![root.0, result.scan, RETIRED_LOCATION],
            )? as u64;
            t.execute("UPDATE nl_roots SET status=0 WHERE id=?", [root.0])?;
            t.execute(
                "UPDATE nl_scans SET state='complete' WHERE id=?",
                [result.scan],
            )?;
            bump(&t, None, "scan complete")?;
            t.commit()?;
            result.completed = true;
        }
        self.conn.execute(
            "UPDATE nl_scans SET visited=?,parsed=?,unchanged=?,errors=? WHERE id=?",
            params![
                result.visited as i64,
                result.parsed as i64,
                result.unchanged as i64,
                result.errors as i64,
                result.scan
            ],
        )?;
        progress(&result);
        Ok(result)
    }
    #[allow(clippy::too_many_arguments)]
    fn walk(
        &mut self,
        root: RootId,
        base: &Path,
        relative: &Path,
        dir: &File,
        ancestors: &mut Vec<(u64, u64)>,
        cancel: &Cancellation,
        verify_all: bool,
        p: &mut ScanProgress,
        incomplete: &mut bool,
        progress: &mut impl FnMut(&ScanProgress),
    ) -> Result<()> {
        let stamp = Stamp::read(&dir.metadata()?);
        if ancestors.len() >= 64 || ancestors.contains(&(stamp.dev, stamp.ino)) {
            *incomplete = true;
            return Ok(());
        }
        ancestors.push((stamp.dev, stamp.ino));
        let proc = Path::new("/proc/self/fd").join(dir.as_raw_fd().to_string());
        let entries = match fs::read_dir(&proc) {
            Ok(x) => x,
            Err(_) => {
                *incomplete = true;
                let _ = ancestors.pop();
                return Ok(());
            }
        };
        for entry in entries {
            if cancel.cancelled() {
                break;
            }
            let entry = match entry {
                Ok(x) => x,
                Err(_) => {
                    *incomplete = true;
                    continue;
                }
            };
            let name = entry.file_name();
            let rel = relative.join(&name);
            let local = proc.join(&name);
            let meta = match fs::symlink_metadata(&local) {
                Ok(x) => x,
                Err(_) => {
                    *incomplete = true;
                    continue;
                }
            };
            if meta.is_dir() {
                match OpenOptions::new()
                    .read(true)
                    .custom_flags(flags() | libc::O_DIRECTORY)
                    .open(&local)
                {
                    Ok(child) => self.walk(
                        root, base, &rel, &child, ancestors, cancel, verify_all, p, incomplete,
                        progress,
                    )?,
                    Err(_) => *incomplete = true,
                }
                continue;
            }
            if !meta.is_file() {
                if meta.file_type().is_symlink() {
                    self.scan_error(root, &rel, p.scan, "symlink excluded", 3)?;
                }
                continue;
            }
            let mut file = match OpenOptions::new()
                .read(true)
                .custom_flags(flags())
                .open(&local)
            {
                Ok(x) => x,
                Err(_) => {
                    self.scan_error(root, &rel, p.scan, "permission/io", 2)?;
                    p.errors += 1;
                    continue;
                }
            };
            if !file.metadata()?.is_file() {
                continue;
            }
            let mut head = [0; 12];
            let n = file.read(&mut head)?;
            file.seek(SeekFrom::Start(0))?;
            let ext = rel.extension().map(|e| e.as_bytes().to_ascii_lowercase());
            let selected = ext
                .as_deref()
                .is_some_and(|e| matches!(e, b"mp3" | b"flac" | b"m4a" | b"aac"))
                || head[..n].starts_with(b"fLaC")
                || head[..n].starts_with(b"ID3")
                || (n >= 8 && &head[4..8] == b"ftyp");
            if !selected {
                continue;
            }
            p.visited += 1;
            let stamp = Stamp::read(&file.metadata()?);
            let prior: Option<String> = self
                .conn
                .query_row(
                    "SELECT stamp FROM nl_locations WHERE root_id=? AND relative=? AND state=0",
                    params![root.0, path_blob(&rel)],
                    |r| r.get(0),
                )
                .optional()?;
            if !verify_all && prior.as_deref() == Some(&format!("{stamp:?}")) {
                self.conn.execute(
                    "UPDATE nl_locations SET seen_scan=? WHERE root_id=? AND relative=?",
                    params![p.scan, root.0, path_blob(&rel)],
                )?;
                p.unchanged += 1;
            } else {
                match inspect(file, cancel) {
                    Ok(mut ob) => {
                        if ob.metadata.title.is_empty() {
                            ob.metadata.title_computed = true;
                            ob.metadata.title = rel.file_stem().map_or_else(
                                || "Untitled".into(),
                                |s| s.to_str().map_or_else(|| format!("{s:?}"), str::to_owned),
                            );
                        }
                        self.observe(root, &rel, p.scan, &ob)?;
                        p.parsed += 1
                    }
                    Err(Error::Cancelled) => {
                        p.cancelled = true;
                        break;
                    }
                    Err(_) => {
                        self.scan_error(
                            root,
                            &rel,
                            p.scan,
                            "unsupported/corrupt/bounded metadata",
                            3,
                        )?;
                        p.errors += 1
                    }
                }
            }
            if p.visited % 128 == 0 {
                self.conn.execute(
                    "UPDATE nl_scans SET visited=?,parsed=?,unchanged=?,errors=? WHERE id=?",
                    params![
                        p.visited as i64,
                        p.parsed as i64,
                        p.unchanged as i64,
                        p.errors as i64,
                        p.scan
                    ],
                )?;
            }
            progress(p);
        }
        let _ = ancestors.pop();
        Ok(())
    }
    fn scan_error(
        &mut self,
        root: RootId,
        relative: &Path,
        scan: i64,
        kind: &str,
        state: i64,
    ) -> Result<()> {
        let t = self
            .conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        t.execute(
            "INSERT OR REPLACE INTO nl_scan_errors VALUES(?,?,?)",
            params![scan, path_blob(relative), kind],
        )?;
        t.execute(
            "UPDATE nl_locations SET state=?,seen_scan=? WHERE root_id=? AND relative=? AND state<>?",
            params![state, scan, root.0, path_blob(relative), RETIRED_LOCATION],
        )?;
        bump(&t, None, "scan error")?;
        t.commit()?;
        Ok(())
    }
}
