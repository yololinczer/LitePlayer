//! Ordinary local playback capability; never a Prepared certificate or permit.
use liteplayer_ffmpeg::{
    AudioCodec, DecoderInfo, FfmpegError, MediaInfo, Operation, PathError, SourceErrorKind,
    StreamIndex, StreamKind,
};
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LocalSourceFailure {
    UnsupportedFormat,
    UnsupportedStreamLayout,
    InvalidOrCorrupt,
    DecoderInitialization,
    ResourceBudget,
    SourceChanged,
    Io(std::io::ErrorKind),
}
pub(crate) fn classify(e: FfmpegError) -> crate::RuntimeError {
    use LocalSourceFailure as F;
    let failure = match e {
        FfmpegError::UnsupportedCodec | FfmpegError::NoAudioStream => F::UnsupportedFormat,
        FfmpegError::UnsupportedChannelLayout
        | FfmpegError::UnsupportedInputFormat
        | FfmpegError::InputFormatChanged => F::UnsupportedStreamLayout,
        FfmpegError::DecoderNotFound => F::DecoderInitialization,
        FfmpegError::Native(ref e)
            if matches!(
                e.operation,
                Operation::DecoderOpen | Operation::CodecParameters
            ) =>
        {
            F::DecoderInitialization
        }
        FfmpegError::AvioAllocation
        | FfmpegError::DecoderAllocation
        | FfmpegError::FrameAllocation
        | FfmpegError::PacketAllocation
        | FfmpegError::ResamplerAllocation
        | FfmpegError::OutputCapacityOverflow => F::ResourceBudget,
        FfmpegError::InvalidPath(PathError::Io(kind)) => F::Io(kind),
        FfmpegError::Source(e) => match e.kind {
            SourceErrorKind::Io(std::io::ErrorKind::WouldBlock) => F::ResourceBudget,
            SourceErrorKind::Io(kind) => F::Io(kind),
            SourceErrorKind::External(0x52434703) => F::SourceChanged,
            _ => F::InvalidOrCorrupt,
        },
        _ => F::InvalidOrCorrupt,
    };
    crate::RuntimeError::LocalSource(failure)
}
/// One actual audio stream, ignoring attached pictures/data. Multiple audio
/// streams are deliberately rejected rather than trusting filename/default flags.
pub(crate) fn select(media: &MediaInfo) -> Result<StreamIndex, crate::RuntimeError> {
    let mut audio = media.streams.iter().filter(|s| s.kind == StreamKind::Audio);
    let s = audio.next().ok_or(crate::RuntimeError::LocalSource(
        LocalSourceFailure::UnsupportedFormat,
    ))?;
    if audio.next().is_some() {
        return Err(crate::RuntimeError::LocalSource(
            LocalSourceFailure::UnsupportedStreamLayout,
        ));
    }
    let container = media.container_name.as_str();
    let supported = match s.codec_name.as_str() {
        "aac" => container.split(',').any(|v| v == "mov"),
        "mp3" => container == "mp3",
        "flac" => container == "flac",
        _ => false,
    };
    if !supported {
        return Err(crate::RuntimeError::LocalSource(
            LocalSourceFailure::UnsupportedFormat,
        ));
    }
    Ok(s.index)
}
pub(crate) fn validate(info: &DecoderInfo) -> Result<(), crate::RuntimeError> {
    let channels = match info.codec {
        AudioCodec::Aac => info.channels == Some(2) && info.profile == Some(1),
        _ => matches!(info.channels, Some(1 | 2)),
    };
    if !channels
        || !matches!(info.sample_rate, Some(44100 | 48000))
        || !matches!(info.channel_layout.as_deref(), Some("mono" | "stereo"))
        || info
            .sample_format
            .is_none_or(|f| matches!(f, liteplayer_ffmpeg::SampleFormat::Unknown(_)))
    {
        return Err(crate::RuntimeError::LocalSource(
            LocalSourceFailure::UnsupportedStreamLayout,
        ));
    }
    Ok(())
}

use liteplayer_ffmpeg::{
    AsyncLocalByteSource, MediaByteSource, SourceCapabilities, SourceError, SourceOperation,
    SourceRead, SourceSeek,
};
use std::{os::unix::fs::MetadataExt, path::PathBuf};
/// The inspected descriptor is transferred to async I/O without reopening.
/// Path metadata binds the same inode/size/mtime/ctime across preflight and reads.
/// This detects ordinary concurrent replacement/editing, not malicious timestamp
/// forgery or modification hidden entirely between checks.
pub(crate) struct StableLocal {
    inner: AsyncLocalByteSource,
    path: PathBuf,
    identity: [u64; 7],
}
impl StableLocal {
    fn identity(m: &std::fs::Metadata) -> [u64; 7] {
        [
            m.dev(),
            m.ino(),
            m.len(),
            m.mtime() as u64,
            m.mtime_nsec() as u64,
            m.ctime() as u64,
            m.ctime_nsec() as u64,
        ]
    }
    pub fn new(
        inner: AsyncLocalByteSource,
        path: PathBuf,
        metadata: &std::fs::Metadata,
    ) -> Result<Self, SourceError> {
        let source = Self {
            inner,
            path,
            identity: Self::identity(metadata),
        };
        source.verify()?;
        Ok(source)
    }
    fn verify(&self) -> Result<(), SourceError> {
        if self
            .path
            .metadata()
            .ok()
            .is_none_or(|m| Self::identity(&m) != self.identity)
        {
            Err(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::External(0x52434703),
            ))
        } else {
            Ok(())
        }
    }
}
impl MediaByteSource for StableLocal {
    fn capabilities(&self) -> SourceCapabilities {
        self.inner.capabilities()
    }
    fn position(&self) -> u64 {
        self.inner.position()
    }
    fn cancelled(&self) -> bool {
        self.inner.cancelled()
    }
    fn failure(&self) -> Option<SourceError> {
        self.verify().err().or_else(|| self.inner.failure())
    }
    fn read(&mut self, dst: &mut [u8]) -> SourceRead {
        if let Err(e) = self.verify() {
            return SourceRead::Failure(e);
        }
        let result = self.inner.read(dst);
        if let Err(e) = self.verify() {
            return SourceRead::Failure(e);
        }
        result
    }
    fn seek(&mut self, target: SourceSeek) -> Result<u64, SourceError> {
        self.verify()?;
        self.inner.seek(target)
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        self.verify()?;
        self.inner.length()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_ffmpeg::{AudioDecoder, FileByteSource, InputContext, LocalIoBudget};
    use std::time::SystemTime;
    fn fixture(name: &str) -> PathBuf {
        std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../tests/qualification/fixtures/local-codecs")
            .join(name)
    }
    #[test]
    fn actual_container_codec_and_single_audio_stream_drive_capability() {
        for name in [
            "vbr-44100-stereo.mp3",
            "16-48000-stereo.flac",
            "24-44100-mono.flac",
            "mp3-renamed.flac",
            "flac-wrong.bin",
            "aac.m4a",
        ] {
            let input = InputContext::open_local(&fixture(name)).unwrap();
            let index = select(input.media_info()).unwrap();
            let decoder = AudioDecoder::from_stream(&input, index).unwrap();
            validate(decoder.info()).unwrap();
        }
        for name in ["unsupported.wav", "ambiguous.m4a"] {
            let input = InputContext::open_local(&fixture(name)).unwrap();
            assert!(select(input.media_info()).is_err());
        }
        for name in ["surround.flac", "rate96.flac"] {
            let input = InputContext::open_local(&fixture(name)).unwrap();
            let index = select(input.media_info()).unwrap();
            assert_eq!(
                validate(AudioDecoder::from_stream(&input, index).unwrap().info()),
                Err(crate::RuntimeError::LocalSource(
                    LocalSourceFailure::UnsupportedStreamLayout
                ))
            );
        }
    }
    #[test]
    fn source_mutation_and_local_io_reservation_fail_typed_and_retire() {
        let p = std::env::temp_dir().join(format!(
            "rcg03-change-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::copy(fixture("16-48000-stereo.flac"), &p).unwrap();
        let budget = LocalIoBudget::default();
        let file = FileByteSource::open(&p).unwrap();
        let metadata = file.metadata().unwrap();
        let first = file.into_async(budget.clone(), true).unwrap();
        let checked = StableLocal::new(first, p.clone(), &metadata).unwrap();
        let second = FileByteSource::open(&p)
            .unwrap()
            .into_async(budget.clone(), true)
            .unwrap();
        let error = FileByteSource::open(&p)
            .unwrap()
            .into_async(budget.clone(), true)
            .err()
            .unwrap();
        assert_eq!(
            classify(FfmpegError::Source(error)),
            crate::RuntimeError::LocalSource(LocalSourceFailure::ResourceBudget)
        );
        assert_eq!(budget.workers(), 2);
        std::fs::write(&p, b"changed").unwrap();
        assert_eq!(
            classify(FfmpegError::Source(checked.failure().unwrap())),
            crate::RuntimeError::LocalSource(LocalSourceFailure::SourceChanged)
        );
        drop(checked);
        drop(second);
        assert_eq!(budget.workers(), 0);
        std::fs::remove_file(p).unwrap();
    }
}
