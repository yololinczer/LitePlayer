use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
};

use serde_json::{Map, Value};

pub(crate) struct Preferences {
    file: PathBuf,
    values: Map<String, Value>,
}

impl Preferences {
    pub fn open(database: &Path, suffix: &str) -> io::Result<Self> {
        let mut path = database.as_os_str().to_os_string();
        path.push(suffix);
        let file = PathBuf::from(path);
        let values = match File::open(&file) {
            Ok(input) => {
                let mut bytes = Vec::new();
                input.take(65_537).read_to_end(&mut bytes)?;
                if bytes.len() > 65_536 {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "Settings file is too large",
                    ));
                }
                serde_json::from_slice(&bytes)?
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => Map::new(),
            Err(error) => return Err(error),
        };
        Ok(Self { file, values })
    }

    pub fn get(&self, key: &str) -> &Value {
        self.values.get(key).unwrap_or(&Value::Null)
    }

    pub fn set(
        &mut self,
        values: impl IntoIterator<Item = (&'static str, Value)>,
    ) -> io::Result<()> {
        let mut updated = self.values.clone();
        updated.extend(
            values
                .into_iter()
                .map(|(key, value)| (key.to_owned(), value)),
        );
        if updated == self.values {
            return Ok(());
        }
        let mut path = self.file.as_os_str().to_os_string();
        path.push(format!(".{:016x}.tmp", fastrand::u64(..)));
        let temporary = PathBuf::from(path);
        let mut output = OpenOptions::new()
            .write(true)
            .mode(0o600)
            .create_new(true)
            .open(&temporary)?;
        let result = (|| {
            serde_json::to_writer(&mut output, &updated)?;
            output.write_all(b"\n")?;
            output.sync_all()?;
            fs::rename(&temporary, &self.file)?;
            self.values = updated;
            let parent = self
                .file
                .parent()
                .filter(|p| !p.as_os_str().is_empty())
                .unwrap_or(Path::new("."));
            File::open(parent)?.sync_all()
        })();
        if result.is_err() {
            let _ = fs::remove_file(temporary);
        }
        result
    }
}
