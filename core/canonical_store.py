"""Lazy canonical persistence in the existing SQLite file.

This store is opt-in; importing it or constructing the player never populates
canonical entities. It uses the existing transaction/foreign-key boundary and
does not change DatabaseManager.user_version or any legacy table.
"""
import logging
import json
from dataclasses import asdict
from pathlib import Path

from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity, new_canonical_id
from core.track_adapters import canonical_from_legacy_track, provider_identity_from_legacy
from core.mapping_schema import MAPPING_SCHEMA
from core.recording_variants import RecordingVariantEvidence
from utils.sqlite_store import connection

logger = logging.getLogger(__name__)

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS canonical_tracks (
        canonical_id TEXT PRIMARY KEY NOT NULL,
        title TEXT NOT NULL, album TEXT, duration_ms INTEGER, isrc TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK(duration_ms IS NULL OR (typeof(duration_ms)='integer' AND duration_ms>0)))""",
    """CREATE TABLE IF NOT EXISTS canonical_track_artists (
        canonical_id TEXT NOT NULL REFERENCES canonical_tracks(canonical_id) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK(position>=0), artist TEXT NOT NULL,
        PRIMARY KEY(canonical_id, position))""",
    """CREATE TABLE IF NOT EXISTS provider_identities (
        canonical_id TEXT NOT NULL REFERENCES canonical_tracks(canonical_id) ON DELETE CASCADE,
        provider TEXT NOT NULL CHECK(length(provider)>0),
        entity_type TEXT NOT NULL CHECK(length(entity_type)>0),
        provider_id TEXT NOT NULL CHECK(length(provider_id)>0),
        UNIQUE(provider, entity_type, provider_id))""",
    "CREATE INDEX IF NOT EXISTS provider_identities_canonical ON provider_identities(canonical_id)",
    "CREATE INDEX IF NOT EXISTS canonical_tracks_isrc ON canonical_tracks(isrc) WHERE isrc IS NOT NULL",
) + MAPPING_SCHEMA


class ProviderIdentityConflict(ValueError):
    """An exact provider key already belongs to another canonical entity."""


class CanonicalTrackStore:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            from utils.paths import database_path
            db_path = database_path()
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with connection(self.db_path) as conn:
            for statement in SCHEMA:
                conn.execute(statement)
            columns = {row['name'] for row in conn.execute('PRAGMA table_info(canonical_tracks)')}
            if 'variant_json' not in columns:
                conn.execute("ALTER TABLE canonical_tracks ADD COLUMN variant_json TEXT NOT NULL DEFAULT '{}'")
            if 'metadata_revision' not in columns:
                conn.execute('ALTER TABLE canonical_tracks ADD COLUMN metadata_revision INTEGER NOT NULL DEFAULT 0')
            conn.execute('''CREATE TABLE IF NOT EXISTS canonical_match_observations (
                provider TEXT NOT NULL, entity_type TEXT NOT NULL, provider_id TEXT NOT NULL,
                revision INTEGER NOT NULL, fingerprint TEXT NOT NULL,
                PRIMARY KEY(provider,entity_type,provider_id))''')

    @staticmethod
    def _owner(conn, identity):
        row = conn.execute(
            "SELECT canonical_id FROM provider_identities WHERE provider=? AND entity_type=? AND provider_id=?",
            (identity.provider.value, identity.entity_type, identity.provider_id),
        ).fetchone()
        return row[0] if row else None

    @staticmethod
    def _identities(conn, canonical_id):
        identities = []
        for row in conn.execute(
            "SELECT provider,provider_id,entity_type FROM provider_identities WHERE canonical_id=? ORDER BY provider,entity_type,provider_id",
            (canonical_id,),
        ):
            try:
                provider = Provider(row["provider"])
            except ValueError:
                # Preserve future provider rows; they cannot be used by this client.
                logger.warning("Canonical identity has an unsupported provider; row retained")
                continue
            if row["entity_type"] != "track":
                logger.warning("Canonical identity has an unsupported entity type; row retained")
                continue
            identities.append(ProviderIdentity(provider, row["provider_id"], row["entity_type"]))
        return tuple(identities)

    @classmethod
    def _get(cls, conn, canonical_id):
        row = conn.execute("SELECT * FROM canonical_tracks WHERE canonical_id=?", (canonical_id,)).fetchone()
        if row is None:
            return None
        artists = tuple(row[0] for row in conn.execute(
            "SELECT artist FROM canonical_track_artists WHERE canonical_id=? ORDER BY position", (canonical_id,)
        ))
        return CanonicalTrack(
            canonical_id=row["canonical_id"], title=row["title"], artists=artists,
            album=row["album"], duration_ms=row["duration_ms"], isrc=row["isrc"],
            provider_identities=cls._identities(conn, canonical_id),
            variant_evidence=RecordingVariantEvidence(**json.loads(row['variant_json']))
                if 'variant_json' in row.keys() else RecordingVariantEvidence(),
            metadata_revision=row['metadata_revision'] if 'metadata_revision' in row.keys() else 0,
        )

    @classmethod
    def _insert(cls, conn, track):
        for identity in track.provider_identities:
            if cls._owner(conn, identity) is not None:
                raise ProviderIdentityConflict("Provider identity already belongs to a canonical track")
        conn.execute(
            "INSERT INTO canonical_tracks(canonical_id,title,album,duration_ms,isrc,variant_json,metadata_revision) VALUES (?,?,?,?,?,?,?)",
            (track.canonical_id, track.title, track.album, track.duration_ms, track.isrc,
             json.dumps(asdict(track.variant_evidence), sort_keys=True), track.metadata_revision),
        )
        conn.executemany("INSERT INTO canonical_track_artists VALUES (?,?,?)",
                         ((track.canonical_id, i, artist) for i, artist in enumerate(track.artists)))
        conn.executemany("INSERT INTO provider_identities VALUES (?,?,?,?)",
                         ((track.canonical_id, item.provider.value, item.entity_type, item.provider_id)
                          for item in track.provider_identities))

    def create(self, track: CanonicalTrack) -> CanonicalTrack:
        with connection(self.db_path) as conn:
            self._insert(conn, track)
        return track

    def get(self, canonical_id: str) -> CanonicalTrack | None:
        with connection(self.db_path, transaction=False) as conn:
            # Three reads form one snapshot even if another thread updates it.
            conn.execute("BEGIN")
            return self._get(conn, canonical_id)

    def get_by_provider_identity(self, identity: ProviderIdentity) -> CanonicalTrack | None:
        with connection(self.db_path, transaction=False) as conn:
            conn.execute("BEGIN")
            canonical_id = self._owner(conn, identity)
            return self._get(conn, canonical_id) if canonical_id else None

    def list_identities(self, canonical_id: str) -> tuple[ProviderIdentity, ...]:
        """Known track identities only; future provider/type rows remain in SQL."""
        with connection(self.db_path, transaction=False) as conn:
            return self._identities(conn, canonical_id)

    def attach_provider_identity(self, canonical_id: str, identity: ProviderIdentity) -> CanonicalTrack:
        if identity.entity_type != "track":
            raise ValueError("CanonicalTrack accepts track identities only")
        with connection(self.db_path) as conn:
            track = self._get(conn, canonical_id)
            if track is None:
                raise KeyError(canonical_id)
            owner = self._owner(conn, identity)
            if owner is not None and owner != canonical_id:
                raise ProviderIdentityConflict("Provider identity belongs to another canonical track")
            if owner is None:
                conn.execute("INSERT INTO provider_identities VALUES (?,?,?,?)",
                             (canonical_id, identity.provider.value, identity.entity_type, identity.provider_id))
                conn.execute("UPDATE canonical_tracks SET updated_at=CURRENT_TIMESTAMP WHERE canonical_id=?", (canonical_id,))
            return self._get(conn, canonical_id)

    def update_metadata(self, canonical_id: str, *, title: str, artists=(), album=None,
                        duration_ms=None, isrc=None, variant_evidence=None) -> CanonicalTrack:
        """Replace display metadata, preserving all identities (including future rows)."""
        metadata = CanonicalTrack(canonical_id, title, artists, album, duration_ms, isrc)
        canonical_id = metadata.canonical_id
        with connection(self.db_path) as conn:
            existing = self._get(conn, canonical_id)
            if existing is None:
                raise KeyError(canonical_id)
            variants = existing.variant_evidence if variant_evidence is None else variant_evidence
            if not isinstance(variants, RecordingVariantEvidence):
                raise TypeError('Expected recording variant evidence')
            conn.execute(
                "UPDATE canonical_tracks SET title=?,album=?,duration_ms=?,isrc=?,variant_json=?,metadata_revision=metadata_revision+1,updated_at=CURRENT_TIMESTAMP WHERE canonical_id=?",
                (metadata.title, metadata.album, metadata.duration_ms, metadata.isrc,
                 json.dumps(asdict(variants), sort_keys=True), metadata.canonical_id),
            )
            conn.execute("DELETE FROM canonical_track_artists WHERE canonical_id=?", (canonical_id,))
            conn.executemany("INSERT INTO canonical_track_artists VALUES (?,?,?)",
                             ((canonical_id, i, artist) for i, artist in enumerate(metadata.artists)))
            return self._get(conn, canonical_id)

    def get_or_create_from_legacy(self, track, *, provider: Provider | None = None) -> CanonicalTrack:
        """Persist/reuse one exact source; never match metadata or auto-merge.

        An existing source returns stored metadata. Refresh is a separate explicit
        update, so stale provider payloads cannot overwrite corrections silently.
        BEGIN IMMEDIATE makes simultaneous first-time calls converge on one UUID.
        """
        identity = provider_identity_from_legacy(track, provider=provider)
        with connection(self.db_path) as conn:
            canonical_id = self._owner(conn, identity)
            if canonical_id:
                return self._get(conn, canonical_id)
            canonical = canonical_from_legacy_track(track, canonical_id=new_canonical_id(), provider=identity.provider)
            self._insert(conn, canonical)
            return canonical
