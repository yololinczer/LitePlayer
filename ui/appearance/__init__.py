"""Inert production appearance foundation; no styling, settings or demo imports."""

from .manager import ThemeManager
from .state import AppearanceState, Pigment, ThemeMode, BackgroundMode, BackgroundScaling
from .tokens import ResolvedTheme, resolve_theme

__all__ = [
    "BackgroundMode", "BackgroundScaling", "AppearanceState", "Pigment", "ResolvedTheme", "ThemeManager", "ThemeMode",
    "resolve_theme",
]
