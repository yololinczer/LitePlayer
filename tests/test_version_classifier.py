"""Independent exact profiles, false-positive and pure-domain regressions."""
from dataclasses import asdict, FrozenInstanceError
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from core.metadata_normalization import (
    NormalizedTrackFields, TitleQualifierContext, extract_title_qualifiers,
    is_noise_qualifier, normalize_canonical_track, normalize_title, normalize_track_fields,
)
from core.version_classifier import (
    EvidenceSource, TrackVersion, TrackVersionProfile, VersionConfidence,
    VersionEvidence, classify_track_version,
)

ROOT = Path(__file__).resolve().parents[1]
CORPUS_PATH = ROOT/'core/fixtures/version_classifier.json'
CORPUS = json.loads(CORPUS_PATH.read_text())


def profile(title, **metadata):
    return classify_track_version(normalize_track_fields(title=title, **metadata))


@pytest.mark.parametrize('case', CORPUS, ids=lambda case: case['id'])
def test_golden_corpus(case):
    result = profile(**case['input'])
    assert json.loads(json.dumps(asdict(result))) == case['expected']
    assert set(result.version_tags) == {item.tag for item in result.evidence}


def test_corpus_precision_and_coverage():
    empty = [row for row in CORPUS if not row['expected']['version_tags']]
    assert 250 <= len(CORPUS) <= 400
    assert .35 <= len(empty)/len(CORPUS) <= .50
    assert all(not profile(**row['input']).version_tags for row in empty)
    tags = {tag for row in CORPUS for tag in row['expected']['version_tags']}
    assert tags == {tag.value for tag in TrackVersion}


def test_unspecified_is_not_original():
    result = profile('Song', album='Live at Wembley', artists=('Remix Band',))
    assert result.version_tags == () and result.evidence == ()
    assert result.confidence == VersionConfidence.LOW
    assert not result.has_alternate_version_evidence and not result.has_conflict
    assert not hasattr(TrackVersion, 'ORIGINAL')


def test_unknown_can_be_high_confidence_alternative():
    result = profile('Song (Special Version)')
    assert result.version_tags == (TrackVersion.UNKNOWN,)
    assert result.confidence == VersionConfidence.HIGH
    assert result.has_alternate_version_evidence


@pytest.mark.parametrize('title', ['Song (Radio Edit)', 'Song - Radio Version', 'Song (Remastered Radio Edit)'])
def test_specific_radio_edit_never_emits_generic_edit(title):
    tags = profile(title).version_tags
    assert TrackVersion.RADIO_EDIT in tags and TrackVersion.EDIT not in tags


@pytest.mark.parametrize('title', ['Song (Edit Radio Edit)', 'Song (Radio Edit) - Edit',
                                 'Song (Edit) [Radio Edit]'])
def test_specific_radio_edit_suppresses_redundant_explicit_edit(title):
    result = profile(title)
    assert result.version_tags == (TrackVersion.RADIO_EDIT,)
    assert all(item.tag != TrackVersion.EDIT for item in result.evidence)


def test_conflict_lowers_overall_but_preserves_strong_evidence():
    result = profile('Song (Slowed Sped Up)')
    assert result.version_tags == (TrackVersion.SLOWED, TrackVersion.SPED_UP)
    assert result.has_conflict and result.confidence == VersionConfidence.LOW
    assert all(item.confidence == VersionConfidence.HIGH for item in result.evidence)


def test_weak_mix_evidence_not_promoted_by_strong_live_evidence():
    result = profile('Song (Mix + Live)')
    assert result.confidence == VersionConfidence.HIGH
    assert {item.tag: item.confidence for item in result.evidence} == {
        TrackVersion.LIVE: VersionConfidence.HIGH, TrackVersion.UNKNOWN: VersionConfidence.LOW}


@pytest.mark.parametrize('title, tags', [
    ('Song (Live at Remix Club)', (TrackVersion.LIVE,)),
    ('Song (Live at Concert Hall)', (TrackVersion.LIVE,)),
    ('Song (Live Band Remix)', (TrackVersion.REMIX,)),
    ('Song (Acoustic Artist Remix)', (TrackVersion.REMIX,)),
    ('Song (Session Band Cover)', (TrackVersion.COVER,)),
    ('Song (Fred again.. Remix)', (TrackVersion.REMIX,)),
])
def test_venue_and_remixer_names_are_opaque(title, tags):
    assert profile(title).version_tags == tags


@pytest.mark.parametrize('title, expected', [
    ('Song - Live - Part II', ()),
    ('Song - Live - Special Version', (TrackVersion.LIVE, TrackVersion.UNKNOWN)),
    ('Song - Live - Official Video', (TrackVersion.LIVE,)),
    ('Song (Live) [Part II]', (TrackVersion.LIVE,)),
    ('Song - Live [Lyrics]', (TrackVersion.LIVE,)),
    ('Song (Unknown - Live', ()),
    ('Song [Unknown] - Live', (TrackVersion.LIVE,)),
    ('Song - (Live)', (TrackVersion.LIVE,)),
    ('Song (Live) - Acoustic', (TrackVersion.LIVE, TrackVersion.ACOUSTIC)),
    ('Song (Part - Live) - Acoustic', (TrackVersion.ACOUSTIC,)),
])
def test_dash_boundary_and_bracket_context_contract(title, expected):
    assert profile(title).version_tags == expected


def test_source_context_and_evidence_order_not_invented_from_hints():
    result = profile('Song - Live [Acoustic] {Live}')
    assert result.version_tags == (TrackVersion.LIVE, TrackVersion.ACOUSTIC)
    assert result.evidence == (
        VersionEvidence(TrackVersion.LIVE, EvidenceSource.DASH_QUALIFIER, 'live', VersionConfidence.HIGH),
        VersionEvidence(TrackVersion.LIVE, EvidenceSource.BRACKET_QUALIFIER, 'live', VersionConfidence.HIGH),
        VersionEvidence(TrackVersion.ACOUSTIC, EvidenceSource.BRACKET_QUALIFIER, 'acoustic', VersionConfidence.HIGH),
    )
    # These legacy hints have no provenance; trusting them would reintroduce FP.
    fields = NormalizedTrackFields('live forever', 'live forever', version_hints=('live',), qualifiers=('live',))
    assert not classify_track_version(fields).version_tags


def test_repeated_same_qualifier_keeps_one_identical_evidence():
    result = profile('Song (Live) (Live)')
    assert len(result.evidence) == 1 and result.version_tags == (TrackVersion.LIVE,)


def test_normalization_context_api_is_additive_and_does_not_rewrite_fields():
    fields = normalize_track_fields(title='Song - Radio Version (Acoustic Live) [Special Version]')
    before = asdict(fields)
    contexts = extract_title_qualifiers(fields)
    assert [(item.text, item.context) for item in contexts] == [
        ('radio version', TitleQualifierContext.DASH),
        ('acoustic live', TitleQualifierContext.BRACKET),
        ('special version', TitleQualifierContext.BRACKET),
    ]
    assert fields.title_core == fields.title and not fields.version_hints and not fields.qualifiers
    assert asdict(fields) == before
    assert contexts == extract_title_qualifiers(normalize_title(fields.title))
    with pytest.raises(FrozenInstanceError):
        contexts[0].text = 'different'


@pytest.mark.parametrize('title', ['Song (Live]', 'Song [Live)', 'Song (Unknown - Live',
                                 '(Live)', 'Song ((Live)', 'Song ) - Live'])
def test_malformed_context_not_recovered_by_keyword_guessing(title):
    assert not extract_title_qualifiers(normalize_title(title))
    assert not profile(title).version_tags


@pytest.mark.parametrize('text', ['official audio', 'lyrics video', 'hd', '4k', '8d audio', 'official video / hd'])
def test_noise_helper_preserves_nonsemantic_quality_markers(text):
    assert is_noise_qualifier(text)
    assert not profile(f'Song ({text})').version_tags


def test_noise_combined_with_version_does_not_invent_new_version():
    assert profile('Song (Live / Official Video)').version_tags == (TrackVersion.LIVE,)
    assert profile('Song (Slowed + Reverb + Lyrics)').version_tags == (TrackVersion.SLOWED, TrackVersion.REVERB)
    assert not profile('Song (Official Video Version)').version_tags


@pytest.mark.parametrize('body', ['Live + Official Video', 'Official Video + Live',
                                'HD / Live', 'Lyrics, Live'])
def test_noise_order_does_not_hide_explicit_version(body):
    assert profile(f'Song ({body})').version_tags == (TrackVersion.LIVE,)


@pytest.mark.parametrize('body', ['feat. Guest + Live', 'ft. Remix / Live',
                                'from Movie + Live', 'with Artist + Remix'])
def test_feature_and_narrative_credits_never_mined_for_version(body):
    assert not profile(f'Song ({body})').version_tags


@pytest.mark.parametrize('title', ['Song (Live + Acoustic)', 'Song (Acoustic / Live)',
                                 'Song (Acoustic, Live)', 'Song (Acoustic and Live)'])
def test_combination_order_is_fixed(title):
    assert profile(title).version_tags == (TrackVersion.LIVE, TrackVersion.ACOUSTIC)


def test_immutability_and_defensive_sequence_copy():
    result = profile('Song (Live)')
    for value, field, replacement in [(result, 'confidence', VersionConfidence.LOW),
                                       (result.evidence[0], 'raw', 'different')]:
        assert not hasattr(value, '__dict__')
        with pytest.raises(FrozenInstanceError):
            setattr(value, field, replacement)
    tags, evidence = list(result.version_tags), list(result.evidence)
    snapshot = TrackVersionProfile(tags, result.confidence, evidence, True)
    tags.clear()
    evidence.clear()
    assert snapshot == result and hash(snapshot) == hash(result)


def test_mutable_evidence_payload_rejected():
    with pytest.raises(ValueError, match='fragment'):
        VersionEvidence(TrackVersion.LIVE, EvidenceSource.BRACKET_QUALIFIER, [], VersionConfidence.HIGH)
    with pytest.raises(ValueError, match='immutable'):
        TrackVersionProfile((TrackVersion.LIVE,), VersionConfidence.HIGH, [{}], True)


def test_canonical_track_provider_and_normalized_fields_not_mutated():
    from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity, new_canonical_id
    identity = ProviderIdentity(Provider.YTMUSIC, 'OpaqueID')
    track = CanonicalTrack(new_canonical_id(), 'Song (Live)', ('P!nk',), 'Album', 123456,
                           provider_identities=(identity,))
    before = copy.deepcopy(track)
    fields = normalize_canonical_track(track)
    normalized_before = copy.deepcopy(fields)
    for _ in range(100):
        assert classify_track_version(fields).version_tags == (TrackVersion.LIVE,)
    assert track == before and track.provider_identities[0] is identity
    assert identity.provider_id == 'OpaqueID' and fields == normalized_before


@pytest.mark.parametrize('seed', ['0', '1', '103', 'random'])
def test_fresh_process_determinism_and_blocked_import_boundaries(seed, tmp_path):
    code = '''
import hashlib,importlib.abc,json,sys
from dataclasses import asdict
from pathlib import Path
sys.path.insert(0,sys.argv[1])
class Blocked(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'PyQt6','sqlite3','requests','ytmusicapi','yt_dlp','audio','ui','integrations','services'} or fullname=='core.canonical_store':
   raise AssertionError('Forbidden import: '+fullname)
sys.meta_path.insert(0,Blocked())
from core.metadata_normalization import normalize_track_fields
from core.version_classifier import classify_track_version
rows=json.loads(Path(sys.argv[2]).read_text())
results=[]
for row in rows:
 result=asdict(classify_track_version(normalize_track_fields(**row['input'])))
 assert json.loads(json.dumps(result))==row['expected'],row['id']
 results.append(result)
assert not any(name.split('.')[0] in {'PyQt6','sqlite3','requests','audio','ui','integrations','services'} for name in sys.modules)
print(hashlib.sha256(json.dumps(results,sort_keys=True).encode()).hexdigest())
'''
    env = os.environ.copy()
    env.pop('PYTHONPATH', None)
    env['PYTHONHASHSEED'] = seed
    completed = subprocess.run([sys.executable, '-c', code, str(ROOT), str(CORPUS_PATH)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    expected = [row['expected'] for row in CORPUS]
    assert completed.stdout.strip() == hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()


@pytest.mark.parametrize('kind', ['unbalanced', 'nonmatch', 'blocks', 'tokens', 'ungrounded'])
def test_oversized_input_safe_without_timing_threshold(kind):
    count = 16384
    inputs = {
        'unbalanced': NormalizedTrackFields('song '+'('*count+'live'+')'*(count-1), 'song'),
        'nonmatch': NormalizedTrackFields('song ('+'a '*count+'remixX)', 'song'),
        'blocks': NormalizedTrackFields('song '+'(live) '*count, 'song'),
        'tokens': NormalizedTrackFields('song ('+'live '*count+'remix)', 'song'),
        'ungrounded': NormalizedTrackFields('song', 'song', qualifiers=('live',)*count, version_hints=('live',)*count),
    }
    expected = {'blocks': (TrackVersion.LIVE,), 'tokens': (TrackVersion.LIVE, TrackVersion.REMIX)}
    result = classify_track_version(inputs[kind])
    assert result.version_tags == expected.get(kind, ())
    assert len(result.evidence) <= 2


def test_wrong_input_type_is_rejected_without_implicit_raw_normalization():
    with pytest.raises(TypeError, match='normalize before'):
        classify_track_version('Song (Live)')
    with pytest.raises(TypeError, match='normalized'):
        extract_title_qualifiers('Song (Live)')
