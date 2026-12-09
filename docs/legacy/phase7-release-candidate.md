# Phase 7 — Release candidate hardening

## Baseline

До изменений: 250 passed / 0 failed; compileall PASS; git diff --check PASS.
Рабочее дерево уже содержало изменения Phase 1–6. Они сохранены. Снимки файлов до Phase 7 использованы для отдельного diff audit.

## Lifecycle architecture

### Timers

| Owner / timer | Интервал | Start | Stop / cleanup |
|---|---|---|---|
| MainWindow._tick | 250 ms | Подключение UI | Полный выход: все дочерние таймеры остановлены |
| MainWindow crossfade | 50 ms | Начало fade | Завершение/смена поколения/новый переход: stop + deleteLater |
| MainWindow shutdown poll | singleShot 100 ms | Если native workers ещё работают | Перестаёт планироваться после завершения |
| Tray notification | singleShot 350 ms | Принятый трек | Tray скрывается на shutdown; handler проверяет visibility |
| AudioEngine seek | singleShot 60 ms | Запрос seek | Commit/reset/cleanup |
| AudioEngine volume retry | singleShot 250 ms, затем backoff | Восстановление громкости | Успех/лимит повторов/cleanup |
| AudioEngine VLC poll | 200 ms | Создание VLC backend | Teardown VLC |
| Equalizer smoothing | 16 ms | Изменение target gain | Достижение target/cleanup |
| AlbumArtLabel fade | 16 ms | Новая обложка | Конец fade/clear_art/уничтожение owner |
| ImageLoader local timeout | singleShot 10 s | run(), worker thread | Возврат event loop, остановка таймера |
| ImageLoader cancellation poll | 50 ms | run(), worker thread | Возврат event loop, остановка таймера |

Таймеры позиции lyrics не добавлены; sync остаётся привязан к playback position. Существующие timers переиспользуются либо освобождаются через QObject ownership/deleteLater.

### Threads / workers

- Album/artist: QThread с generation validation. После исправления по одному активному worker на тип; новый запрос заменяет предыдущий ожидающий. Back/navigation invalidation запрещают публикацию и запуск stale pending; полный выход очищает pending.
- LyricsFetcher: QObject-parent сохраняет native worker до finish. Подтверждённый ресурсный дефект исправлен локально: максимум два tracked workers и один последний pending request. Cache hit может завершаться синхронно; positive cache/key/order/sync сохранены.
- ImageLoader: host удерживает worker до native finish; stop/interruption и собственный event loop. Running worker не уничтожается принудительно.
- Streamer: существующий ограниченный QThreadPool, bridge в GUI-поток, generation отдельно для режимов, cooperative cancellation и completion accounting. Реализация Phase 3/4 не изменена.
- RecommendationService и metadata: существующие bounded pools. Рекомендации валидируют generation/context в GUI-потоке. Algorithm/weights не изменены.

### Network replies / ownership

CoverLoader singleton владеет QNetworkAccessManager. Каждый finished проходит finally deleteLater. На полном выходе cancel_pending освобождает callbacks, abort replies и не запускает fallback для отменённого reply. Transfer inactivity timeout задан 10 s; это не гарантированный общий deadline скачивания. RAM cache ограничен 64 entries, hit обновляет recency; disk hit также соблюдает лимит.

Новые detail widgets заменяют прежние через deleteLater. Qt ownership уничтожает дочерние widgets/signals. Временные контекстные меню теперь deleteLater после exec в finally. Постоянное tray menu имеет parent MainWindow. TrackItemWidget._on_cover_loaded и существующие deleted/stale callback guards не изменены.

## Findings

### F-01 HIGH — накопление native QThread при медленных ответах

Evidence: настоящие Qt workers с gated fake provider: 8 быстрых запросов альбома → 8 tracked QThread; 8 lyrics requests → 8 дочерних LyricsFetcher. Обе проверки падали до исправления.
Root cause: generation подавлял результат, но каждый запрос создавал отдельный native thread, пока прежний network call ещё выполнялся.
Impact: быстрое переключение могло накопить ресурсы и увеличить время выхода.
Fix: latest-pending coalescing; album/artist по одному worker на тип, lyrics максимум два; pending очищается cancel/back/shutdown. Existing generation validation сохранена.
Status: FIXED, native regression tests. Изменение lyrics ограничено scheduling, порядок providers и parsing не менялись.

### F-02 MEDIUM — временные QMenu оставались до уничтожения окна

Evidence: QMenu(self) создавались в каждом вызове add-to-playlist/context menu без deleteLater; QObject parent удерживал их.
Root cause: lifetime popup ошибочно равен lifetime MainWindow/track widget.
Impact: меню, actions и closures накапливались в длинной сессии.
Fix: finally deleteLater после exec; tray menu получает явный owner.
Status: FIXED. 100 повторов с fake exec сохраняют baseline menu count.

### F-03 MEDIUM — повреждённое QSettings могло сорвать startup

Evidence: value(..., type=int/bool) выполнял преобразование вне защиты; queue_state также приводился к str до try.
Root cause: доверие сохранённым типам.
Impact: плохой volume/repeat/queue field мешал старту или давал неверный bool.
Fix: raw reads, строгие bool defaults, безопасные int conversions, volume 0–100, неизвестный repeat → OFF; queue type validation внутри try.
Status: FIXED. Native QSettings tests и прежние restore tests проходят.

### F-04 MEDIUM — cover cache / shutdown ресурсов

Evidence: _cache добавлял каждую уникальную обложку без ограничения; singleton NAM не находился среди children MainWindow; quit не отменял его replies и waiters.
Root cause: отсутствовали memory bound и full-exit hook для singleton.
Impact: рост RAM cache, сохранение callback references до ответа после закрытия.
Fix: 64-entry LRU, transfer inactivity timeout, cancel_pending и hook full shutdown. Defensive callback dispatch и lifecycle guards сохранены.
Status: FIXED. Проверены RAM и disk-hit paths, отмена native fake reply, отсутствие fallback/publication и фактический deleteLater.

### F-05 MEDIUM — ресурсы отсутствовали в декларации установленного пакета

Evidence: pyproject перечислял packages без assets, но resources размещены в assets/style.qss; readme ссылался на отсутствующий README.md.
Root cause: package-data glob сам по себе не добавляет неуказанный package.
Impact: установленный ресурсный путь мог указывать на отсутствующий файл; build metadata incomplete.
Fix: assets как отдельный package с пустым initializer, сохранённые resource globs, README добавлен.
Status: FIXED по config/source; wheel build NOT VERIFIED — environment dependency missing: setuptools (также отсутствует build frontend). Зависимости не устанавливались. Проверка source resource path из другого cwd проходит.

### F-06 MEDIUM — keyboard paths расходились с UI controls

Evidence: Space вызывал engine.toggle напрямую и ничего не делал для restored queue без loaded source; global arrows обходили pending-source guard; focused progress slider имел только sliderReleased handler.
Root cause: отдельные пути dispatch для клавиатуры и кнопок.
Impact: обход queue handoff, seek исходящего источника во время resolve, изменение slider без перемотки.
Fix: Space → _on_play_clicked; global arrows → _on_seek_changed; slider user actions → seek_changed. Programmatic setValue не создаёт seek; drag остаётся на release. Single step совпадает с существующими 5 s keyboard arrows.
Status: FIXED. Space в search остаётся текстом; regression tests native Qt, также scale 200%.

### F-07 LOW — ошибки и accessibility names

Evidence: raw playback/lyrics error передавался в tooltip/lyrics placeholder; icon buttons/slider не имели явных accessible names.
Root cause: диагностический текст использовался как пользовательское сообщение.
Impact: технические подробности в основном UI; неясные имена для assistive tools.
Fix: короткие пользовательские ошибки, детали сохранены в diagnostic log/state; accessibleName для основных controls. Album/artist load failures видны через существующий search status, loading завершается.
Status: FIXED. Полноценный screen-reader audit остаётся ручным.

### F-08 LOW — pytest env warning

Evidence: env указан в pytest config, pytest-env отсутствует в dev dependencies и в среде.
Root cause: настройка зависела от необъявленного plugin.
Impact: предупреждение и неприменённый offscreen default.
Fix: env config удалён; tests/conftest.py задаёт offscreen и временный data root до import, сохраняя явные overrides.
Status: FIXED. Обычный python -m pytest проходит без warning и без дополнительных установок.

## Files changed

- ui/main_window.py: временные menus, safe settings, bounded detail scheduling, shared keyboard handlers, UI errors, shutdown cover cancellation и logs.
- ui/widgets.py: только освобождение контекстного меню; cover callback не изменён.
- ui/player_bar.py: accessible names, keyboard slider action dispatch.
- utils/cover_loader.py: cache bound, transfer timeout, cancellation; существующие guards сохранены.
- integrations/lyrics_manager.py: bounded workers/latest pending, очистка pending при cancel.
- tests/test_lyrics_scenarios.py: metadata cache fixture завершает каждый fake worker; прежняя проверка отличающихся keys сохранена и больше не оставляет четыре незавершённых запроса.
- tests/test_release_scenarios.py: native Qt regressions, fake audio/providers, temporary SQLite/QSettings, stress measurement.
- tests/conftest.py: ранние defaults тестового окружения без pytest-env.
- pyproject.toml: assets package, удаление plugin-specific env option.
- assets/__init__.py: package marker, без runtime side effects.
- main.py: startup log через существующий logging.
- README.md: отсутствовавший project readme и минимальные runtime/test instructions.
- docs/phase7-release-candidate.md: аудит и smoke checklist.

## UI semantics

Resize: текущий минимум 1100×680 сохранён. Native Qt тест проверяет controls на 1100×680, 1200×720, 1600×1000 и Unicode/очень длинных названиях. Pixel-perfect layout/maximize/узкий физический экран не сертифицированы.
HiDPI: offscreen Qt devicePixelRatioF=2 подтверждён; keyboard/resize tests проходят при QT_SCALE_FACTOR=2. Sharpness обложек, emoji fallback и визуальный контраст требуют осмотра.
Focus: существующие Tab/StrongFocus controls сохранены; поиск принимает Space, основной player controls имеют accessible names. Новые shortcuts не добавлены.
Shortcuts: Space и arrows используют existing UI handoff; progress slider arrows/home/end публикуют seek без программных feedback loops. Media keys/WM поведение проверяется вручную.
Loading/Empty/Error: Search и Lyrics сохраняют раздельные состояния; detail failures показывают короткую ошибку вместо одного debug log. RecommendationService имеет состояния, но separate recommendation UI/автоматические запросы отсутствуют и не добавлены. Пустой artist track/album list остаётся пустым существующим layout.
Buttons: queue boundary semantics не изменены; существующие no-op кнопки при невозможном действии не заменялись новым disabling contract.

## Long-session result

Сценарий: 20 warmup + 200 циклов fake search render → actual artist widget → Back → actual album widget → Back → plain lyrics render, с обработкой DeferredDelete и GC. Network/audio mocked; сами Qt widgets/signals/layouts реальные.

Измерения последнего прогона приведены ниже. Tracemalloc начат после warmup: before=0 означает ноль отслеживаемых новых allocations, а не нулевую память процесса. Метрики/списки самого теста также входят в after. RSS/native decoder memory не измерялись.

| Метрика | Значение |
|---|---|
| Iterations | 200 + 20 warmup |
| QObject before / after | 346 / 347 |
| QObject samples (50/100/150/200) | 347, 347, 347, 347 |
| Tracemalloc before / after | 0 / 44658 bytes |
| Peak tracked allocation | 212642 bytes |
| Средняя / максимальная стоимость cycle | 15.13 / 16.60 ms |

Интерпретация: QObject count вышел на плато; существенного монотонного роста widget tree в этом сценарии не обнаружено. Результат не доказывает отсутствие всех утечек. Native audio, live providers, большие изображения и многочасовая сессия не покрыты этим измерением.
Дополнительно: 100 context-menu cycles без роста числа menu objects; 8 gated album/lyrics requests проверяют concurrency bounds и публикацию только последнего результата.

## Shutdown

Combined native test: активные search QRunnable, recommendation QRunnable, LyricsFetcher, album QThread и fake QNetworkReply; latest pending album/lyrics также присутствуют. Quit немедленно закрывает publications, pending/covers/timers и fake audio; application.quit вызывается только после release/завершения native workers. Late received results: 0. Deleted reply подтверждён sip.isdeleted.

Active audio: проверено управление fake boundary и прежние 26 playback tests, actual audio NOT VERIFIED.
Active search: native pool, no late publication, completion accounting.
Active lyrics: native threads, pending discarded, all tracked workers removed.
Active recommendations: native pool, closed generation rejects late result.
Active covers: abort/deleteLater, callbacks cleared, no fallback.
Close-to-tray сохраняет playback/session и отличается от полного Quit; реальный tray нужен для ручной проверки.

## Packaging/runtime

Resource paths: utils.paths использует package root для assets и пользовательские config/cache paths, не cwd. Asset package теперь заявлен явно. MainWindow QSS остаётся inline/default, дизайн не менялся.
Working-directory independence: чтение style.qss из временного cwd проверено; запуск installed GUI entry point/wheel отдельно не проверен.
Dependencies: всё перечисленное в project.dependencies обязательно для стандартной установки, включая syncedlyrics, lyricsgenius и mutagen. Runtime guards отдельных lyrics adapters и fallback VLC → Qt позволяют частичную деградацию, но не превращают mandatory dependencies в optional. Системный libVLC отдельный от python-vlc; доступность Qt audio/декодеров проверяется в release environment. Discord failures обрабатываются существующим RPC layer.
Settings: volume/mute/shuffle/repeat/queue restore сохранены; missing local entries остаются в очереди, restore без autoplay. Config JSON/crossfade/equalizer error protections предыдущих фаз сохранены. Window geometry persistence отсутствует, новая persistence не добавлена.
SQLite default остаётся ~/.liteplayer/liteplayer.db; QSettings использует platform organization storage. LITEPLAYER_DATA_DIR не изолирует их автоматически: full-window tests отдельно подменяют DB/QSettings. Fresh-profile manual smoke выполняйте в отдельном OS account.
Logging: существующая ротация 2 MiB × backups, UI log максимум 100 блоков. Добавлены startup/settings/backend/shutdown checkpoints. Измеренная fake-navigation стоимость не указывает на >100 ms GUI rebuild; медленная SQLite и Discord RPC остаются синхронными.

## Tests added

19 tests: corrupt settings/queue, bounds/enums/bools, Space input, long Unicode titles/resize/Tab, context menu cleanup, 200 navigation cycles/single handler, timer shutdown, album coalescing, lyrics worker bounds, Back invalidation, short errors/accessibility, combined active shutdown, missing-file queue restore without autoplay, Space queue handoff, keyboard seek/programmatic no-seek, pending seek guard, resource path/cwd, cover LRU/disk-hit and reply cancellation.
Не используют настоящий интернет; screenshot tests не добавлены.

## Validation

| Проверка | Результат |
|---|---|
| Phase 7 | 19 passed |
| Stats/recommendations | 39 passed |
| Lyrics | 48 passed |
| Search | 26 passed |
| Playback | 26 passed |
| Cover lifecycle | 6 passed |
| Migration | 9 passed |
| Full pytest | 269 passed / 0 failed; 14 subtests passed |
| compileall | PASS |
| git diff --check | PASS |
| Browser-only QSS search | 0 matches |
| Scale 200% targeted Qt checks | 3 passed |

Финальные full/target проверки завершены после последних изменений. Ни scoring, ни provider order, ни queue/shuffle/repeat/migration logic не изменены. AST/byte comparison со snapshot подтверждает unchanged protected components и TrackItemWidget cover callback.

## Remaining risks

- Реальная audio initialization заблокирована средой: PulseAudio unavailable/sandbox wakeup denied; trace остановился на AudioEngine.__init__: QAudioOutput(self). Запуск прерван timeout; не считается доказанным project failure.
- Wheel build NOT VERIFIED — environment dependency missing: setuptools; отдельная чистая установка/GUI entry point требует release environment. Конфигурация исправлена, это не доказательство собранного пакета.
- SQLite и Discord RPC синхронные: медленный/заблокированный storage или IPC может задержать GUI. Новая writer/network architecture не вводилась без измерений.
- Cooperative cancellation не прерывает сторонний provider внутри blocking call. При таком вызове безопасный shutdown ждёт его окончания.
- Cover RAM ограничена количеством entries, не общим byte budget; большие изображения и disk cover cache (без собственного pruning) требуют проверки на реальных данных.
- Нет полного screen reader/WM/system tray/media-key/platform audit. Смешанный язык старого UI сохранён; общий перевод не входил в эту фазу.

## Manual test required — release smoke checklist

В release environment с VLC/Qt audio, display server и отдельным тестовым OS profile:

1. Собрать wheel без missing resources, установить в чистое venv; запустить `liteplayer` из другого cwd и из read-only install location. Проверить asset/style paths и logs.
2. Fresh start, затем existing/corrupt settings; пустая история. Убедиться, что окно открывается, queue restore не запускает музыку.
3. Play local file и remote YouTube Music track; подтвердить реально звучащий трек, cover/title/duration/lyrics совпадают.
4. Pause/resume, seek мышью и keyboard вперёд/назад; Space внутри search вводит пробел. Проверить Tab, controls и screen reader names.
5. Rapid Next/Previous/Play, все repeat modes и shuffle; missing restored file и недоступный источник показывают понятную ошибку.
6. Search → Artist → Back → Album → Back многократно; сменить query при загрузке; повторить с offline/slow network и пустыми ответами.
7. Synced/plain/not-found/error lyrics, смена трека, Repeat ONE; проверить highlight/scroll после seek и pause.
8. Min/maximize/restore, scale 100/150/200%, длинные кириллические/CJK/emoji названия, non-square/small covers. Оценить sharpness/contrast/клиппинг.
9. Несколько часов работы: наблюдать RSS, threads, reply count, cache/disk growth; проверить медленный storage и включённый Discord RPC.
10. Close-to-tray, медиаклавиши и уведомления; затем полный Quit во время одновременной загрузки audio/search/lyrics/cover. Процесс должен завершиться после прекращения работ без QThread warnings.
11. Restart: queue index, repeat/shuffle, mute и volume=0 восстанавливаются, autoplay отсутствует.
12. Actual audio quality, fade smoothness, decoder quirks и смена устройства — обязательно слушать на реальном backend.

## Release readiness

RC READY WITH KNOWN MANUAL CHECKS — автоматическая регрессия и fake-provider/native-widget lifecycle проходят. Это готовность к ручной проверке кандидата, не утверждение о проверенном звуке, multi-hour RSS, системных интеграциях или установленном wheel.

## Diff summary

Относительно снимка перед Phase 7:

`13 files changed, +877 / -28 lines`.
