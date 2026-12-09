"""Recommendation presentation; request generations remain owned by the service."""
from PyQt6.QtCore import pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QWidget, QPushButton, QVBoxLayout, QHBoxLayout, QScrollArea
from ui.spotify_search_widget import SearchResultItemWidget
from ui.elided_label import ElidedLabel
from ui.appearance.context import AccentTitle, is_playing
from ui.appearance.states import StateBlock
from ui.appearance.recommendations import apply_recommendations_theme, apply_recommendation_row_theme, paint_recommendation_row


class RecommendationRow(SearchResultItemWidget):
    """Keep the existing row actions and cover lifecycle; adapt its background."""
    def paintEvent(self, event):
        if getattr(self, "_appearance_theme", None) is None:
            super().paintEvent(event)
        else:
            paint_recommendation_row(self)


class RecommendationsWidget(QWidget):
    refresh_requested = pyqtSignal()
    play_requested = pyqtSignal(dict)
    next_requested = pyqtSignal(dict)
    queue_requested = pyqtSignal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("recommendationsPage")
        self.setStyleSheet("QWidget#recommendationsPage { background-color: #121212; }")
        self._theme = None
        self._appearance_owner = parent
        self._playback_bound = False
        self._section_titles = []
        self.context = None
        self.states = {}
        self.sections = {}
        root = QVBoxLayout(self)
        heading = QHBoxLayout()
        title = AccentTitle("Рекомендации", self)
        title.setToolTip("Рекомендации")
        self._heading_title = title
        title.setStyleSheet("color: #ffffff; font-size: 24px; font-weight: 700;")
        heading.addWidget(title, 1)
        self.refresh_button = QPushButton("Обновить", self)
        self.refresh_button.setFixedWidth(120)
        self.refresh_button.setAccessibleName("Обновить рекомендации")
        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        heading.addWidget(self.refresh_button)
        root.addLayout(heading)
        self.context_label = ElidedLabel("Включите трек для похожих рекомендаций и микса", self)
        self.context_label.setStyleSheet("color: #b3b3b3; font-size: 13px;")
        root.addWidget(self.context_label)
        scroll = QScrollArea(self)
        scroll.setProperty("appearanceRole", "recommendationScroll")
        scroll.setWidgetResizable(True)
        content = QWidget(scroll)
        content.setProperty("appearanceRole", "recommendationContent")
        layout = QVBoxLayout(content)
        for tag, title in (("for_you", "Для вас"), ("similar", "Похожие исполнители"), ("mix", "Ваш микс")):
            section = QWidget(content)
            section.setProperty("appearanceRole", "recommendationSection")
            section_layout = QVBoxLayout(section)
            label = AccentTitle(title, section)
            label.setToolTip(title)
            label.setAccessibleName(title)
            self._section_titles.append(label)
            label.setStyleSheet("color: #ffffff; font-size: 20px; font-weight: 700;")
            section_layout.addWidget(label)
            status = StateBlock(parent=section)
            status.setWordWrap(True)
            font = status.font()
            font.setPixelSize(13)
            status.setFont(font)
            status.setStyleSheet("color: #b3b3b3; font-size: 13px;")
            section_layout.addWidget(status)
            rows = QVBoxLayout()
            section_layout.addLayout(rows)
            self.sections[tag] = (status, rows)
            layout.addWidget(section)
            self.set_state(tag, "IDLE")
        layout.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll)
        owner = parent
        while owner is not None and not hasattr(owner, '_appearance'):
            owner = owner.parent()
        if owner is not None:
            owner._appearance.themeChanged.connect(self.apply_theme)
            self.apply_theme(owner._appearance.theme)

    def bind_playback(self, owner):
        """Observe accepted playback only after MainWindow has created QueueModel."""
        if self._playback_bound:
            return
        self._playback_bound = True
        self._appearance_owner = owner
        owner._engine.playback_state_changed.connect(self._refresh_playing)
        owner._queue_model.dataChanged.connect(self._refresh_playing)
        owner._queue_model.modelReset.connect(self._refresh_playing)
        self._refresh_playing()

    @pyqtSlot()
    def _refresh_playing(self):
        for _, layout in self.sections.values():
            for i in range(layout.count()):
                row = layout.itemAt(i).widget()
                active = is_playing(self._appearance_owner, row._presentation_key)
                row.setAccessibleDescription(('Воспроизводится. ' if active else '') + row.toolTip())
                row.update()

    @pyqtSlot(object)
    def apply_theme(self, theme):
        self._theme = theme
        apply_recommendations_theme(self, theme)
        self._refresh_playing()

    def set_context(self, seed):
        from utils.track_identity import track_id
        key = track_id(seed) if seed else None
        self.context_label.setText(
            f"На основе: {seed.get('artist', '')} — {seed.get('title', '')}" if seed else
            "Включите трек для похожих рекомендаций и микса")
        if key == self.context:
            return
        self.context = key
        for tag in ("similar", "mix"):
            self._clear_rows(tag)
            self.set_state(tag, "IDLE")

    def _clear_rows(self, tag):
        layout = self.sections[tag][1]
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()

    def set_state(self, tag, state):
        if tag not in self.sections:
            return
        self.states[tag] = state
        messages = {"IDLE": "Нажмите «Обновить» или послушайте несколько треков.",
                    "LOADING": "Подбираем треки…", "READY": "",
                    "EMPTY": "Пока нет подходящих треков. Послушайте музыку или добавьте избранное.",
                    "ERROR": "Не удалось обновить эту секцию. Повторите попытку."}
        if tag == "similar" and state == "EMPTY":
            messages[state] = "Пока нет сохранённых данных о похожих исполнителях."
        if tag != "for_you" and not self.context and state in {"IDLE", "EMPTY"}:
            messages[state] = "Включите трек, чтобы получить рекомендации."
        self.sections[tag][0].setText(messages.get(state, ""))
        self.sections[tag][0].set_kind(state)

    def set_results(self, tag, results):
        if tag not in self.sections:
            return
        self._clear_rows(tag)
        from utils.track_identity import track_id
        seen = set()
        for data in results[:20]:
            key = track_id(data)
            if key in seen:
                continue
            seen.add(key)
            row = RecommendationRow(data, self)
            row._presentation_key = key
            row._appearance_owner = self._appearance_owner
            # Saved playlists remain available on the search screen.
            row._add_btn.hide()
            if data.get("reason"):
                row.setToolTip(data["reason"])
            row._type_label.hide()
            row.play_requested.connect(self.play_requested.emit)
            row.next_requested.connect(self.next_requested.emit)
            row.queue_requested.connect(self.queue_requested.emit)
            row._title_label.setToolTip(row._title_label.full_text())
            row._subtitle_label.setToolTip(row._subtitle_label.full_text())
            if self._theme is not None:
                apply_recommendation_row_theme(row, self._theme)
            self.sections[tag][1].addWidget(row)
        self.set_state(tag, "READY" if seen else "EMPTY")
        self._refresh_playing()
