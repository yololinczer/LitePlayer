use super::*;
use liteplayer_pipewire::{OutputEndpoint, OutputRouteSnapshot, PipeWireOutput};
use std::collections::VecDeque;

#[derive(Default)]
pub(super) struct Routes {
    pub snapshot: OutputRouteSnapshot,
    pub queue: VecDeque<Envelope>,
    next_request: u64,
}
impl Control {
    pub(super) fn route_busy(&self) -> bool {
        self.routes.snapshot.switching() || !self.routes.queue.is_empty()
    }
    pub(super) fn route_tick(
        &mut self,
        output: &mut PipeWireOutput<'_>,
    ) -> Result<(), RuntimeError> {
        if !self.active_valid() {
            self.route_retired();
            return Ok(());
        }
        let session = self.sessions.current().ok_or(RuntimeError::Protocol)?;
        output.bind_route_context(
            session.generation().get(),
            session.media_epoch().get(),
            self.refresh.snapshot.revision.max(1),
        );
        self.routes.snapshot = output.route_snapshot();
        // An authorization refresh can originate asynchronously. It takes
        // priority, and the route's irrevocable revoke barrier must finish
        // before refresh code can apply a new source on this output.
        if self.refresh.frozen && self.routes.snapshot.pending.id != 0 {
            output.revoke_route(self.routes.snapshot.pending);
        }
        while let Some(envelope) = self.routes.queue.pop_front() {
            let result = match envelope.command {
                RuntimeCommand::OutputInventory { reply } => {
                    let _ = reply.try_send(Ok(output.route_endpoints()));
                    Ok(())
                }
                RuntimeCommand::RequestOutputRoute {
                    serial,
                    server_cookie,
                } => {
                    if !self.prepared.quiescent()
                        || self.refresh.frozen
                        || self.sessions.player().state() == PlaybackState::Seeking
                        || !matches!(
                            self.execution,
                            ExecutionState::Running
                                | ExecutionState::Paused
                                | ExecutionState::OutputLost
                        )
                    {
                        Err(RuntimeError::RouteBusy)
                    } else {
                        self.routes.next_request = self
                            .routes
                            .next_request
                            .checked_add(1)
                            .ok_or(RuntimeError::Protocol)?;
                        match output.request_route(serial, server_cookie, self.routes.next_request)
                        {
                            0 | 1 => Ok(()),
                            _ => Err(RuntimeError::RouteRejected),
                        }
                    }
                }
                RuntimeCommand::RevokeOutputRoute { authority } => {
                    match output.revoke_route(authority) {
                        0 | 1 => Ok(()),
                        _ => Err(RuntimeError::StaleOutputRoute),
                    }
                }
                _ => unreachable!("only output commands are deferred"),
            };
            self.routes.snapshot = output.route_snapshot();
            let answer = result.map(|()| self.snapshot());
            let _ = envelope.reply.try_send(answer);
        }
        self.routes.snapshot = output.route_snapshot();
        if self.routes.snapshot.lost != 0 || self.routes.snapshot.failed != 0 {
            self.desired_pause = true;
            if let Some(signals) = &self.active {
                signals.gate.request(true)?;
            }
            if self.output_active {
                // A committed terminal drain is already irreversible. Route
                // validity still blocks ordinary Playing/Ended publication.
                if self.sessions.check_pause().is_ok() {
                    output.pause().map_err(RuntimeError::NativePauseFailed)?;
                }
                self.output_active = false;
            }
            if self.sessions.player().state() == PlaybackState::Playing
                && self.sessions.check_pause().is_ok()
            {
                self.apply(PlaybackCommand::Pause)?;
            }
            self.execution = ExecutionState::OutputLost;
            self.worker.wake();
        }
        Ok(())
    }
    pub(super) fn route_retired(&mut self) {
        self.routes.snapshot.effective = 0;
        self.routes.snapshot.pending = Default::default();
        self.routes.snapshot.pending_request = 0;
        self.routes.snapshot.stopped = 1;
        self.routes.snapshot.lost = 0;
        while let Some(envelope) = self.routes.queue.pop_front() {
            if let RuntimeCommand::OutputInventory { reply } = envelope.command {
                let _ = reply.try_send(Ok(Vec::<OutputEndpoint>::new()));
            }
            let _ = envelope.reply.try_send(Err(RuntimeError::StaleOutputRoute));
        }
    }
}
