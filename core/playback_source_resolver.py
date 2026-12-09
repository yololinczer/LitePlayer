"""Pure, opt-in selection among mapped source identities, never media URLs.

The caller supplies mapping/trust/availability snapshots. Runtime transport,
discovery and failover remain outside this foundation.
"""
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from uuid import UUID

from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.provider_capabilities import (
    CapabilitySupport, ProviderCapabilities, ProviderCapability, get_provider_capabilities,
)
from core.provider_trust import SourceClass, TrustLevel, TrustProfile

RESOLVER_POLICY_VERSION = 1


class SourceAvailability(str, Enum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class PlaybackEligibility(str, Enum):
    ELIGIBLE = "eligible"
    FALLBACK = "fallback"
    INELIGIBLE = "ineligible"


class ResolutionReason(str, Enum):
    PLAYBACK_SUPPORTED = "playback_supported"
    PLAYBACK_CONDITIONAL_UNPROVEN = "playback_conditional_unproven"
    PLAYBACK_UNSUPPORTED = "playback_unsupported"
    PLAYBACK_CAPABILITY_UNKNOWN = "playback_capability_unknown"
    SOURCE_AVAILABLE = "source_available"
    SOURCE_AVAILABILITY_UNKNOWN = "source_availability_unknown"
    SOURCE_UNAVAILABLE = "source_unavailable"
    COMMUNITY_BLOCKED = "community_blocked"
    COMMUNITY_ALLOWED = "community_allowed"
    UNKNOWN_SOURCE_BLOCKED = "unknown_source_blocked"
    UNKNOWN_SOURCE_ALLOWED = "unknown_source_allowed"
    TRUST_CONFLICT = "trust_conflict"
    PLAYBACK_TRUST_HIGH = "playback_trust_high"
    PLAYBACK_TRUST_MEDIUM = "playback_trust_medium"
    PLAYBACK_TRUST_LOW = "playback_trust_low"
    PLAYBACK_TRUST_UNKNOWN = "playback_trust_unknown"
    LOCAL_PREFERRED = "local_preferred"
    STABLE_IDENTITY_TIE_BREAK = "stable_identity_tie_break"
    SELECTED = "selected"
    LOWER_PRIORITY = "lower_priority"


@dataclass(frozen=True, slots=True)
class PlaybackSourcePolicy:
    prefer_local: bool = True
    allow_community: bool = False
    allow_unknown: bool = True

    def __post_init__(self):
        if any(type(value) is not bool for value in (self.prefer_local, self.allow_community, self.allow_unknown)):
            raise TypeError("Policy flags must be bool")


DEFAULT_PLAYBACK_SOURCE_POLICY = PlaybackSourcePolicy()


@dataclass(frozen=True, slots=True)
class PlaybackCandidate:
    canonical_id: str
    identity: ProviderIdentity
    trust: TrustProfile
    playback_capability: CapabilitySupport
    availability: SourceAvailability

    def __post_init__(self):
        if not isinstance(self.canonical_id, str):
            raise TypeError("canonical_id must be a UUID string")
        object.__setattr__(self, "canonical_id", str(UUID(self.canonical_id)))
        if not isinstance(self.identity, ProviderIdentity):
            raise TypeError("Expected ProviderIdentity")
        if self.identity.entity_type != "track":
            raise ValueError("Playback candidates must identify tracks")
        if not isinstance(self.trust, TrustProfile):
            raise TypeError("Expected prepared TrustProfile")
        if not isinstance(self.playback_capability, CapabilitySupport):
            raise TypeError("Expected CapabilitySupport")
        if not isinstance(self.availability, SourceAvailability):
            raise TypeError("Expected SourceAvailability")


def prepare_playback_candidate(*, canonical_id: str, identity: ProviderIdentity,
                               trust: TrustProfile, availability: SourceAvailability,
                               capabilities: ProviderCapabilities | None = None) -> PlaybackCandidate:
    """Optional pure registry bridge; supplied profiles must match the identity."""
    if not isinstance(identity, ProviderIdentity):
        raise TypeError("Expected ProviderIdentity")
    profile = get_provider_capabilities(identity.provider) if capabilities is None else capabilities
    if not isinstance(profile, ProviderCapabilities):
        raise TypeError("Expected ProviderCapabilities")
    if profile.provider != identity.provider:
        raise ValueError("Capabilities belong to another provider")
    return PlaybackCandidate(canonical_id, identity, trust,
                             profile.support_for(ProviderCapability.PLAYBACK), availability)


@dataclass(frozen=True, slots=True)
class PlaybackResolutionRequest:
    canonical_track: CanonicalTrack
    candidates: tuple[PlaybackCandidate, ...]
    policy: PlaybackSourcePolicy = DEFAULT_PLAYBACK_SOURCE_POLICY

    def __post_init__(self):
        if not isinstance(self.canonical_track, CanonicalTrack):
            raise TypeError("Expected prepared CanonicalTrack")
        if not isinstance(self.policy, PlaybackSourcePolicy):
            raise TypeError("Expected PlaybackSourcePolicy")
        candidates = tuple(self.candidates)
        mapped = set(self.canonical_track.provider_identities)
        seen = set()
        for candidate in candidates:
            if not isinstance(candidate, PlaybackCandidate):
                raise TypeError("Expected PlaybackCandidate")
            if candidate.canonical_id != self.canonical_track.canonical_id:
                raise ValueError("Candidate belongs to another canonical track")
            if candidate.identity not in mapped:
                raise ValueError("Candidate identity is not in the prepared canonical mappings")
            if candidate.identity in seen:
                raise ValueError("Duplicate candidate identity")
            seen.add(candidate.identity)
        object.__setattr__(self, "candidates", candidates)


@dataclass(frozen=True, slots=True)
class CandidateEvaluation:
    identity: ProviderIdentity
    eligibility: PlaybackEligibility
    position: int
    reasons: tuple[ResolutionReason, ...]

    def __post_init__(self):
        if not isinstance(self.identity, ProviderIdentity) or not isinstance(self.eligibility, PlaybackEligibility):
            raise TypeError("Expected typed identity/eligibility")
        if type(self.position) is not int or self.position < 0:
            raise ValueError("position must be a nonnegative integer")
        reasons = tuple(self.reasons)
        if any(not isinstance(reason, ResolutionReason) for reason in reasons):
            raise TypeError("Expected ResolutionReason entries")
        object.__setattr__(self, "reasons", reasons)


@dataclass(frozen=True, slots=True)
class PlaybackSelection:
    selected: CandidateEvaluation | None
    ranked: tuple[CandidateEvaluation, ...]

    def __post_init__(self):
        ranked = tuple(self.ranked)
        if any(not isinstance(item, CandidateEvaluation) for item in ranked):
            raise TypeError("Expected CandidateEvaluation entries")
        if tuple(item.position for item in ranked) != tuple(range(len(ranked))):
            raise ValueError("Evaluation positions must be contiguous")
        expected = next((item for item in ranked if item.eligibility != PlaybackEligibility.INELIGIBLE), None)
        if self.selected != expected:
            raise ValueError("Selection must be the first selectable evaluation")
        object.__setattr__(self, "ranked", ranked)


# Ordering and fallback status interpret the supplied playback tier only.
_TRUST_INFO = MappingProxyType({
    TrustLevel.HIGH: (0, False, ResolutionReason.PLAYBACK_TRUST_HIGH),
    TrustLevel.MEDIUM: (1, False, ResolutionReason.PLAYBACK_TRUST_MEDIUM),
    TrustLevel.LOW: (2, True, ResolutionReason.PLAYBACK_TRUST_LOW),
    TrustLevel.UNKNOWN: (3, True, ResolutionReason.PLAYBACK_TRUST_UNKNOWN),
})
_CAPABILITY_REASON = MappingProxyType({CapabilitySupport.SUPPORTED: ResolutionReason.PLAYBACK_SUPPORTED,
    CapabilitySupport.CONDITIONAL: ResolutionReason.PLAYBACK_CONDITIONAL_UNPROVEN,
    CapabilitySupport.UNSUPPORTED: ResolutionReason.PLAYBACK_UNSUPPORTED,
    CapabilitySupport.UNKNOWN: ResolutionReason.PLAYBACK_CAPABILITY_UNKNOWN})
_AVAILABILITY_REASON = MappingProxyType({SourceAvailability.AVAILABLE: ResolutionReason.SOURCE_AVAILABLE,
    SourceAvailability.UNKNOWN: ResolutionReason.SOURCE_AVAILABILITY_UNKNOWN,
    SourceAvailability.UNAVAILABLE: ResolutionReason.SOURCE_UNAVAILABLE})
_ELIGIBILITY_RANK = MappingProxyType({PlaybackEligibility.ELIGIBLE: 0,
    PlaybackEligibility.FALLBACK: 1, PlaybackEligibility.INELIGIBLE: 2})
_AVAILABILITY_RANK = MappingProxyType({SourceAvailability.AVAILABLE: 0,
    SourceAvailability.UNKNOWN: 1, SourceAvailability.UNAVAILABLE: 2})


def _evaluate(candidate, policy):
    trust = candidate.trust
    trust_rank, weak_playback, trust_reason = _TRUST_INFO[trust.playback]
    community = trust.source_class == SourceClass.COMMUNITY
    unknown = trust.source_class == SourceClass.UNKNOWN
    blocked = (candidate.playback_capability != CapabilitySupport.SUPPORTED
               or candidate.availability == SourceAvailability.UNAVAILABLE
               or (community and not policy.allow_community)
               or (unknown and not policy.allow_unknown))
    fallback = (trust.has_conflict or unknown
                or candidate.availability == SourceAvailability.UNKNOWN
                or weak_playback)
    eligibility = (PlaybackEligibility.INELIGIBLE if blocked else
                   PlaybackEligibility.FALLBACK if fallback else PlaybackEligibility.ELIGIBLE)
    local = (eligibility == PlaybackEligibility.ELIGIBLE and policy.prefer_local
             and candidate.identity.provider == Provider.LOCAL
             and trust.source_class == SourceClass.LOCAL_EXACT)
    reasons = [_CAPABILITY_REASON[candidate.playback_capability], _AVAILABILITY_REASON[candidate.availability]]
    if community:
        reasons.append(ResolutionReason.COMMUNITY_ALLOWED if policy.allow_community else ResolutionReason.COMMUNITY_BLOCKED)
    if unknown:
        reasons.append(ResolutionReason.UNKNOWN_SOURCE_ALLOWED if policy.allow_unknown else ResolutionReason.UNKNOWN_SOURCE_BLOCKED)
    if trust.has_conflict:
        reasons.append(ResolutionReason.TRUST_CONFLICT)
    reasons.append(trust_reason)
    if local:
        reasons.append(ResolutionReason.LOCAL_PREFERRED)
    # Lower tuple wins. Clean fallbacks outrank conflicted ones; within that
    # group confirmed availability outranks unknown, before trust preference.
    semantic = (_ELIGIBILITY_RANK[eligibility], trust.has_conflict,
                _AVAILABILITY_RANK[candidate.availability], not local, trust_rank)
    identity = candidate.identity
    key = (semantic, (identity.provider.value, identity.entity_type, identity.provider_id))
    return key, eligibility, tuple(reasons), identity


def resolve_playback_source(request: PlaybackResolutionRequest) -> PlaybackSelection:
    """Rank all prepared candidates; no eligible source is a normal result.

    Order: eligibility, no conflict, known availability, eligible local bonus,
    playback trust, then opaque identity tuple. Metadata/evidence ignored.
    """
    if not isinstance(request, PlaybackResolutionRequest):
        raise TypeError("Expected PlaybackResolutionRequest")
    rows = sorted((_evaluate(candidate, request.policy) for candidate in request.candidates), key=lambda row: row[0])
    selected_position = next((i for i, row in enumerate(rows) if row[1] != PlaybackEligibility.INELIGIBLE), None)
    semantic_counts = {}
    for row in rows:
        semantic = row[0][0]
        semantic_counts[semantic] = semantic_counts.get(semantic, 0) + 1
    ranked = []
    for position, (key, eligibility, reasons, identity) in enumerate(rows):
        if semantic_counts[key[0]] > 1:
            reasons += (ResolutionReason.STABLE_IDENTITY_TIE_BREAK,)
        if position == selected_position:
            reasons += (ResolutionReason.SELECTED,)
        elif eligibility != PlaybackEligibility.INELIGIBLE:
            reasons += (ResolutionReason.LOWER_PRIORITY,)
        ranked.append(CandidateEvaluation(identity, eligibility, position, reasons))
    ranked = tuple(ranked)
    return PlaybackSelection(ranked[selected_position] if selected_position is not None else None, ranked)
