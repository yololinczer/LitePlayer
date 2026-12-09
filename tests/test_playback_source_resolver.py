"""Offline mapping-safe playback selection, independent golden ordering."""
from dataclasses import FrozenInstanceError, asdict, replace
import ast
import hashlib
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.provider_capabilities import (
    CapabilityDescriptor, CapabilitySupport, ProviderCapabilities, ProviderCapability,
    get_provider_capabilities,
)
from core.provider_trust import SourceClass, TrustLevel, TrustProfile
from core.playback_source_resolver import (
    DEFAULT_PLAYBACK_SOURCE_POLICY, CandidateEvaluation, PlaybackCandidate,
    PlaybackEligibility, PlaybackResolutionRequest, PlaybackSelection,
    PlaybackSourcePolicy, ResolutionReason, SourceAvailability,
    prepare_playback_candidate, resolve_playback_source,
)

ROOT = Path(__file__).resolve().parents[1]
CORPUS = json.loads((ROOT / 'tests/fixtures/playback_source_resolver.json').read_text())
CID = '00000000-0000-0000-0000-000000000138'


def build(row):
    candidates = tuple(PlaybackCandidate(row['canonical_id'],
        ProviderIdentity(item['provider'], item['provider_id']),
        TrustProfile(SourceClass(item['source_class']), TrustLevel(item['metadata']),
                     TrustLevel(item['playback']), (), item['conflict']),
        CapabilitySupport(item['capability']), SourceAvailability(item['availability']))
        for item in row['candidates'])
    track = CanonicalTrack(row['canonical_id'], '', provider_identities=tuple(c.identity for c in candidates))
    return PlaybackResolutionRequest(track, candidates, PlaybackSourcePolicy(**row['policy']))


def snapshot(selection, row):
    tags = {(item['provider'], item['provider_id']): item['tag'] for item in row['candidates']}
    def tag(identity):return tags[(identity.provider.value, identity.provider_id)]
    return {'selected': tag(selection.selected.identity) if selection.selected else None,
            'order': [tag(item.identity) for item in selection.ranked],
            'eligibility': {tag(item.identity): item.eligibility.value for item in selection.ranked}}


@pytest.mark.parametrize('row', CORPUS, ids=lambda row: row['id'])
def test_independent_golden_selection_order_eligibility_and_safety(row):
    request = build(row); result = resolve_playback_source(request)
    assert snapshot(result, row) == {key: row[key] for key in ('selected', 'order', 'eligibility')}
    assert tuple(e.position for e in result.ranked) == tuple(range(len(request.candidates)))
    if result.selected:
        candidate = next(c for c in request.candidates if c.identity == result.selected.identity)
        assert candidate.playback_capability is CapabilitySupport.SUPPORTED
        assert candidate.availability is not SourceAvailability.UNAVAILABLE
        assert request.policy.allow_community or candidate.trust.source_class is not SourceClass.COMMUNITY
        assert request.policy.allow_unknown or candidate.trust.source_class is not SourceClass.UNKNOWN
        assert ResolutionReason.SELECTED in result.selected.reasons
    else:
        assert all(e.eligibility is PlaybackEligibility.INELIGIBLE for e in result.ranked)


@pytest.mark.parametrize('row', CORPUS, ids=lambda row: row['id'])
def test_input_permutations_same_complete_result_and_no_mutation(row):
    request = build(row); before = asdict(request); raw_before = json.dumps(row, sort_keys=True)
    result = resolve_playback_source(request)
    for permutation in itertools.permutations(request.candidates):
        assert resolve_playback_source(replace(request, candidates=permutation)) == result
    assert asdict(request) == before
    assert json.dumps(row, sort_keys=True) == raw_before


@pytest.mark.parametrize('support', list(CapabilitySupport))
@pytest.mark.parametrize('availability', list(SourceAvailability))
@pytest.mark.parametrize('community_allowed', [False, True])
def test_exhaustive_capability_availability_and_community_hard_gates(support, availability, community_allowed):
    candidate = simple(capability=support, availability=availability, source=SourceClass.COMMUNITY)
    result = run(candidate, policy=PlaybackSourcePolicy(allow_community=community_allowed))
    expected = support is CapabilitySupport.SUPPORTED and availability is not SourceAvailability.UNAVAILABLE and community_allowed
    assert (result.selected is not None) is expected


def simple(*, provider=Provider.YOUTUBE, source=SourceClass.OFFICIAL_CATALOG,
           playback=TrustLevel.HIGH, metadata=TrustLevel.LOW, conflict=False,
           capability=CapabilitySupport.SUPPORTED, availability=SourceAvailability.AVAILABLE, tag='a'):
    return PlaybackCandidate(CID, ProviderIdentity(provider, tag),
        TrustProfile(source, metadata, playback, (), conflict), capability, availability)


def run(*candidates, policy=DEFAULT_PLAYBACK_SOURCE_POLICY):
    track = CanonicalTrack(CID, 'Presentation only', artists=('Different Artist',),
                           provider_identities=tuple(c.identity for c in candidates))
    return resolve_playback_source(PlaybackResolutionRequest(track, candidates, policy))


@pytest.mark.parametrize('provider', list(Provider))
def test_static_capability_helper_and_spotify_reservation(provider):
    candidate = simple(provider=provider)
    prepared = prepare_playback_candidate(canonical_id=CID, identity=candidate.identity,
        trust=candidate.trust, availability=candidate.availability)
    assert prepared.playback_capability is get_provider_capabilities(provider).support_for(ProviderCapability.PLAYBACK)
    assert (run(prepared).selected is not None) is (provider is not Provider.SPOTIFY)
    # Explicit future support is a caller-supplied generic contract, not API integration.
    assert run(candidate).selected is not None


def test_helper_accepts_precomputed_capabilities_and_checks_provider():
    value = simple()
    caps = ProviderCapabilities(Provider.YOUTUBE, tuple(
        CapabilityDescriptor(c, CapabilitySupport.CONDITIONAL) for c in ProviderCapability))
    prepared = prepare_playback_candidate(canonical_id=CID, identity=value.identity,
        trust=value.trust, availability=value.availability, capabilities=caps)
    assert run(prepared).selected is None
    with pytest.raises(ValueError):
        prepare_playback_candidate(canonical_id=CID, identity=value.identity, trust=value.trust,
            availability=value.availability, capabilities=get_provider_capabilities(Provider.LOCAL))
    with pytest.raises(TypeError):
        prepare_playback_candidate(canonical_id=CID, identity=value.identity, trust=value.trust,
            availability=value.availability, capabilities={})


def test_unknown_future_provider_boundary_cannot_grant_playback():
    caps = get_provider_capabilities('persisted-future-provider')
    value = simple(capability=caps.support_for(ProviderCapability.PLAYBACK))
    assert run(value).selected is None


@pytest.mark.parametrize('provider', list(Provider))
def test_provider_neutral_semantics_and_only_explicit_local_bonus(provider):
    generic = simple(provider=provider)
    result = run(generic)
    assert result.ranked[0].eligibility is PlaybackEligibility.ELIGIBLE
    assert ResolutionReason.LOCAL_PREFERRED not in result.ranked[0].reasons
    local = simple(provider=provider, source=SourceClass.LOCAL_EXACT)
    assert (ResolutionReason.LOCAL_PREFERRED in run(local).ranked[0].reasons) is (provider is Provider.LOCAL)


def test_metadata_title_and_trust_evidence_are_not_ranking_inputs(monkeypatch):
    from core import provider_trust as trust_module
    def fail(*args, **kwargs):raise AssertionError('Trust must not be recalculated')
    monkeypatch.setattr(trust_module, 'classify_source_trust', fail)
    first = simple(tag='a', metadata=TrustLevel.LOW)
    second = simple(tag='b', metadata=TrustLevel.HIGH)
    assert run(first, second).selected.identity == first.identity
    request = PlaybackResolutionRequest(CanonicalTrack(CID, 'Official Video Remix Live',
        provider_identities=(first.identity,)), (first,))
    assert resolve_playback_source(request).selected.identity == first.identity


def test_duplicate_unmapped_and_mismatched_canonical_are_caller_errors():
    value = simple();track = CanonicalTrack(CID, '', provider_identities=(value.identity,))
    with pytest.raises(ValueError, match='Duplicate'):
        PlaybackResolutionRequest(track, (value, value))
    with pytest.raises(ValueError, match='not in'):
        PlaybackResolutionRequest(CanonicalTrack(CID, ''), (value,))
    other = replace(value, canonical_id='00000000-0000-0000-0000-000000000139')
    with pytest.raises(ValueError, match='another canonical'):
        PlaybackResolutionRequest(track, (other,))


@pytest.mark.parametrize('field,bad', [('canonical_id', None), ('canonical_id', 'bad'),
    ('identity', {}), ('trust', {}), ('playback_capability', 'supported'), ('availability', 'available'),
    ('identity', ProviderIdentity(Provider.YOUTUBE, 'album', 'album'))])
def test_candidate_validates_prepared_domain_input(field, bad):
    with pytest.raises((ValueError, TypeError)):
        replace(simple(), **{field: bad})


@pytest.mark.parametrize('field', ['prefer_local', 'allow_community', 'allow_unknown'])
@pytest.mark.parametrize('bad', [1, None, 'False'])
def test_policy_flags_require_bool(field, bad):
    with pytest.raises(TypeError):PlaybackSourcePolicy(**{field: bad})


def test_models_frozen_slots_and_container_copies():
    value = simple(); candidates = [value]
    track = CanonicalTrack(CID, '', provider_identities=(value.identity,))
    request = PlaybackResolutionRequest(track, candidates);candidates.clear()
    result = resolve_playback_source(request)
    reasons = list(result.selected.reasons)
    copied = replace(result.selected, reasons=reasons);reasons.clear()
    assert copied == result.selected
    ranked = list(result.ranked);again = PlaybackSelection(copied, ranked);ranked.clear()
    assert again == result
    for obj, field in ((value,'availability'), (request,'policy'), (request.policy,'prefer_local'),
                       (result,'selected'), (copied,'position')):
        assert not hasattr(obj, '__dict__')
        with pytest.raises(FrozenInstanceError):setattr(obj, field, None)


def test_public_request_result_validation_and_normal_unresolved():
    with pytest.raises(TypeError):resolve_playback_source({})
    with pytest.raises(TypeError):PlaybackResolutionRequest({}, ())
    with pytest.raises(TypeError):PlaybackResolutionRequest(CanonicalTrack(CID,''), (), {})
    with pytest.raises(TypeError):PlaybackResolutionRequest(CanonicalTrack(CID,''), ({},))
    assert run().selected is None and run().ranked == ()
    evaluation = run(simple()).selected
    with pytest.raises(ValueError):replace(evaluation, position=-1)
    with pytest.raises(TypeError):replace(evaluation, reasons=('selected',))
    with pytest.raises(ValueError):PlaybackSelection(None, (evaluation,))
    with pytest.raises(ValueError):PlaybackSelection(replace(evaluation,position=1), (replace(evaluation,position=1),))


def test_dependencies_are_only_pure_foundations_and_no_runtime_hooks():
    tree = ast.parse((ROOT / 'core/playback_source_resolver.py').read_text())
    allowed = {'dataclasses','enum','types','uuid','core.canonical_tracks','core.provider_trust','core.provider_capabilities'}
    assert {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} <= allowed
    assert not any(isinstance(node, ast.Import) for node in ast.walk(tree))
    forbidden = {'classify_source_trust','extract_stream','resolve_playable_stream','match_tracks','open','stat','exists'}
    calls = {node.func.id for node in ast.walk(tree) if isinstance(node,ast.Call) and isinstance(node.func,ast.Name)}
    assert not calls.intersection(forbidden)


@pytest.mark.parametrize('seed', ['0','1','107','random'])
def test_fresh_process_determinism_no_network_db_qt_runtime_or_io(seed, tmp_path):
    code = r'''
import builtins, dataclasses, hashlib, importlib.abc, json, os, pathlib, sys
sys.path.insert(0,sys.argv[1])
rows=json.loads(pathlib.Path(sys.argv[2]).read_text())
from core.canonical_tracks import CanonicalTrack,ProviderIdentity
from core.provider_trust import SourceClass,TrustLevel,TrustProfile
from core.provider_capabilities import CapabilitySupport
class Block(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  prefixes=('PyQt6','sqlite3','socket','requests','yt_dlp','ytmusicapi','audio','services','ui','integrations',
            'core.track_matcher','core.mapping_policy','core.mapping_service','core.canonical_store','core.database',
            'core.source_trust_adapters','core.metadata_normalization','core.version_classifier')
  if any(fullname==p or fullname.startswith(p+'.') for p in prefixes):raise AssertionError(fullname)
sys.meta_path.insert(0,Block())
def fail(*a,**k):raise AssertionError('Forbidden application I/O')
builtins.open=fail
pathlib.Path.open=pathlib.Path.exists=pathlib.Path.is_file=fail
os.getenv=fail
type(os.environ).__getitem__=type(os.environ).get=fail
import core.provider_trust as trust
trust.classify_source_trust=fail
from core.playback_source_resolver import *
results=[]
for row in rows:
 candidates=tuple(PlaybackCandidate(row['canonical_id'],ProviderIdentity(i['provider'],i['provider_id']),
  TrustProfile(SourceClass(i['source_class']),TrustLevel(i['metadata']),TrustLevel(i['playback']),(),i['conflict']),
  CapabilitySupport(i['capability']),SourceAvailability(i['availability'])) for i in row['candidates'])
 track=CanonicalTrack(row['canonical_id'],'',provider_identities=tuple(c.identity for c in candidates))
 results.append(dataclasses.asdict(resolve_playback_source(PlaybackResolutionRequest(track,candidates,PlaybackSourcePolicy(**row['policy'])))))
print(hashlib.sha256(json.dumps(results,sort_keys=True).encode()).hexdigest())
'''
    env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE='1')
    child = subprocess.run([sys.executable,'-c',code,str(ROOT),str(ROOT/'tests/fixtures/playback_source_resolver.json')],
        cwd=tmp_path,env=env,capture_output=True,text=True,timeout=20)
    assert child.returncode == 0, child.stderr
    results = [asdict(resolve_playback_source(build(row))) for row in CORPUS]
    assert child.stdout.strip() == hashlib.sha256(json.dumps(results,sort_keys=True).encode()).hexdigest()
