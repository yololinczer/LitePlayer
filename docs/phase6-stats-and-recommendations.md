# Phase 6 — статистика и рекомендации

Аудит и локальная стабилизация. Предыдущие изменения Phase 1–5 сохранены. Проверки используют временную SQLite, fake providers и offscreen Qt; пользовательские настройки и база не затрагиваются.

## Baseline

До изменений: 211 passed / 0 failed; compileall и git diff --check PASS.
Предупреждение pytest: неизвестная настройка `env`, pytest-env не установлен. Переменные окружения для проверок заданы явно; зависимости не обновлялись.

## Фактическая архитектура

Подтверждённый `AudioEngine.source_started` либо PLAYING → `MainWindow._record_started_track` → проверка source generation, queue identity и уже записанного generation → история SQLite → `PlayStatsStore.record_play`.
Разрешение URL само по себе ничего не считает. `_record_play_for_recommendations` пишет статистику, но не запускает рекомендации.

`history` содержит последнюю запись на canonical track_id, а не журнал каждого проигрывания. `play_stats` содержит накопленный счётчик и последнее время на identity. Столбец исторически называется video_id, но теперь содержит canonical track_id. Artist affinity вычисляется по нормализованному первому исполнителю.

`RecommendationService.request_*` → QRunnable/QThreadPool → RecommendationEngine → приватный queued Qt signal → проверка generation в QObject GUI-потока → публичные ready/failed и состояния.

В актуальном MainWindow нет вызовов request_for_you/request_similar_to/request_mix, нет панели рекомендаций: `_on_recommendations_ready` лишь пишет первые пять результатов в лог. По умолчанию похожие исполнители не запрашиваются: engine создан без provider. Last.fm и Deezer существуют как необязательные адаптеры. Это граница существующей функциональности, а не основание добавлять новый UI.

## Stats contract

- Confirmed start: ровно один intended play-start на source generation.
- Повторные PLAYING, pause/resume и seek, включая seek к нулю: без увеличения счётчика.
- Manual restart и Repeat ONE: реальный новый запуск с новым generation считается новым play.
- Manual skip: отдельного skip-события нет. Даже короткий подтверждённый запуск считается play.
- Natural EOF: отдельного completed-события нет; новый старт следующего трека учитывается отдельно.
- Ошибка разрешения или запуск без подтверждения: play не записывается.
- Timestamp: Unix seconds, не позиция воспроизведения.
- Нет session statistics, meaningful-listen threshold и накопленного времени прослушивания.

## Recommendation inputs и формула

Фактические поля: canonical identity, title, artist, thumbnail, play_count, last_played_at, membership favorites; для mix дополнительно seed. Входы — известные history/stats/favorites, не локальный индексатор и не поиск новых треков в сети.

Для исполнителя:

```
age_days = max(0, (now - last_played_at) / 86400)
decay = 0.5 ** (age_days / 30)
affinity = sum(play_count * decay + (4 if favourite else 0))
```

Неизвестное время → decay 0. Для For You исключаются треки, проигранные менее 6 часов назад; score = affinity / (1 + log1p(play_count)), с множителем 1.25 для избранного. Similar: 1 + 0.1 * play_count. Mix сначала берёт того же исполнителя с score 100 + count, затем similar, затем For You; исключает seed, удаляет canonical duplicates, применяет limit. При равенстве score порядок title.casefold + stable identity. Случайности нет.

Веса и ranking не перепроектированы. 20 свежих повторных стартов дают в 20 раз больший play-вклад, чем один; защиты от монополии одного исполнителя нет. Recent suppression действует на For You, не на все ветки mix/similar.

## Findings

### F-01 HIGH — потеря стабильной идентичности статистики

Evidence: прежний record_play игнорировал переданный track_id, local записи сводились к artist/title; payload рекомендаций выдавал любую identity за video_id.
Root cause: отдельный устаревший контракт идентификации.
Impact: разные файлы с одинаковыми тегами сливались, local queue handoff получал неверный источник.
Fix: общий track_identity API, canonical track_id и playable source в payload; транзакционная идемпотентная нормализация старых raw IDs. Неоднозначный старый local:artist|title сохраняется как legacy, а не выдуманный путь.
Status: FIXED; SQLite/payload regressions.

### F-02 HIGH — избранное фабриковало прослушивания

Evidence: backfill создавал count=1 и текущее last_played_at для favorites.
Root cause: preference signal смешан с playback event.
Impact: ложные plays и ложный recent suppression.
Fix: backfill только истории, favourite bonus отдельно; непрослушанное избранное получает виртуальные count=0/time=0 без записи play_stats. Реальное число вставок возвращается по rowcount.
Status: FIXED для новых/backfill событий. Старые уже смешанные агрегаты автоматически не вычитаются: происхождение недоказуемо.

### F-03 HIGH — stale результат рекомендаций

Evidence: задачи не имели generation, публичный signal публиковал любой завершившийся запрос.
Root cause: отсутствие проверки контекста при доставке результата.
Impact: поздний A мог заменить B; результат старой статистики мог остаться после смены трека/favorites.
Fix: generation отдельно для каждой полки, GUI-side validation, invalidation на смене трека/подтверждённом старте/favorites; snapshot seed. IDLE/LOADING/READY/EMPTY/ERROR различаются; serialization/submission failures завершают loading.
Status: FIXED; fake и native Qt pool regressions.

### F-04 MEDIUM — повреждённые значения ломали чтение всей статистики

Evidence: int/float conversion без изоляции строки; JSON/time cache conversion; сумма нормализуемых counts могла выйти за SQLite integer.
Root cause: доверие динамическим типам SQLite и содержимому cache.
Impact: один entry мешал остальным рекомендациям или запуску normalization.
Fix: safe finite timestamps и неотрицательные ограниченные counts, per-row identity validation, JSON list validation, ограничение суммы при merge.
Status: FIXED. Полная физическая порча SQLite этим не восстанавливается.

### F-05 MEDIUM — сбой provider кэшировался как отсутствие похожих исполнителей

Evidence: network/API exceptions преобразовывались в [], затем записывались с TTL 7 дней.
Root cause: error и valid empty смешаны.
Impact: retry не обращался к восстановившемуся provider.
Fix: ошибки проходят до service ERROR; HTTP 200 error payload также ошибка; только корректный пустой ответ допускает negative cache. Expired cache очищается при записи.
Status: FIXED; fake HTTP, без интернета.

### F-06 MEDIUM — нестабильные ties и дубликаты кандидатов

Evidence: equal score опирался на порядок входов; raw/canonical identities и seed сравнивались по-разному.
Root cause: несогласованный stable key на границе источников.
Impact: duplicate slots, seed в mix, меняющийся порядок.
Fix: canonical dedup, stable tie breaker, seed exclusion, безопасный limit<=0; artist separators выбираются по первой позиции.
Status: FIXED. Разные local/remote identities с одинаковыми тегами не сливаются fuzzy matching.

### F-07 MEDIUM — ошибка записи истории подавляла запись статистики

Evidence: history write/refresh и stats последовательно без изоляции первой операции.
Root cause: exception разрывал цепочку подтверждённого старта.
Impact: корректное play-событие не доходило до независимого stats store.
Fix: изолированная history exception; PlayStatsStore использует тот же явный db_path, что DatabaseManager.
Status: FIXED. Две записи остаются отдельными транзакциями, гарантии durable exactly-once при ошибке диска нет.

## Persistence semantics

SQLite, таблицы play_stats/similar_artists_cache/recommendation_meta. Существующие поля и схема сохранены; нормализация identity транзакционная и повторяемая. Старые raw и canonical строки объединяются с суммой counts и максимальным timestamp; это сохранение агрегатов, не реконструкция событий.

Каждый повтор обновляет одну строку. History и stats растут по числу уникальных треков, а не по числу plays; тест 30 запусков подтверждает одну stats строку. Lifetime aggregates и history не имеют retention/pruning: удалять предпочтения автоматически без продуктового правила не стали. Similar cache имеет TTL 7 дней и удаление expired при записи.

Повреждённые counts/time имеют безопасные defaults; плохая identity пропускается; повреждённый cache становится miss. Неправильные значения не исправляют физическую порчу файла БД. Хранилище использует общий sqlite_store с транзакциями, foreign_keys и timeout 10 секунд.

## Async semantics

Generation per tag; контекст MainWindow инвалидирует все полки. После context change предыдущие results удаляются. Ошибка refresh в том же контексте сохраняет предыдущий принятый result и выставляет ERROR. Старые success/error не меняют state. Независимые полки друг друга не отменяют.

Физической отмены running provider нет. Stale queued задача пропускает работу при старте; pool ограничен двумя потоками. Shutdown закрывает публикацию, очищает очередь и ждёт заданный timeout. MainWindow сохраняет Qt event loop и pool до завершения активных задач через существующий shutdown lifecycle. QWidget из worker не вызывается.

## Tests added

39 независимых от сети проверок: canonical local/remote/symlink и same-title identity; старые ключи и bounded count merge; backfill once без fabricated favorite plays; corrupted counts/time/JSON; row growth и TTL; playable payload; empty/single history; cooldown boundary; ties/dedup/seed/limit; normalization; repeat weighting; invalid tuning; provider failure/retry и HTTP 200 errors; A/B reorder; invalidation; сохранение результата при ошибке; serialization/submission errors; independent tags/seed snapshot; native GUI-thread delivery и shutdown active task; confirmed-start guards, resume/seek/repeat/manual restart; resolve failure и history failure; MainWindow context hooks.

## Remaining risks / Product decisions

- Синхронные SQLite записи и startup normalization/backfill могут задержать GUI на медленном/заблокированном диске. Новый writer subsystem не вводился.
- Running network provider завершает собственные bounded requests; logical cancel не прерывает сокет. Быстрый поток запросов может временно заполнить очередь stale tasks, которые затем пропускаются.
- Исторически уже засчитанные favorites и неоднозначные surrogate identities нельзя достоверно восстановить автоматически.
- History/stats транзакции отдельные; при отказе записи событие может не сохраниться, автоматического durable retry нет.
- Прямая внешняя запись в store требует explicit service invalidation; MainWindow hooks охватывают существующие пользовательские пути.
- Рекомендации не отображаются отдельной полкой и автоматически не запрашиваются в текущем UI; live provider не настроен по умолчанию.

PRODUCT DECISION REQUIRED: started vs meaningful/completed/skipped, repeat weighting и artist diversity, recent window для всех полок, retention уникальной истории. Текущие значения сохранены.

manual test required: длинная VLC/Qt сессия с resume/seek/repeat, заблокированная/медленная SQLite, живые optional provider failures и окончательное визуальное поведение при будущем подключении полок. Unit/native Qt tests не доказывают audible playback и внешний API.

## Validation

| Проверка | Результат |
|---|---|
| Stats/recommendations | 39 passed |
| Lyrics | 48 passed |
| Search | 26 passed |
| Playback | 26 passed |
| Cover lifecycle | 6 passed |
| Migration (обе группы) | 9 passed |
| Full pytest | 250 passed / 0 failed; 14 subtests passed |
| compileall | PASS |
| git diff --check | PASS |

Target run: 152 passed (включает 7 critical migration tests), отдельно stats + storage migration: 41 passed (39 + 2). Проверки без реального интернета. Единственное предупреждение — существующая настройка pytest `env` без pytest-env.

Phase 6 меняет только core/recommendations.py и hooks MainWindow; добавляет tests/test_recommendation_scenarios.py и этот отчёт. Изменения engine, lyrics, search, cover, QSS и migration в рабочем дереве существовали до Phase 6.
