"""Real provider DTO → recording → comparison → mapping → durable SQLite."""
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import json
from uuid import uuid4

import pytest

from core.canonical_tracks import Provider
from core.canonical_store import CanonicalTrackStore
from core.mapping_service import CanonicalMappingService
from core.mapping_policy import MappingAction
from core.match_authority import MatchAuthorityError
from core.recording_variants import VariantTruth, VariantProvenance, RecordingVariantEvidence
from core.search_contracts import SearchResponse, SearchRequest
from core.track_adapters import canonical_from_ytmusic_track
from core.track_matcher import MatchDecision, match_tracks
from integrations.ytmusic_search_adapter import convert_ytmusic_results, to_legacy_ytmusic_results

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT/'tests/artifacts/stability/stab2-debt-closure'


def dto(key, title='Owned Song', artist='Owned Artist', duration=180, **extra):
    return dict(resultType='song', videoId=key, title=title,
                artists=[dict(name=artist)], album=dict(name='Owned Album'),
                duration_seconds=duration, **extra)


def canonical(raw):
    result = convert_ytmusic_results([raw])
    legacy = to_legacy_ytmusic_results(SearchResponse(Provider.YTMUSIC, SearchRequest('owned'), result))[0]
    return canonical_from_ytmusic_track(legacy, canonical_id=str(uuid4()))


CASES = [
    ('explicit-clean', dict(isExplicit=True), dict(isExplicit=False), False),
    ('known-unknown', dict(isExplicit=True), {}, False),
    ('unknown-clean', {}, dict(isExplicit=False), False),
    ('unknown-unknown', {}, {}, True),
    ('same-explicit', dict(isExplicit=True), dict(isExplicit=True), True),
    ('same-clean', dict(isExplicit=False), dict(isExplicit=False), True),
    ('live-studio', dict(title='Owned Song (Live)'), {}, False),
    ('remaster-original', dict(title='Owned Song (2020 Remaster)'), {}, False),
    ('radio-album', dict(title='Owned Song (Radio Edit)'), {}, False),
    ('acoustic', dict(title='Owned Song (Acoustic)'), {}, False),
    ('instrumental-vocal', dict(title='Owned Song (Instrumental)'), {}, False),
    ('karaoke', dict(title='Owned Song (Karaoke)'), {}, False),
    ('cover-original', dict(title='Owned Song (Cover)'), {}, False),
    ('sped-slowed', dict(title='Owned Song (Sped Up)'), dict(title='Owned Song (Slowed)'), False),
    ('deluxe-label', dict(title='Owned Song (Deluxe Edition)'), {}, False),
    ('rerecording', dict(title='Owned Song (Re-recorded Version)'), dict(title='Owned Song (Original Version)'), False),
    ('feat-punctuation', dict(title='Owned Song (feat. Guest)'), dict(title='Owned Song [ft Guest]'), True),
    ('unicode', dict(title='Композиция 夜'), dict(title='КОМПОЗИЦИЯ 夜'), True),
    ('different-artist', {}, dict(artist='Other Artist'), False),
    ('similar-title', dict(title='Owned Song Part I'), dict(title='Owned Song Part II'), False),
    ('duration', {}, dict(duration=400), False),
    ('missing-duration', {}, dict(duration=None), False),
    ('malformed-explicit', dict(isExplicit='false'), {}, True),
]


@pytest.mark.parametrize('name,left,right,allow', CASES, ids=[x[0]for x in CASES])
def test_adversarial_provider_to_persistence(tmp_path, name, left, right, allow):
    a, b = canonical(dto('target', **left)), canonical(dto('candidate', **right))
    store = CanonicalTrackStore(tmp_path/'owned.db');store.create(a)
    service = CanonicalMappingService(store);identity=b.provider_identities[0]
    result = service.compare_candidate(b, identity, a.canonical_id)
    decision = service.apply_auto_mapping(identity, a.canonical_id, result)
    assert (decision.action == MappingAction.AUTO_MAP) is allow
    reopened = CanonicalTrackStore(store.db_path)
    assert (identity in reopened.get(a.canonical_id).provider_identities) is allow
    if name in ('known-unknown', 'unknown-clean'):
        assert result.decision == MatchDecision.UNCERTAIN
        assert not result.contradictions  # missing fact never fabricates clean.
    if name == 'explicit-clean':
        assert result.contradictions
    row = dict(case=name, decision=result.decision.value, mapping=decision.action.value,
               score=result.score, expected_auto=allow, persisted_auto=allow,
               target_variant=a.variant_evidence.explicit.value,
               candidate_variant=b.variant_evidence.explicit.value)
    directory=ARTIFACTS/'adversarial-cases';directory.mkdir(parents=True, exist_ok=True)
    (directory/(name+'.json')).write_text(json.dumps(row, indent=2)+'\n')


@pytest.mark.parametrize('value,expected', [(True, VariantTruth.KNOWN_TRUE),
    (False, VariantTruth.KNOWN_FALSE), (None, VariantTruth.UNKNOWN),
    ('false', VariantTruth.UNKNOWN), (0, VariantTruth.UNKNOWN)])
def test_variant_boundary_and_storage(tmp_path, value, expected):
    track=canonical(dto('owned',isExplicit=value))
    assert track.variant_evidence.explicit == expected
    assert track.variant_evidence.provenance == (VariantProvenance.UNKNOWN if expected==VariantTruth.UNKNOWN else VariantProvenance.PROVIDER_DECLARED)
    with pytest.raises(FrozenInstanceError):track.variant_evidence.explicit=VariantTruth.UNKNOWN
    store=CanonicalTrackStore(tmp_path/'v.db');store.create(track)
    assert store.get(track.canonical_id).variant_evidence == track.variant_evidence
    store.update_metadata(track.canonical_id,title='Corrected')
    assert store.get(track.canonical_id).variant_evidence == track.variant_evidence
    with pytest.raises(ValueError):RecordingVariantEvidence(VariantTruth.KNOWN_TRUE)


def setup_pair(tmp_path):
    a=canonical(dto('target'));b=canonical(dto('candidate'))
    store=CanonicalTrackStore(tmp_path/'pairs.db');store.create(a)
    service=CanonicalMappingService(store)
    return service,a,b,b.provider_identities[0]


def test_result_cannot_authorize_another_pair(tmp_path):
    service,a,b,identity=setup_pair(tmp_path)
    c=replace(a,canonical_id=str(uuid4()),provider_identities=())
    service.store.create(c)
    result=service.compare_candidate(b,identity,a.canonical_id)
    with pytest.raises(MatchAuthorityError,match='MatchPairOrPipelineMismatch'):
        service.apply_auto_mapping(identity,c.canonical_id,result)
    assert service.get_mapping_state(identity) is None
    assert service.apply_auto_mapping(identity,a.canonical_id,result).action==MappingAction.AUTO_MAP
    assert service.apply_auto_mapping(identity,a.canonical_id,result).action==MappingAction.KEEP_EXISTING


@pytest.mark.parametrize('changed', ['target','source','pipeline'])
def test_old_async_comparison_cannot_authorize_new_facts(tmp_path,changed):
    service,a,b,identity=setup_pair(tmp_path)
    inputs=service.prepare_comparison(b,identity,a.canonical_id)
    if changed=='target':
        service.store.update_metadata(a.canonical_id,title=a.title,artists=a.artists,
            album='New Album',duration_ms=a.duration_ms)
    elif changed=='source':
        service.observe_candidate(replace(b,album='New Album'),identity)
    result=match_tracks(*inputs)  # async completion arrives after new facts.
    if changed=='pipeline':result=replace(result,authority=replace(result.authority,pipeline_revision='old'))
    with pytest.raises(MatchAuthorityError):service.apply_auto_mapping(identity,a.canonical_id,result)
    assert service.get_mapping_state(identity) is None


def test_unbound_result_rejected_and_user_intent_independent(tmp_path):
    service,a,b,identity=setup_pair(tmp_path)
    result=replace(service.compare_candidate(b,identity,a.canonical_id),authority=None)
    with pytest.raises(MatchAuthorityError,match='UnboundMatchResult'):
        service.apply_auto_mapping(identity,a.canonical_id,result)
    service.reject_mapping(identity,a.canonical_id)
    service.confirm_mapping(identity,a.canonical_id)
    assert service.get_mapping_state(identity).origin.value=='user'


def test_exact_identity_proof_cannot_hide_known_variant_conflict(tmp_path):
    a=canonical(dto('target',isExplicit=False))
    b=replace(canonical(dto('candidate',isExplicit=True)),canonical_id=a.canonical_id)
    store=CanonicalTrackStore(tmp_path/'exact.db');store.create(a)
    service=CanonicalMappingService(store);identity=b.provider_identities[0]
    result=service.compare_candidate(b,identity,a.canonical_id)
    assert result.decision==MatchDecision.EXACT and result.has_anomaly
    assert service.apply_auto_mapping(identity,a.canonical_id,result).action==MappingAction.NEEDS_REVIEW
    assert service.get_mapping_state(identity)is None
