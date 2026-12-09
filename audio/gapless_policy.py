"""Optional preparation policy. Native terminal PCM remains the boundary clock."""
from dataclasses import dataclass
from enum import Enum
from uuid import UUID


class GaplessIneligibility(str, Enum):
    BACKEND_UNSUPPORTED = 'BackendUnsupported'
    PREPARATION_REJECTED = 'PreparationRejected'
    BUDGET_EXCEEDED = 'BudgetExceeded'
    TIMELINE_UNSUPPORTED = 'TimelineUnsupported'
    LATE_PREPARATION = 'LatePreparation'
    SOURCE_UNAVAILABLE = 'SourceUnavailable'
    AUTHORITY_CHANGED = 'AuthorityChanged'


def preparation_reason(code):
    if code == 'PreparedResourceBudgetExceeded':
        return GaplessIneligibility.BUDGET_EXCEEDED
    if code in ('PreparedTimelineMismatch', 'HandoffBoundaryMismatch'):
        return GaplessIneligibility.TIMELINE_UNSUPPORTED
    if code in ('StalePreparedSource', 'StaleQueueEntry', 'StaleCanonicalMapping'):
        return GaplessIneligibility.AUTHORITY_CHANGED
    return GaplessIneligibility.PREPARATION_REJECTED


def committed_successor_terminal(snapshot, authority, target):
    """A delayed observer may see B's verified Ended before seeing Playing.

    The immutable grant/commit already binds the full selected source. Its
    exact source/plan/generation receipt plus current terminal facts remain
    authoritative after Native retires the live active binding. Closed/Failed,
    old-generation facts and an uncommitted seal cannot substitute for this.
    """
    prep = snapshot.preparation
    fact = getattr(prep, 'successor', None)
    if (authority is None or fact is None or snapshot.state != 'Ended'
            or getattr(snapshot, 'failure', None) is not None
            or not getattr(snapshot, 'facts_current', False)
            or getattr(snapshot, 'facts_generation', None) != snapshot.generation
            or not getattr(snapshot, 'terminal_committed', False)
            or getattr(snapshot, 'ended_count', 0) < 1
            or snapshot.generation != authority.playback_generation + 1
            or getattr(snapshot, 'media_epoch', None) != authority.media_timeline_epoch + 1
            or prep.state != 'Committed' or prep.source_id != authority.prepared_source_id
            or prep.plan_id != authority.handoff_plan_id):
        return False
    return (fact.state == 'Committed' and fact.authority_id == authority.authority_id
        and fact.prepared_source_id == authority.prepared_source_id
        and fact.handoff_plan_id == authority.handoff_plan_id
        and fact.old_generation == authority.playback_generation
        and fact.old_media_epoch == authority.media_timeline_epoch
        and fact.old_source_revision == authority.source_revision
        and fact.new_generation == snapshot.generation
        and bytes(fact.from_queue_entry_id) == UUID(authority.queue.from_queue_entry_id).bytes
        and bytes(fact.to_queue_entry_id) == UUID(authority.queue.to_queue_entry_id).bytes
        and target.queue_entry_id == authority.queue.to_queue_entry_id)


@dataclass(frozen=True, slots=True)
class GaplessPreparationDeadline:
    """Last admission point, checked against an observed Native media position.

    This never schedules a switch or delays Ended. After Ready has been admitted
    and armed, only Native's terminal timeline can perform the exchange.
    """
    duration_ns: int
    reserve_ns: int = 250_000_000

    def allows(self, snapshot):
        pos = snapshot.position_ns
        return (snapshot.state in ('Playing', 'Paused') and pos is not None
                and int(pos) < self.duration_ns - self.reserve_ns)


@dataclass(frozen=True, slots=True)
class GaplessEligible:
    authority_id: int
    prepared_source_id: int
    predicted_cre: int
    preparation_budget: int


@dataclass(frozen=True, slots=True)
class GaplessTriggerPolicy:
    lead_ns: int = 5_000_000_000
    reserve_ns: int = 250_000_000

    def remaining(self, snapshot):
        duration, position = snapshot.duration_ns, snapshot.position_ns
        if duration is None or position is None or duration <= 0:
            return None
        return max(0, int(duration) - int(position))

    def due(self, snapshot):
        remaining = self.remaining(snapshot)
        return remaining is not None and self.reserve_ns < remaining <= self.lead_ns
