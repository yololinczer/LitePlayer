"""Pure opt-in persistence policy, independent of providers and SQLite.

Identity comparison belongs to TrackMatcher. This layer grants permission to
persist a direct pair; it neither discovers candidates nor propagates matches.
"""
from dataclasses import dataclass
from enum import Enum
from uuid import UUID

from core.canonical_tracks import ProviderIdentity
from core.track_matcher import (
    EvidenceOutcome, MatchDecision, MatchResult, MatchSignal, STRONG_THRESHOLD,
)

POLICY_VERSION = 2


class MappingAction(str, Enum):
    AUTO_MAP = "auto_map"
    NEEDS_REVIEW = "needs_review"
    REJECT = "reject"
    KEEP_EXISTING = "keep_existing"
    CONFLICT = "conflict"


class MappingStatus(str, Enum):
    AUTO_CONFIRMED = "auto_confirmed"
    USER_CONFIRMED = "user_confirmed"
    USER_REJECTED = "user_rejected"
    LEGACY = "legacy"


class MappingOrigin(str, Enum):
    AUTO = "auto"
    USER = "user"
    LEGACY = "legacy"


class MappingReason(str, Enum):
    SAME_OWNER = "same_owner"
    OTHER_OWNER = "other_owner"
    USER_REJECTION = "user_rejection"
    INVALID_RESULT = "invalid_result"
    MATCHER_REJECT = "matcher_reject"
    UNCERTAIN = "uncertain"
    CONTRADICTIONS = "contradictions"
    CLEAN_MATCH = "clean_match"


@dataclass(frozen=True, slots=True)
class MappingDecision:
    action: MappingAction
    reason: MappingReason
    auto_allowed: bool

    def __post_init__(self):
        if not isinstance(self.action, MappingAction) or not isinstance(self.reason, MappingReason):
            raise TypeError("Expected typed mapping action/reason")
        if type(self.auto_allowed) is not bool or self.auto_allowed != (self.action == MappingAction.AUTO_MAP):
            raise ValueError("Only AUTO_MAP grants automatic persistence")


@dataclass(frozen=True, slots=True)
class MappingRecord:
    identity: ProviderIdentity
    canonical_id: str
    status: MappingStatus
    origin: MappingOrigin
    matcher_decision: MatchDecision | None = None
    matcher_score: int | None = None
    had_anomaly: bool | None = None
    had_contradictions: bool | None = None
    override_warning: bool = False
    policy_version: int | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "canonical_id", validate_pair(self.identity, self.canonical_id))
        if not isinstance(self.status, MappingStatus) or not isinstance(self.origin, MappingOrigin):
            raise TypeError("Expected typed mapping status/origin")
        if (self.status, self.origin) not in (
            (MappingStatus.AUTO_CONFIRMED, MappingOrigin.AUTO),
            (MappingStatus.USER_CONFIRMED, MappingOrigin.USER),
            (MappingStatus.LEGACY, MappingOrigin.LEGACY),
        ):
            raise ValueError("Positive mapping requires matching origin/status")
        if type(self.override_warning) is not bool:
            raise ValueError("override_warning must be bool")
        snapshot = (self.matcher_decision, self.matcher_score, self.had_anomaly, self.had_contradictions)
        if any(value is not None for value in snapshot):
            if not isinstance(self.matcher_decision, MatchDecision) or type(self.matcher_score) is not int or not 0 <= self.matcher_score <= 100:
                raise ValueError("Invalid matcher diagnostic snapshot")
            if type(self.had_anomaly) is not bool or type(self.had_contradictions) is not bool:
                raise ValueError("Matcher diagnostic flags must be bool")
        if self.status == MappingStatus.LEGACY:
            if any(value is not None for value in (*snapshot, self.policy_version, self.created_at, self.updated_at)) or self.override_warning:
                raise ValueError("Legacy provenance is unknown, not inferred")
        elif type(self.policy_version) is not int or self.policy_version < 1 or not self.created_at or not self.updated_at:
            raise ValueError("Persisted mapping requires version and timestamps")
        if self.status == MappingStatus.AUTO_CONFIRMED and (
            self.matcher_decision not in (MatchDecision.EXACT, MatchDecision.STRONG)
            or self.had_anomaly or self.had_contradictions or self.override_warning
        ):
            raise ValueError("Automatic provenance must have clean matcher diagnostics")


@dataclass(frozen=True, slots=True)
class MappingRejection:
    identity: ProviderIdentity
    canonical_id: str
    created_at: str
    origin: MappingOrigin = MappingOrigin.USER
    status: MappingStatus = MappingStatus.USER_REJECTED

    def __post_init__(self):
        object.__setattr__(self, "canonical_id", validate_pair(self.identity, self.canonical_id))
        if self.origin != MappingOrigin.USER or self.status != MappingStatus.USER_REJECTED or not self.created_at:
            raise ValueError("Rejection is explicit user pair memory")


def validate_pair(identity: ProviderIdentity, canonical_id: str) -> str:
    if not isinstance(identity, ProviderIdentity) or identity.entity_type != "track":
        raise ValueError("Expected exact track ProviderIdentity")
    if not isinstance(canonical_id, str):
        raise ValueError("Expected canonical UUID string")
    return str(UUID(canonical_id))


def consistent_match_result(result: MatchResult) -> bool:
    """Defensive contract check, not a second matcher or score evaluator.

    Results must come from a direct matcher call bound to the service pair.
    This checks structural/decision invariants; it cannot authenticate evidence.
    """
    if not isinstance(result, MatchResult) or type(result.has_anomaly) is not bool:
        return False
    by_signal = {item.signal: item for item in result.evidence}
    if len(result.evidence) != len(MatchSignal) or set(by_signal) != set(MatchSignal):
        return False
    negatives = tuple(item for item in result.evidence if item.outcome in
                      (EvidenceOutcome.CONTRADICTION, EvidenceOutcome.HARD_CONTRADICTION))
    if negatives != result.contradictions:
        return False
    proof = any(by_signal[signal].outcome == EvidenceOutcome.EXACT and by_signal[signal].weight == 100
                for signal in (MatchSignal.CANONICAL_ID, MatchSignal.PROVIDER_IDENTITY, MatchSignal.ISRC))
    if result.decision == MatchDecision.EXACT:
        return proof and result.score == 100 and result.has_anomaly == bool(negatives)
    if proof or result.has_anomaly or result.score != max(0, min(100, sum(item.weight for item in result.evidence))):
        return False
    if result.decision != MatchDecision.STRONG:
        return True  # Never grants auto permission for UNCERTAIN/REJECT.
    title, artists, duration, version = (by_signal[s] for s in
        (MatchSignal.TITLE, MatchSignal.ARTIST, MatchSignal.DURATION, MatchSignal.VERSION))
    return (not negatives and result.score >= STRONG_THRESHOLD
            and (by_signal[MatchSignal.RECORDING_VARIANT].outcome,
                 by_signal[MatchSignal.RECORDING_VARIANT].weight) == (EvidenceOutcome.NEUTRAL, 0)
            and title.outcome == EvidenceOutcome.EXACT and title.weight == 40
            and (artists.outcome, artists.weight) in ((EvidenceOutcome.EXACT, 30), (EvidenceOutcome.SUPPORT, 28))
            and duration.outcome == EvidenceOutcome.SUPPORT and duration.weight in (18, 20)
            and (version.outcome, version.weight) in ((EvidenceOutcome.NEUTRAL, 0), (EvidenceOutcome.SUPPORT, 4))
            and all((by_signal[s].outcome, by_signal[s].weight) == (EvidenceOutcome.NEUTRAL, 0)
                    for s in (MatchSignal.CANONICAL_ID, MatchSignal.PROVIDER_IDENTITY, MatchSignal.ISRC))
            and all((by_signal[s].outcome, by_signal[s].weight) in
                    ((EvidenceOutcome.NEUTRAL, 0), (EvidenceOutcome.SUPPORT, weight))
                    for s, weight in ((MatchSignal.FEATURED_ARTIST, 1), (MatchSignal.ALBUM, 5))))


def evaluate_mapping(result: MatchResult, *, target_canonical_id: str,
                     existing: MappingRecord | None = None,
                     pair_rejected: bool = False) -> MappingDecision:
    """Persistent authority precedes re-evaluation; no write or provider ranking."""
    target = str(UUID(target_canonical_id))
    if existing is not None and not isinstance(existing, MappingRecord):
        raise TypeError("Expected immutable MappingRecord")
    if type(pair_rejected) is not bool:
        raise TypeError("pair_rejected must be bool")
    if existing is not None:
        if existing.canonical_id == target:
            return MappingDecision(MappingAction.KEEP_EXISTING, MappingReason.SAME_OWNER, False)
        return MappingDecision(MappingAction.CONFLICT, MappingReason.OTHER_OWNER, False)
    if pair_rejected:
        return MappingDecision(MappingAction.REJECT, MappingReason.USER_REJECTION, False)
    if isinstance(result, MatchResult) and result.decision == MatchDecision.REJECT:
        return MappingDecision(MappingAction.REJECT, MappingReason.MATCHER_REJECT, False)
    if not consistent_match_result(result):
        return MappingDecision(MappingAction.NEEDS_REVIEW, MappingReason.INVALID_RESULT, False)
    if result.decision == MatchDecision.UNCERTAIN:
        return MappingDecision(MappingAction.NEEDS_REVIEW, MappingReason.UNCERTAIN, False)
    if result.has_anomaly or result.contradictions:
        return MappingDecision(MappingAction.NEEDS_REVIEW, MappingReason.CONTRADICTIONS, False)
    return MappingDecision(MappingAction.AUTO_MAP, MappingReason.CLEAN_MATCH, True)
