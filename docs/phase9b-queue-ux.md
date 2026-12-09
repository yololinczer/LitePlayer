# Phase 9B — очередь LitePlayer

## Baseline

До изменений: 300 passed / 0 failed, 14 subtests; compileall и git diff --check — PASS.
Исходное рабочее дерево уже содержало результаты предыдущих фаз. Они сохранены.
Сравнение этого этапа сделано с отдельными копиями файлов до Phase 9B, а не со всем git diff.

## Existing queue architecture

- Owner: `ui/main_window.py::PlaylistManager`, отдельно от менеджера сохранённых плейлистов `integrations/playlist_manager.py`.
- Queue: `_items: list[TrackMetadata]`; current index: `_current_index`.
- Playing identity: MainWindow `_playing_queue_key` и принятый source generation движка. Добавлена ссылка `_playing_queue_entry` для различения одинаковых треков в разных строках.
- Shuffle order: индексы в `_shuffle_order`. Раньше изменение сигнатуры очереди перестраивало цикл; теперь публичные мутации отображают старые индексы в новые.
- Shuffle history: префикс фактического traversal до `_shuffle_cursor`; это история текущего цикла, не PlayStatsStore.
- Repeat и включение shuffle: существующие настройки MainWindow.
- Persistence: прежний `QSettings['queue_state']`, JSON version 1, настройки repeat/shuffle сохраняются существующим путём.
- Next: ручная команда MainWindow и существующий `_on_playback_finished`, с прежней защитой от EOF при pending playback.

Фактический pipeline:

```text
Search / Artist / Album / Recommendations
  → signals(dict/list)
  → MainWindow._metadata_from_data
  → PlaylistManager public operations
  → selection + pending logical identity
  → MainWindow._play_queue_item / _request_playback
  → existing Streamer resolution
  → accepted source / generation
  → shared QueueModel → panel + queue screen
```

Play Next и append сохраняют логический источник. Они не запускают resolve и не запрашивают аудио заранее.

## Queue mutation contract

| Операция | Контракт |
|---|---|
| Add | В конец; текущий источник остаётся. Прежняя duplicate policy сохранена: первая найденная canonical копия перемещается в хвост с обновлёнными metadata. Первый элемент пустой очереди выбирается без autoplay. |
| Play Next | Следующий фактический переход, включая shuffle и автоматический EOF при Repeat ONE. Уже имеющаяся строка перемещается; текущий canonical трек — no-op. |
| Batch Play Next | Один блок в исходном порядке, перед прежними upcoming. Последний явный блок имеет приоритет. Внутри входного блока повторный canonical ID не вставляется снова. |
| Remove | Удаляется выбранная позиция; остальные индексы, приоритеты и shuffle traversal отображаются в новые. |
| Remove current | По ответу пользователя: убрать из очереди, дать принятому источнику доиграть. Он показывается как «вне очереди»; дальнейший Next/EOF использует актуальные оставшиеся строки. |
| Remove loading | Pending resolve отменяется существующим путём. Если старый источник ещё принят, выбор возвращается к нему; новый источник не запускается. |
| Clear upcoming | Сохраняет текущую строку и прошлые строки сессии; удаляет future и недоступные upcoming. Не останавливает источник. |
| Stop & clear | Явно останавливает и очищает существующим playback API. |
| Reorder | Меняется base order, selected occurrence и источник сохраняются; resolve/restart не вызывается. |
| Shuffle reorder | Сохраняются фактические past/current/upcoming; меняются их индексы, но не уже созданный traversal. |

`set_tracks` по-прежнему допускает отдельные повторные occurrences — очередь не превращена в deduplicated search result list.
Удаление источника из очереди не создаёт вторую очередь: MainWindow хранит только связь с принятым источником.

## Findings

### [F-01] HIGH — мутации и shuffle не имели общего устойчивого контракта

Evidence: прежние `PlaylistManager._ensure_shuffle`, `add_track` и `MainWindow._remove_queue_item`: пересоздание порядка по изменённой сигнатуре, прямое удаление `_items` из UI.
Root cause: индексы traversal не отображались при перестановках/удалениях, отсутствовали публичные remove/move/insert-next.
Impact: будущие расширения UI могли потерять фактическую историю и выбранный трек; физическая вставка сама по себе не гарантировала next в shuffle.
Fix: публичные операции, общий `_commit`, shuffle cursor и явный приоритет следующего блока.
Status: FIXED — reorder, Previous, next, удаления и быстрые мутации покрыты тестами.

### [F-02] MEDIUM — потеря album при переходе в очередь

Evidence: `TrackMetadata` и `_metadata_from_data` раньше не сохраняли album; альбомные строки могли не содержать metadata заголовка страницы.
Root cause: поле отсутствовало в существующей модели очереди.
Impact: Play Next / save / restore теряли album; metadata отдельного трека зависели от полноты ответа API.
Fix: необязательное поле album, единый adapter, заполнение только отсутствующих album/artist/cover из заголовка альбома.
Status: FIXED — provider metadata не перезаписываются, проверены batch и save/restore.

### [F-03] MEDIUM — стоимость полного пересоздания списка

Evidence: прежний `MainWindow._update_queue_widget` создавал TrackItemWidget на каждый трек и вызывал `DatabaseManager.is_favorite` для каждой строки.
Root cause: QWidget-per-track представление и полная перестройка при обновлении состояния.
Impact: линейный рост QObject/QWidget и задержка GUI; измерения ниже.
Fix: QAbstractListModel + QListView, общая модель двух представлений, роли обновляются по изменению состояния, позиционные тики не перестраивают список. Избранное и сохранённые плейлисты остаются контекстными действиями.
Status: FIXED.

### [F-04] MEDIUM — rollback после ошибки выбирал первую canonical копию

Evidence: `MainWindow._on_resolve_failed` выбирал `next(... track_key == playing)`.
Root cause: logical ID не различает два occurrences одной композиции.
Impact: после ошибки следующего трека current index мог вернуться к другой строке, хотя источник не сменился.
Fix: `_accepted_queue_index` сначала ищет принятую occurrence по ссылке; canonical fallback оставлен для обновлённых metadata.
Status: FIXED — тест двух одинаковых ID с принятой второй строкой.

Изменение удаления текущего источника является согласованным продуктовым решением, а не объявлением прежнего поведения ошибкой.
Новая навигационная кнопка первоначально подняла minimumSizeHint до 712 px; локальное уменьшение sidebar spacing с 8 до 4 px исправило эту регрессию. Тест подтверждает размещение при 1100×680 и масштабе 200%.

## Queue UI

- Отдельный экран очереди и прежняя боковая панель читают один QueueModel.
- Current: «Играет», «Пауза / завершён», «Загрузка», «Выбран»; состояние принятого источника отличается от pending selection. Внеочередной источник указан в заголовке.
- Upcoming: «Далее №N» показывает фактический порядок, включая shuffle и Play Next.
- History: «Уже было» — префикс текущего traversal. Если одна строка намеренно повторяется, базовый список показывает её актуальное состояние, а история Previous остаётся в core.
- Actions: Play, Next, Remove, Favorite, saved playlist, up/down; отдельные clear-upcoming и stop-clear.
- Drag/drop: native internal move, MIME с revision, старое перетаскивание после другой мутации отклоняется.
- Keyboard: arrows/Tab, Enter/Space, Delete, Alt+Up/Down; Space внутри списка не запускает global toggle дополнительно.
- QListView использует те же queueList QSS правила и текущую тёмную палитру; темы и оформление других экранов не переделаны.

## Shuffle semantics

Current cycle сохраняется при append/reorder/remove. Previous возвращается по фактическому traversal, включая намеренное повторное Play Next ранее сыгранного трека.
Play Next вставляет приоритет сразу после cursor и обходит Repeat ONE при очередном переходе. После блока действует прежний repeat/shuffle.
Repeat ALL создаёт новый цикл с прежним правилом отсутствия немедленного повторения текущей строки в очереди из нескольких элементов.
История сбрасывается при новом цикле. Префикс намеренных повторов в одном цикле ограничен 1000 позициями; штатная очередь из 1000 строк сохраняет весь цикл.

При ошибке явно выбранного Play Next сохраняется Phase 3 rollback к принятому источнику; недоступная строка помечается и пропускается последующей навигацией. Можно повторить её вручную или добавить снова. Бесконечного автоматического retry нет.
Обычная ошибка следующего трека сохраняет прежний Phase 3 контракт, включая допустимую повторную попытку. Новый непрерывный автоматический обход всех ошибок не введён.

## Persistence

Queue items, album и selection сохраняются прежним snapshot. Дополнительный необязательный `session` в том же JSON хранит shuffle order/cursor, next priority и detached anchors.
Приоритет необходим: линейный порядок не выражает «сыграть явно вставленный X перед Repeat ONE», а также не восстанавливает фактический shuffle traversal.
Это не отдельное хранилище; старые version-1 snapshots без session принимаются.
Session проверяется по типам, границам и соответствию selection; повреждённая session не отменяет валидную очередь.
Restore не запускает аудио. Удалённый из очереди источник не воспроизводится после перезапуска; сохраняется только позиция дальнейшей навигации.
Transient unavailable markers не сохраняются навечно.

## Product UI integration

Search и Recommendations используют общий SearchResultItemWidget и тот же MainWindow adapter.
Artist: selected top track Next и context menu.
Album: track Next и batch album Next; исходный порядок альбома сохранён.
Все четыре источника используют существующие queue/playback paths. YouTube Music остаётся реальным remote source; SpotifySearchWidget не добавляет Spotify API.

## Identity preservation

Canonical `track_id`, video ID, logical URL/local path, title, artist, duration, cover, webpage URL и album сохраняются моделью и snapshot.
Источник выводится прежним `playable_source`; новая параллельная track model не введена.
Reorder работает по occurrences старого списка, не dedup по названию. Payload из словарей источников копируется до нормализации; дополнительные provider-specific поля не становятся отдельными persisted полями очереди.

## Files changed

- `ui/main_window.py`: public queue operations, index mapping, shuffle priority/history, detached accepted source, shared queue model wiring, album adapter и session snapshot.
- `ui/queue_view.py`: shared native model, screen/panel view, accessible actions, revision-protected DnD и роли состояния.
- `ui/spotify_search_widget.py`: Play Next и context actions с полным исходным payload.
- `ui/artist_view.py`: Next для выбранного top track и context actions.
- `ui/album_view.py`: track/batch Next, заполнение отсутствующих metadata альбома.
- `ui/recommendations_widget.py`: relay существующих row next signals, без scoring изменений.
- `ui/styles.py`: те же четыре queueList QSS правила применены к QListView.
- `tests/test_queue_ux_scenarios.py`: 53 regression cases.
- `tests/test_playback_scenarios.py`: один прежний тест удаления обновлён под явно выбранный пользователем контракт; остальные ожидания сохранены.
- `docs/phase9b-queue-ux.md`: этот отчёт.

## Tests added

Play Next, batch order, duplicate-tail policy, empty queue, removing current/only/future, detached continuation, clear future/stop clear, reorder current/before current/future, shuffle Next/Previous/history/replay/new cycle, Repeat ONE priority, session round-trip и повреждённая session, rapid mutations, accepted vs loading/paused, native keyboard/menu/mime move wiring, source actions без prefetch, album metadata, duplicate-occurrence rollback, unavailable next rollback, EOF после reorder/remove, old EOF during pending resolve, destroyed-model cover callback, bounded DecorationRole representations, отсутствие rebuild на 100 position updates, minimum layout.

Все provider/audio boundary подменены; QSettings/SQLite/data directories временные. Реального YouTube Music в тестах нет.
CoverLoader используется прежний; новый model callback держит weak reference и проверяет isdeleted до обращения к Qt. До 32 QIcon — ограниченные DecorationRole representations; сеть и общий pixmap cache принадлежат прежнему CoverLoader.

## Validation

| Проверка | Результат |
|---|---:|
| Phase 9B | 53 passed |
| Phase 8 | 31 passed |
| Phase 7 | 19 passed |
| Stats/recommendations | 39 passed |
| Lyrics | 48 passed |
| Search | 26 passed |
| Playback | 26 passed |
| Cover lifecycle | 6 passed |
| Migration | 9 passed |
| Full pytest | 353 passed / 0 failed, 14 subtests |
| compileall | PASS |
| git diff --check | PASS |
| HiDPI 200%, Phase 9B + Phase 8 | 84 passed |

Отдельно выполнены 79 queue/playback cases и 9 migration cases.
AST-сравнение с копиями до этапа подтвердило, что `_on_playback_finished`, cover methods MainWindow/Search/Album не изменены. Audio engine internals, providers, search generations, scoring, stats и migration не менялись в Phase 9B.

## Performance

Измерен старый `_update_queue_widget` из копии до этапа против новой QueueModel/QueueView.
Условия: offscreen Qt, viewport 300×420, настоящие QWidget, временная SQLite, covers пустые, fake playback state; медиана трёх созданий/первичных отображений на каждый размер. Это измерение стоимости списка, не полноценного приложения с сетевыми обложками и звуком.

| Tracks | Старый список, ms | Новая модель, ms | QWidget старый / новый |
|---|---:|---:|---:|
| 100 | 55.25 | 1.47 | 705 / 5 |
| 500 | 286.71 | 4.02 | 3505 / 5 |
| 1000 | 587.49 | 7.55 | 7005 / 5 |

Position updates не пересоздают строки; проверено отдельно. Произвольная структурная mutation пока использует model reset, а native DnD — beginMoveRows/endMoveRows. Постоянная виртуализация сторонним framework не добавлена.

## Remaining risks

- Offscreen тесты не подтверждают физический native drag/drop и визуальную плавность на конкретном desktop/compositor.
- Настоящее звучание, EOF и fade во время reorder/remove требуют VLC/manual проверки; в среде тестов аудиоустройства заменены.
- После ошибки на автоматическом EOF сохранён rollback/error контракт Phase 3: дальнейший переход возможен через Next; отдельная политика непрерывного auto-skip не добавлена.
- Сетевая обложка и долгие remote resolve на большой живой очереди требуют ручной проверки. Bench не измерял этот сетевой сценарий.

## Manual test required

Native drag/drop внутри панели и экрана, real playback при reorder/remove/loading, Play Next album с shuffle и Repeat ONE, Previous по сессии, close/restore без autoplay, HiDPI/узкое окно, прокрутка 1000 треков с реальными covers.

## Product decisions

None — вопрос удаления current решён пользователем: убрать строку, дать источнику доиграть.

## Diff summary

Подсчёт относительно копий перед Phase 9B, включая новые файлы; прежние изменения фаз не включены: **10 files changed, +1596 / -165 lines**.
