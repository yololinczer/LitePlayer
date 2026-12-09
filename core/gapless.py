"""Stable successor identities and serialized queue operations. No traversal here."""
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from itertools import count

_AUTHORITY_IDS = count(1)


class GaplessAuthorityError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FactualSuccessorSnapshot:
    domain: str
    from_queue_entry_id: str
    to_queue_entry_id: str
    queue_revision: int
    traversal_revision: int
    play_next_revision: int
    shuffle_cycle_revision: int
    repeat_mode_revision: int
    shuffle: bool
    repeat: int


@dataclass(frozen=True, slots=True)
class GaplessSuccessorAuthority:
    authority_id: int
    queue: FactualSuccessorSnapshot
    playback_generation: int
    media_timeline_epoch: int
    source_revision: int
    prepared_source_id: int | None = None
    handoff_plan_id: int | None = None
    authority_revision: int = 1

    @classmethod
    def create(cls, queue, active):
        return cls(next(_AUTHORITY_IDS), queue, active.generation,
                   active.media_epoch, active.source_revision)


class TransitionOwner(str, Enum):
    SUCCESSOR = 'GaplessSuccessorCommit'
    COMPLETION = 'OrdinaryCompletion'
    NEXT = 'ExplicitNext'
    PLAY = 'ExplicitPlay'


class LogicalTrackTransitionOwner:
    """A generation can exit once. Monotonic floor also rejects retired facts."""
    def __init__(self):
        self.generation = -1
        self.owner = None
        self.transitions = 0

    def claim(self, generation, owner):
        if generation <= self.generation:
            return False
        self.generation, self.owner = generation, owner
        self.transitions += 1
        return True


def _occurrence_arguments(queue, args, kwargs, parameters):
    """Capture row arguments at request time, including keyword-only callers."""
    entries = {}
    for position, name in parameters:
        value = args[position] if position < len(args) else kwargs.get(name)
        if type(value) is int and 0 <= value < len(queue._items):
            entries[position, name] = queue._items[value].queue_entry_id

    def resolve():
        values, named = list(args), dict(kwargs)
        for (position, name), entry_id in entries.items():
            index = next((i for i, item in enumerate(queue._items)
                          if item.queue_entry_id == entry_id), None)
            if index is None:
                return None
            if position < len(values):
                values[position] = index
            else:
                named[name] = index
        return values, named
    return resolve


def queue_mutation(method):
    """Gate the canonical model, including callers outside the UI.

    Pending operations refer to occurrences, never a durable row index. Relative
    operations (insert-next, clear-upcoming) evaluate against the adopted current.
    Existing synchronous return values are unchanged while no grant is live.
    A gated caller receives a PendingQueueMutation with its eventual result.
    """
    @wraps(method)
    def guarded(queue, *args, **kwargs):
        parameters = {'move': ((0, 'from_index'), (1, 'to_index')),
                      'remove_at': ((0, 'index'),), 'play_at_index': ((0, 'index'),),
                      'mark_failed': ((0, 'index'),)}.get(method.__name__, ())
        resolve = _occurrence_arguments(queue, args, kwargs, parameters)
        def apply():
            arguments = resolve()
            if arguments is None:
                return None
            values, named = arguments
            outer = queue._authority_depth == 0
            if outer:
                queue._authority_revision += 1
            queue._authority_depth += 1
            try:
                return method(queue, *values, **named)
            finally:
                queue._authority_depth -= 1
        gate = getattr(queue, '_successor_gate', None)
        if gate is not None and not queue._authority_depth:
            return gate.mutate(apply)
        return apply()
    return guarded


def product_transition(owner=None, *, terminal=False):
    """Composition-only wiring for existing product command entry points."""
    def decorate(method):
        @wraps(method)
        def guarded(window, *args, **kwargs):
            service = getattr(window, '_gapless', None)
            if service is None:
                return method(window, *args, **kwargs)
            parameters = {'_remove_queue_item': ((0, 'idx'),),
                          '_play_queue_row': ((0, 'index'),),
                          '_queue_row_next': ((0, 'index'),),
                          '_on_queue_play_clicked': ((1, 'index'),)}.get(method.__name__, ())
            resolve = _occurrence_arguments(window._playlist, args, kwargs, parameters)
            def operation():
                arguments = resolve()
                return None if arguments is None else method(window, *arguments[0], **arguments[1])
            if terminal:
                return service.transaction(operation, owner, terminal=True)
            return service.transaction(operation, owner)
        return guarded
    return decorate


def engine_transaction(owner=None, *, terminal=False):
    def decorate(method):
        @wraps(method)
        def guarded(engine, *args, **kwargs):
            transaction = getattr(engine, '_successor_transaction', None)
            operation = lambda: method(engine, *args, **kwargs)
            if transaction is None:
                return operation()
            return transaction(operation, owner, terminal=True) if terminal else transaction(operation, owner)
        return guarded
    return decorate
