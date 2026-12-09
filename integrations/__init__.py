"""Integration modules for external services."""

from integrations.discord_rpc import DiscordRPC
from integrations.global_hotkeys import GlobalHotkeys
from integrations.lyrics_manager import LyricsManager
from integrations.playlist_manager import PlaylistManager

__all__ = ["DiscordRPC", "GlobalHotkeys", "LyricsManager", "PlaylistManager"]
