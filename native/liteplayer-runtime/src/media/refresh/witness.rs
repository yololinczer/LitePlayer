//! Capture only bytes already requested by demux. No extra initial read/Seek.
use liteplayer_ffmpeg::*;
use std::{cell::RefCell, rc::Rc};
pub(super) struct Prefix {
    pub bytes: Vec<u8>,
    pub invalid: bool,
    limit: usize,
}
impl Prefix {
    pub fn new(length: u64) -> Rc<RefCell<Self>> {
        let limit = length.min(65536) as usize;
        Rc::new(RefCell::new(Self {
            bytes: Vec::with_capacity(limit),
            invalid: false,
            limit,
        }))
    }
}
pub(super) struct WitnessSource<S> {
    pub source: S,
    pub prefix: Rc<RefCell<Prefix>>,
}
fn invalid() -> SourceError {
    SourceError::new(SourceOperation::Read, SourceErrorKind::InvalidRead)
}
impl<S: MediaByteSource> MediaByteSource for WitnessSource<S> {
    fn capabilities(&self) -> SourceCapabilities {
        self.source.capabilities()
    }
    fn position(&self) -> u64 {
        self.source.position()
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        self.source.length()
    }
    fn seek(&mut self, target: SourceSeek) -> Result<u64, SourceError> {
        self.source.seek(target)
    }
    fn cancelled(&self) -> bool {
        self.source.cancelled()
    }
    fn failure(&self) -> Option<SourceError> {
        if self.prefix.borrow().invalid {
            Some(invalid())
        } else {
            self.source.failure()
        }
    }
    fn read(&mut self, dst: &mut [u8]) -> SourceRead {
        if self.prefix.borrow().invalid {
            return SourceRead::Failure(invalid());
        }
        let position = self.source.position();
        let result = self.source.read(dst);
        if let SourceRead::Data(n) = result {
            if n == 0 || n > dst.len() {
                self.prefix.borrow_mut().invalid = true;
                return SourceRead::Failure(invalid());
            }
            let mut p = self.prefix.borrow_mut();
            if position < (p.limit as u64) {
                let start = position as usize;
                let count = n.min(p.limit - start);
                if start <= p.bytes.len() {
                    let overlap = count.min(p.bytes.len() - start);
                    if p.bytes[start..start + overlap] != dst[..overlap] {
                        p.invalid = true;
                        return SourceRead::Failure(invalid());
                    }
                    if count > overlap {
                        p.bytes.extend_from_slice(&dst[overlap..count]);
                    }
                }
            }
        }
        result
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn source() -> WitnessSource<FileByteSource> {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/long.m4a");
        let mut file = FileByteSource::open(&path).unwrap();
        let n = file.length().unwrap().unwrap();
        WitnessSource {
            source: file,
            prefix: Prefix::new(n),
        }
    }
    #[test]
    fn byte_seek_does_not_duplicate_or_replace_initial_witness() {
        let mut s = source();
        let mut buf = [0; 4096];
        assert_eq!(s.read(&mut buf), SourceRead::Data(4096));
        let expected = buf;
        s.seek(SourceSeek::Start(0)).unwrap();
        assert_eq!(s.read(&mut buf), SourceRead::Data(4096));
        assert_eq!(buf, expected);
        assert_eq!(s.prefix.borrow().bytes.len(), 4096);
        s.seek(SourceSeek::Start(20000)).unwrap();
        s.read(&mut buf);
        assert_eq!(s.prefix.borrow().bytes.len(), 4096);
        s.seek(SourceSeek::Start(4096)).unwrap();
        for _ in 0..50 {
            s.read(&mut buf);
        }
        assert_eq!(s.prefix.borrow().bytes.len(), 65536);
    }
    #[test]
    fn prefix_is_immutable_and_mismatch_is_not_forwarded_as_data() {
        let mut s = source();
        let mut buf = [0; 4096];
        s.read(&mut buf);
        // Corrupt the stored proof to simulate a different representation on a
        // repeated underlying read, without modifying an owned fixture on disk.
        s.prefix.borrow_mut().bytes[100] ^= 1;
        s.seek(SourceSeek::Start(0)).unwrap();
        assert!(matches!(s.read(&mut buf), SourceRead::Failure(_)));
        assert!(s.failure().is_some());
        assert!(s.prefix.borrow().invalid);
    }
}
