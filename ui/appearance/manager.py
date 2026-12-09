"""GUI-thread appearance owner; consumers render, the Settings controller saves."""

from dataclasses import replace

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from .state import AppearanceState, Pigment, ThemeMode
from .tokens import ResolvedTheme, resolve_theme


class ThemeManager(QObject):
    """Commit final state/tokens before notifications, with no persistence or IO.

    Mode change emits themeChanged(ResolvedTheme). Pigment change emits
    pigmentChanged(Pigment), then themeChanged(ResolvedTheme), exactly once each.
    Both notifications observe the committed final state, including batch changes.
    Consumers should render from themeChanged rather than subscribing twice.
    Animation-only changes emit animationSettingsChanged without resolving tokens
    or refreshing visual consumers. This is a preference, not a transition engine.
    Mutations must occur on this QObject's owning (GUI) thread.
    """

    backgroundChanged = pyqtSignal()
    themeChanged = pyqtSignal(object)
    pigmentChanged = pyqtSignal(object)
    animationSettingsChanged = pyqtSignal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._state = AppearanceState()
        self._theme = resolve_theme(self._state)

    @property
    def state(self) -> AppearanceState:
        return self._state

    @property
    def theme(self) -> ResolvedTheme:
        return self._theme

    def set_mode(self, mode: ThemeMode) -> None:
        if not isinstance(mode, ThemeMode):
            raise TypeError("mode must be a ThemeMode")
        self.set_state(replace(self._state, mode=mode))

    def set_pigment(self, pigment: Pigment) -> None:
        if not isinstance(pigment, Pigment):
            raise TypeError("pigment must be a Pigment")
        self.set_state(replace(self._state, pigment=pigment))

    def set_animations_enabled(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        self.set_state(replace(self._state, animations_enabled=enabled))

    def set_state(self, state: AppearanceState) -> None:
        if not isinstance(state, AppearanceState):
            raise TypeError("state must be an AppearanceState")
        if QThread.currentThread() != self.thread():
            raise RuntimeError("appearance mutations must run on the owner thread")
        if state == self._state:
            return
        visual_changed = (state.mode, state.pigment) != (self._state.mode, self._state.pigment)
        background_fields = ('background_mode', 'background_intensity', 'contrast_protection', 'background_scaling')
        background_changed = any(getattr(state, field) != getattr(self._state, field) for field in background_fields)
        animations_changed = state.animations_enabled != self._state.animations_enabled
        theme = resolve_theme(state) if visual_changed else self._theme
        pigment_changed = state.pigment is not self._state.pigment
        self._state, self._theme = state, theme
        if pigment_changed:
            self.pigmentChanged.emit(state.pigment)
        if visual_changed:
            self.themeChanged.emit(theme)
        if animations_changed:
            self.animationSettingsChanged.emit(state.animations_enabled)
        if background_changed:
            self.backgroundChanged.emit()
