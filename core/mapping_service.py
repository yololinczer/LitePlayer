"""Opt-in direct mapping transactions over existing canonical identity ownership.

No discovery, reconciliation, networking or runtime hooks.
prepare_comparison snapshots pair/revisions before async matching; apply verifies
that automatic authority is still current in the attachment transaction. User methods require explicit user intent.
"""
from datetime import datetime, timezone
from dataclasses import replace
import logging

from core.canonical_store import CanonicalTrackStore, ProviderIdentityConflict
from core.canonical_tracks import Provider, ProviderIdentity
from core.mapping_policy import (
    POLICY_VERSION, MappingAction, MappingDecision, MappingOrigin, MappingRecord, MappingRejection,
    MappingStatus, consistent_match_result, evaluate_mapping, validate_pair,
)
from core.track_matcher import MatchDecision, MatchResult, prepare_match_input, match_tracks
from core.match_authority import MatchAuthority, MatchAuthorityError, MATCH_PIPELINE_REVISION, metadata_fingerprint
from core.metadata_normalization import normalize_canonical_track
from core.version_classifier import classify_track_version
from utils.sqlite_store import connection

logger = logging.getLogger(__name__)
_SELECT = """SELECT p.canonical_id,p.provider,p.entity_type,p.provider_id,
    m.status,m.origin,m.matcher_decision,m.matcher_score,m.had_anomaly,
    m.had_contradictions,m.override_warning,m.policy_version,m.created_at,m.updated_at
    FROM provider_identities p LEFT JOIN canonical_mapping_metadata m
    ON m.provider=p.provider AND m.entity_type=p.entity_type AND m.provider_id=p.provider_id"""


def _key(identity):
    if not isinstance(identity, ProviderIdentity) or identity.entity_type != "track":
        raise ValueError("Expected exact track ProviderIdentity")
    return (identity.provider.value, identity.entity_type, identity.provider_id)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class CanonicalMappingService:
    def __init__(self, store: CanonicalTrackStore):
        if not isinstance(store, CanonicalTrackStore):
            raise TypeError("Expected existing CanonicalTrackStore")
        self.store = store

    @staticmethod
    def _observe(conn, candidate, identity):
        if identity not in candidate.provider_identities:
            raise MatchAuthorityError('CandidateSourceMismatch')
        fingerprint = metadata_fingerprint(candidate)
        row = conn.execute('''SELECT revision,fingerprint FROM canonical_match_observations
            WHERE provider=? AND entity_type=? AND provider_id=?''', _key(identity)).fetchone()
        revision = 1 if row is None else row['revision'] + (row['fingerprint'] != fingerprint)
        conn.execute('''INSERT INTO canonical_match_observations VALUES (?,?,?,?,?)
            ON CONFLICT(provider,entity_type,provider_id) DO UPDATE SET
            revision=excluded.revision,fingerprint=excluded.fingerprint''',
            (*_key(identity), revision, fingerprint))
        return revision, fingerprint

    def observe_candidate(self, candidate, identity):
        """Publish new provider facts before starting asynchronous comparisons.

        This is an explicit ordered observation boundary, never called when an
        old comparison finishes. It creates no canonical entity or mapping.
        """
        with connection(self.store.db_path) as conn:
            return self._observe(conn, candidate, identity)

    def prepare_comparison(self, candidate, identity, canonical_id):
        """Snapshot the direct pair; returned immutable inputs may be matched off-thread."""
        target_id = validate_pair(identity, canonical_id)
        with connection(self.store.db_path) as conn:
            target = self.store._get(conn, target_id)
            if target is None:
                raise KeyError(target_id)
            revision, fingerprint = self._observe(conn, candidate, identity)
            authority = MatchAuthority(identity, target_id, revision, fingerprint,
                                       target.metadata_revision, metadata_fingerprint(target))
        def prepared(track):
            normalized = normalize_canonical_track(track)
            value = prepare_match_input(track, normalized, classify_track_version(normalized))
            return replace(value, authority=authority)
        return prepared(candidate), prepared(target)

    def compare_candidate(self, candidate, identity, canonical_id):
        return match_tracks(*self.prepare_comparison(candidate, identity, canonical_id))

    def _validate_authority(self, conn, identity, target, result):
        authority = result.authority
        if not isinstance(authority, MatchAuthority):
            raise MatchAuthorityError('UnboundMatchResult')
        if (authority.source != identity or authority.target_canonical_id != target
                or authority.pipeline_revision != MATCH_PIPELINE_REVISION):
            raise MatchAuthorityError('MatchPairOrPipelineMismatch')
        current = self.store._get(conn, target)
        source = conn.execute('''SELECT revision,fingerprint FROM canonical_match_observations
            WHERE provider=? AND entity_type=? AND provider_id=?''', _key(identity)).fetchone()
        if (current is None or source is None
                or current.metadata_revision != authority.target_revision
                or metadata_fingerprint(current) != authority.target_fingerprint
                or source['revision'] != authority.source_revision
                or source['fingerprint'] != authority.source_fingerprint):
            raise MatchAuthorityError('StaleMatchMetadata')

    @staticmethod
    def _record(row):
        identity = ProviderIdentity(Provider(row['provider']), row['provider_id'], row['entity_type'])
        if row['status'] is None:
            return MappingRecord(identity, row['canonical_id'], MappingStatus.LEGACY, MappingOrigin.LEGACY)
        return MappingRecord(identity, row['canonical_id'], MappingStatus(row['status']), MappingOrigin(row['origin']),
            MatchDecision(row['matcher_decision']) if row['matcher_decision'] else None, row['matcher_score'],
            bool(row['had_anomaly']) if row['had_anomaly'] is not None else None,
            bool(row['had_contradictions']) if row['had_contradictions'] is not None else None,
            bool(row['override_warning']), row['policy_version'], row['created_at'], row['updated_at'])

    @classmethod
    def _state(cls, conn, identity):
        row = conn.execute(_SELECT+" WHERE p.provider=? AND p.entity_type=? AND p.provider_id=?", _key(identity)).fetchone()
        return cls._record(row) if row else None

    @staticmethod
    def _require_target(conn, target):
        if conn.execute("SELECT 1 FROM canonical_tracks WHERE canonical_id=?", (target,)).fetchone() is None:
            raise KeyError(target)

    @staticmethod
    def _rejected(conn, identity, target):
        return conn.execute("SELECT 1 FROM canonical_mapping_rejections WHERE provider=? AND entity_type=? AND provider_id=? AND canonical_id=?",
                            (*_key(identity), target)).fetchone() is not None

    def get_mapping_state(self, identity: ProviderIdentity) -> MappingRecord | None:
        _key(identity)
        with connection(self.store.db_path, transaction=False) as conn:
            return self._state(conn, identity)

    def list_mapping_records(self, canonical_id: str) -> tuple[MappingRecord, ...]:
        from uuid import UUID
        target = str(UUID(canonical_id))
        with connection(self.store.db_path, transaction=False) as conn:
            records = []
            for row in conn.execute(_SELECT+" WHERE p.canonical_id=? ORDER BY p.provider,p.entity_type,p.provider_id", (target,)):
                if row["provider"] not in {provider.value for provider in Provider} or row["entity_type"] != "track":
                    logger.warning("Unsupported canonical mapping identity retained in SQLite")
                    continue
                records.append(self._record(row))
            return tuple(records)

    def is_pair_rejected(self, identity: ProviderIdentity, canonical_id: str) -> bool:
        target = validate_pair(identity, canonical_id)
        with connection(self.store.db_path, transaction=False) as conn:
            return self._rejected(conn, identity, target)

    @staticmethod
    def _attach_identity(conn, identity, target):
        conn.execute("INSERT INTO provider_identities(canonical_id,provider,entity_type,provider_id) VALUES (?,?,?,?)",
                     (target, *_key(identity)))
        conn.execute("UPDATE canonical_tracks SET updated_at=CURRENT_TIMESTAMP WHERE canonical_id=?", (target,))

    @staticmethod
    def _write_metadata(conn, identity, target, status, result, created_at=None):
        now = _now()
        origin = MappingOrigin.AUTO if status == MappingStatus.AUTO_CONFIRMED else MappingOrigin.USER
        diagnostic = (result.decision.value, result.score, int(result.has_anomaly), int(bool(result.contradictions))) if result is not None else (None, None, None, None)
        warning = result is not None and (result.decision not in (MatchDecision.EXACT, MatchDecision.STRONG)
            or result.has_anomaly or bool(result.contradictions) or not consistent_match_result(result))
        conn.execute("""INSERT INTO canonical_mapping_metadata
            (provider,entity_type,provider_id,canonical_id,status,origin,matcher_decision,
             matcher_score,had_anomaly,had_contradictions,override_warning,policy_version,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(provider,entity_type,provider_id) DO UPDATE SET
            status=excluded.status,origin=excluded.origin,matcher_decision=excluded.matcher_decision,
            matcher_score=excluded.matcher_score,had_anomaly=excluded.had_anomaly,
            had_contradictions=excluded.had_contradictions,override_warning=excluded.override_warning,
            policy_version=excluded.policy_version,updated_at=excluded.updated_at""",
            (*_key(identity), target, status.value, origin.value, *diagnostic, int(warning), POLICY_VERSION, created_at or now, now))

    @staticmethod
    def _clear_rejection(conn, identity, target):
        conn.execute("DELETE FROM canonical_mapping_rejections WHERE provider=? AND entity_type=? AND provider_id=? AND canonical_id=?",
                     (*_key(identity), target))

    @staticmethod
    def _save_rejection(conn, identity, target):
        conn.execute("""INSERT INTO canonical_mapping_rejections
            (provider,entity_type,provider_id,canonical_id,created_at) VALUES (?,?,?,?,?)
            ON CONFLICT(provider,entity_type,provider_id,canonical_id) DO NOTHING""", (*_key(identity), target, _now()))
        row = conn.execute("SELECT created_at FROM canonical_mapping_rejections WHERE provider=? AND entity_type=? AND provider_id=? AND canonical_id=?",
                           (*_key(identity), target)).fetchone()
        return MappingRejection(identity, target, row['created_at'])

    @staticmethod
    def _detach(conn, identity, target):
        conn.execute("DELETE FROM provider_identities WHERE provider=? AND entity_type=? AND provider_id=? AND canonical_id=?",
                     (*_key(identity), target))  # Provenance cascades; canonical entity survives.
        conn.execute("UPDATE canonical_tracks SET updated_at=CURRENT_TIMESTAMP WHERE canonical_id=?", (target,))

    def apply_auto_mapping(self, identity: ProviderIdentity, canonical_id: str, result: MatchResult) -> MappingDecision:
        target = validate_pair(identity, canonical_id)
        with connection(self.store.db_path) as conn:
            self._require_target(conn, target)
            state = self._state(conn, identity)
            decision = evaluate_mapping(result, target_canonical_id=target, existing=state,
                                        pair_rejected=self._rejected(conn, identity, target))
            if decision.action == MappingAction.AUTO_MAP:
                self._validate_authority(conn, identity, target, result)
                self._attach_identity(conn, identity, target)
                self._write_metadata(conn, identity, target, MappingStatus.AUTO_CONFIRMED, result)
            return decision

    def confirm_mapping(self, identity: ProviderIdentity, canonical_id: str,
                        result: MatchResult | None = None) -> MappingRecord:
        """Explicit user confirmation; another owner requires reassign_mapping_by_user."""
        target = validate_pair(identity, canonical_id)
        if result is not None and not isinstance(result, MatchResult):
            raise TypeError("Expected immutable MatchResult or None")
        with connection(self.store.db_path) as conn:
            self._require_target(conn, target)
            state = self._state(conn, identity)
            if state is not None and state.canonical_id != target:
                raise ProviderIdentityConflict("Use explicit user reassign for another owner")
            self._clear_rejection(conn, identity, target)
            if state is None:
                self._attach_identity(conn, identity, target)
            if state is None or state.status != MappingStatus.USER_CONFIRMED:
                self._write_metadata(conn, identity, target, MappingStatus.USER_CONFIRMED, result,
                                     state.created_at if state else None)
            return self._state(conn, identity)

    def reject_mapping(self, identity: ProviderIdentity, canonical_id: str) -> MappingRejection:
        """Explicit user pair rejection; never deletes the canonical entity."""
        target = validate_pair(identity, canonical_id)
        with connection(self.store.db_path) as conn:
            self._require_target(conn, target)
            if self.store._owner(conn, identity) == target:
                self._detach(conn, identity, target)
            return self._save_rejection(conn, identity, target)

    def reassign_mapping_by_user(self, identity: ProviderIdentity, expected_canonical_id: str,
                                target_canonical_id: str, result: MatchResult | None = None) -> MappingRecord:
        """Explicit atomic move; expected owner prevents stale user actions stealing."""
        old = validate_pair(identity, expected_canonical_id)
        target = validate_pair(identity, target_canonical_id)
        if old == target:
            raise ValueError("Reassign requires a different target")
        if result is not None and not isinstance(result, MatchResult):
            raise TypeError("Expected immutable MatchResult or None")
        with connection(self.store.db_path) as conn:
            self._require_target(conn, target)
            if self.store._owner(conn, identity) != old:
                raise ProviderIdentityConflict("Expected owner changed; user move not applied")
            self._detach(conn, identity, old)
            self._save_rejection(conn, identity, old)
            self._clear_rejection(conn, identity, target)
            self._attach_identity(conn, identity, target)
            self._write_metadata(conn, identity, target, MappingStatus.USER_CONFIRMED, result)
            return self._state(conn, identity)
