"""Product route state. Native alone owns authority and graph operations."""
from dataclasses import dataclass


@dataclass(frozen=True)
class OutputRouteModel:
    requested: object = None
    effective: object = None
    pending: object = None
    revision: int = 0
    state: str = 'Stopped'
    busy: bool = False
    failure: object = None
    publication: int = 0
    auto_fallback: bool = False


class OutputRouteController:
    """One receipt and one latest intent; no playback or queue side effects."""
    def __init__(self, player, publish=None):
        self._player = player
        self._publish = publish or (lambda event, model: None)
        self.model = OutputRouteModel()
        self._receipt = None
        self._desired = None
        self._context = (0, 0, 0)
        self._revision = 0
        self._generation = 0
        self._epoch = 0
        self._publication = 0
        self._event_sequence = 0
        self._loss_id = 0
        self._server_cookie = 0
        self._enabled = True
        self.publications = 0
        self.stale = 0
        self.duplicates = 0

    def retire(self):
        self._enabled = False
        self._receipt = self._desired = None
        self.model = OutputRouteModel(revision=self.model.revision, publication=self.model.publication)
        self._publish('OutputRouteStopped', self.model)

    def activate(self):
        self._enabled = True

    def server_lost(self):
        """Native proved whole-server loss; every old graph object is gone."""
        self._enabled = False
        self._receipt = self._desired = None
        self.model = OutputRouteModel(
            requested=self.model.requested, revision=self.model.revision,
            state='OutputLost', failure='PipeWireServerLost',
            publication=self.model.publication)
        self._publish('PipeWireServerLost', self.model)

    def request(self, endpoint):
        if not self._enabled:
            return False
        import liteplayer_native as native
        if not isinstance(endpoint, native.OutputEndpoint):
            raise TypeError('Native output identity required')
        if self.model.state == 'Stable' and endpoint.serial == self.model.effective and endpoint.server_cookie == self._server_cookie and self._receipt is None and self._desired is None:
            return False
        self._desired = endpoint
        self._submit()
        return True

    def _submit(self):
        if self._receipt is not None or self._desired is None:
            return
        player = self._player()
        if player is None:
            return
        endpoint, self._desired = self._desired, None
        self._receipt = player.try_request_output_route(endpoint)
        self.model = OutputRouteModel(
            endpoint.serial, self.model.effective, self.model.pending,
            self.model.revision, 'Requested', publication=self.model.publication)
        self._publish('OutputRouteRequested', self.model)

    def poll(self):
        if self._receipt is not None:
            answer = self._receipt.poll()
            if answer is not None:
                self._receipt = None
                if answer.error_code:
                    if answer.error_code == 'QueueFull':
                        # The next normal poll may retry only the latest intent.
                        self.model = OutputRouteModel(
                            self.model.requested, self.model.effective,
                            revision=self.model.revision, state='Rejected',
                            failure=answer.error_code, publication=self.model.publication)
                    else:
                        busy = answer.error_code == 'RouteBusy'
                        self.model = OutputRouteModel(
                            self.model.requested, self.model.effective,
                            revision=self.model.revision, state='Busy' if busy else 'Rejected',
                            busy=busy, failure=answer.error_code, publication=self.model.publication)
                        self._publish('OutputRouteBusy' if busy else 'OutputRouteRejected', self.model)
                elif answer.snapshot is not None:
                    self.observe(answer.snapshot, acknowledged=True)
        self._submit()

    def observe(self, snapshot, *, acknowledged=False):
        if not self._enabled:
            self.stale += 1
            return False
        route = getattr(snapshot, 'output_route', None)
        if route is None:
            return False
        import liteplayer_native as native
        if not isinstance(snapshot, native.PlaybackSnapshot) or not isinstance(route, native.OutputRouteSnapshot):
            self.stale += 1
            return False
        generation = snapshot.generation or 0
        epoch = snapshot.native_epoch or 0
        context = (generation, snapshot.media_epoch or 0, max(1, snapshot.source_revision))
        if (generation and context < self._context
                or generation and generation < self._generation
                or epoch and epoch < self._epoch
                or route.revision < self._revision
                or route.publication < self._publication):
            self.stale += 1
            return False
        if generation:
            self._context = max(self._context, context)
        self._revision = max(self._revision, route.revision)
        self._server_cookie = route.server_cookie
        self._generation = max(self._generation, generation)
        self._epoch = max(self._epoch, epoch)
        # The immutable commit keeps its original media context. A later
        # source handoff may retain this physical stream and effective route.
        # Only a fresh frozen Native snapshot can report that current state;
        # whole-context/revision watermarks reject older observations.
        commit = route.committed
        if route.publication > self._publication and route.effective is not None:
            if (commit is None or commit.to_output != route.effective
                    or commit.native_output_epoch != epoch
                    or commit.native_stream_identity != route.native_stream_identity
                    or commit.server_cookie != route.server_cookie):
                self.stale += 1
                return False
            self._publication = route.publication
            self.publications += 1
            event = 'OutputRouteCommitted'
        elif route.event_sequence == self._event_sequence:
            self.duplicates += 1
            # An accepted A→A request after Busy/rejection changes no Native
            # fact. Its receipt still settles the requested presentation; a
            # normal duplicate poll must not erase an unacknowledged intent.
            if (acknowledged and route.state == 'Stable'
                    and self.model.state == 'Requested'
                    and self.model.requested == route.effective):
                self.model = OutputRouteModel(
                    route.requested, route.effective, route.pending,
                    route.revision, route.state, publication=route.publication)
                self._publish('OutputRouteNoOp', self.model)
            return False
        else:
            event = route.event
        if route.lost and route.lost_transaction_id != self._loss_id:
            self._loss_id = route.lost_transaction_id
            event = 'ActiveOutputLost'
        self._event_sequence = route.event_sequence
        requested = self.model.requested if route.switching else route.requested
        if route.state == 'Stopped':
            requested = None
            self._desired = None
        self.model = OutputRouteModel(
            requested, route.effective, route.pending, route.revision,
            route.state, failure=route.failure, publication=route.publication)
        self._publish(event, self.model)
        return True
