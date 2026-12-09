"""Offline review-contract checks, not certification of a Spotify API client."""
import json
from pathlib import Path
from urllib.parse import urlparse

import pytest

from core.canonical_tracks import Provider
from core.provider_capabilities import (
    CapabilitySupport, ProviderCapability, get_provider_capabilities,
)

CONTRACT = json.loads((Path(__file__).parent / "fixtures/spotify_api_contract.json").read_text())


@pytest.mark.parametrize("endpoint", CONTRACT["endpoints"], ids=lambda e: e["method"] + e["path"])
def test_endpoint_contract_is_typed_current_and_not_a_live_implementation(endpoint):
    assert endpoint["method"] in {"GET", "POST", "PUT", "DELETE"}
    assert endpoint["path"].startswith("/")
    assert endpoint["path"].count("{") == endpoint["path"].count("}")
    assert urlparse(endpoint["source_url"]).hostname == "developer.spotify.com"
    assert endpoint["verified_at"] == CONTRACT["verified_at"]
    assert endpoint["implemented"] is False
    scopes = endpoint["scopes_listed"]
    assert isinstance(scopes, list) and all(isinstance(s, str) and s for s in scopes)
    assert len(scopes) == len(set(scopes))
    if endpoint["deprecated"]:
        assert endpoint["phase"] == "audit_only"
        assert endpoint["status"] == "deprecated_do_not_implement"
    if endpoint["pagination"]["kind"] == "offset":
        pagination = endpoint["pagination"]
        assert 1 <= pagination["chosen_min_limit"] <= pagination["default_limit"] <= pagination["max_limit"]
        assert pagination["next_nullable"] is True


def test_operation_keys_are_unique():
    keys = [(e["method"], e["path"]) for e in CONTRACT["endpoints"]]
    assert len(keys) == len(set(keys))


def test_saved_track_read_not_confused_with_deprecated_write_or_check():
    operations = {(e["method"], e["path"]): e for e in CONTRACT["endpoints"]}
    assert not operations["GET", "/me/tracks"]["deprecated"]
    assert operations["GET", "/me/tracks"]["scopes_listed"] == ["user-library-read"]
    assert operations["GET", "/me/tracks/contains"]["deprecated"]
    assert not operations["GET", "/me/library/contains"]["deprecated"]
    assert operations["PUT", "/me/tracks"]["deprecated"]
    assert not operations["PUT", "/me/library"]["deprecated"]


def test_identity_scope_ambiguity_is_not_silently_certified():
    oauth = CONTRACT["oauth"]
    assert oauth["initial_scopes"] is None
    assert oauth["initial_scopes_status"] == "REVIEW_REQUIRED"
    assert oauth["account_only_candidate_scopes"] == []
    assert oauth["email_needed"] is False
    assert all(not row["now"] for row in CONTRACT["scope_matrix"])
    assert not any("user-read-email" in row["scopes"] for row in CONTRACT["scope_matrix"])


def test_desktop_pkce_contract_has_no_bundled_secret_or_localhost():
    oauth = CONTRACT["oauth"]
    assert oauth["selected_flow"] == "authorization_code_pkce"
    assert oauth["challenge_method"] == "S256"
    assert oauth["verifier_min"] == 43 and oauth["verifier_max"] == 128
    assert oauth["client_secret_bundled"] is False
    assert oauth["state_required_by_liteplayer"] is True
    assert oauth["browser"] == "system" and not oauth["embedded_browser"]
    assert urlparse(oauth["registered_redirect"]).hostname == "127.0.0.1"
    assert oauth["dynamic_loopback_port"] is True
    assert not oauth["localhost_allowed"]


def test_account_identity_is_separate_from_track_identity():
    assert CONTRACT["account"]["identity_field"] == "account_id"
    assert not CONTRACT["account"]["track_identity_model_used_for_account"]
    assert "provider_id=id" in CONTRACT["metadata_mapping"][0]["target"]
    assert "uri" not in CONTRACT["metadata_mapping"][0]["target"]


def test_isrc_optional_and_march_reversion_preserved():
    isrc = CONTRACT["isrc"]
    assert isrc["path"] == "external_ids.isrc"
    assert not isrc["required"]
    assert isrc["adapter_accepts_missing_or_null"]
    assert isrc["removed_in_february_then_restored_in_march"]
    assert not isrc["extra_fetch_required_for_isrc"]


def test_2026_token_lifecycle_not_indefinite():
    lifecycle = CONTRACT["token_lifecycle"]
    assert lifecycle["refresh_lifetime_months"] == 6
    assert not lifecycle["refresh_extends_lifetime"]
    assert lifecycle["access_deadline_from"] == "actual expires_in"
    assert "preserve old" in lifecycle["refresh_rotation"]
    assert CONTRACT["retry"]["refresh_on_401_max"] == 1
    assert "reauthorize" in CONTRACT["retry"]["invalid_grant"]
    assert "QUOTA_EXCEEDED" in CONTRACT["retry"]["429"]


def test_retention_categories_cover_account_content_and_mapping_separately():
    rows = {row["data"]: row for row in CONTRACT["retention_matrix"]}
    assert set(rows) == {"tokens", "account_id", "library_membership", "track_metadata", "track_id_mapping", "artwork", "search_results"}
    assert rows["tokens"]["category"] == "SECRET"
    assert rows["library_membership"]["category"] == "ACCOUNT_DATA"
    assert rows["track_id_mapping"]["persist"] == "REVIEW_REQUIRED"
    assert rows["track_metadata"]["ttl"] == "not indefinite"


@pytest.mark.parametrize("capability", list(ProviderCapability))
def test_official_api_existence_does_not_enable_production_capability(capability):
    assert CONTRACT["spotify_capabilities"][capability.value] == "unknown"
    assert get_provider_capabilities(Provider.SPOTIFY).support_for(capability) is CapabilitySupport.UNKNOWN


def test_policy_gate_blocks_substitution_and_does_not_whitelist_account_in_multiservice_app():
    gates = CONTRACT["policy_gates"]
    assert gates["metadata_external_playback"]["status"] == "BLOCKED"
    assert all(gates[k]["status"] == "REVIEW_REQUIRED" for k in ("oauth_account", "library_read", "canonical_mapping", "spotify_display"))
    assert CONTRACT["recommendation"] == "PHASE 14.1 NEEDS POLICY REVIEW BEFORE IMPLEMENTATION"
    assert not CONTRACT["production_changes"] and not CONTRACT["db_schema_changes"]
    assert not CONTRACT["next_phase_started"] and not CONTRACT["runtime_implemented"]


def test_contract_has_only_official_dated_sources_and_no_secret_values():
    for source in CONTRACT["sources"].values():
        assert urlparse(source["source_url"]).hostname in {"developer.spotify.com", "support.spotify.com", "www.spotify.com", "spotify.com"}
        assert source["verified_at"] == CONTRACT["verified_at"]
    forbidden = {"access_token", "refresh_token", "client_secret", "code_verifier", "authorization_code", "client_id"}

    def check(value):
        if isinstance(value, dict):
            assert not (set(value) & forbidden), "Audit fixture must not contain credential value fields"
            for child in value.values():
                check(child)
        elif isinstance(value, list):
            for child in value:
                check(child)

    check(CONTRACT)
