use super::*;
use liteplayer_core::{MediaPosition, MediaTimelineEpoch};
impl Control {
    pub(super) fn natural_progress(
        &mut self,
        output: &mut liteplayer_pipewire::PipeWireOutput<'_>,
        signals: &Signals,
        epoch: MediaTimelineEpoch,
    ) -> Result<(), RuntimeError> {
        if signals.seek.sealed_epoch.load(Ordering::Acquire) == epoch.get()
            && matches!(
                output.terminal_state(),
                liteplayer_pipewire::TerminalState::Open
                    | liteplayer_pipewire::TerminalState::Ready(_)
            )
        {
            let summary = signals.finite.get(epoch).ok_or(RuntimeError::Protocol)?;
            self.sessions
                .confirm_terminal_endpoint(signals.generation, epoch, summary.endpoint, self.now())
                .map_err(|_| RuntimeError::Protocol)?;
            if !signals.done.load(Ordering::Acquire) {
                self.report = summary.media;
            }
            self.capabilities.duration = liteplayer_core::DurationKnowledge::Exact(
                liteplayer_core::MediaDuration::from_nanos(summary.endpoint.as_nanos())
                    .map_err(|_| RuntimeError::Protocol)?,
            );
            self.eof.summary = Some(summary);
            output.seal_media(summary.media.produced_frames)?;
            self.eof.stage = if matches!(
                output.terminal_state(),
                liteplayer_pipewire::TerminalState::Ready(_)
            ) {
                if self.eof.owner_times_ns[0] == 0 {
                    self.eof.owner_times_ns[0] = signals.finite.elapsed();
                }
                crate::EofStage::TerminalReady
            } else {
                crate::EofStage::TailPending
            };
        }
        // Accepted contiguous MEDIA grants eligibility only. It says nothing
        // about the physical DAC. Silence and graph timing never enter this sum.
        if self.continuation_running()
            && let Some(actual) = signals.seek.actual(epoch)
        {
            let accepted = output.source_stats().accepted_media_frames;
            let mut horizon = actual.as_nanos() + u128::from(accepted) * 1_000_000_000 / 48000;
            let samples = signals.finite.playable_samples.load(Ordering::Acquire);
            let rate = signals.finite.sample_rate.load(Ordering::Relaxed);
            if rate > 0 {
                horizon = horizon.min(
                    actual.as_nanos() + u128::from(samples) * 1_000_000_000 / u128::from(rate),
                );
            }
            if let Some(summary) = self.eof.summary.filter(|s| s.epoch == Some(epoch)) {
                horizon = horizon.min(summary.endpoint.as_nanos());
            }
            if let Some(s) = &self.seek
                && let liteplayer_core::DurationKnowledge::Exact(end) = s.mapping.duration()
            {
                horizon = horizon.min(end.as_nanos());
            }
            self.eof.horizon =
                Some(MediaPosition::from_nanos(horizon).map_err(|_| RuntimeError::Protocol)?);
            self.sessions
                .grant_presentation(
                    signals.generation,
                    epoch,
                    self.now(),
                    MediaPosition::from_nanos(horizon).map_err(|_| RuntimeError::Protocol)?,
                )
                .map_err(|_| RuntimeError::Protocol)?;
        }
        Ok(())
    }
}
