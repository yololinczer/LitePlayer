from core.cache import StreamCache, StreamInfo


def __getattr__(name):
    # Keep legacy exports without pulling Qt into pure domain-model imports.
    if name in {"AudioEngine", "STATE_PLAYING", "STATE_PAUSED", "STATE_STOPPED"}:
        from core import player
        value = getattr(player, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "StreamCache",
    "StreamInfo",
    "AudioEngine",
    "STATE_PLAYING",
    "STATE_PAUSED",
    "STATE_STOPPED",
]
