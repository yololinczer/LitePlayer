//! Same HTTP worker and entity from inspection through retained replay.
use super::{Error, InspectedSource, MetadataReplay, PreparedInspectionCertificate, inspect};
use liteplayer_engine::prepared::PreparationAuthority;
use liteplayer_http::{
    HttpByteSource, HttpFailureKind, HttpSourceRequest, PreparedEntityCertificate,
};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Instant,
};
pub struct RemoteInspectedSource {
    entity: PreparedEntityCertificate,
    inspected: InspectedSource<HttpByteSource>,
    inspecting: Arc<AtomicBool>,
}
impl RemoteInspectedSource {
    pub fn inspect(
        request: HttpSourceRequest,
        authority: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
        cancel: impl Fn() -> bool + 'static,
    ) -> Result<Self, Error> {
        let inspecting = Arc::new(AtomicBool::new(true));
        let state = inspecting.clone();
        let source = HttpByteSource::open_prepared(request, move || {
            cancel() || (state.load(Ordering::Acquire) && Instant::now() >= deadline)
        })
        .map_err(|e| match e.kind {
            HttpFailureKind::RecoveryIdentityUnavailable
            | HttpFailureKind::RecoveryRangeUnavailable => {
                Error::PreparedMetadataIdentityUnavailable
            }
            HttpFailureKind::ResourceChanged => Error::PreparedMetadataChanged,
            HttpFailureKind::Cancelled => Error::PreparedAdmissionCancelled,
            _ => Error::PreparedInspectionFailed,
        })?;
        let entity = source
            .prepared_entity()
            .ok_or(Error::PreparedMetadataIdentityUnavailable)?;
        let inspected = inspect(source, authority, runtime_revision, deadline)?;
        Ok(Self {
            entity,
            inspected,
            inspecting,
        })
    }
    pub fn certificate(&self) -> PreparedInspectionCertificate {
        self.inspected.certificate()
    }
    pub fn verify(
        &mut self,
        authority: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
    ) -> Result<(), Error> {
        // The first replay range starts at zero; inspection ends after a nonzero
        // metadata read. Seeking back forces the retained HTTP worker to issue a
        // new Range against its existing Entity (never Entity=None).
        if self.inspected.replay.source.prepared_entity() != Some(self.entity) {
            return Err(Error::PreparedMetadataChanged);
        }
        self.inspected
            .verify(authority, runtime_revision, deadline)?;
        if self.inspected.replay.source.prepared_entity() != Some(self.entity) {
            return Err(Error::PreparedMetadataChanged);
        }
        Ok(())
    }
    pub fn into_replay(self) -> MetadataReplay<HttpByteSource> {
        self.inspecting.store(false, Ordering::Release);
        self.inspected.into_replay()
    }
}

const _: () = assert!(
    size_of::<PreparedEntityCertificate>() + size_of::<PreparedInspectionCertificate>() <= 2048
);
