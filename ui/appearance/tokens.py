"""Pure semantic color resolution. Geometry and typography are separate contracts."""

from dataclasses import dataclass, replace
from types import MappingProxyType

from .state import AppearanceState, Pigment, ThemeMode


@dataclass(frozen=True, slots=True)
class ResolvedTheme:
    bg_deep: str
    bg_base: str
    bg_canvas: str
    bg_surface: str
    bg_elevated: str
    text_primary: str
    text_secondary: str
    text_muted: str
    ink_primary: str
    ink_secondary: str
    ink_faint: str
    pigment_primary: str
    pigment_soft: str
    pigment_deep: str
    selected_fill: str
    selected_edge: str
    hover_fill: str
    focus_ink: str
    divider: str
    player_surface: str
    queue_surface: str
    button_surface: str
    button_active: str
    progress_accent: str
    favorite_active: str
    playing_marker: str
    error_text: str
    warning_text: str
    disabled_text: str


_DARK = ResolvedTheme(
    bg_deep="#0D0C0B", bg_base="#12110F", bg_canvas="#181614",
    bg_surface="#211F1C", bg_elevated="#2A2723",
    text_primary="#F4EFE5", text_secondary="#C9C0B3", text_muted="#ADA397",
    ink_primary="#FFF8EA", ink_secondary="#D8CDBD", ink_faint="#70685F",
    pigment_primary="#D8CDBD", pigment_soft="#D8CDBD", pigment_deep="#D8CDBD",
    selected_fill="#393530", selected_edge="#D8CDBD", hover_fill="#211F1C",
    focus_ink="#FFF8EA", divider="#82786B",
    player_surface="#211F1C", queue_surface="#211F1C",
    button_surface="#211F1C", button_active="#393530",
    progress_accent="#D8CDBD", favorite_active="#D8CDBD", playing_marker="#D8CDBD",
    error_text="#F2A19A", warning_text="#E2BE78", disabled_text="#ADA397",
)
_LIGHT = ResolvedTheme(
    bg_deep="#DED6CA", bg_base="#E9E2D7", bg_canvas="#F3EEE6",
    bg_surface="#E5DDD1", bg_elevated="#D8CFC2",
    text_primary="#191613", text_secondary="#4F4841", text_muted="#534B43",
    ink_primary="#171411", ink_secondary="#4A433D", ink_faint="#938679",
    pigment_primary="#4A433D", pigment_soft="#4A433D", pigment_deep="#4A433D",
    selected_fill="#C9BEAE", selected_edge="#4A433D", hover_fill="#E5DDD1",
    focus_ink="#171411", divider="#837667",
    player_surface="#E5DDD1", queue_surface="#E5DDD1",
    button_surface="#E5DDD1", button_active="#C9BEAE",
    progress_accent="#4A433D", favorite_active="#4A433D", playing_marker="#4A433D",
    error_text="#8B2C26", warning_text="#735113", disabled_text="#534B43",
)

# Central dark/light pigment variants. Soft/deep are decorative, not text colors.
# Tuples and a read-only mapping avoid shared mutable palette state.
_PIGMENTS = MappingProxyType({
    Pigment.MOSS: (("#8D9A67", "#68734F", "#3F4730"),
                   ("#59643F", "#68734F", "#3F4730")),
    Pigment.TERRACOTTA: (("#B77761", "#8F5848", "#55352C"),
                         ("#885440", "#8F5848", "#55352C")),
    Pigment.DUSTY_BLUE: (("#7790A8", "#5D7184", "#374552"),
                         ("#4E6579", "#5D7184", "#374552")),
    Pigment.OCHRE: (("#B78C56", "#8C693E", "#574128"),
                    ("#775A32", "#8C693E", "#574128")),
})


def resolve_theme(state: AppearanceState) -> ResolvedTheme:
    """Resolve only color tokens; never create Qt objects or apply a theme."""
    if not isinstance(state, AppearanceState):
        raise TypeError("state must be an AppearanceState")
    base = _DARK if state.mode is ThemeMode.DARK else _LIGHT
    if state.pigment is Pigment.NEUTRAL:
        return base
    primary, soft, deep = _PIGMENTS[state.pigment][0 if state.mode is ThemeMode.DARK else 1]
    return replace(
        base, pigment_primary=primary, pigment_soft=soft, pigment_deep=deep,
        selected_edge=primary, progress_accent=primary,
        favorite_active=primary, playing_marker=primary,
    )
