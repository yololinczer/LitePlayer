"""Immutable comparison authorization; no provider discovery or transport data."""
from dataclasses import asdict, dataclass
import hashlib
import json

from core.canonical_tracks import ProviderIdentity

MATCH_PIPELINE_REVISION = "normalization-1/version-1/variants-1/matcher-2"


def metadata_fingerprint(track):
    # Attaching another identity must not invalidate an idempotent attachment.
    fields = {name: getattr(track, name) for name in
              ("canonical_id", "title", "artists", "album", "duration_ms", "isrc")}
    fields["variants"] = asdict(track.variant_evidence)
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class MatchAuthority:
    source: ProviderIdentity
    target_canonical_id: str
    source_revision: int
    source_fingerprint: str
    target_revision: int
    target_fingerprint: str
    pipeline_revision: str = MATCH_PIPELINE_REVISION


class MatchAuthorityError(ValueError):
    """Missing, wrong-pair or obsolete automatic mapping authority."""
