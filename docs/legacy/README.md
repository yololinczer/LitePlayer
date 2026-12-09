# LitePlayer (legacy Python/PyQt application)

> **Legacy.** This document describes the earlier Python/PyQt LitePlayer
> (`main.py`, version 1.0.0rc1 in `pyproject.toml`). It is not the current
> application and is not part of the 0.6 release. For the current native
> LitePlayer, see the [main README](../../README.md).


Музыкальный плеер на Python/PyQt6 с Dark/Light интерфейсом, локальной библиотекой,
очередью, поиском YouTube Music, текстами и рекомендациями.
`SpotifySearchWidget` — историческое имя: Spotify API не используется.

## Установка RC

Пакет содержит native extension с ABI `cp311-abi3`, а не pure-Python wheel.
Python floor metadata — 3.11; это не сертификация всех версий Python/ОС.
Automatic Native сертифицирован на Fedora 44 x86_64 / CPython 3.14,
FFmpeg 8.1.3 / PipeWire 1.6.9. Другие среды требуют отдельной проверки;
совместимый Legacy-путь сохраняется.
Публичная публикация на PyPI не подтверждена. Из каталога с полученным wheel:

```bash
python -m venv .venv
# Linux/macOS; на Windows: .venv\Scripts\activate
source .venv/bin/activate
python -m pip install ./liteplayer-1.0.0rc1-cp311-abi3-linux_x86_64.whl
liteplayer
```

Интернет нужен для установки зависимостей и удалённых сервисов, но не для запуска
или воспроизведения локальных файлов. Используйте доверенный источник wheel.

## Аудио и системные зависимости

Automatic выбирает Rust Native для сертифицированного AAC-LC stereo M4A/MP4
44.1/48 kHz, локального и HTTP/HTTPS playback. Eligibility подтверждается
реальным probe; неизвестный или неподдерживаемый источник идёт в Legacy VLC/Qt.
Opus/WebM Native не поддерживается. Это ограничение Native, а не запрет playback.

Для совместимого backend установите VLC/libVLC вашей ОС; python-vlc сам VLC
не содержит. При недоступности VLC используется Qt Multimedia с ограничениями
системных codecs и функций эквалайзера. Native использует системные FFmpeg/PipeWire
библиотеки; CLI ffmpeg не является частью его playback pipeline.

Backend override: `LITEPLAYER_AUDIO_BACKEND=auto|legacy|native`, приоритет выше
сохранённой настройки. Native preference не расширяет codecs и не меняет quality
policy. Настройка применяется к следующему Open. После первого Native Open один
host переиспользуется между треками и при Native↔Legacy; окончательный shutdown
уничтожает его один раз. Повторный Native host в том же процессе отклоняется;
после окончательной retirement нужен перезапуск приложения.

Для обычного окна нужен графический сеанс, для Native — доступный PipeWire,
для VLC/Qt — поддерживаемый системный аудиосервис. Текущие контракты:
[архитектура](../architecture/current.md) и
[backend policy](../architecture/backend-policy.md).

## Библиотека, поиск и тексты

Добавьте папку через экран библиотеки и выполните сканирование. Изменения тегов
и файлов обновляются через «Пересканировать»; файлового watcher нет.
Исчезнувшие файлы сохраняются как недоступные, музыка на диске не удаляется.
Удалённый поиск и разрешение треков зависят от YouTube Music/yt-dlp и доступности
источника. Пользовательские cookies и credentials в пакет не входят.

Тексты: LRCLIB → syncedlyrics → Genius → embedded tags. Это интеграции с fallback:
их отказ не должен мешать запуску. Зависимости устанавливаются обычным wheel;
Genius API требует собственного токена в пользовательском config.json.
В syncedlyrics отключён внутренний Musixmatch: он пишет токен в текущий каталог
и имеет неограниченный retry. Остальные внутренние провайдеры сохранены.

## Данные

Для изолированного профиля задайте абсолютный `LITEPLAYER_DATA_DIR`:

```bash
LITEPLAYER_DATA_DIR="$HOME/.local/share/liteplayer-rc" liteplayer
```

В нём находятся liteplayer.db (библиотека/история/статистика), settings.ini
(очередь/параметры), config.json, equalizer.json, cache/ и logs/.
Без override сохранена совместимость: БД — ~/.liteplayer/liteplayer.db,
QSettings — native профиль liteplayer/LitePlayer; JSON/кэш/логи используют
Qt AppLocalDataLocation либо системный fallback. Portable-профиль — data/
рядом с приложением при portable.flag; этот маркер не входит в дистрибутив.
Удаление/переустановка wheel не удаляет профиль или пользовательскую музыку.
Перед обновлением сделайте резервную копию профиля при закрытом приложении.

## Диагностика и ограничения

Логи: logs/liteplayer.log в каталоге данных. Если нет звука, проверьте активный
backend, доступность аудиосервиса и соответствующих системных библиотек. Если не работает поиск, проверьте сеть
и текущую совместимость yt-dlp; бесконечный retry не предусмотрен.
Блокирующие вызовы сторонних провайдеров/сетевых дисков нельзя принудительно
прервать; завершение может ждать их возврата. Для Similar может не хватать данных.
Реальное аудио, медиаклавиши, трей и 2–4 часа работы требуют ручной сертификации.
Лицензия проекта требует решения владельца: LICENSE в исходниках отсутствует;
неподтверждённое заявление MIT удалено из metadata. Публичная публикация до
выбора лицензии не рекомендуется.

## Разработка и сборка

Для сборки из исходников нужен Rust toolchain с edition 2024 / resolver 3,
C compiler, pkg-config, FFmpeg и PipeWire development headers, Python build
зависимости из pyproject.toml (включая setuptools-rust). Cargo.lock фиксирует
Rust dependencies. Сертифицированные версии библиотек указаны выше; системные
пакеты не устанавливаются самим плеером. Готовый wheel не требует Rust compiler.


```bash
python -m pip install -e '.[dev]'
python -m pytest
python -m compileall .
python -m build
```

Повторную сборку выполняйте из чистой копии исходников без build/ и egg-info:
compileall может оставить байткод в старом build/, который setuptools затем
упакует в wheel. Всегда проверяйте содержимое готового архива.

Стандартная сборка wheel/sdist описана в
[Python Packaging Guide](https://packaging.python.org/en/latest/tutorials/packaging-projects/).
В среде без frontend `build` можно вызвать `setuptools.build_meta.build_wheel`
и `build_sdist` напрямую с установленными build-system dependencies.
Checklist и проверка установленного wheel:
[docs/legacy/v1.0-rc1-checklist.md](v1.0-rc1-checklist.md).

## Оформление и финальная RC-проверка

Dark/Light, пять цветовых акцентов, импортированный фон и свой холст доступны
в настройках. [Руководство по оформлению](appearance.md),
[изменения и ограничения RC](phase11b12-notes.md),
[native checklist Linux/Windows](manual-certification.md).
Технические offscreen-проверки не заменяют реальный звук и native GUI.

### Local native playback and compatibility backend (AE2.15)

The Fedora wheel includes `liteplayer_native`. Automatic policy selects Native
for certified local AAC-LC stereo MP4/M4A at 44.1/48 kHz. Unsupported local codecs,
uncertified timelines and remote sources retain VLC/Qt. Certification is limited
to Fedora 44 x86_64, CPython 3.14, PipeWire 1.6.9 and the FFmpeg 8.1.3 family.

Settings → Audio backend offers Automatic, compatibility-only (VLC/Qt), and
Native for local AAC. The Native preference makes availability failures visible
for native-eligible local files; it does not add codec/network support. Changes
apply at the next Open. `LITEPLAYER_AUDIO_BACKEND=auto|legacy|native` overrides the
stored preference. `legacy` is the emergency rollback and never imports native
or creates its host. The old pilot flag is no longer required or used.

Automatic may select Legacy after a pre-Open native availability rejection.
An accepted Native attempt never silently restarts the same track in VLC.
Tiny 44.1 sources 22..30 samples remain playable/non-seekable;31+ are seekable
when the native timeline is verified. UI Seek follows the snapshot capability.
See [backend policy and rollback](../architecture/backend-policy.md).

The native host is lazy and can be constructed once per process. Track changes
and native→VLC→native routing reuse it. Explicit application cleanup joins and
retires the host permanently; a later constructor returns
`NativeRuntimeRestartUnsupported`. A failed construction also consumes the
reservation. Restart the application to obtain a new native host; no automatic
runtime resurrection is supported. See
[the PipeWire host lifetime contract](../architecture/pipewire-runtime-lifetime.md).

Native volume and mute use the existing product controls. Supported local AAC
at 48 kHz receives Seek capability from bounded Rust timeline evidence during initial decode;
44.1 kHz currently retains sequential playback without Seek because the last-sample
resampler tail gate is unresolved. Unsafe or unproven mappings also keep Seek
disabled. Volume and mute
persist across Open, Seek and replacement. Output gain ramps for 10 ms during
playback; PCM remains entirely in Rust. Equalizer remains unavailable for native.
The backend remains opt-in pending a separate controlled migration. Certification
and tested platform limits are recorded in
`tests/artifacts/audio_engine_v2/ae2.14/report.md`.

Native source builds use setuptools-rust 1.12.0 and require a Rust toolchain,
libclang and Fedora FFmpeg/PipeWire/SPA development SDKs. The extension uses the
CPython abi3 ABI with a 3.11 floor; this phase tests CPython 3.14 on Fedora 44
x86_64 only. The wheel dynamically links system multimedia libraries and does
not claim manylinux or cross-distribution portability.
