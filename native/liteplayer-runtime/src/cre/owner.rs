//! Retained inspector owner. Construct and consume on the same worker thread.
use super::*;
use crate::SourceSpec;
use liteplayer_engine::{CancellationToken, prepared::PreparationAuthority};
use liteplayer_ffmpeg::*;
use std::time::Instant;
#[allow(clippy::large_enum_variant)] // Bounded inline authority, no additional heap owner.
pub(crate) enum Owner {
    Local(LocalInspectedSource, Option<SeekMapping>),
    Remote(RemoteInspectedSource, bool),
}
impl Owner {
    pub fn inspect(
        source: SourceSpec,
        authority: PreparationAuthority,
        revision: u64,
        deadline: Instant,
        token: CancellationToken,
        budget: LocalIoBudget,
    ) -> Result<Self, Error> {
        let cancel = move || token.checkpoint().is_err();
        match source {
            SourceSpec::PinnedLocal(file) => Ok(Self::Local(
                LocalInspectedSource::inspect_pinned(file, authority, revision, deadline, cancel, budget)?,
                None,
            )),
            SourceSpec::AutomaticLocal(path) => Ok(Self::Local(
                LocalInspectedSource::inspect_with_budget(
                    &path, authority, revision, deadline, cancel, budget,
                )?,
                None,
            )),
            SourceSpec::SeekableLocal { path, mapping } => Ok(Self::Local(
                LocalInspectedSource::inspect_with_budget(
                    &path, authority, revision, deadline, cancel, budget,
                )?,
                Some(mapping),
            )),
            SourceSpec::Http(request) => Ok(Self::Remote(
                RemoteInspectedSource::inspect(*request, authority, revision, deadline, cancel)?,
                false,
            )),
            SourceSpec::RefreshableHttp { request, .. } => Ok(Self::Remote(
                RemoteInspectedSource::inspect(*request, authority, revision, deadline, cancel)?,
                true,
            )),
            _ => Err(Error::PreparedLayoutUnsupported),
        }
    }
    pub fn certificate(&self) -> PreparedInspectionCertificate {
        match self {
            Self::Local(s, _) => s.certificate(),
            Self::Remote(s, _) => s.certificate(),
        }
    }
    pub fn verify(&mut self, a: PreparationAuthority, r: u64, d: Instant) -> Result<(), Error> {
        match self {
            Self::Local(s, _) => s.verify(a, r, d),
            Self::Remote(s, _) => s.verify(a, r, d),
        }
    }
    pub fn open(self) -> Result<(Opened, Option<SeekMapping>, bool), Error> {
        Ok(match self {
            Self::Local(s, m) => {
                let lead = s.certificate().encoded_lead_model();
                // A long sparse or oversized-packet source cannot obtain Ready
                // on byte count alone. Short sources can own their entire tail.
                if lead.payload_end - lead.payload_start > LOCAL_BYTE_CAPACITY as u64
                    && lead.lead_ns(
                        lead.payload_start,
                        lead.payload_start
                            .saturating_add(LOCAL_LOW_WATERMARK as u64),
                    ) < LOCAL_REQUIRED_MEDIA_LEAD_NS
                {
                    return Err(Error::PreparedLayoutUnsupported);
                }
                let mut replay = s.into_replay();
                replay.source.set_lead_model(lead);
                (Opened::Local(replay), m, false)
            }
            Self::Remote(s, refresh) => (Opened::Remote(s.into_replay()), None, refresh),
        })
    }
}
pub(crate) enum Opened {
    Local(MetadataReplay<AsyncLocalByteSource>),
    Remote(MetadataReplay<liteplayer_http::HttpByteSource>),
}
impl Opened {
    pub fn local_monitor(&self) -> Option<LocalByteMonitor> {
        match self {
            Self::Local(s) => Some(s.source.monitor()),
            Self::Remote(_) => None,
        }
    }
    pub fn interrupt(&mut self, f: impl Fn() -> bool + 'static) {
        match self {
            Self::Remote(s) => s.source.prepared_interrupt(f),
            Self::Local(s) => s.source.set_interrupt(f),
        }
    }
}
impl MediaByteSource for Opened {
    fn capabilities(&self) -> SourceCapabilities {
        match self {
            Self::Local(s) => s.capabilities(),
            Self::Remote(s) => s.capabilities(),
        }
    }
    fn cancelled(&self) -> bool {
        match self {
            Self::Local(s) => s.cancelled(),
            Self::Remote(s) => s.cancelled(),
        }
    }
    fn failure(&self) -> Option<SourceError> {
        match self {
            Self::Local(s) => s.failure(),
            Self::Remote(s) => s.failure(),
        }
    }
    fn read(&mut self, b: &mut [u8]) -> SourceRead {
        match self {
            Self::Local(s) => s.read(b),
            Self::Remote(s) => s.read(b),
        }
    }
    fn seek(&mut self, t: SourceSeek) -> Result<u64, SourceError> {
        match self {
            Self::Local(s) => s.seek(t),
            Self::Remote(s) => s.seek(t),
        }
    }
    fn position(&self) -> u64 {
        match self {
            Self::Local(s) => s.position(),
            Self::Remote(s) => s.position(),
        }
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        match self {
            Self::Local(s) => s.length(),
            Self::Remote(s) => s.length(),
        }
    }
}
