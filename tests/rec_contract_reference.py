"""Test-only REC-CONTRACTS-0 certification oracle.

This deliberately small, stdlib-only model exercises contract consequences. It is
not a shipped event store, resolver, feature service, or recommendation engine.
Passing these tests does not certify an application integration. Integers below
are UTC instants in one test clock; real wire timestamp validation lives elsewhere.
"""

import json
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5


class ConflictError(ValueError):
    """An immutable fact or user constraint would be contradicted."""


Conflict = ConflictError


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def stable_id(kind, value):
    return str(uuid5(NAMESPACE_URL, kind + ":" + canonical(value)))


class Observations:
    """Idempotency excludes transport batch/arrival data, never source semantics."""

    def __init__(self, knowledge_clock=None):
        self.rows = {}
        self.keys = {}
        self.payloads = {}
        self.knowledge_clock = knowledge_clock
        self.receipt_sequence = 0

    def import_record(self, record, *, known_at, batch_id=None, payload=None):
        record = deepcopy(record)
        if not record.get("source_account_id"):
            raise ValueError("source account namespace is required for import idempotency")
        encoded = canonical(record)
        occurrence_key = (
            ("source_event", record["source_event_id"])
            if record.get("source_event_id")
            else ("source_row", record["source_row_key"])
            if record.get("source_row_key")
            else ("content_hash", sha256(encoded.encode()).hexdigest())
        )
        key = (
            record["subject"],
            record["source"],
            record["source_account_id"],
            occurrence_key,
        )
        if key in self.keys:
            old_id = self.keys[key]
            if self.rows[old_id]["canonical"] != encoded:
                raise Conflict("source id/content hash collision; preserve and investigate")
            if not record.get("source_event_id") and not record.get("source_row_key"):
                # Byte identity without an occurrence key cannot distinguish a
                # reimport from two genuinely identical coarse provider rows.
                self.rows[old_id]["occurrence_ambiguity"] = True
                if "ambiguity_known_at" not in self.rows[old_id]:
                    self.receipt_sequence = (
                        self.knowledge_clock.next_receipt()
                        if self.knowledge_clock
                        else self.receipt_sequence + 1
                    )
                    self.rows[old_id]["ambiguity_known_at"] = known_at
                    self.rows[old_id]["ambiguity_receipt_sequence"] = self.receipt_sequence
            return old_id
        observation_id = stable_id("observation", key)
        self.receipt_sequence = (
            self.knowledge_clock.next_receipt()
            if self.knowledge_clock
            else self.receipt_sequence + 1
        )
        self.keys[key] = observation_id
        self.rows[observation_id] = {
            "fact": record,
            "canonical": encoded,
            "known_at": known_at,
            "batch_id": batch_id,
            "occurrence_ambiguity": False,
            "receipt_sequence": self.receipt_sequence,
        }
        if payload is not None:
            self.payloads[observation_id] = deepcopy(payload)
        return observation_id

    def purge_provider_payload(self, provider):
        for oid, row in self.rows.items():
            if row["fact"]["source"] == provider:
                self.payloads.pop(oid, None)

    def erase_subject(self, subject):
        removed = {oid for oid, row in self.rows.items() if row["fact"]["subject"] == subject}
        for oid in removed:
            del self.rows[oid]
            self.payloads.pop(oid, None)
        self.keys = {key: oid for key, oid in self.keys.items() if oid not in removed}
        return removed


def interval(fact):
    """Normalize only explicitly documented start/end semantics with duration."""
    if fact.get("clock_confidence") != "trusted" or fact.get("duration") is None:
        return None
    if fact["timestamp_semantics"] in {"play_started_at", "provider_reported_start"}:
        return fact["time"], fact["time"] + fact["duration"]
    if fact["timestamp_semantics"] in {"play_ended_at", "provider_reported_end"}:
        return fact["time"] - fact["duration"], fact["time"]
    return None


def derive_listens(
    observations,
    *,
    as_of,
    knowledge_revision,
    builder_version="oracle-dedup-1",
    knowledge_cutoff=None,
):
    """Require explicit origin linkage or exact cross-source trusted intervals.

    Mere overlap, fuzzy identity, unknown timestamp meaning and low confidence
    never justify a merge here. Exact matching is intentionally conservative;
    future builders may version stronger evidence without changing observations.
    """
    groups = []
    cutoff = as_of if knowledge_cutoff is None else knowledge_cutoff
    if not isinstance(knowledge_revision, int) or cutoff > as_of:
        raise ValueError("recorded knowledge revision and cutoff <= as_of are required")

    def ambiguous(oid):
        row = observations.rows[oid]
        return (
            row["occurrence_ambiguity"]
            and row["ambiguity_known_at"] <= cutoff
            and row["ambiguity_receipt_sequence"] <= knowledge_revision
        )

    def compatible(left, right):
        if left["subject"] != right["subject"] or left["representation"] != right["representation"]:
            return False
        if left.get("kind", "play") != "play" or right.get("kind", "play") != "play":
            return False
        a, b = left.get("origin_play_id"), right.get("origin_play_id")
        if a and b:
            if (
                left.get("origin_trusted") is True
                and right.get("origin_trusted") is True
                and left.get("origin_namespace")
                and left.get("origin_namespace") == right.get("origin_namespace")
            ):
                return a == b
            # Untrusted imported tags cannot force a match, or bridge unrelated
            # native occurrences, even when their provider clocks happen to agree.
            return False
        # Two independently identified native occurrences are positive replay
        # evidence even if a wall clock repeats or drifts.
        if left["source"] == right["source"]:
            return False
        return interval(left) is not None and interval(left) == interval(right)

    for oid, row in sorted(observations.rows.items()):
        if row["known_at"] > cutoff or row["fact"].get("kind", "play") != "play":
            continue
        if knowledge_revision is not None and row["receipt_sequence"] > knowledge_revision:
            continue
        fact = row["fact"]
        for group in groups:
            # Complete-link avoids a weak bridge merging two real occurrences.
            if all(compatible(fact, observations.rows[other]["fact"]) for other in group):
                group.append(oid)
                break
        else:
            groups.append([oid])
    return tuple(
        {
            "listen_id": stable_id(builder_version, sorted(group)),
            "builder_version": builder_version,
            "observation_ids": tuple(sorted(group)),
            "occurrence_count": None if any(ambiguous(o) for o in group) else 1,
            "confidence": "ambiguous_occurrence_count"
            if any(ambiguous(o) for o in group)
            else "linked"
            if all(observations.rows[o]["fact"].get("origin_play_id") for o in group)
            else "conservative",
        }
        for group in groups
    )


@dataclass(frozen=True)
class Revision:
    known_at: int
    resolver_version: str
    mapping_version: str
    mapping: tuple
    redirects: tuple
    receipt_sequence: int
    scope: str
    subject: str | None
    effective_at: int


@dataclass(frozen=True)
class Assertion:
    assertion_id: str
    subject: str
    left: str
    right: str
    relation: str
    known_at: int
    receipt_sequence: int


class Identity:
    """Snapshot revisions retain representation anchors through merge/split."""

    def __init__(self):
        self.revisions = []
        self.assertions = []
        self.retractions = []
        self.receipt_sequence = 0

    def next_receipt(self):
        self.receipt_sequence += 1
        return self.receipt_sequence

    def assert_different(self, subject, left, right, *, known_at):
        return self.assert_relation(subject, left, right, "different_recording", known_at=known_at)

    def active_assertions(self, *, as_of=None, knowledge_revision=None):
        def visible(item):
            return (as_of is None or item.known_at <= as_of) and (
                knowledge_revision is None or item.receipt_sequence <= knowledge_revision
            )

        retracted = {
            item["assertion_id"]
            for item in self.retractions
            if (as_of is None or item["known_at"] <= as_of)
            and (knowledge_revision is None or item["receipt_sequence"] <= knowledge_revision)
        }
        return [
            item for item in self.assertions if visible(item) and item.assertion_id not in retracted
        ]

    @staticmethod
    def components(assertions, existing_pairs=()):
        graph = {}
        for left, right in existing_pairs:
            graph.setdefault(left, set()).add(right)
            graph.setdefault(right, set()).add(left)
        for item in assertions:
            if item.relation == "same_recording":
                graph.setdefault(item.left, set()).add(item.right)
                graph.setdefault(item.right, set()).add(item.left)

        def group(anchor):
            seen, pending = {anchor}, [anchor]
            while pending:
                for other in graph.get(pending.pop(), set()) - seen:
                    seen.add(other)
                    pending.append(other)
            return seen

        return group

    def assert_relation(self, subject, left, right, relation, *, known_at):
        if relation not in {"same_recording", "different_recording"}:
            raise ValueError("unsupported assertion relation")
        item = Assertion(
            stable_id("assertion", [subject, left, right, relation, self.receipt_sequence + 1]),
            subject,
            left,
            right,
            relation,
            known_at,
            self.receipt_sequence + 1,
        )
        active = [
            assertion for assertion in self.active_assertions() if assertion.subject == subject
        ] + [item]
        group = self.components(active)
        if any(
            assertion.relation == "different_recording" and assertion.right in group(assertion.left)
            for assertion in active
        ):
            raise Conflict("same/different user assertions contradict transitively")
        self.next_receipt()
        self.assertions.append(item)
        return item.assertion_id

    def retract_assertion(self, assertion_id, *, subject, known_at):
        if not any(
            item.assertion_id == assertion_id and item.subject == subject
            for item in self.active_assertions()
        ):
            raise Conflict("retraction must target an active assertion owned by this subject")
        self.retractions.append(
            {
                "assertion_id": assertion_id,
                "subject": subject,
                "known_at": known_at,
                "receipt_sequence": self.next_receipt(),
            }
        )

    def publish(
        self,
        mapping,
        *,
        known_at,
        version,
        redirects=None,
        scope="personal",
        subject=None,
        effective_at=None,
    ):
        if scope not in {"personal", "catalog"}:
            raise ValueError("identity revision must declare personal/catalog ownership")
        redirects = redirects or {}
        if any(revision.mapping_version == version for revision in self.revisions):
            raise Conflict("mapping version is immutable and unique")
        for origin in redirects:
            visited, current = set(), origin
            while current in redirects:
                if current in visited:
                    raise Conflict("redirect cycle")
                visited.add(current)
                current = redirects[current]

        def target(entity):
            while entity in redirects:
                entity = redirects[entity]
            return entity

        for assertion in self.active_assertions():
            if subject is None or assertion.subject == subject:
                left, right = (
                    target(mapping.get(assertion.left)),
                    target(mapping.get(assertion.right)),
                )
                if (
                    assertion.relation == "different_recording"
                    and left is not None
                    and left == right
                ):
                    raise Conflict("user different_recording assertion overrides resolver")
        self.revisions.append(
            Revision(
                known_at,
                "oracle-resolver-1",
                version,
                tuple(sorted(mapping.items())),
                tuple(sorted(redirects.items())),
                self.next_receipt(),
                scope,
                subject,
                known_at if effective_at is None else effective_at,
            )
        )

    def revision(self, as_of, mode, knowledge_revision, knowledge_cutoff=None, subject=None):
        if mode not in {"identity_as_known_at_T", "latest_identity_applied_to_past"}:
            raise ValueError("explicit identity mode required")
        cutoff = as_of if knowledge_cutoff is None else knowledge_cutoff
        revisions = (
            self.revisions
            if mode == "latest_identity_applied_to_past"
            else [
                revision
                for revision in self.revisions
                if revision.known_at <= cutoff
                and revision.effective_at <= as_of
                and revision.receipt_sequence <= knowledge_revision
            ]
        )
        revisions = [
            revision
            for revision in revisions
            if revision.scope == "catalog"
            or revision.subject is None
            or revision.subject == subject
        ]
        return revisions[-1] if revisions else None

    def resolve(
        self,
        representation,
        *,
        as_of,
        mode,
        knowledge_revision,
        subject=None,
        knowledge_cutoff=None,
    ):
        cutoff = as_of if knowledge_cutoff is None else knowledge_cutoff
        revision = self.revision(as_of, mode, knowledge_revision, cutoff, subject)
        if revision is None:
            return None
        entity = dict(revision.mapping).get(representation)
        redirects = dict(revision.redirects)
        while entity in redirects:
            entity = redirects[entity]
        active = self.active_assertions(
            as_of=None if mode == "latest_identity_applied_to_past" else cutoff,
            knowledge_revision=None
            if mode == "latest_identity_applied_to_past"
            else knowledge_revision,
        )
        if subject is not None:
            active = [assertion for assertion in active if assertion.subject == subject]
        mapping = dict(revision.mapping)

        def target(anchor):
            value = mapping.get(anchor)
            while value in redirects:
                value = redirects[value]
            return value

        by_entity = {}
        for anchor in mapping:
            if target(anchor) is not None:
                by_entity.setdefault(target(anchor), []).append(anchor)
        existing_pairs = [
            (anchors[0], anchor) for anchors in by_entity.values() for anchor in anchors[1:]
        ]
        group = self.components(active, existing_pairs)
        anchors = group(representation)
        for assertion in active:
            if (
                assertion.relation == "different_recording"
                and (assertion.left in anchors or assertion.right in anchors)
                and assertion.right in group(assertion.left)
            ):
                return None  # user disallows old merge; wait for a supported split
        candidates = [target(anchor) for anchor in anchors if target(anchor) is not None]
        if candidates:
            entity = min(candidates)
        return entity

    def erase_subject(self, subject):
        # Unscoped local identity snapshots are personal by default. Shared
        # catalog snapshots survive only by explicit declaration at publication.
        self.revisions = [
            revision
            for revision in self.revisions
            if revision.scope == "catalog" or revision.subject not in {None, subject}
        ]
        self.assertions = [
            assertion for assertion in self.assertions if assertion.subject != subject
        ]
        self.retractions = [item for item in self.retractions if item["subject"] != subject]


class History:
    """One feature path for replay and present-time calls; not production code."""

    def __init__(self, identity, observations=None):
        self.identity = identity
        self.observations = observations
        self.facts = {}
        self.exclusions = []
        self.current_denied_providers = set()

    @property
    def receipt_sequence(self):
        return self.identity.receipt_sequence

    def append(
        self,
        fact_id,
        *,
        subject,
        representation,
        kind,
        occurred_at,
        known_at,
        provider="native",
        scope="NORMAL",
        playlist=None,
        parent_revisions=None,
        occurrence_id=None,
        position=None,
        resolved_entries=None,
    ):
        if fact_id in self.facts:
            raise Conflict("immutable fact id reused")
        if kind not in {
            "play",
            "like",
            "unlike",
            "playlist_add",
            "playlist_remove",
            "playlist_move",
            "playlist_create",
            "playlist_delete",
            "playlist_resolve",
        }:
            raise ValueError("unsupported fact kind")
        if parent_revisions is None:
            # Local operations causally follow all currently observed heads.
            # Offline/imported branches supply their real parent IDs explicitly.
            family = "like" if kind in {"like", "unlike"} else "playlist"
            related = {
                fid
                for fid, fact in self.facts.items()
                if fact["subject"] == subject
                and (family == "playlist" or fact["representation"] == representation)
                and fact["playlist"] == playlist
                and fact["kind"] != "play"
                and ("like" if fact["kind"] in {"like", "unlike"} else "playlist") == family
            }
            ancestors = {
                parent for fid in related for parent in self.facts[fid]["parent_revisions"]
            }
            parent_revisions = related - ancestors
        self.facts[fact_id] = {
            "subject": subject,
            "representation": representation,
            "kind": kind,
            "occurred_at": occurred_at,
            "known_at": known_at,
            "provider": provider,
            "scope": scope,
            "playlist": playlist,
            "receipt_sequence": self.identity.next_receipt(),
            "parent_revisions": tuple(parent_revisions),
            "occurrence_id": occurrence_id or representation,
            "position": position,
            "resolved_entries": deepcopy(resolved_entries),
        }

    def exclude_range(self, subject, start, end):
        if start >= end:
            raise ValueError("exclusion ranges are half-open [start, end)")
        self.exclusions.append((subject, start, end))

    def features(
        self, entity, *, subject, as_of, identity_mode, knowledge_revision, knowledge_cutoff=None
    ):
        if not isinstance(knowledge_revision, int) or knowledge_revision < 0:
            raise ValueError("recorded replica knowledge high-water mark is required")
        cutoff = as_of if knowledge_cutoff is None else knowledge_cutoff
        if cutoff > as_of:
            raise ValueError("knowledge_cutoff must not exceed as_of")
        # Historical knowledge and event time constrain every kind, including
        # likes and playlist removals. Current permissions always constrain replay.
        facts = [
            (fid, fact)
            for fid, fact in self.facts.items()
            if fact["subject"] == subject
            and fact["known_at"] <= cutoff
            and fact["receipt_sequence"] <= knowledge_revision
            and fact["occurred_at"] is not None
            and fact["occurred_at"] <= as_of
            and fact["scope"] == "NORMAL"
            and fact["provider"] not in self.current_denied_providers
            and not any(
                owner == subject and start <= fact["occurred_at"] < end
                for owner, start, end in self.exclusions
            )
        ]
        # Playlist causality is evaluated before projecting onto one entity.
        # Independent sibling states never imply that their entries coexisted.
        visible = dict(facts)
        plays = 0
        likes = {}
        playlist_groups = {}
        supporting = []

        def matches(fact):
            return (
                self.identity.resolve(
                    fact["representation"],
                    as_of=as_of,
                    mode=identity_mode,
                    knowledge_revision=knowledge_revision,
                    subject=subject,
                    knowledge_cutoff=cutoff,
                )
                == entity
            )

        for fid, fact in facts:
            if fact["kind"].startswith("playlist_"):
                playlist_groups.setdefault(fact["playlist"], []).append(fid)
            elif matches(fact):
                supporting.append(fid)
                if fact["kind"] == "play":
                    plays += 1
                else:
                    likes.setdefault(fact["representation"], []).append(fid)

        def ancestor(left, right, visited=None):
            visited = set() if visited is None else visited
            if right in visited or right not in visible:
                return False
            visited.add(right)
            parents = visible[right]["parent_revisions"]
            return left in parents or any(ancestor(left, parent, visited) for parent in parents)

        def heads(ids):
            return [
                fid
                for fid in ids
                if not any(fid != other and ancestor(fid, other) for other in ids)
            ]

        liked = False
        uncertain_mutations = 0
        for ids in likes.values():
            values = {visible[fid]["kind"] == "like" for fid in heads(ids)}
            if len(values) == 1:
                liked |= values.pop()
            else:
                uncertain_mutations += 1

        playlist_occurrences = []
        for playlist, ids in playlist_groups.items():
            playlist_heads = heads(ids)

            def complete(fid, visiting=None, expected_playlist=playlist):
                visiting = set() if visiting is None else visiting
                if (
                    fid in visiting
                    or fid not in visible
                    or visible[fid]["playlist"] != expected_playlist
                ):
                    return False
                return all(
                    complete(parent, visiting | {fid})
                    for parent in visible[fid]["parent_revisions"]
                )

            def fold(fid):
                fact = visible[fid]
                parents = fact["parent_revisions"]
                kind = fact["kind"]
                if kind == "playlist_resolve":
                    entries = fact["resolved_entries"]
                    if len(parents) < 2 or entries is None:
                        return None
                    if len({entry[0] for entry in entries}) != len(entries):
                        return None
                    return True, {entry[0]: (entry[1], entry[2]) for entry in entries}
                if len(parents) > 1:
                    return None  # multiple branches require an explicit full snapshot
                previous = fold(parents[0]) if parents else (True, {})
                if previous is None:
                    return None
                exists, entries = previous[0], dict(previous[1])
                occurrence = fact["occurrence_id"]
                if kind == "playlist_create":
                    return True, {}
                if kind == "playlist_delete":
                    return False, {}
                if not exists:
                    return None
                if kind == "playlist_add":
                    if occurrence in entries:
                        return None
                    entries[occurrence] = (fact["representation"], fact["position"])
                elif kind == "playlist_remove":
                    entries.pop(occurrence, None)
                elif kind == "playlist_move":
                    if occurrence not in entries:
                        return None  # a move can never resurrect a removed occurrence
                    entries[occurrence] = (entries[occurrence][0], fact["position"])
                return exists, entries

            state = None
            if len(playlist_heads) == 1 and complete(playlist_heads[0]):
                state = fold(playlist_heads[0])
            if state is None:
                uncertain_mutations += 1
                continue
            supporting.extend(ids)
            if state[0]:
                for occurrence, (representation, position) in state[1].items():
                    if matches({"representation": representation}):
                        playlist_occurrences.append((playlist, occurrence, position))
        observation_support = []
        uncertain_listens = 0
        if self.observations is not None:
            if self.observations.knowledge_clock is not self.identity:
                raise ValueError("features and observations must share the replica receipt clock")
            for listen in derive_listens(
                self.observations,
                as_of=as_of,
                knowledge_revision=knowledge_revision,
                knowledge_cutoff=cutoff,
            ):
                allowed = []
                # A provider echo cannot reintroduce a private/guest occurrence.
                # Scope and retrospective exclusions constrain the underlying
                # occurrence, even if another source omitted that information.
                occurrence_excluded = False
                for oid in listen["observation_ids"]:
                    observed = self.observations.rows[oid]["fact"]
                    observed_range = interval(observed)
                    if observed["subject"] == subject and (
                        observed.get("scope", "NORMAL") != "NORMAL"
                        or (
                            observed_range is not None
                            and any(
                                owner == subject and start <= observed_range[0] < end
                                for owner, start, end in self.exclusions
                            )
                        )
                    ):
                        occurrence_excluded = True
                if occurrence_excluded:
                    continue
                for oid in listen["observation_ids"]:
                    fact = self.observations.rows[oid]["fact"]
                    time_range = interval(fact)
                    if (
                        fact["subject"] == subject
                        and time_range is not None
                        and time_range[0] <= as_of
                        and fact.get("scope", "NORMAL") == "NORMAL"
                        and fact["source"] not in self.current_denied_providers
                        and not any(
                            owner == subject and start <= time_range[0] < end
                            for owner, start, end in self.exclusions
                        )
                        and self.identity.resolve(
                            fact["representation"],
                            as_of=as_of,
                            mode=identity_mode,
                            knowledge_revision=knowledge_revision,
                            subject=subject,
                            knowledge_cutoff=cutoff,
                        )
                        == entity
                    ):
                        allowed.append(oid)
                if allowed:
                    observation_support.extend(allowed)
                    if listen["occurrence_count"] is None:
                        uncertain_listens += 1
                    else:
                        plays += 1
        revision = self.identity.revision(as_of, identity_mode, knowledge_revision, cutoff, subject)
        return {
            "plays": plays,
            "liked": liked,
            "playlists": tuple(sorted({entry[0] for entry in playlist_occurrences})),
            "playlist_occurrences": tuple(sorted(playlist_occurrences)),
            "uncertain_mutations": uncertain_mutations,
            "uncertain_listens": uncertain_listens,
            "supporting_fact_ids": tuple(sorted(supporting + observation_support)),
            "identity_mapping_version": revision.mapping_version if revision else None,
            "feature_builder_version": "oracle-features-1",
        }


class Privacy:
    """Transitive lineage oracle; model quarantine never claims machine unlearning."""

    def __init__(self, observations, history):
        self.observations = observations
        self.history = history
        self.artifacts = {}

    def derive(self, artifact_id, *, parents, provider_policies, kind="feature", value=None):
        if artifact_id in self.artifacts:
            raise Conflict("artifact identity is immutable")
        self.artifacts[artifact_id] = {
            "parents": set(parents),
            "provider_policies": deepcopy(provider_policies),
            "kind": kind,
            "status": "active",
            "value": deepcopy(value),
            "versions": {
                "feature": "oracle-features-1",
                "resolver": "oracle-resolver-1",
                "outcome": "oracle-outcome-1",
            },
            "training_timestamp": 100 if kind == "model" else None,
        }

    def affected(self, raw_ids=(), provider=None):
        changed = set(raw_ids)
        if provider is not None:
            changed.update(
                oid
                for oid, row in self.observations.rows.items()
                if row["fact"]["source"] == provider
            )
            changed.update(
                fid for fid, fact in self.history.facts.items() if fact["provider"] == provider
            )
        while True:
            added = {
                aid
                for aid, artifact in self.artifacts.items()
                if artifact["parents"] & changed or provider in artifact["provider_policies"]
            }
            if added <= changed:
                return changed & self.artifacts.keys()
            changed |= added

    def purge_provider(self, provider, *, envelope_may_persist=False, persistence_basis=None):
        if envelope_may_persist and not persistence_basis:
            raise ValueError("explicit reviewed persistence basis is required to retain envelopes")
        affected = self.affected(provider=provider)
        self.observations.purge_provider_payload(provider)
        self.history.current_denied_providers.add(provider)
        for aid in affected:
            artifact = self.artifacts[aid]
            artifact["status"] = "quarantined" if artifact["kind"] == "model" else "invalid"
            artifact["value"] = None
        if not envelope_may_persist:
            removed = {
                oid
                for oid, row in self.observations.rows.items()
                if row["fact"]["source"] == provider
            }
            self.observations.rows = {
                oid: row for oid, row in self.observations.rows.items() if oid not in removed
            }
            self.observations.keys = {
                key: oid for key, oid in self.observations.keys.items() if oid not in removed
            }
            self.history.facts = {
                fid: fact
                for fid, fact in self.history.facts.items()
                if fact["provider"] != provider
            }
        return affected

    def erase_subject(self, subject):
        observation_ids = {
            oid for oid, row in self.observations.rows.items() if row["fact"]["subject"] == subject
        }
        fact_ids = {fid for fid, fact in self.history.facts.items() if fact["subject"] == subject}
        identity_ids = {
            revision.mapping_version
            for revision in self.history.identity.revisions
            if revision.scope == "personal" and revision.subject in {None, subject}
        }
        assertion_ids = {
            assertion.assertion_id
            for assertion in self.history.identity.assertions
            if assertion.subject == subject
        }
        affected = self.affected(raw_ids=observation_ids | fact_ids | identity_ids | assertion_ids)
        self.observations.erase_subject(subject)
        self.history.facts = {
            fid: fact for fid, fact in self.history.facts.items() if fid not in fact_ids
        }
        self.history.exclusions = [item for item in self.history.exclusions if item[0] != subject]
        self.history.identity.erase_subject(subject)
        for aid in affected:
            artifact = self.artifacts[aid]
            if artifact["kind"] == "model":
                # No per-person event identifiers remain in the quarantine marker.
                self.artifacts[aid] = {
                    "kind": "model",
                    "status": "quarantined",
                    "parents": set(),
                    "provider_policies": {},
                    "value": None,
                }
            else:
                del self.artifacts[aid]
        return affected
