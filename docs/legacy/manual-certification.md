# Native certification — LitePlayer production RC

Статус: **NOT VERIFIED**. Offscreen Linux/Python 3.14/Qt 6.8 не подтверждает
реальное аудио, native dialogs, дисплей, трей, медиаклавиши или Windows.
Выполнять с отдельным профилем `LITEPLAYER_DATA_DIR`, без пользовательской БД.
Сохранить версию wheel, ОС, Qt, backend, GPU, масштаб, результаты и логи без secrets.
Перед публичным распространением владелец должен определить лицензию.

## Linux

- [ ] Установить wheel в новый venv, запустить из домашнего и другого каталога.
- [ ] Первый запуск: Dark / Neutral / Default, затем перезапуск с сохранёнными настройками.
- [ ] VLC: локальный и удалённый трек, Play/Pause, громкость, mute, seek вперёд/назад.
- [ ] Без VLC: Qt/FFmpeg playback, корректная недоступность DSP эквалайзера.
- [ ] Живая обложка: provider → callback → видимая artwork в PlayerBar, A→B→A.
- [ ] Queue: DnD, Play Next, удаление звучащего трека с доигрыванием, repeat/shuffle.
- [ ] Search: быстрые A→B, пустой запрос, offline/error, категории, добавить в очередь.
- [ ] Library: scan, missing/moved file, permission denied, 50k filter/scroll.
- [ ] Favorites / History / Playlists: действия и меню, списки 100–500 строк.
- [ ] Artist / Album: открыть, воспроизвести, Back → Dashboard.
- [ ] Lyrics: synced/plain, pause/resume, forward/backward seek, смена трека.
- [ ] Recommendations: refresh, error, повторные переходы, отсутствие dead rows.
- [ ] Dark/Light × Neutral/Moss/Ochre/Terracotta/Dusty Blue: текст, focus, selected,
      disabled, ошибки, меню/диалоги. Измерить задержку темы отдельно от загрузки данных.
- [ ] Imported background: PNG/JPEG/WebP, fill/fit, яркие white/black/red/blue/checker,
      интенсивность/защита контраста, недоступный исходник, restart.
- [ ] Custom background: Ink/Chalk/Dry Brush/Eraser, Undo/Redo/Clear,
      Draft/Apply/Cancel, сохранить и перезапустить.
- [ ] CanvasEditor: mouse/stylus, brush cursor, keyboard Apply/Cancel/Undo,
      закрытие во время Save; рисунок после темы не меняется.
- [ ] EQ: enabled/preset/gains/preamp, restart, **слуховая/измерительная проверка DSP**.
- [ ] Input/confirmation/playlist dialogs; native file dialog при импорте.
- [ ] Tab/Shift+Tab, Space/Enter/Return/Escape, стрелки; Queue Delete/Alt+Up/Down;
      Canvas Ctrl+Z/Ctrl+Shift+Z/Ctrl+Y. Фокус виден без опоры только на цвет.
- [ ] Геометрия 1100×680, 1920×1080 и 2560×1440: controls доступны, нет обрезания.
- [ ] HiDPI 100/125/150/200%; SVG, fonts, menus, cover, brush cursor.
- [ ] Multi-monitor DPR 1→2→1.25: окно, background и открытый CanvasEditor.
- [ ] Трей: hide/show, уведомления, системные медиаклавиши.
- [ ] Exit при idle/playing/search/lyrics/cover/library scan/background import/editor save:
      нет crash, dangling callbacks или QThread destroyed while running.
- [ ] Сессия 2–4 часа: playback/navigation/theme, RSS/QObject/worker trend через 10 минут,
      после stress и после закрытия editor/GC. Нет монотонного роста.

## Windows

Отдельный запуск на Windows обязателен; Linux результаты сюда не переносить.

- [ ] Выполнить весь функциональный список Linux с отдельным Windows-профилем.
- [ ] Установка VLC соответствующей архитектуры, fallback Qt, пути с кириллицей.
- [ ] Native QFileDialog, tray/hotkeys, Windows permissions/read-only install.
- [ ] DPI 100/125/150/200%, разные мониторы; перемещение открытого CanvasEditor.
- [ ] Перезапуск/обновление wheel сохраняет данные; exit с активными workers.
- [ ] Записать результаты 2–4 часовой сессии и фактический backend.

## macOS

Этот RC не сертифицирован для macOS. Отдельный target/run в данной фазе не заявлен.

## Решение

Отмечать PASS только после фактического выполнения. Ошибки playback/lifecycle/data
считать P0/P1 и вернуть на исправление. Задержки больших synthetic списков и темы
не превращать в утверждение о native UX без наблюдения на целевой машине.
