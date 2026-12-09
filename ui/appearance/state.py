"""Immutable, in-memory appearance choices; no settings or widget dependencies."""

from dataclasses import dataclass
from enum import Enum


class ThemeMode(str, Enum):
    DARK = "dark"
    LIGHT = "light"


class Pigment(str, Enum):
    NEUTRAL = "neutral"
    MOSS = "moss"
    TERRACOTTA = "terracotta"
    DUSTY_BLUE = "dusty_blue"
    OCHRE = "ochre"


class BackgroundMode(str, Enum):
    DEFAULT = "default"
    IMPORTED = "imported"
    CUSTOM = "custom"


class BackgroundScaling(str, Enum):
    FILL = "fill"
    FIT = "fit"


@dataclass(frozen=True, slots=True)
class AppearanceState:
    mode: ThemeMode = ThemeMode.DARK
    pigment: Pigment = Pigment.NEUTRAL
    animations_enabled: bool = True
    background_mode: BackgroundMode = BackgroundMode.DEFAULT
    background_intensity: int = 50
    contrast_protection: bool = True
    background_scaling: BackgroundScaling = BackgroundScaling.FILL

    def __post_init__(self) -> None:
        if not isinstance(self.mode, ThemeMode):
            raise TypeError("mode must be a ThemeMode")
        if type(self.animations_enabled) is not bool:
            raise TypeError("animations_enabled must be bool")
        if not isinstance(self.pigment, Pigment):
            raise TypeError("pigment must be a Pigment")
        if not isinstance(self.background_mode, BackgroundMode):
            raise TypeError("background_mode must be BackgroundMode")
        if not isinstance(self.background_scaling, BackgroundScaling):
            raise TypeError("background_scaling must be BackgroundScaling")
        if type(self.background_intensity) is not int or not 0 <= self.background_intensity <= 100:
            raise ValueError("background_intensity must be an integer in [0, 100]")
        if type(self.contrast_protection) is not bool:
            raise TypeError("contrast_protection must be bool")
