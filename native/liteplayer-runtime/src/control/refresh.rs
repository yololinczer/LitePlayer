use super::*;
use crate::{LogicalSourceId, RefreshFailure, RefreshReason, RefreshRequest};
impl Control {
    fn refresh_authority(&mut self, authority: RefreshRequest) -> Result<(), RuntimeError> {
        let current = self.refresh.accepts(authority, authority.source);
        let expired = self
            .refresh
            .started
            .is_none_or(|t| t.elapsed() >= crate::refresh::RESPONSE_TIMEOUT);
        if !self.active_valid() || !current || expired {
            return Err(RuntimeError::StaleRefreshResult);
        }
        Ok(())
    }
    pub(super) fn apply_refreshed(
        &mut self,
        authority: RefreshRequest,
        identity: LogicalSourceId,
        request: liteplayer_http::HttpSourceRequest,
    ) -> Result<(), RuntimeError> {
        self.refresh_authority(authority)?;
        if identity != authority.source {
            self.fail(RuntimeError::Refresh(RefreshFailure::SourceMismatch))?;
            return Err(RuntimeError::Refresh(RefreshFailure::SourceMismatch));
        }
        self.refresh.preparing = true;
        let signals = self.active.as_ref().ok_or(RuntimeError::Protocol)?;
        *signals
            .refresh
            .candidate
            .lock()
            .unwrap_or_else(|p| p.into_inner()) = Some(request);
        self.worker.wake();
        Ok(())
    }
    pub(super) fn reject_refresh(
        &mut self,
        authority: RefreshRequest,
        reason: RefreshFailure,
    ) -> Result<(), RuntimeError> {
        self.refresh_authority(authority)?;
        self.refresh.finish(false);
        self.fail(RuntimeError::Refresh(reason))
    }
    pub(super) fn expire_source(
        &mut self,
        generation: liteplayer_core::PlaybackGeneration,
        revision: u64,
    ) -> Result<(), RuntimeError> {
        if !self.active_valid()
            || self.refresh.source.is_none()
            || self.sessions.player().generation() != Some(generation)
            || self.refresh.snapshot.revision != revision
        {
            return Err(RuntimeError::StaleRefreshResult);
        }
        self.sessions
            .check_pause()
            .map_err(|_| RuntimeError::TerminalCompletionCommitted)?;
        if self.refresh.explicit_expired_revision == revision {
            return Ok(());
        }
        self.refresh.explicit_expired_revision = revision;
        // A committed fresh revision can expire while its first Seek is still
        // priming. It is distinct from duplicate expiry facts for the revision
        // currently being resolved.
        if !self.refresh.active() || self.refresh.applying {
            self.refresh.frozen = true;
            let s = self.active.as_ref().ok_or(RuntimeError::Protocol)?;
            s.refresh.explicit_expiry.store(true, Ordering::Release);
            s.refresh.interrupt.store(true, Ordering::Release);
            if let Some(http) = s.http.lock().unwrap_or_else(|p| p.into_inner()).as_ref() {
                http.retire_transport();
            }
            self.worker.wake();
        }
        Ok(())
    }
    pub(super) fn refresh_tick(
        &mut self,
        mut output: Option<&mut liteplayer_pipewire::PipeWireOutput<'_>>,
    ) -> Result<(), RuntimeError> {
        if self.refresh.source.is_none() || !self.active_valid() {
            return Ok(());
        }
        if self.sessions.check_pause().is_err() {
            return Ok(());
        }
        let signals = self.active.as_ref().ok_or(RuntimeError::Protocol)?.clone();
        if signals.done.load(Ordering::Acquire) {
            return Ok(());
        }
        let auth = signals
            .http
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
            .and_then(|o| o.snapshot())
            .and_then(|s| s.failure)
            .is_some_and(|e| {
                e.kind == liteplayer_http::HttpFailureKind::Authorization
                    && matches!(e.status, Some(401 | 403))
            });
        if (auth
            || self.refresh.frozen
            || signals.refresh.explicit_expiry.load(Ordering::Acquire)
            || signals.refresh.reason.load(Ordering::Acquire) != 0)
            && self.routes.snapshot.switching()
        {
            self.refresh.frozen = true;
            if let Some(o) = output.as_mut() {
                o.revoke_route(self.routes.snapshot.pending);
            }
            return Ok(());
        }
        if let Some(o) = output.as_mut() {
            let accepted = o.source_stats().accepted_media_frames;
            self.refresh
                .progress(accepted.saturating_sub(self.refresh_output_progress));
            self.refresh_output_progress = accepted;
        }
        if !self.refresh.applying
            && (auth
                || signals.refresh.explicit_expiry.load(Ordering::Acquire)
                || self.refresh.frozen
                || signals.refresh.reason.load(Ordering::Acquire) != 0)
        {
            if let Some(o) = output.as_mut()
                && self.output_active
            {
                o.pause().map_err(RuntimeError::NativePauseFailed)?;
                self.output_active = false;
            }
            self.refresh.frozen = true;
            // begin_seek already froze the previous presentation epoch. Its
            // replacement epoch is not anchored until landing; never freeze
            // that old clock using the new media identity.
            if self.sessions.player().state() != PlaybackState::Seeking {
                self.sessions
                    .freeze_presentation(signals.generation, self.now())
                    .map_err(|_| RuntimeError::Protocol)?;
            }
            self.execution = ExecutionState::RefreshingSource;
            if auth && !self.refresh.active() {
                signals.refresh.interrupt.store(true, Ordering::Release);
                self.worker.wake();
            }
        }
        let reason = signals.refresh.reason.swap(0, Ordering::AcqRel);
        if reason != 0 {
            if self.refresh.active() {
                self.refresh.finish(false);
            }
            let resume = self
                .sessions
                .presentation_at(self.now())
                .map_err(|_| RuntimeError::Protocol)?
                .map_or(liteplayer_core::MediaPosition::ZERO, |p| p.media);
            let target = self
                .seek
                .as_ref()
                .and_then(|s| s.snapshot)
                .filter(|s| !s.completed)
                .map_or(resume, |s| s.requested);
            let target = self.refresh.target.unwrap_or(target);
            self.next_refresh_id = self
                .next_refresh_id
                .checked_add(1)
                .ok_or(RuntimeError::Protocol)?;
            let reason = match reason {
                401 => RefreshReason::Unauthorized,
                403 => RefreshReason::Forbidden,
                _ => RefreshReason::UrlExpired,
            };
            if let Err(error) =
                self.refresh
                    .begin(self.next_refresh_id, signals.generation, reason, target)
            {
                self.fail(RuntimeError::Refresh(error))?;
                return Ok(());
            }
            self.execution = ExecutionState::RefreshingSource;
        }
        if self.refresh.active()
            && signals.refresh.prepared.load(Ordering::Acquire)
            && !self.refresh.applying
        {
            let expired = signals
                .refresh
                .deadline
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .is_none_or(|d| Instant::now() >= d);
            if expired {
                self.fail(RuntimeError::Refresh(RefreshFailure::Timeout))?;
                return Ok(());
            }
            let revision = self
                .refresh
                .snapshot
                .revision
                .checked_add(1)
                .ok_or(RuntimeError::Protocol)?;
            self.refresh.snapshot.http_headers_ns =
                signals.refresh.open_times[3].load(Ordering::Acquire);
            self.refresh.snapshot.prefix_ns = signals.refresh.open_times[2].load(Ordering::Acquire);
            self.refresh.snapshot.http_ready_ns =
                signals.refresh.open_times[0].load(Ordering::Acquire);
            self.refresh.snapshot.probe_ns = signals.refresh.open_times[1].load(Ordering::Acquire);
            self.refresh.applying = true;
            if !signals.constructed.load(Ordering::Acquire) {
                let epoch = self
                    .sessions
                    .refresh_constructing()
                    .map_err(|_| RuntimeError::Protocol)?;
                signals.seek.epoch.store(epoch.get(), Ordering::Release);
                self.refresh.snapshot.revision = revision;
            } else {
                if matches!(
                    self.sessions.player().state(),
                    PlaybackState::Opening | PlaybackState::Ready
                ) && self.seek.is_none()
                {
                    self.fail(RuntimeError::Refresh(RefreshFailure::PreparationFailed))?;
                    return Ok(());
                }
                let target = self.refresh.target.ok_or(RuntimeError::Protocol)?;
                let (tx, rx) = std::sync::mpsc::sync_channel(1);
                self.seek_command(target, tx);
                if let Ok(Err(e)) = rx.try_recv() {
                    self.fail(e)?;
                    return Ok(());
                }
                self.refresh.snapshot.revision = revision;
            }
            signals.refresh.prepared.store(false, Ordering::Release);
            self.worker.wake();
        }
        Ok(())
    }
}

#[cfg(all(test, feature = "diagnostics"))]
mod tests {
    use super::*;
    #[test]
    fn failure_commitment_retires_refresh_fact_before_cleanup_finishes() {
        let (mut c, _handle) = super::super::terminal_tests::make_control();
        c.sessions
            .apply(
                PlaybackCommand::Open {
                    source: SourceId::new(1),
                },
                c.now(),
            )
            .unwrap();
        let current = c.sessions.current().unwrap();
        let token = current.token();
        let signals = Arc::new(Signals::new(
            current.generation(),
            current.media_epoch(),
            c.ingress.wake.clone(),
        ));
        c.active = Some(signals.clone());
        c.token = Some(token);
        c.sessions
            .construct(
                |_| {
                    Ok(Lease {
                        output_closed: Rc::new(Cell::new(true)),
                        signals: signals.clone(),
                    })
                },
                c.now(),
            )
            .unwrap();
        c.sessions.apply(PlaybackCommand::Play, c.now()).unwrap();
        c.refresh.source = Some(LogicalSourceId([1; 32]));
        c.refresh.snapshot.revision = 1;
        c.refresh
            .begin(
                1,
                signals.generation,
                RefreshReason::Forbidden,
                liteplayer_core::MediaPosition::ZERO,
            )
            .unwrap();
        c.fail(RuntimeError::Refresh(RefreshFailure::ProviderUnavailable))
            .unwrap();
        let snapshot = c.snapshot();
        assert_eq!(snapshot.state, PlaybackState::Failed);
        assert!(snapshot.refresh.request.is_none());
        assert!(!signals.done.load(Ordering::Acquire));
        assert_eq!(snapshot.refresh.failures, 1);
        signals.done.store(true, Ordering::Release);
    }
    #[test]
    fn expired_prepared_candidate_cannot_mint_source_or_media_revision() {
        let (mut c, _handle) = super::super::terminal_tests::make_control();
        c.sessions
            .apply(
                PlaybackCommand::Open {
                    source: SourceId::new(1),
                },
                c.now(),
            )
            .unwrap();
        let current = c.sessions.current().unwrap();
        let token = current.token();
        let epoch = current.media_epoch();
        let signals = Arc::new(Signals::new(
            current.generation(),
            epoch,
            c.ingress.wake.clone(),
        ));
        c.active = Some(signals.clone());
        c.token = Some(token);
        c.sessions
            .construct(
                |_| {
                    Ok(Lease {
                        output_closed: Rc::new(Cell::new(true)),
                        signals: signals.clone(),
                    })
                },
                c.now(),
            )
            .unwrap();
        c.sessions.apply(PlaybackCommand::Play, c.now()).unwrap();
        c.refresh.source = Some(LogicalSourceId([1; 32]));
        c.refresh.snapshot.revision = 1;
        c.refresh
            .begin(
                1,
                signals.generation,
                RefreshReason::Forbidden,
                liteplayer_core::MediaPosition::ZERO,
            )
            .unwrap();
        c.refresh.preparing = true;
        signals.refresh.prepared.store(true, Ordering::Release);
        *signals.refresh.deadline.lock().unwrap() =
            Some(Instant::now() - std::time::Duration::from_secs(1));
        c.refresh_tick(None).unwrap();
        assert_eq!(c.refresh.snapshot.revision, 1);
        assert!(c.refresh.snapshot.request.is_none());
        assert_eq!(
            c.failure,
            Some(RuntimeError::Refresh(RefreshFailure::Timeout))
        );
        assert_eq!(signals.seek.epoch.load(Ordering::Acquire), epoch.get());
        signals.done.store(true, Ordering::Release);
    }
}
