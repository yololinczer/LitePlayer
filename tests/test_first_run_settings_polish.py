"""Phase 16.6: isolated, offline first-run and preference regressions."""

import json
from unittest.mock import patch

from PyQt6.QtCore import QSettings, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QMessageBox

from test_appearance_settings import window_factory
from test_appearance_foundation import production_window
from ui.appearance.state import AppearanceState, ThemeMode
from utils.config import update_config_file
from utils.paths import config_path


def test_fresh_profile_explains_empty_sections(window_factory, qapp):
    construct, settings = window_factory
    window = construct()
    window.show(); qapp.processEvents()
    assert window._stacked_widget.currentWidget() is window._dashboard_page
    assert window._welcome.isVisible()
    assert window._favorites_empty.isVisibleTo(window._favorites_page)
    assert window._history_empty.isVisibleTo(window._history_page)
    assert window._playlist_list_widget._empty_label.isVisibleTo(window._playlist_list_widget)
    assert window._queue_page.empty_hint.isVisibleTo(window._queue_page)
    assert window._queue_panel_empty.isVisibleTo(window._queue_panel)
    assert 'Введите название' in window._spotify_search._search_status.text()
    assert 'Включите трек' in window._recommendations_page.context_label.full_text()
    assert settings.value('onboarding/completed') is None
    window._library_page.set_snapshot({'folders': [], 'tracks': []})
    assert window._library_page.add_folder_hint.isVisibleTo(window._library_page)


def test_first_run_actions_use_existing_flows(window_factory, qapp):
    construct, settings = window_factory
    window = construct(); window.show(); qapp.processEvents()
    with patch.object(window._library_page, '_choose_folder', return_value=False) as choose:
        window._first_run_add_folder()
        choose.assert_called_once_with()
    assert settings.value('onboarding/completed') is None
    with patch.object(window._library_page, '_choose_folder', return_value=True):
        window._first_run_add_folder()
    assert settings.value('onboarding/completed', type=bool)
    assert not window._welcome.isVisible()
    window._first_run_search()
    assert window._stacked_widget.currentWidget() is window._dashboard_page
    assert window._dashboard_search.hasFocus()
    window._first_run_settings()
    assert window._stacked_widget.currentWidget() is window._settings_page
    restarted = construct()
    assert restarted._welcome.isHidden()


def test_notification_setting_persists_and_controls_runtime(window_factory):
    construct, settings = window_factory
    first = construct()
    assert first._track_notify_cb.isChecked()
    first._track_notify_cb.setChecked(False)
    assert settings.value('track_notifications', type=bool) is False
    first._settings.sync()
    fresh = QSettings(settings.fileName(), QSettings.Format.IniFormat)
    assert fresh.value('track_notifications', type=bool) is False
    second = construct()
    assert not second._track_notify_cb.isChecked()
    assert second._track_notifications is False


def test_search_zero_results_only_after_query(window_factory):
    construct, _settings = window_factory
    window = construct()
    assert 'Ничего не найдено' not in window._spotify_search._search_status.text()
    window._active_search_query = 'несуществующий трек'
    window._on_search_completed_with_categorization([])
    assert 'несуществующий трек' in window._spotify_search._search_status.text()
    window._on_search_failed('несуществующий трек', 'offline')
    assert 'Не удалось' in window._spotify_search._search_status.text()


def test_reset_preserves_user_content_and_unknown_keys(production_window):
    window, settings, _legacy = production_window
    window._db.toggle_favorite({'video_id': 'keep-me', 'title': 'Saved'})
    playlist_id = window._db.create_playlist('Do not erase')
    settings.setValue('queue_recovery_snapshot', 'keep damaged copy')
    settings.setValue('future/key', 'keep future')
    settings.setValue('onboarding/completed', True)
    settings.setValue('volume', 19)
    settings.setValue('track_notifications', False)
    settings.setValue('appearance/theme_mode', 'light')
    settings.sync()
    update_config_file(config_path(), {'genius_token': 'KEEP_SECRET', 'equalizer': {'preamp': -3}})
    before_queue = [track.title for track in window._playlist.items]
    with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
        window._confirm_reset_preferences()
    assert settings.value('volume', type=int) == 80
    assert settings.value('track_notifications', type=bool) is True
    assert settings.value('appearance/theme_mode') is None
    assert window._appearance.state == AppearanceState()
    assert window._track_notify_cb.isChecked()
    assert [track.title for track in window._playlist.items] == before_queue
    assert window._db.is_favorite('keep-me')
    assert any(playlist.id == playlist_id for playlist in window._user_playlist_manager.get_all_playlists())
    assert settings.value('queue_recovery_snapshot') == 'keep damaged copy'
    assert settings.value('future/key') == 'keep future'
    assert settings.value('onboarding/completed', type=bool)
    config = json.loads(config_path().read_text(encoding='utf-8'))
    assert config['crossfade'] == {'enabled': False, 'duration': 3.0}
    assert config['discord_rpc_enabled'] is False
    assert config['genius_token'] == 'KEEP_SECRET'
    assert config['equalizer'] == {'preamp': -3}


def test_reset_rejected_leaves_state_unchanged(production_window):
    window, settings, _legacy = production_window
    settings.setValue('volume', 33)
    with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
        window._confirm_reset_preferences()
    assert settings.value('volume', type=int) == 33


class FailingSync:
    def __init__(self, wrapped):
        self.wrapped = wrapped
    def contains(self, key): return self.wrapped.contains(key)
    def value(self, *args, **kwargs): return self.wrapped.value(*args, **kwargs)
    def setValue(self, *args): return self.wrapped.setValue(*args)
    def remove(self, key): return self.wrapped.remove(key)
    def sync(self): pass
    def status(self): return QSettings.Status.AccessError


def test_reset_write_failure_does_not_change_runtime(production_window):
    window, settings, _legacy = production_window
    window._appearance.set_mode(ThemeMode.LIGHT)
    old_state = window._appearance.state
    settings.setValue('volume', 35)
    window._settings = FailingSync(settings)
    assert not window._reset_preferences()
    assert window._appearance.state == old_state
    assert settings.value('volume', type=int) == 35
    assert 'Не удалось' in window.statusBar().currentMessage()
    window._settings = settings


def test_json_failure_rolls_back_settings(production_window):
    window, settings, _legacy = production_window
    settings.setValue('volume', 35)
    settings.sync()
    with patch('ui.main_window.update_config_file', side_effect=OSError('disk full')):
        assert not window._reset_preferences()
    assert settings.value('volume', type=int) == 35
    assert window._player_bar.volume_slider.value() == 47


def test_notification_write_failure_rolls_back_checkbox(production_window):
    window, settings, _legacy = production_window
    window._settings = FailingSync(settings)
    window._track_notify_cb.setChecked(False)
    assert window._track_notify_cb.isChecked()
    assert window._track_notifications is True
    assert settings.value('track_notifications') is None
    window._settings = settings


def test_other_settings_report_save_failures(production_window):
    window, settings, _legacy = production_window
    window._settings = FailingSync(settings)
    window._close_to_tray_cb.setChecked(False)
    assert window._close_to_tray and window._close_to_tray_cb.isChecked()
    window._settings = settings
    with patch('ui.main_window.update_config_file', side_effect=OSError('disk full')):
        window._on_crossfade_toggled(True)
    assert window._crossfade_enabled
    assert 'не удалось сохранить' in window.statusBar().currentMessage()
    with patch('integrations.discord_rpc.update_config_file', side_effect=OSError('disk full')):
        window._on_discord_rpc_toggled(False)
    assert 'не удалось сохранить' in window.statusBar().currentMessage()


def test_animation_setting_controls_existing_cover_fade(production_window):
    window, _settings, _legacy = production_window
    cover = QPixmap(16, 16)
    cover.fill()
    targets = (window._now_cover, window._player_bar._cover)
    for target in targets:
        target.set_source(cover)
        assert target._fade_timer.isActive()
    window._appearance_panel.animations_button.click()
    assert not window._appearance.state.animations_enabled
    for target in targets:
        assert not target._fade_timer.isActive()
        assert target._opacity == 1.0
        target.set_source(cover)
        assert not target._fade_timer.isActive()
    window._appearance_panel.animations_button.click()
    for target in targets:
        target.set_source(cover)
        assert target._fade_timer.isActive()


def test_about_diagnostics_are_allowlisted_and_temp_mode_persistent(production_window, qapp):
    window, _settings, _legacy = production_window
    window._last_requested_query = 'https://example.invalid/audio?signature=SECRET'
    window._terminal_playback_error = 'OAuth token SECRET'
    window.set_temporary_profile()
    window.statusBar().showMessage('Other status', 100)
    assert 'Временный профиль' in window._temporary_profile_indicator.text()
    diagnostics = window._diagnostics_text()
    assert 'LitePlayer' in diagnostics and 'Python:' in diagnostics and 'Qt:' in diagnostics
    assert 'Database schema:' in diagnostics and 'Data folder:' in diagnostics
    assert 'signature=' not in diagnostics and 'OAuth token' not in diagnostics and 'SECRET' not in diagnostics
    dialog = window._create_about_dialog()
    assert 'не перенесутся' in ' '.join(label.text() for label in dialog.findChildren(type(window._temporary_profile_indicator)))
    dialog.deleteLater(); qapp.processEvents()


def test_about_dialog_repeated_creation_has_no_timers(production_window, qapp):
    window, _settings, _legacy = production_window
    before = len(window.findChildren(QTimer))
    for _ in range(100):
        dialog = window._create_about_dialog()
        assert not dialog.findChildren(QTimer)
        dialog.deleteLater()
    qapp.processEvents()
    assert len(window.findChildren(QTimer)) == before
