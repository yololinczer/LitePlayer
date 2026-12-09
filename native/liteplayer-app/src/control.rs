//! Local application and qualification control. No separate playback process or authority.
use std::{
    io::{Read, Write},
    os::unix::{
        fs::{MetadataExt, PermissionsExt},
        net::{UnixListener, UnixStream},
    },
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, SyncSender},
    },
    thread::{self, JoinHandle},
    time::Duration,
};
pub struct Request {
    pub line: String,
    pub reply: SyncSender<String>,
}
/// Native reopen/quit client; does not initialize a UI, library or audio host.
pub fn send(path: &std::path::Path, command: &str) -> std::io::Result<()> {
    let mut stream = UnixStream::connect(path)?;
    stream.set_read_timeout(Some(Duration::from_secs(5)))?;
    stream.set_write_timeout(Some(Duration::from_secs(5)))?;
    writeln!(stream, "{command}")?;
    let mut reply = Vec::new();
    stream.take(16 * 1024 * 1024).read_to_end(&mut reply)?;
    let reply: serde_json::Value = serde_json::from_slice(&reply).map_err(std::io::Error::other)?;
    if reply["ok"] != true {
        return Err(std::io::Error::other(reply["error"].to_string()));
    }
    Ok(())
}
pub struct Control {
    pub requests: Receiver<Request>,
    worker: Option<JoinHandle<()>>,
    stop: Arc<AtomicBool>,
    path: PathBuf,
    identity: (u64, u64),
}
impl Control {
    pub fn start(path: PathBuf) -> std::io::Result<Self> {
        let listener = UnixListener::bind(&path)?;
        let metadata = std::fs::symlink_metadata(&path)?;
        let identity = (metadata.dev(), metadata.ino());
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
        listener.set_nonblocking(true)?;
        let (tx, requests) = mpsc::sync_channel(8);
        let stop = Arc::new(AtomicBool::new(false));
        let done = stop.clone();
        let worker = thread::Builder::new()
            .name("liteplayer-control".into())
            .spawn(move || {
                while !done.load(Ordering::Acquire) {
                    match listener.accept() {
                        Ok((mut stream, _)) => {
                            let _ = stream.set_read_timeout(Some(Duration::from_millis(100)));
                            let _ = stream.set_write_timeout(Some(Duration::from_millis(100)));
                            let mut input = vec![];
                            while input.len() < 2048 && !done.load(Ordering::Acquire) {
                                let mut byte = [0];
                                match stream.read(&mut byte) {
                                    Ok(1) if byte[0] != b'\n' => input.push(byte[0]),
                                    _ => break,
                                }
                            }
                            if input.len() == 2048 {
                                continue;
                            }
                            let Ok(line) = String::from_utf8(input) else {
                                continue;
                            };
                            let (reply, rx) = mpsc::sync_channel(1);
                            if tx.try_send(Request { line, reply }).is_ok() {
                                for _ in 0..30 {
                                    if done.load(Ordering::Acquire) {
                                        break;
                                    }
                                    match rx.recv_timeout(Duration::from_millis(100)) {
                                        Ok(s) => {
                                            let _ = writeln!(stream, "{s}");
                                            break;
                                        }
                                        Err(mpsc::RecvTimeoutError::Disconnected) => break,
                                        Err(mpsc::RecvTimeoutError::Timeout) => {}
                                    }
                                }
                            }
                        }
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                            thread::sleep(Duration::from_millis(5))
                        }
                        Err(_) => break,
                    }
                }
            })?;
        Ok(Self {
            requests,
            worker: Some(worker),
            stop,
            path,
            identity,
        })
    }
}
impl Drop for Control {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(w) = self.worker.take() {
            let _ = w.join();
        }
        if std::fs::symlink_metadata(&self.path)
            .is_ok_and(|m| (m.dev(), m.ino()) == self.identity) {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn request_reply_and_owned_socket_cleanup() {
        let path = std::env::temp_dir().join(format!("lp-ui0-control-{}.sock", std::process::id()));
        let control = Control::start(path.clone()).unwrap();
        let endpoint = path.clone();
        let client = thread::spawn(move || send(&endpoint, "show"));
        let request = control.requests.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(request.line, "show");
        request.reply.send("{\"ok\":true}".into()).unwrap();
        client.join().unwrap().unwrap();
        assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        // Drop must not remove a replacement at the same name.
        std::fs::remove_file(&path).unwrap();
        std::fs::write(&path, "replacement").unwrap();
        drop(control);
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "replacement");
        std::fs::remove_file(&path).unwrap();
        let control = Control::start(path.clone()).unwrap();
        drop(control);
        assert!(!path.exists());
    }
}
