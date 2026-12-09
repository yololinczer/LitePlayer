"""
ui/equalizer_widget.py
=======================

UI 10-полосного эквалайзера в тёмном минималистичном стиле, согласованном
с общим оформлением плеера.

Компоненты:
    * QComboBox        — выбор готового пресета.
    * ToggleSwitch      — переключатель "Включить эквалайзер" (bypass).
    * 10 x QSlider      — вертикальные ползунки по каждой полосе,
                          с подписью текущего значения в dB сверху и
                          подписью частоты снизу.
    * QPushButton       — сброс в Flat.

Виджет ничего не знает об аудио-движке напрямую — все изменения идут
через переданный EqualizerManager, который сам рассылает Qt-сигналы
(bandGainChanged/gainsChanged) остальным подписчикам приложения. Это и
обеспечивает мгновенное применение изменений звука без задержек.
"""

from __future__ import annotations

from typing import List

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from audio.equalizer import (
    BAND_LABELS,
    DEFAULT_GAIN_DB,
    GAIN_MAX_DB,
    GAIN_MIN_DB,
    NUM_BANDS,
    PRESET_NAMES,
    EqualizerManager,
)

# ---------------------------------------------------------------------------
# Палитра тёмной темы
# ---------------------------------------------------------------------------

BG_WINDOW = "#141414"
BG_PANEL = "#1e1e1e"
BG_CONTROL = "#262626"
ACCENT = "#3ddc84"          # акцентный зелёный (ползунки, переключатель, кнопки)
ACCENT_DIM = "#2a5c3f"
TEXT_PRIMARY = "#e8e8e8"
TEXT_SECONDARY = "#8a8a8a"
BORDER = "#333333"

# Внутреннее разрешение слайдеров: значение хранится как gain_db * SLIDER_SCALE,
# что даёт шаг 0.1 dB при целочисленном QSlider.
SLIDER_SCALE = 10


class ToggleSwitch(QCheckBox):
    """
    Компактный переключатель-"свитч" в духе тёмного минимализма,
    реализованный поверх QCheckBox через QSS (без картинок).
    """

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"""
            QCheckBox {{
                color: {TEXT_PRIMARY};
                font-size: 13px;
                spacing: 10px;
            }}
            QCheckBox::indicator {{
                width: 40px;
                height: 22px;
                border-radius: 11px;
                background-color: {BG_CONTROL};
                border: 1px solid {BORDER};
            }}
            QCheckBox::indicator:checked {{
                background-color: {ACCENT};
                border: 1px solid {ACCENT};
            }}
            QCheckBox::indicator:unchecked:hover {{
                border: 1px solid {TEXT_SECONDARY};
            }}
        """)


class _BandSliderColumn(QWidget):
    """
    Одна колонка эквалайзера: значение в dB сверху, вертикальный слайдер
    посередине, подпись частоты снизу.
    """

    #: gain_db этой полосы изменился по действию пользователя
    gainChanged = pyqtSignal(float)

    def __init__(self, band_index: int, freq_label: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.band_index = band_index

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(6)
        layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self.value_label = QLabel(self._format_db(DEFAULT_GAIN_DB))
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.value_label.setStyleSheet(f"color: {ACCENT}; font-size: 11px; font-weight: 600;")

        self.slider = QSlider(Qt.Orientation.Vertical)
        self.slider.setMinimum(int(GAIN_MIN_DB * SLIDER_SCALE))
        self.slider.setMaximum(int(GAIN_MAX_DB * SLIDER_SCALE))
        self.slider.setValue(int(DEFAULT_GAIN_DB * SLIDER_SCALE))
        self.slider.setSingleStep(1)          # 0.1 dB
        self.slider.setPageStep(10)           # 1.0 dB
        self.slider.setTickInterval(int(5 * SLIDER_SCALE))
        self.slider.setTickPosition(QSlider.TickPosition.TicksBothSides)
        self.slider.setMinimumHeight(160)
        self.slider.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider.setStyleSheet(f"""
            QSlider::groove:vertical {{
                background: {BG_CONTROL};
                width: 6px;
                border-radius: 3px;
            }}
            QSlider::sub-page:vertical {{
                background: {BG_CONTROL};
                border-radius: 3px;
            }}
            QSlider::add-page:vertical {{
                background: {ACCENT_DIM};
                border-radius: 3px;
            }}
            QSlider::handle:vertical {{
                background: {ACCENT};
                height: 14px;
                margin: 0 -6px;
                border-radius: 7px;
            }}
            QSlider::handle:vertical:hover {{
                background: #55e89c;
            }}
        """)
        self.slider.valueChanged.connect(self._on_slider_value_changed)

        self.freq_label = QLabel(freq_label)
        self.freq_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.freq_label.setStyleSheet(f"color: {TEXT_SECONDARY}; font-size: 11px;")

        layout.addWidget(self.value_label)
        layout.addWidget(self.slider, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.freq_label)

    @staticmethod
    def _format_db(gain_db: float) -> str:
        return f"{gain_db:+.1f} dB"

    def _on_slider_value_changed(self, raw_value: int) -> None:
        gain_db = raw_value / SLIDER_SCALE
        self.value_label.setText(self._format_db(gain_db))
        self.gainChanged.emit(gain_db)

    def set_gain_silent(self, gain_db: float) -> None:
        """Программно выставить значение без повторной генерации gainChanged."""
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(gain_db * SLIDER_SCALE)))
        self.slider.blockSignals(False)
        self.value_label.setText(self._format_db(gain_db))


class EqualizerWidget(QDialog):
    """
    Окно 10-полосного эквалайзера.

    Параметры
    ---------
    equalizer_manager : EqualizerManager
        Общий на всё приложение менеджер эквалайзера (создаётся один раз
        в main_window / audio-движке и передаётся сюда).
    parent : QWidget | None
        Родительское окно (обычно главное окно плеера).
    """

    def __init__(self, equalizer_manager: EqualizerManager, parent: QWidget | None = None):
        super().__init__(parent)
        self._manager = equalizer_manager

        self.setWindowTitle("Эквалайзер")
        self.setModal(False)
        self.setMinimumWidth(620)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {BG_WINDOW};
            }}
            QLabel {{
                color: {TEXT_PRIMARY};
            }}
            QComboBox {{
                background-color: {BG_CONTROL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER};
                border-radius: 6px;
                padding: 5px 10px;
                min-width: 140px;
            }}
            QComboBox::drop-down {{
                border: none;
            }}
            QComboBox QAbstractItemView {{
                background-color: {BG_CONTROL};
                color: {TEXT_PRIMARY};
                selection-background-color: {ACCENT_DIM};
                outline: none;
            }}
            QPushButton {{
                background-color: {BG_CONTROL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER};
                border-radius: 6px;
                padding: 6px 16px;
            }}
            QPushButton:hover {{
                border: 1px solid {ACCENT};
                color: {ACCENT};
            }}
            QPushButton:pressed {{
                background-color: {ACCENT_DIM};
            }}
        """)

        self._band_columns: List[_BandSliderColumn] = []
        self._build_ui()
        self._connect_manager_signals()
        self._sync_ui_from_manager()

    # ------------------------------------------------------------------
    # Построение интерфейса
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(16)

        # --- верхняя панель: заголовок + пресеты + переключатель ---
        top_bar = QHBoxLayout()
        top_bar.setSpacing(14)

        title = QLabel("Эквалайзер", parent=self)
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        self.preset_combo = QComboBox(parent=self)
        self.preset_combo.addItems(PRESET_NAMES)
        self.preset_combo.currentTextChanged.connect(self._on_preset_selected)

        self.enable_toggle = ToggleSwitch("Включить эквалайзер", parent=self)
        self.enable_toggle.setChecked(True)
        self.enable_toggle.toggled.connect(self._on_enable_toggled)

        top_bar.addWidget(title)
        top_bar.addStretch(1)
        top_bar.addWidget(QLabel("Пресет:", parent=self))
        top_bar.addWidget(self.preset_combo)
        top_bar.addSpacing(12)
        top_bar.addWidget(self.enable_toggle)

        root.addLayout(top_bar)
        self._dsp_status = QLabel(parent=self)
        self._dsp_status.setWordWrap(True)
        root.addWidget(self._dsp_status)
        self.set_dsp_available(self._manager.vlc_dsp_available())

        # --- панель с полосами ---
        bands_panel = QWidget(parent=self)
        bands_panel.setStyleSheet(f"background-color: {BG_PANEL}; border-radius: 10px;")
        bands_layout = QHBoxLayout(bands_panel)
        bands_layout.setContentsMargins(18, 18, 18, 12)
        bands_layout.setSpacing(14)

        for i in range(NUM_BANDS):
            column = _BandSliderColumn(i, BAND_LABELS[i])
            column.gainChanged.connect(self._make_band_handler(i))
            bands_layout.addWidget(column)
            self._band_columns.append(column)

        root.addWidget(bands_panel)

        # --- нижняя панель: сброс / закрыть ---
        bottom_bar = QHBoxLayout()
        self.reset_button = QPushButton("Сброс", parent=self)
        self.reset_button.clicked.connect(self._on_reset_clicked)

        self.close_button = QPushButton("Закрыть", parent=self)
        self.close_button.clicked.connect(self.close)

        bottom_bar.addWidget(self.reset_button)
        bottom_bar.addStretch(1)
        bottom_bar.addWidget(self.close_button)

        root.addLayout(bottom_bar)

    def _make_band_handler(self, band_index: int):
        """Замыкание, чтобы передать индекс полосы в обработчик слайдера."""
        def handler(gain_db: float) -> None:
            self._manager.set_band_gain(band_index, gain_db)
        return handler

    # ------------------------------------------------------------------
    # Обработчики UI -> менеджер
    # ------------------------------------------------------------------
    def _on_preset_selected(self, preset_name: str) -> None:
        self._manager.apply_preset(preset_name)

    def _on_enable_toggled(self, checked: bool) -> None:
        self._manager.set_enabled(checked)
        self._set_bands_interactive(checked)

    def _on_reset_clicked(self) -> None:
        self._manager.reset()
        self.preset_combo.blockSignals(True)
        self.preset_combo.setCurrentText("Flat")
        self.preset_combo.blockSignals(False)

    # ------------------------------------------------------------------
    # Обработчики менеджер -> UI (внешняя синхронизация, напр. из настроек)
    # ------------------------------------------------------------------
    def _connect_manager_signals(self) -> None:
        self._manager.gainsChanged.connect(self._sync_sliders)
        self._manager.enabledChanged.connect(self._sync_enabled)

    def set_dsp_available(self, available: bool) -> None:
        self._dsp_status.setText("DSP VLC активен" if available else
                                 "Qt: эквалайзер не применяется к звуку. Настройки сохраняются для VLC.")

    def _sync_ui_from_manager(self) -> None:
        self._sync_sliders(self._manager.get_gains())
        self._sync_enabled(self._manager.is_enabled())

        preset = self._manager.current_preset()
        if preset in PRESET_NAMES:
            self.preset_combo.blockSignals(True)
            self.preset_combo.setCurrentText(preset)
            self.preset_combo.blockSignals(False)

    def _sync_sliders(self, gains: List[float]) -> None:
        for column, gain in zip(self._band_columns, gains):
            column.set_gain_silent(gain)

    def _sync_enabled(self, enabled: bool) -> None:
        self.enable_toggle.blockSignals(True)
        self.enable_toggle.setChecked(enabled)
        self.enable_toggle.blockSignals(False)
        self._set_bands_interactive(enabled)

    def _set_bands_interactive(self, enabled: bool) -> None:
        for column in self._band_columns:
            column.slider.setEnabled(enabled)
        self.preset_combo.setEnabled(enabled)
        self.reset_button.setEnabled(enabled)