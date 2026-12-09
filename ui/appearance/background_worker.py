"""Finite QRunnable jobs, QImage only; Qt queued signals are the GUI boundary."""
from PyQt6.QtCore import QObject, QRunnable, pyqtSignal


class JobSignals(QObject):
    completed = pyqtSignal(str, int, object, str)


class BackgroundJob(QRunnable):
    def __init__(self, kind, generation, operation):
        super().__init__()
        self.setAutoDelete(True)
        self.kind, self.generation, self.operation = kind, generation, operation
        self.signals = JobSignals()

    def run(self):
        result, error = None, ''
        try:
            result = self.operation()
        except (OSError, ValueError, RuntimeError, MemoryError) as exc:
            error = str(exc) or 'Не удалось подготовить фон'
        self.signals.completed.emit(self.kind, self.generation, result, error)
