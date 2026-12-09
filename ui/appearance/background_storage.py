"""Owned raster files only. Decode/save functions run in background workers."""
from pathlib import Path
import os
import re
import uuid
from time import time, perf_counter

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QSaveFile, QSize, Qt
from PyQt6.QtGui import QImage, QImageReader, QImageWriter

MAX_ENCODED = 25 * 1024 * 1024
MAX_PIXELS = 16_000_000
MAX_NORMALIZED = QSize(1920, 1080)
DISK_BUDGET = 32 * 1024 * 1024
_OWNED = re.compile(r'(?:background|custom)-[0-9a-f]{32}\.png\Z')
_PENDING = re.compile(r'pending-[0-9a-f]{32}\.png\Z')


def decode_image(path):
    """Bound bytes and dimensions before decode; preserve Qt's allocation limit."""
    started = perf_counter()
    path = Path(path)
    if not path.is_file():
        raise ValueError('Изображение недоступно')
    if path.stat().st_size > MAX_ENCODED:
        raise ValueError('Изображение превышает 25 МиБ')
    with path.open('rb') as handle:
        blob = handle.read(MAX_ENCODED + 1)
    if len(blob) > MAX_ENCODED:
        raise ValueError('Изображение превышает 25 МиБ')
    buffer = QBuffer()
    buffer.setData(QByteArray(blob))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    fmt = bytes(reader.format()).lower()
    if fmt not in (b'png', b'jpeg', b'jpg', b'webp'):
        raise ValueError('Поддерживаются только PNG, JPEG и доступный WebP')
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > MAX_PIXELS:
        raise ValueError('Изображение превышает 16 мегапикселей или повреждено')
    # Square decoding bound also accommodates EXIF rotation; final shape follows
    # the transformed image, not the unrotated header dimensions.
    reader.setScaledSize(size.scaled(QSize(1920, 1920), Qt.AspectRatioMode.KeepAspectRatio)
                         if max(size.width(), size.height()) > 1920 else size)
    image = reader.read()
    if image.isNull():
        raise ValueError('Не удалось прочитать изображение')
    decoded = perf_counter()
    if image.width() > 1920 or image.height() > 1080:
        image = image.scaled(MAX_NORMALIZED, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return image, {'decode_ms': (decoded-started)*1000,
                   'normalize_ms': (perf_counter()-decoded)*1000,
                   'source_size': [size.width(), size.height()],
                   'normalized_size': [image.width(), image.height()]}


class BackgroundStorage:
    def __init__(self, directory=None):
        if directory is None:
            from utils.paths import data_root
            directory = data_root() / 'appearance' / 'backgrounds'
        self.directory = Path(directory).absolute()

    def owns(self, path, *, pending=False):
        if not isinstance(path, (str, Path)) or not path:
            return False
        path = Path(path)
        pattern = _PENDING if pending else _OWNED
        return bool(pattern.fullmatch(path.name) and path.is_absolute() and
                    path.parent.resolve() == self.directory.resolve() and not path.is_symlink())

    def stage(self, image):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / ('pending-' + uuid.uuid4().hex + '.png')
        output = QSaveFile(str(path))
        # Never allow Qt to fall back to overwriting a destination in place.
        output.setDirectWriteFallback(False)
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError('Не удалось записать фон: ' + output.errorString())
        writer = QImageWriter(output, b'png')
        if not writer.write(image):
            output.cancelWriting()
            raise OSError('Не удалось сохранить фон: ' + writer.errorString())
        if not output.commit():
            raise OSError('Не удалось завершить запись фона: ' + output.errorString())
        if path.stat().st_size > DISK_BUDGET // 2:
            path.unlink(missing_ok=True)
            raise ValueError('Нормализованное изображение превышает бюджет хранения')
        return str(path)

    def publish(self, staged, kind="background"):
        if not self.owns(staged, pending=True):
            raise ValueError('Недопустимый временный файл фона')
        if kind not in ('background', 'custom', 'draft'):
            raise ValueError('Invalid asset kind')
        target = self.directory / ('custom-draft.png' if kind == 'draft' else kind + '-' + uuid.uuid4().hex + '.png')
        if target.is_symlink():
            raise ValueError('Недопустимый файл черновика')
        # Publication must fit the eventual four-version + one-draft budget.
        # Do not delete the previous/current artwork to make a failed save fit.
        retained = []
        for prefix in ('background-', 'custom-'):
            files = sorted((p for p in self.directory.iterdir() if self.owns(p) and p.name.startswith(prefix)),
                           key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
            retained.extend(files[:1 if kind+'-' == prefix else 2])
        draft = self.directory / 'custom-draft.png'
        if kind != 'draft' and draft.is_file() and not draft.is_symlink():
            retained.append(draft)
        if Path(staged).stat().st_size + sum(p.stat().st_size for p in retained) > DISK_BUDGET:
            raise ValueError('Недостаточно бюджета хранения фонов (32 МиБ)')
        os.replace(staged, target)
        return str(target)

    def discard(self, staged):
        if self.owns(staged, pending=True):
            Path(staged).unlink(missing_ok=True)

    def cleanup(self, active, previous=''):
        """Never touch originals, foreign names, symlinks, or the active asset.

        Crash orphans are reclaimed on successful restore/import. Fresh pending
        files may belong to another request; only day-old pending files expire.
        """
        if not self.directory.is_dir():
            return
        owned = [p for p in self.directory.iterdir() if self.owns(p)]
        keep = set()
        for prefix in ('background-', 'custom-'):
            family = [p for p in owned if p.name.startswith(prefix)]
            selected = {str(Path(p).absolute()) for p in (active, previous)
                        if self.owns(p) and Path(p).name.startswith(prefix)}
            for p in sorted(family, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True):
                if len(selected) >= 2:
                    break
                selected.add(str(p))
            keep.update(selected)
        for p in owned:
            if str(p) not in keep:
                p.unlink(missing_ok=True)
        for p in self.directory.iterdir():
            if self.owns(p, pending=True) and time()-p.stat().st_mtime > 86400:
                p.unlink(missing_ok=True)
