"""Offline current-integration matrix, immutable contracts and pure lookup."""
import ast
from dataclasses import FrozenInstanceError, asdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from core.canonical_tracks import Provider
from core.provider_capabilities import (
    CAPABILITY_SCHEMA_VERSION, CapabilityDescriptor, CapabilitySupport,
    ProviderCapabilities, ProviderCapability, get_provider_capabilities,
    iter_provider_capabilities,
)

ROOT = Path(__file__).resolve().parents[1]
MATRIX = json.loads((ROOT / 'tests/fixtures/provider_capabilities.json').read_text())
CELLS = [(row['provider'], capability, support)
         for row in MATRIX['providers'] for capability, support in row['support'].items()]


@pytest.mark.parametrize('provider,capability,expected', CELLS)
def test_independent_current_implementation_matrix(provider, capability, expected):
    profile = get_provider_capabilities(Provider(provider))
    assert profile.provider == Provider(provider)
    assert profile.support_for(ProviderCapability(capability)) == CapabilitySupport(expected)


def test_registry_is_exhaustive_ordered_and_fixture_is_independent():
    profiles = iter_provider_capabilities()
    assert isinstance(profiles, tuple)
    assert tuple(p.provider for p in profiles) == tuple(Provider)
    assert MATRIX['schema_version'] == CAPABILITY_SCHEMA_VERSION == 1
    assert tuple(MATRIX['capabilities']) == tuple(c.value for c in ProviderCapability)
    assert tuple(row['provider'] for row in MATRIX['providers']) == tuple(p.value for p in Provider)
    for profile, row in zip(profiles, MATRIX['providers']):
        assert tuple(c.capability for c in profile.capabilities) == tuple(ProviderCapability)
        assert tuple(row['support']) == tuple(MATRIX['capabilities'])
        assert all(row['references'][capability] for capability in MATRIX['capabilities'])


@pytest.mark.parametrize('provider', list(Provider))
def test_lookup_reuses_static_immutable_descriptor(provider):
    before = asdict(get_provider_capabilities(provider))
    assert get_provider_capabilities(provider) is get_provider_capabilities(provider.value)
    for _ in range(10):
        assert asdict(get_provider_capabilities(provider)) == before


@pytest.mark.parametrize('unknown', ['future-v2', '', 'SPOTIFY', None, 1, {}, []])
def test_future_persisted_provider_boundary_is_unknown(unknown):
    profile = get_provider_capabilities(unknown)
    assert profile.provider is None
    assert all(profile.support_for(c) is CapabilitySupport.UNKNOWN for c in ProviderCapability)
    assert profile is get_provider_capabilities('other-future-provider')


def test_known_missing_descriptor_is_not_silently_treated_as_future(monkeypatch):
    from core import provider_capabilities as module
    monkeypatch.setattr(module, '_REGISTRY', {})
    with pytest.raises(KeyError):
        module.get_provider_capabilities(Provider.LOCAL)


def test_reservation_and_historical_spotify_naming_do_not_claim_integration():
    spotify = get_provider_capabilities(Provider.SPOTIFY)
    assert all(entry.support is CapabilitySupport.UNKNOWN for entry in spotify.capabilities)
    assert get_provider_capabilities(Provider.YTMUSIC).support_for(ProviderCapability.SEARCH) is CapabilitySupport.SUPPORTED
    assert get_provider_capabilities(Provider.YOUTUBE).support_for(ProviderCapability.SEARCH) is CapabilitySupport.UNSUPPORTED


@pytest.mark.parametrize('state', list(CapabilitySupport))
def test_explicit_support_states_including_conditional_remain_visible(state):
    entries = [CapabilityDescriptor(c, state) for c in ProviderCapability]
    profile = ProviderCapabilities(Provider.YOUTUBE, entries)
    entries.clear()
    assert tuple(profile.support_for(c) for c in ProviderCapability) == (state,) * len(ProviderCapability)
    assert not hasattr(profile, 'supports')  # No truthy conditional shorthand.


@pytest.mark.parametrize('provider', list(Provider))
def test_frozen_slots_descriptors_and_registry(provider):
    from core import provider_capabilities as module
    profile = get_provider_capabilities(provider)
    entry = profile.capabilities[0]
    for obj, field in ((profile, 'provider'), (entry, 'support')):
        assert not hasattr(obj, '__dict__')
        with pytest.raises(FrozenInstanceError):
            setattr(obj, field, None)
    with pytest.raises(TypeError):
        module._REGISTRY[provider] = profile
    with pytest.raises(TypeError):
        module._CAPABILITY_INDEX[ProviderCapability.SEARCH] = 99


@pytest.mark.parametrize('bad', ['search', None, 1, {}, []])
def test_query_requires_typed_capability(bad):
    with pytest.raises(TypeError):
        get_provider_capabilities(Provider.LOCAL).support_for(bad)


@pytest.mark.parametrize('field,bad', [('capability', 'search'), ('capability', None),
                                    ('support', 'supported'), ('support', True)])
def test_descriptor_requires_typed_states(field, bad):
    args = dict(capability=ProviderCapability.SEARCH, support=CapabilitySupport.SUPPORTED)
    args[field] = bad
    with pytest.raises(TypeError):
        CapabilityDescriptor(**args)


@pytest.mark.parametrize('invalid', ['missing', 'duplicate', 'reversed', 'untyped', 'wrong_provider'])
def test_profile_rejects_incomplete_ambiguous_or_untyped_contract(invalid):
    entries = list(get_provider_capabilities(Provider.LOCAL).capabilities)
    provider = Provider.LOCAL
    if invalid == 'missing': entries.pop()
    if invalid == 'duplicate': entries[-1] = entries[0]
    if invalid == 'reversed': entries.reverse()
    if invalid == 'untyped': entries[0] = {}
    if invalid == 'wrong_provider': provider = 'local'
    with pytest.raises((TypeError, ValueError)):
        ProviderCapabilities(provider, entries)


@pytest.mark.parametrize('provider', [Provider.YTMUSIC, Provider.YOUTUBE])
@pytest.mark.parametrize('available', [True, False, None])
def test_capability_separate_from_source_trust_and_availability(provider, available):
    from core.provider_trust import SourceTrustInput, TrustLevel, classify_source_trust
    before = get_provider_capabilities(provider)
    community = classify_source_trust(SourceTrustInput(provider, is_community=True, is_available=available))
    assert community.metadata is TrustLevel.LOW
    assert before.support_for(ProviderCapability.PLAYBACK) is CapabilitySupport.SUPPORTED
    assert before is get_provider_capabilities(provider)
    if available is False:
        assert community.playback is TrustLevel.LOW


@pytest.mark.parametrize('enabled,authenticated,network', [(True, True, True), (False, False, False), (True, False, False)])
def test_runtime_session_flags_do_not_change_static_profile(monkeypatch, enabled, authenticated, network):
    before = tuple(asdict(p) for p in iter_provider_capabilities())
    # These are deliberately outside the API, not actual app configuration.
    for name, value in (('TEST_PROVIDER_ENABLED', enabled), ('TEST_AUTHENTICATED', authenticated), ('TEST_NETWORK_UP', network)):
        monkeypatch.setenv(name, str(value))
    assert tuple(asdict(p) for p in iter_provider_capabilities()) == before


def test_static_import_boundaries_and_no_implementation_lifecycle():
    tree = ast.parse((ROOT / 'core/provider_capabilities.py').read_text())
    allowed = {'dataclasses', 'enum', 'types', 'core.canonical_tracks'}
    assert {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} <= allowed
    assert not any(isinstance(node, ast.Import) for node in ast.walk(tree))
    forbidden = {'Protocol', 'ABC', 'BaseProvider', 'register', 'rank_sources', 'select_source', 'supports'}
    assert not forbidden.intersection(node.name for node in ast.walk(tree) if isinstance(node, (ast.ClassDef, ast.FunctionDef)))


@pytest.mark.parametrize('seed', ['0', '1', '107', 'random'])
def test_fresh_process_pure_import_and_determinism(seed, tmp_path):
    code = r'''
import builtins, dataclasses, enum, hashlib, importlib.abc, json, os, pathlib, sys, types
sys.path.insert(0, sys.argv[1])
from core.canonical_tracks import Provider
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        prefixes = ('PyQt6', 'sqlite3', 'socket', 'requests', 'ytmusicapi', 'yt_dlp', 'services', 'integrations', 'ui',
                    'core.provider_trust', 'core.source_trust_adapters', 'core.track_matcher', 'core.mapping_policy', 'core.mapping_service', 'core.mapping_schema', 'core.canonical_store', 'core.database')
        if any(fullname == p or fullname.startswith(p + '.') for p in prefixes):
            raise AssertionError('Forbidden dependency: ' + fullname)
sys.meta_path.insert(0, Block())
def fail(*args, **kwargs): raise AssertionError('Forbidden application I/O or session access')
builtins.open = fail
pathlib.Path.open = pathlib.Path.exists = pathlib.Path.is_file = fail
os.getenv = fail
type(os.environ).__getitem__ = type(os.environ).get = fail
from core.provider_capabilities import ProviderCapability, get_provider_capabilities, iter_provider_capabilities
profiles = iter_provider_capabilities()
for _ in range(10):
    for p in Provider:
        profile = get_provider_capabilities(p)
        for c in ProviderCapability: profile.support_for(c)
assert get_provider_capabilities('future').provider is None
payload = json.dumps([dataclasses.asdict(p) for p in profiles], sort_keys=True)
print(hashlib.sha256(payload.encode()).hexdigest())
'''
    env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE='1')
    run = subprocess.run([sys.executable, '-c', code, str(ROOT)], cwd=tmp_path,
                         env=env, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    payload = json.dumps([asdict(p) for p in iter_provider_capabilities()], sort_keys=True)
    assert run.stdout.strip() == hashlib.sha256(payload.encode()).hexdigest()
