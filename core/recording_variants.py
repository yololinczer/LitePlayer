"""Recording facts, separate from heuristic title/version classification."""
from dataclasses import dataclass
from enum import Enum


class VariantTruth(str, Enum):
    UNKNOWN = "unknown"
    KNOWN_TRUE = "known_true"
    KNOWN_FALSE = "known_false"


class VariantProvenance(str, Enum):
    UNKNOWN = "unknown"
    PROVIDER_DECLARED = "provider_declared"
    USER_CONFIRMED = "user_confirmed"


@dataclass(frozen=True, slots=True)
class RecordingVariantEvidence:
    explicit: VariantTruth = VariantTruth.UNKNOWN
    provenance: VariantProvenance = VariantProvenance.UNKNOWN
    provider: str = ""
    provider_id: str = ""

    def __post_init__(self):
        object.__setattr__(self, "explicit", VariantTruth(self.explicit))
        object.__setattr__(self, "provenance", VariantProvenance(self.provenance))
        if not isinstance(self.provider, str) or not isinstance(self.provider_id, str):
            raise TypeError("Variant origin must be immutable text")
        if self.explicit != VariantTruth.UNKNOWN:
            if self.provenance == VariantProvenance.UNKNOWN:
                raise ValueError("Known recording fact requires provenance")
            if self.provenance == VariantProvenance.PROVIDER_DECLARED and not (self.provider and self.provider_id):
                raise ValueError("Provider fact requires its exact source")

    @classmethod
    def from_provider(cls, value, provider, provider_id):
        # Missing, null, malformed and truthy strings are not clean/explicit facts.
        if type(value) is not bool:
            return cls()
        return cls(VariantTruth.KNOWN_TRUE if value else VariantTruth.KNOWN_FALSE,
                   VariantProvenance.PROVIDER_DECLARED, str(provider), str(provider_id))
