"""Additive statements consumed by CanonicalTrackStore's existing schema setup."""
MAPPING_SCHEMA = (
    """CREATE UNIQUE INDEX IF NOT EXISTS provider_identities_relation
       ON provider_identities(provider, entity_type, provider_id, canonical_id)""",
    """CREATE TABLE IF NOT EXISTS canonical_mapping_metadata (
        provider TEXT NOT NULL, entity_type TEXT NOT NULL, provider_id TEXT NOT NULL,
        canonical_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('auto_confirmed','user_confirmed')),
        origin TEXT NOT NULL CHECK(origin IN ('auto','user')),
        matcher_decision TEXT CHECK(matcher_decision IN ('exact','strong','uncertain','reject')),
        matcher_score INTEGER CHECK(matcher_score IS NULL OR
            (typeof(matcher_score)='integer' AND matcher_score BETWEEN 0 AND 100)),
        had_anomaly INTEGER CHECK(had_anomaly IN (0,1)),
        had_contradictions INTEGER CHECK(had_contradictions IN (0,1)),
        override_warning INTEGER NOT NULL CHECK(override_warning IN (0,1)),
        policy_version INTEGER NOT NULL CHECK(typeof(policy_version)='integer' AND policy_version>0),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(provider,entity_type,provider_id),
        FOREIGN KEY(provider,entity_type,provider_id,canonical_id)
            REFERENCES provider_identities(provider,entity_type,provider_id,canonical_id)
            ON DELETE CASCADE ON UPDATE RESTRICT,
        CHECK((status='auto_confirmed' AND origin='auto') OR
              (status='user_confirmed' AND origin='user')),
        CHECK((matcher_decision IS NULL AND matcher_score IS NULL AND
               had_anomaly IS NULL AND had_contradictions IS NULL) OR
              (matcher_decision IS NOT NULL AND matcher_score IS NOT NULL AND
               had_anomaly IS NOT NULL AND had_contradictions IS NOT NULL)),
        CHECK(status!='auto_confirmed' OR
              (matcher_decision IS NOT NULL AND matcher_decision IN ('exact','strong') AND
               had_anomaly=0 AND had_contradictions=0 AND override_warning=0)))""",
    "CREATE INDEX IF NOT EXISTS canonical_mapping_metadata_canonical ON canonical_mapping_metadata(canonical_id)",
    """CREATE TABLE IF NOT EXISTS canonical_mapping_rejections (
        provider TEXT NOT NULL CHECK(length(provider)>0),
        entity_type TEXT NOT NULL CHECK(length(entity_type)>0),
        provider_id TEXT NOT NULL CHECK(length(provider_id)>0),
        canonical_id TEXT NOT NULL REFERENCES canonical_tracks(canonical_id) ON DELETE CASCADE,
        origin TEXT NOT NULL DEFAULT 'user' CHECK(origin='user'),
        status TEXT NOT NULL DEFAULT 'user_rejected' CHECK(status='user_rejected'),
        created_at TEXT NOT NULL,
        PRIMARY KEY(provider,entity_type,provider_id,canonical_id))""",
)
