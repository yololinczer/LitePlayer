//! Stable product paths and a per-database process guard, before any DB/audio open.
use std::{
    fs::{self, File, OpenOptions},
    hash::{DefaultHasher, Hash, Hasher},
    io::{self, Write},
    os::unix::{ffi::OsStrExt, fs::OpenOptionsExt},
    path::{Path, PathBuf},
};

pub fn default_database() -> io::Result<PathBuf> {
    let data = std::env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute());
    let data = match data {
        Some(p) => p,
        None => PathBuf::from(std::env::var_os("HOME").ok_or_else(|| {
            io::Error::other("Set HOME or an absolute XDG_DATA_HOME, or use --library PATH")
        })?).join(".local/share"),
    };
    Ok(data.join("liteplayer-0.2/library.db"))
}

pub fn database_path(path: &Path, create_parent: bool) -> io::Result<PathBuf> {
    if path.exists() {
        return path.canonicalize();
    }
    let absolute = std::path::absolute(path)?;
    let parent = absolute.parent().ok_or_else(|| io::Error::other("Database needs a parent"))?;
    if create_parent {
        fs::create_dir_all(parent)?;
    }
    Ok(parent.canonicalize()?.join(absolute.file_name().ok_or_else(|| io::Error::other("Database filename required"))?))
}

pub fn socket_path(database: &Path) -> PathBuf {
    // A short socket name also works with long Unicode database paths.
    let mut hash = DefaultHasher::new();
    database.hash(&mut hash);
    let parent = std::env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from).filter(|p| p.is_absolute())
        .unwrap_or_else(|| database.parent().unwrap().to_path_buf());
    parent.join(format!("liteplayer-{:016x}.sock", hash.finish()))
}

pub struct Instance { _file: File }
impl Instance {
    pub fn acquire(database: &Path, socket: &Path) -> io::Result<Option<Self>> {
        let mut name = database.as_os_str().to_os_string();
        name.push(".app.lock");
        let mut file = OpenOptions::new().read(true).write(true).create(true)
            .truncate(false).mode(0o600).open(PathBuf::from(name))?;
        match file.try_lock() {
            Ok(()) => {
                file.set_len(0)?;
                file.write_all(socket.as_os_str().as_bytes())?;
                file.sync_all()?;
                Ok(Some(Self { _file: file }))
            }
            Err(std::fs::TryLockError::WouldBlock) => Ok(None),
            Err(std::fs::TryLockError::Error(e)) => Err(e),
        }
    }

    pub fn existing_socket(database: &Path) -> io::Result<PathBuf> {
        use std::os::unix::ffi::OsStringExt;
        let mut name = database.as_os_str().to_os_string();
        name.push(".app.lock");
        Ok(PathBuf::from(std::ffi::OsString::from_vec(fs::read(PathBuf::from(name))?)))
    }
}

pub fn initialize(database: &Path, create: bool) -> Result<(), String> {
    if create {
        let file = OpenOptions::new().write(true).create_new(true).mode(0o600)
            .open(database).map_err(|e| format!("Cannot create library {}: {e}", database.display()))?;
        // Keep a failed exclusive creation available for diagnosis; never replace an existing DB.
        drop(file);
        liteplayer_library::Library::open(database)
            .map_err(|e| format!("Database initialization: {e:?}"))?;
    } else {
        liteplayer_library::LibraryReader::open(database).and_then(|r| r.revision())
            .and_then(|_| liteplayer_library::Library::open(database).map(|_| ()))
            .map_err(|e| format!("Database unavailable (no fallback): {e:?}"))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exclusive_profile_unicode_and_override() {
        let dir = std::env::temp_dir().join(format!("lp-ui0-{}-профиль с пробелами", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let db = database_path(&dir.join("library.db"), false).unwrap();
        let sock = dir.join("ipc");
        let guard = Instance::acquire(&db, &sock).unwrap().unwrap();
        assert!(Instance::acquire(&db, &sock).unwrap().is_none());
        assert_eq!(Instance::existing_socket(&db).unwrap(), sock);
        initialize(&db, true).unwrap();
        let bytes = fs::read(&db).unwrap();
        assert!(initialize(&db, true).is_err());
        assert_eq!(bytes, fs::read(&db).unwrap());
        initialize(&db, false).unwrap();
        assert!(initialize(&dir.join("missing.db"), false).is_err());
        assert!(!dir.join("missing.db").exists());
        drop(guard);
        assert!(Instance::acquire(&db, &sock).unwrap().is_some());
        fs::remove_dir_all(dir).unwrap();
    }
}
