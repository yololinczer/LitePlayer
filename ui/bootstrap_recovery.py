"""Recovery choices shown before the production window is constructed."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

from core.bootstrap_recovery import BootstrapResult, BootstrapStatus
from utils.paths import logs_dir


_MESSAGES = {
    BootstrapStatus.CORRUPT: "База данных профиля повреждена или не читается.",
    BootstrapStatus.INCOMPATIBLE: "Профиль создан более новой версией LitePlayer.",
    BootstrapStatus.PERMISSION: "LitePlayer не может записывать данные в папку профиля.",
    BootstrapStatus.BUSY: "База данных профиля сейчас занята другим процессом.",
    BootstrapStatus.UNKNOWN: "Не удалось открыть профиль LitePlayer.",
}


class BootstrapRecoveryDialog(QDialog):
    def __init__(self, result: BootstrapResult, backups: tuple[Path, ...]) -> None:
        super().__init__()
        self.setWindowTitle("LitePlayer — восстановление профиля")
        self.setMinimumWidth(470)
        self.choice = "exit"
        layout = QVBoxLayout(self)
        label = QLabel(_MESSAGES.get(result.status, _MESSAGES[BootstrapStatus.UNKNOWN]))
        label.setWordWrap(True)
        layout.addWidget(label)
        path = QLabel(f"Профиль: {result.db_path.parent}")
        path.setWordWrap(True)
        layout.addWidget(path)
        if result.status == BootstrapStatus.CORRUPT and backups:
            button = QPushButton("Восстановить из проверенной резервной копии")
            button.clicked.connect(lambda: self._choose("restore"))
            layout.addWidget(button)
        temporary = QPushButton("Открыть временный профиль")
        temporary.clicked.connect(lambda: self._choose("temporary"))
        layout.addWidget(temporary)
        folder = QPushButton("Открыть папку профиля")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.db_path.parent))))
        layout.addWidget(folder)
        logs = QPushButton("Открыть логи")
        logs.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(logs_dir()))))
        layout.addWidget(logs)
        exit_button = QPushButton("Выйти")
        exit_button.clicked.connect(self.reject)
        layout.addWidget(exit_button)
        self.setStyleSheet("QDialog {background:#191b20;color:#eceef1;} QLabel {color:#eceef1;} "
                           "QPushButton {background:#30333b;color:#eceef1;padding:9px;text-align:left;} "
                           "QPushButton:hover {background:#444954;}")

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()
