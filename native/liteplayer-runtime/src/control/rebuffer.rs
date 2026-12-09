use super::*;

impl Control {
    pub(super) fn converge_rebuffer(
        &mut self,
        output: &mut liteplayer_pipewire::PipeWireOutput<'_>,
        signals: &Signals,
    ) -> Result<bool, RuntimeError> {
        let (low_water, resume_water) = crate::rebuffer::thresholds();
        let flow = signals
            .http
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
            .and_then(|s| s.snapshot());
        let sealed = signals.seek.sealed_epoch.load(Ordering::Acquire)
            == signals.seek.epoch.load(Ordering::Acquire);
        if !self.rebuffer.active()
            && self.output_active
            && !self.desired_pause
            && !sealed
            && matches!(
                output.terminal_state(),
                liteplayer_pipewire::TerminalState::Open
            )
            && flow.is_some_and(|s| s.consumer_waiting)
            && self.ring_frames <= low_water
        {
            output.pause().map_err(RuntimeError::NativePauseFailed)?;
            self.output_active = false;
            self.sessions
                .freeze_presentation(signals.generation, self.now())
                .map_err(|_| RuntimeError::Protocol)?;
            self.rebuffer.enter();
            signals
                .prime_threshold
                .store(resume_water, Ordering::Release);
            signals.need_prime.store(true, Ordering::Release);
            self.worker.wake();
        }
        if !self.rebuffer.active() {
            return Ok(false);
        }
        if self.desired_pause {
            let previous = self.execution;
            if signals.gate.paused() || signals.done.load(Ordering::Acquire) {
                if self.sessions.player().state() == PlaybackState::Playing {
                    self.apply(PlaybackCommand::Pause)?;
                }
                self.execution = ExecutionState::Paused;
            } else {
                self.execution = ExecutionState::Pausing;
            }
            if previous != self.execution {
                signals.wake.notify();
            }
            return Ok(true);
        }
        self.execution = ExecutionState::Rebuffering;
        if self.ring_frames >= resume_water || sealed {
            output.resume().map_err(RuntimeError::NativeResumeFailed)?;
            self.output_active = true;
            if self.sessions.player().state() == PlaybackState::Paused {
                self.apply(PlaybackCommand::Resume)?;
            }
            self.execution = ExecutionState::Running;
            self.rebuffer.finish();
            signals
                .prime_threshold
                .store(crate::PRIME_FRAMES, Ordering::Release);
            signals.need_prime.store(false, Ordering::Release);
        }
        Ok(true)
    }
}
