"""Explicit source selection authority, independent of transport and alignment.

Only existing durable canonical associations enter this module. No matcher,
provider search, title comparison, ranking or implicit provider substitution.
"""
from dataclasses import dataclass, field, replace
from enum import Enum
from uuid import UUID

from core.canonical_tracks import CanonicalTrack, ProviderIdentity, has_playback_association, native_playback_identity
from core.provider_capabilities import CapabilitySupport, ProviderCapability, get_provider_capabilities
from core.recording_variants import RecordingVariantEvidence, VariantTruth
from services.playback_source_refresh import LogicalPlaybackSource

ALIGNMENT_POLICY_REVISION = 1


class SourceShiftError(ValueError):
    """Allowlisted diagnostic code only; never a provider exception or URL."""


class SourceShiftAlignment(str, Enum):
    EXACT_TIMELINE = 'ExactTimeline'
    SIGNAL_CERTIFIED = 'SignalCertified'
    UNCERTAIN = 'Uncertain'
    UNSAFE = 'Unsafe'


class CandidateState(str, Enum):
    CURRENT = 'Current'
    AVAILABLE = 'Available'
    PREPARING = 'Preparing'
    UNAVAILABLE = 'Unavailable'
    UNALIGNED = 'Unaligned'
    BACKEND_UNSUPPORTED = 'SourceShiftBackendUnsupported'
    PROVIDER_UNAVAILABLE = 'ProviderUnavailable'
    RESOURCE_EXCEEDED = 'PreparedResourceBudgetExceeded'


def variants_contradict(a, b):
    if not isinstance(a, RecordingVariantEvidence) or not isinstance(b, RecordingVariantEvidence):
        raise TypeError('ExpectedVariantEvidence')
    return (a.explicit != VariantTruth.UNKNOWN and b.explicit != VariantTruth.UNKNOWN
            and a.explicit != b.explicit)


@dataclass(frozen=True, slots=True)
class SameRecordingAuthority:
    track: CanonicalTrack = field(repr=False)
    current: ProviderIdentity = field(repr=False)
    target: ProviderIdentity = field(repr=False)
    # Complete immutable canonical snapshot includes mapping set, metadata and
    # revision. Equality revalidation catches attach/detach as well as edits.

    def __post_init__(self):
        if (not isinstance(self.track, CanonicalTrack)
                or not has_playback_association(self.track, self.current)
                or not has_playback_association(self.track, self.target)):
            raise SourceShiftError('SourceShiftRecordingAuthorityRequired')

    @property
    def revision(self):
        return self.track.metadata_revision

    def validate(self, store):
        if store.get(self.track.canonical_id) != self.track:
            raise SourceShiftError('SourceShiftStaleMapping')
        validate = getattr(store, 'validate_source_shift_pair', None)
        if validate is not None:
            validate(self)


@dataclass(frozen=True, slots=True)
class ExactTimelineAuthority:
    """An asserted common timeline from a trusted representation owner.

    Not constructed from a canonical id, user confirmation, URL, duration or
    metadata. Product local duplicate producer hashes retained files; other
    producers must provide their own reviewed exact-representation evidence.
    Native retains and independently verifies the admitted target entity.
    """
    current: LogicalPlaybackSource = field(repr=False)
    target: LogicalPlaybackSource = field(repr=False)
    representation: bytes = field(repr=False)
    evidence_revision: str

    def __post_init__(self):
        if (not isinstance(self.current, LogicalPlaybackSource)
                or not isinstance(self.target, LogicalPlaybackSource)
                or type(self.representation) is not bytes or len(self.representation) != 32
                or not any(self.representation)
                or self.evidence_revision not in ('sha256-file-v1', 'owned-exact-entity-v1')):
            raise SourceShiftError('SourceShiftExactTimelineAuthorityRequired')


@dataclass(frozen=True, slots=True)
class SourceShiftCandidate:
    source: LogicalPlaybackSource = field(repr=False)
    recording: SameRecordingAuthority = field(repr=False)
    state: CandidateState
    alignment: SourceShiftAlignment = SourceShiftAlignment.UNCERTAIN
    exact: ExactTimelineAuthority | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.source.identity != self.recording.target:
            raise SourceShiftError('SourceShiftWrongCandidate')
        if self.alignment == SourceShiftAlignment.EXACT_TIMELINE:
            if (self.exact is None or self.exact.target != self.source
                    or self.exact.current.identity != self.recording.current):
                raise SourceShiftError('SourceShiftExactTimelineAuthorityRequired')
        elif self.exact is not None:
            raise SourceShiftError('SourceShiftConflictingAlignment')
        # SIGNAL_CERTIFIED is native-owned. A product enum cannot mint a proof.
        if self.alignment == SourceShiftAlignment.SIGNAL_CERTIFIED:
            raise SourceShiftError('SourceShiftNativeAlignmentCertificateRequired')


class SourceShiftCandidateService:
    """Read-only, explicit menu discovery. No timers or provider/network I/O."""
    def discover(self, track, current, *, sources=(), exact=(), available=lambda _: True,
                 enabled=lambda _: True, backend='native', variants=(), unsafe_sources=()):
        if not isinstance(track, CanonicalTrack) or not has_playback_association(track, current.identity):
            raise SourceShiftError('SourceShiftRecordingAuthorityRequired')
        if len(track.provider_identities) > 32:
            raise SourceShiftError('SourceShiftTooManyCandidates')
        by_identity = {native_playback_identity(s.identity): replace(s, identity=native_playback_identity(s.identity))
                       for s in sources}
        by_identity[current.identity] = current
        proofs = {p.target: p for p in exact if p.current == current}
        facts = {}
        conflicting_aliases = set()
        for identity, evidence in variants:
            if not isinstance(evidence, RecordingVariantEvidence):
                raise TypeError('ExpectedVariantEvidence')
            identity = native_playback_identity(identity)
            prior = facts.get(identity)
            if prior is not None and variants_contradict(prior, evidence):
                conflicting_aliases.add(identity)
            if prior is None or prior.explicit == VariantTruth.UNKNOWN:
                facts[identity] = evidence
        unknown = RecordingVariantEvidence()
        result = []
        seen = set()
        unsafe_sources = (frozenset(native_playback_identity(i) for i in unsafe_sources)
                          | conflicting_aliases)
        # CanonicalTrack guarantees deterministic unique stable identities.
        for identity in track.provider_identities:
            identity = native_playback_identity(identity)
            if identity in seen:
                continue
            seen.add(identity)
            source = by_identity.get(identity) or LogicalPlaybackSource(identity, 'native-aac-v1')
            proof = proofs.get(source)
            alignment = SourceShiftAlignment.EXACT_TIMELINE if proof else SourceShiftAlignment.UNCERTAIN
            if identity == current.identity:
                state = CandidateState.CURRENT
            elif backend != 'native':
                state = CandidateState.BACKEND_UNSUPPORTED
            elif (get_provider_capabilities(identity.provider).support_for(ProviderCapability.PLAYBACK)
                  != CapabilitySupport.SUPPORTED):
                state = CandidateState.UNAVAILABLE
            elif not enabled(identity.provider):
                state = CandidateState.PROVIDER_UNAVAILABLE
            elif (identity in unsafe_sources or current.identity in unsafe_sources
                  or variants_contradict(facts.get(current.identity, unknown), facts.get(identity, unknown))
                  or variants_contradict(track.variant_evidence, facts.get(current.identity, unknown))
                  or variants_contradict(track.variant_evidence, facts.get(identity, unknown))):
                state, alignment = CandidateState.UNALIGNED, SourceShiftAlignment.UNSAFE
                proof = None
            elif not available(identity):
                state = CandidateState.UNAVAILABLE
            else:
                state = CandidateState.AVAILABLE
            result.append(SourceShiftCandidate(source, SameRecordingAuthority(track, current.identity, identity),
                                                state, alignment, proof))
        return tuple(result)


@dataclass(frozen=True, slots=True)
class SourceShiftRequestId:
    value: int

    def __post_init__(self):
        if type(self.value) is not int or not 0 < self.value < 2**64:
            raise SourceShiftError('SourceShiftInvalidRequestId')


@dataclass(frozen=True, slots=True)
class SourceShiftAuthority:
    request_id: SourceShiftRequestId
    canonical_id: str
    queue_entry_id: str
    current: LogicalPlaybackSource = field(repr=False)
    target: LogicalPlaybackSource = field(repr=False)
    generation: int
    media_epoch: int
    source_revision: int
    mapping_revision: int
    alignment_policy_revision: int = ALIGNMENT_POLICY_REVISION

    def __post_init__(self):
        for name in ('canonical_id', 'queue_entry_id'):
            object.__setattr__(self, name, str(UUID(getattr(self, name))))
        if (not isinstance(self.request_id, SourceShiftRequestId)
                or any(type(n) is not int or n <= 0 for n in
                       (self.generation, self.media_epoch, self.source_revision))
                or self.alignment_policy_revision != ALIGNMENT_POLICY_REVISION):
            raise SourceShiftError('SourceShiftInvalidAuthority')
