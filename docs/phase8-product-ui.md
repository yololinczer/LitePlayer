# Phase 8 — Recommendations и Search UI

## Baseline

До изменений: pytest **269 passed / 0 failed**, 14 subtests; compileall PASS;
git diff --check PASS. Рабочая копия уже содержала незакоммиченные изменения
предыдущих фаз. Они сохранены. Сравнение этой фазы выполнено со снимками файлов
до изменений, а не с общим git diff относительно HEAD.

## Existing recommendation architecture

- Backend: PlayStatsStore → RecommendationEngine: recommend_for_you,
  similar_to_artist, build_mix. Данные — история/избранное/статистика известных
  треков. Нового поиска музыки и локального индексатора нет.
- Request trigger до Phase 8: реальные запросы из окна отсутствовали.
- Async: RecommendationService, QThreadPool/QRunnable, queued result signals.
- Context validation: отдельный generation на for_you/similar/mix,
  invalidate при переключении источника/подтверждённом старте/избранном.
  Устаревшие success/error не публикуются. Это сохранено.
- Current UI до изменений: _on_recommendations_ready только логировал результаты.

Фактический новый путь:

```text
Открытие экрана / Обновить / подтверждённый старт / избранное
→ MainWindow._refresh_recommendations
→ существующий RecommendationService
→ неизменённый RecommendationEngine в worker
→ проверка generation в service
→ state_changed / recommendations_ready в GUI thread
→ RecommendationsWidget
→ существующая SearchResultItemWidget / CoverLoader
→ MainWindow → PlaylistManager
```

## Existing search architecture

- Provider: YouTube Music через ytmusicapi; yt-dlp используется существующим
  fallback/resolution. Spotify API не появился.
- Categories: All, Songs, Artists, Albums, Playlists. Видео представлены как
  треки в существующей нормализации. Пустая неподдерживаемая вкладка Genres &
  Moods убрана только из UI; контракты категоризатора не менялись.
- Detail pages: альбом имел реальную загрузку, артист возвращал placeholder.
  Новый fetch_artist_details использует get_artist, формат проверен по коду
  установленного ytmusicapi: songs.results, albums.results, singles.results.
  Неиспользуемый extract_ytmusic_profile не переписывался.
- Queue handoff: MainWindow, общий адаптер _metadata_from_data, Phase 3
  PlaylistManager. Сохранение плейлистов — отдельное действие.
- Identity: utils.track_identity; stable source ID имеет приоритет.

```text
Enter → MainWindow → Streamer (generation) → ytmusicapi
→ SearchCategorizer → существующий формат UI → SpotifySearchWidget
→ artist/album selection → ограниченный QThread
→ актуальность поколения и shutdown guard → detail page
→ Play/Add → MainWindow → PlaylistManager
```

Историческое имя SpotifySearchWidget оставлено для совместимости импортов и
тестового API. Оно описывает оформление, а не источник данных.

## Findings

### [F-01] MEDIUM — Backend рекомендаций недоступен пользователю

Evidence: ui/main_window.py, _on_recommendations_ready и инициализация service.
Root cause: результаты только логировались; UI не запускал request_*.
Impact: существующие три режима нельзя было использовать из приложения.
Fix: отдельная страница на существующих строках, независимые состояния и
запросы, триггеры по событиям вместо position timer.
Status: FIXED.

### [F-02] MEDIUM — Страница артиста возвращала placeholder

Evidence: ui/main_window.py, ArtistFetchWorker.run: top_tracks=[], albums=[].
Root cause: отсутствовал вызов API.
Impact: навигация открывала пустую страницу даже при наличии данных провайдера.
Fix: fetch_artist_details, реальные songs/albums/singles; сохранены bounded
worker lifecycle, pending latest request и generation guards Phase 4.
Status: FIXED.

### [F-03] MEDIUM — Add альбома направлялся в сохранённый плейлист

Evidence: _on_album_add_all выбирал первый плейлист; add_track_requested
соединялся с _on_spotify_add_to_playlist.
Root cause: смешение saved playlist и текущей очереди в UI actions.
Impact: действие не выполняло запрошенный Phase 8 queue contract.
Fix: общая _add_search_track_to_queue, публичный PlaylistManager.add_track;
подсказки явно называют очередь. Поиск сохраняет отдельную кнопку плейлиста.
Status: FIXED.

### [F-04] HIGH — Строка поиска могла терять canonical identity и метаданные

Evidence: SpotifySearchWidget.set_search_results → SearchResultItemWidget:
ограниченная промежуточная модель, восстановление _raw_data из её полей.
_on_clicked генерировал duration_ms=0 и не принимал совпадающие поля raw data.
Root cause: перенос только display fields вместо сохранения исходного payload.
Impact: local/url identity и длительность могли теряться перед playback/queue.
Fix: сохраняется исходный payload; при dispatch поля источника имеют приоритет;
длительность в секундах/строках не маскируется искусственным duration_ms=0.
Проверены все четыре источника и generic YTMusicTrack.
Status: FIXED.

### [F-05] MEDIUM — Новое содержимое артиста обрезалось на минимальном окне

Evidence: пробный offscreen render 1100×680 после подключения реальных списков:
область альбомов слишком мала, vertical scrolling отключён.
Root cause: весь detail content в непрокручиваемом вертикальном layout.
Impact: релизы нельзя было нормально просмотреть на минимальной высоте.
Fix: прокрутка существующего содержимого страницы и ограниченные размеры таблицы
и блока альбомов. Карточки релизов переиспользуют AlbumCard.
Status: FIXED.

### [F-06] MEDIUM — Фиксированная сетка и отсутствующая клавиатурная активация

Evidence: _show_artist_results/_show_album_results: COLS=4;
карточки открывались только mousePressEvent.
Root cause: число колонок не связано с доступной шириной; не было focus/key path.
Impact: переполнение узкой страницы и недоступная навигация с клавиатуры.
Fix: reflow существующих карточек при resize без новых запросов обложек;
Tab focus/accessibility и Enter/Space activation, таблица артиста activated.
Status: FIXED.

## Recommendation UI

- Sections: Для вас, Похожие исполнители, Ваш микс; явная строка seed context.
- States: IDLE, LOADING, READY, EMPTY, ERROR отдельно на каждую секцию.
- Refresh: открытие, кнопка Обновить, подтверждённый старт после записи stats,
  изменение избранного. Автообновление только на видимой странице; скрытая
  страница запрашивает актуальные данные при следующем открытии.
- Actions: Play и Add to queue. Play next не добавлялся: существующего публичного
  контракта такой вставки нет.
- Empty: без искусственных треков; понятное приглашение слушать/добавлять
  избранное. Без seed Similar/Mix не запрашиваются.
- Error: краткое сообщение секции, подробности только в логах; последняя валидная
  выдача прежнего контекста остаётся при loading/error.
- Context: при другом источнике Similar/Mix очищаются. Для вас не зависит от
  конкретного seed. Повторный запуск той же canonical identity сохраняет строки,
  но всё равно инвалидирует старые requests. Повторные results заменяют строки,
  а не дописывают их; стабильный dedup по canonical ID.

## Search UI

- Categories: сохранены реальные категории; до 20 результатов на категорию,
  All до 10 строк, существующая hero card артиста.
- Artist page: до 10 популярных треков, до 20 релизов; Play/Enter/double click,
  выбранный трек в очередь; релизы открывают существующий album handler.
  Пустые optional sections допустимы, malformed section не скрывает остальные.
  Метаданные collaborations не заменяются именем страницы артиста.
- Album page: настоящий header/list; Play album и Add album to queue;
  отдельный track Play/Add. Существующий play_all contract сохранён.
- History: существующая SQLite search_suggestions (история запросов), а не
  отдельный subsystem и не playback history. Пустой ввод снова получает
  предложения; remote search не запускается. Удаление истории не добавлялось.
- Error: краткий актуальный статус; неудачный detail fetch сохраняет search
  results и завершает loading. Stale success/error guards сохранены.
- Partial success: смешанный search — один ответ API, независимых запросов
  категорий нет. UI показывает предоставленные непустые категории; новые
  параллельные запросы категорий и искусственные ошибки не вводились.

## Queue handoff / Identity

```text
Search / artist / album / recommendations
Play → _on_spotify_track_selected → _play_track_from_data
     → _metadata_from_data → add_track → play_at_index → _play_queue_item
Add  → _add_search_track_to_queue → _metadata_from_data → add_track
Album Play all → _play_all_tracks → set_tracks → _play_queue_item
Album Add all → _add_search_track_to_queue для каждого трека
```

Сохранены поведение duplicates, current index, shuffle/repeat Phase 3.
YouTube video IDs, namespaced track_id, local/url sources проходят через общий
адаптер без title-only/fuzzy dedup. Add сам по себе не запускает воспроизведение.

## Files changed

- ui/main_window.py — экран, сигналы, контекст, queue handoff и реальный artist worker.
- ui/recommendations_widget.py — только presentation/state и существующие строки.
- ui/spotify_search_widget.py — сохранение payload, queue/play buttons, focus,
  elided labels, лимиты, reflow, немедленное извлечение старых layout items.
- ui/artist_view.py — реальные ограниченные списки, shared AlbumCard, queue action,
  keyboard activation, scrollable content, длительность и stable IDs.
- ui/album_view.py — явные queue tooltips/accessibility, кнопка track Play.
- integrations/search_integration.py — небольшой get_artist adapter.
- tests/test_product_ui_scenarios.py — native Qt regression tests с fake API.
- docs/phase8-product-ui.md — этот отчёт.

CoverLoader, TrackItemWidget cover lifecycle, audio engine, очередной алгоритм,
scoring/weights, stats identity, lyrics, migration и зависимости в этой фазе
не изменялись. Дополнительных image loaders или карточных систем нет.

## Tests added

31 проверка: state loading/ready/empty/error/retry; stale request и track context;
repeated refresh/dedup/destruction; fresh history; реальные три режима;
Play/Add из четырёх экранов и canonical identity/duration; album add without
play; API schema/partial fields/dedup/limits/bad response; native artist worker,
Back invalidation/error isolation; категории/search limits/history empty input;
CoverLoader reuse/accessibility/resize; raw local identity; confirmed-start once
после stats; favorite refresh; card Enter/reflow; artist table Enter once и
scrolling; repeat same seed/invalidation; generic track; collaboration metadata.
Все хранилища временные, аудио заменено SilentEngine, providers/covers — fakes.

## Validation

```text
Phase 8 tests:          31 passed
Phase 7 tests:          19 passed
Stats/recommendations: 39 passed
Lyrics:                48 passed
Search:                26 passed
Playback:              26 passed
Cover lifecycle:        6 passed
Migration:              9 passed
Full pytest:          300 passed / 0 failed; 14 subtests
compileall:           PASS
git diff --check:     PASS
```

Нативные Qt widgets проверены offscreen. Выполнено пробное отображение
1100×680, тесты resize 1100/1600 и отдельный прогон новых сценариев с
QT_SCALE_FACTOR=2. Это не заменяет проверку нативного рабочего стола.

## Remaining risks / Manual test required

- Similar: внешний similar-artist provider существующего engine не настроен;
  доступны сохранённые связи. Может закономерно возвращать EMPTY. Формулы и
  настройки backend не расширялись.
- get_artist зависит от текущего ответа YouTube Music. У установленного
  ytmusicapi default requests timeout 30 секунд; физическая отмена такого
  вызова не добавлялась. Generation и bounded worker/cleanup сохраняются.
- Manual: live YouTube Music songs/albums/singles и сетевые ошибки; медленная
  сеть и выход при запросе; нативный desktop keyboard/focus; визуальная оценка
  с настоящими обложками, экраном 200% DPI и воспроизведением.
- Нативное аудио в этой среде ранее блокировалось при создании QAudioOutput;
  продуктовые UI tests используют SilentEngine, качество звука ими не проверено.

## Product decisions

None. Новые providers, Play next semantics, удаление истории, библиотека,
Spotify API и алгоритмы рекомендаций оставлены за пределами этого этапа.

## Diff summary

8 files changed; +982 / -115 lines (только Phase 8).
