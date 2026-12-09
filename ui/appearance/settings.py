"""Additive QSettings adapter; only explicit user actions persist."""
import logging
from dataclasses import replace
from PyQt6.QtCore import QObject, QSettings, pyqtSignal
from .state import AppearanceState, ThemeMode, Pigment, BackgroundMode, BackgroundScaling

logger = logging.getLogger(__name__)
KEYS = {'mode': 'appearance/theme_mode', 'pigment': 'appearance/pigment',
        'animations_enabled': 'appearance/animations',
        'background_mode': 'appearance/background_mode',
        'background_intensity': 'appearance/background_intensity',
        'contrast_protection': 'appearance/contrast_protection',
        'background_scaling': 'appearance/background_scaling'}
BACKGROUND_PATH_KEY = 'appearance/background_path'
ASSET_PATH_KEYS = {BackgroundMode.IMPORTED: 'appearance/imported_background_path',
                   BackgroundMode.CUSTOM: 'appearance/custom_background_path'}
SCHEMA_KEY = 'appearance/schema_version'
SCHEMA_VERSION = 2


def load_appearance(settings):
    def enum_value(key, enum, default):
        value = settings.value(key, default.value)
        try:
            return enum(value.strip().lower()) if isinstance(value, str) else default
        except ValueError:
            logger.warning('Invalid %s; using appearance default', key)
            return default
    def boolean(key, default=True):
        raw = settings.value(key, default)
        return raw if isinstance(raw, bool) else (
            str(raw).strip().lower() in ('true', '1') if isinstance(raw, (str, int)) and
            str(raw).strip().lower() in ('true', 'false', '1', '0') else default)
    raw = settings.value(KEYS['background_intensity'], 50)
    intensity = int(raw) if type(raw) is int or isinstance(raw, str) and raw.isdigit() else 50
    if not 0 <= intensity <= 100:
        intensity = 50
    # Future schemas: read known validated fields, preserve marker/unknown keys.
    return AppearanceState(enum_value(KEYS['mode'], ThemeMode, ThemeMode.DARK),
                           enum_value(KEYS['pigment'], Pigment, Pigment.NEUTRAL),
                           boolean(KEYS['animations_enabled']),
                           enum_value(KEYS['background_mode'], BackgroundMode, BackgroundMode.DEFAULT),
                           intensity, boolean(KEYS['contrast_protection']),
                           enum_value(KEYS['background_scaling'], BackgroundScaling, BackgroundScaling.FILL))


def save_appearance(settings, state, fields=None, *, background_path=None, asset_paths=None):
    if not isinstance(state, AppearanceState):
        raise TypeError('state must be AppearanceState')
    fields = tuple(KEYS) if fields is None else tuple(fields)
    if any(field not in KEYS for field in fields):
        raise ValueError('Unknown appearance field')
    asset_paths = asset_paths or {}
    if any(mode not in ASSET_PATH_KEYS for mode in asset_paths):
        raise ValueError('Invalid asset descriptor')
    touched = [ASSET_PATH_KEYS[mode] for mode in asset_paths] + [KEYS[field] for field in fields] + [SCHEMA_KEY]
    if background_path is not None:
        touched.append(BACKGROUND_PATH_KEY)
    previous = {key: settings.value(key) for key in touched}
    try:
        for field in fields:
            value = getattr(state, field)
            settings.setValue(KEYS[field], value.value if hasattr(value, 'value') else value)
        if background_path is not None:
            settings.setValue(BACKGROUND_PATH_KEY, background_path)
        for mode, path in asset_paths.items():
            settings.setValue(ASSET_PATH_KEYS[mode], path)
        version = settings.value(SCHEMA_KEY)
        if not isinstance(version, (int, str)) or not str(version).isdigit() or int(version) < SCHEMA_VERSION:
            settings.setValue(SCHEMA_KEY, SCHEMA_VERSION)
        settings.sync()
        if settings.status() == QSettings.Status.NoError:
            return True
    except (OSError, RuntimeError):
        pass
    if background_path is not None or asset_paths:
        # QSettings performs atomic INI sync by default. Roll back its buffered
        # import keys as well, protecting later unrelated application syncs.
        for key, value in previous.items():
            if value is None and hasattr(settings, 'remove'):
                settings.remove(key)
            else:
                settings.setValue(key, value)
    logger.warning('Appearance settings write failed; session appearance stays active')
    return False


class AppearanceSettingsController(QObject):
    save_failed = pyqtSignal(str)
    saved = pyqtSignal()

    def __init__(self, manager, settings, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.settings = settings
        self.background = None

    def choose(self, field, value):
        if field not in KEYS:
            raise ValueError('Unknown appearance field')
        if field == 'background_mode' and value is BackgroundMode.IMPORTED and self.background is not None and self.background.renderer.source.isNull():
            self.save_failed.emit('Сначала выберите изображение.')
            return
        state = replace(self.manager.state, **{field: value})
        if state == self.manager.state:
            return
        self.manager.set_state(state)
        if save_appearance(self.settings, state, (field,)):
            self.saved.emit()
        else:
            self.save_failed.emit('Не удалось сохранить оформление. Изменения действуют до выхода.')
