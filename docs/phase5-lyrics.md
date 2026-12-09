# Phase 5 — Lyrics Reliability

## Baseline и scope

До Phase 5: pytest 163 passed / 0 failed; compileall PASS; git diff --check PASS.
После: pytest 211 passed / 0 failed; 48 новых lyrics tests; compileall PASS; git diff --check PASS.
До начала сохранены снимки четырёх изменяемых production-файлов; diff Phase 5 отделён от уже существующих правок Phase 1–4.
Изменены только integrations/lyrics_providers.py, integrations/lyrics_manager.py, lyrics-методы ui/main_window.py, ui/lyrics_widget.py, новый тест и этот отчёт. Playback engine, queue semantics, search, миграции, обложки, рекомендации и QSS не менялись.

## Actual lyrics map

MainWindow._prepare_track_change → clear manager / clear+loading widget → _request_playback → resolver/local path → _on_track_found → AudioEngine принимает новый source generation → _fetch_lyrics_for_current_track.
_fetch_lyrics_for_current_track получает metadata текущего элемента очереди: title, artist, canonical track_id, duration_s, локальный путь к stream_url, если это файл. У TrackMetadata нет album, поэтому album hint в этом пути не передаётся.
LyricsManager.fetch_lyrics → отмена предыдущего запроса, увеличение _generation, установка _track_id → проверка положительного cache → LyricsFetcher(QThread).
LyricsFetcher.run → LyricsProviderChain.fetch → провайдеры → Lyrics / parse_lrc → Lyrics.to_dict → Qt signal → queued GUI callback LyricsManager._accept_result/_accept_error → сравнение generation + identity → MainWindow._on_lyrics_loaded/_on_lyrics_failed → LyricsWidget.set_lyrics.
AudioEngine.position_changed (включая существующую Phase 3 защиту seek) → MainWindow._on_position сохраняет _lyrics_position_ms → LyricsWidget.update_current_line → bisect_right по cached timestamps → обновление только изменившейся строки и её scroll.
После прихода текста подсветка сразу вычисляется по последней принятой позиции, без ожидания следующего сигнала.

Owner: LyricsManager владеет active fetcher, generation, request identity и положительным cache. MainWindow владеет последней принятой playback position и отражает accepted lyrics data. LyricsWidget хранит rendering state, timeline и active line index. ProviderChain выбирает synced/plain, parse_lrc парсит timeline. LyricsManager.get_current_line — совместимый helper, основной UI-путь его не вызывает.

## Provider chain

Фактический порядок сохранён: LRCLIB → syncedlyrics → Genius → EmbeddedTagProvider.
При prefer_synced=True первый plain результат сохраняется, но цепочка продолжает поиск synced; первый synced завершает цепочку. Без synced возвращается первый plain. Недоступные зависимости/отсутствующий Genius token пропускаются. Ошибка одного провайдера не блокирует следующий, включая TLS error; проверка TLS не отключалась.

| Provider | Тип / источник | Timeout | Identity / формат |
|---|---|---|---|
| LRCLIB | synced или plain, HTTP GET /get затем /search | 6 s на собственный HTTP request | Title+artist сравниваются после NFKC/casefold и нормализации разделителей; versions не удаляются. При известной duration и candidate duration сохранена прежняя граница max(10 s, 8%). Dict /get проходит ту же проверку, что search rows. |
| syncedlyrics | synced или plain, агрегатор внешних источников | Общего timeout API в установленной версии нет | Query содержит title+artist; возвращается raw text без identity. Поддержан фактический search(..., allow_plain_format=True), а также старые варианты API. |
| Genius | plain, API search затем HTML page | 6 s на request | Больше не берётся hits[0] без проверки: title и primary_artist должны соответствовать запросу. HTML/BeautifulSoup выполняются в worker. |
| EmbeddedTagProvider | synced/plain, mutagen по текущему file_path | Не сетевой запрос | SYLT с format=2 (ms), USLT, ©lyr, LYRICS/UNSYNCEDLYRICS. Format=1 (MPEG frames) не принимается как ms; возможен plain fallback. |

Для формата SYLT проверена официальная спецификация: https://id3.org/id3v2.4.0-frames , раздел 4.9. Format 1 — MPEG frames; format 2 — milliseconds. Конвертация MPEG frames не добавлялась.
Для совместимости syncedlyrics изучен именно установленный __init__.py; live lyrics-запросов при аудите и в тестах не выполнялось.

## Findings

### [F-01] HIGH — несовместимый вызов syncedlyrics

Evidence: вызов search(query, plain_only=False), затем fallback get_lyrics(...). Установленная версия имеет search(..., allow_plain_format=False) и не имеет используемого fallback API.
Root cause: несовпадение адаптера с реальной сигнатурой.
Impact: доступный провайдер неизменно пропускался после TypeError/AttributeError.
Fix: выбор поддержанного аргумента по сигнатуре search; старые API сохранены. Невалидный raw response изолируется chain.
Status: FIXED, fake API tests, без сети.

### [F-02] HIGH — позиция lyrics обходила Phase 3 seek guard

Evidence: отдельный 250-ms timer вызывал _engine.position(), хотя сигнал position_changed фильтрует прежние backend-позиции и сразу публикует seek target.
Root cause: два конкурирующих источника playback position.
Impact: подсветка могла вернуться назад после seek и реагировала с задержкой.
Fix: удалена только lyrics-подписка на timer; используется принятый position_changed. Клик строки проходит существующий _on_seek_changed guard. Нового timer нет.
Status: FIXED, forward/backward/pause/resume/pending-load tests.

### [F-03] HIGH — загрузка нового текста оставляла старый synced state

Evidence: LyricsWidget.show_loading/show_no_lyrics удаляли labels, но сохраняли _current_lyrics_data предыдущего трека. Рендер plain повторно угадывал LRC и мог расходиться с provider mode.
Root cause: placeholder state не сбрасывал timeline; два места решали synced/plain.
Impact: старый текст продолжал участвовать в sync; plain контракт был неоднозначен.
Fix: loading/not_found сбрасывают timeline state, plain не переинтерпретируется; labels немедленно убираются из layout и скрываются перед deleteLater. QLabel явно PlainText. has_lyrics учитывает только synced/plain.
Status: FIXED, real Qt tests.

### [F-04] HIGH — принятие неподходящей композиции

Evidence: LRCLIB /get dict не проходил select_lrclib_result; Genius брал первый search hit. Search matching допускал приблизительные title/artist.
Root cause: response identity не проверялась одинаково на границах провайдеров.
Impact: одноимённый трек другого исполнителя или версия могла дать неверный текст.
Fix: консервативная нормализованная title+artist equality, сохранение edition markers, проверка duration в LRCLIB, выбор соответствующего Genius hit. Source identity/generation guards сохранены.
Status: FIXED для явных несовпадений, покрыто fake responses. Полную семантическую точность raw syncedlyrics подтвердить невозможно: API не возвращает identity.

### [F-05] MEDIUM — ERROR смешивался с NOT_FOUND и ломал fallback

Evidence: провайдеры часто возвращали None на timeout/HTTP failure; Lyrics.to_dict выдавал error на обычный miss; widget все error превращал в No lyrics available. TLS exception мог прервать всю цепочку.
Root cause: потеря причины неуспеха на границах.
Impact: отсутствие текста и сбой сети неразличимы; local fallback мог не выполняться.
Fix: явные error/not_found формы; chain собирает ошибки и продолжает fallback. При наличии успешного plain он сохраняется даже после ошибок следующих провайдеров. При отсутствии успеха и наличии известной ошибки — ERROR, иначе NOT_FOUND. В UI разные placeholder-сообщения.
Status: FIXED для ошибок, доступных адаптерам. syncedlyrics может сам скрывать внутренние ошибки; это предел внешнего API.

### [F-06] MEDIUM — BOM/невалидные timestamps и SYLT units

Evidence: BOM перед [offset] мешал metadata regex; секунды 99 принимались как валидное время; EmbeddedTagProvider считал все SYLT stamps миллисекундами; один плохой pair отбрасывал всю frame.
Root cause: недостаточная проверка входного timeline.
Impact: неверный offset/подсветка либо потеря пригодных строк.
Fix: обработка BOM, seconds < 60, пропуск плохих SYLT pairs, clamp отрицательного SYLT stamp, проверка format. Стабильная сортировка и повторные timestamps сохранены.
Status: FIXED, parser/ID3 tests.

### Existing protection — сохранена

Generation + canonical track_id уже отклоняли stale success/error. QThread.stop был логической отменой, chain проверял её между провайдерами. Полный shutdown собирал дочерние threads и удерживал Qt event loop до их завершения — running QThread не удалялся принудительно.
Улучшение cleanup: finished/deleteLater соединяются до start, включая естественное завершение; current-fetcher reference очищается, не затрагивая новый worker. Native Qt tests подтвердили GUI-thread callback и отсутствие late callback после clear с уничтоженным widget.

## Минимальный план и готовность

1. Provider adapters и identity, низкая сложность: отфильтровать явные несовпадения и восстановить рабочий syncedlyrics API. Готово после fake HTTP/API tests.
2. Error/not_found и fallback, низкая сложность; зависит от шага 1. Готово после misses/errors/partial-success tests.
3. Один playback position source + очистка UI mode, низкая сложность; использует Phase 3 signal. Готово после seek/pause/repeat/stop и real Qt tests.
4. Parser/ID3 проверки, низкая сложность, без замены модели. Готово после BOM/offset/duplicate/malformed tests.
5. Небольшой manager cache и worker cleanup, средняя сложность; зависит от generation protection. Готово после A→B→A, TTL/local freshness и shutdown tests.
6. Full regression + diff audit, выполнено. Продолжения на следующую фазу нет.

## Lyrics / sync semantics

Track switch: прежние callbacks инвалидируются; UI clear/loading, старый timeline не используется. При источнике, отвергнутом playback, существующий Phase 3 recovery восстанавливает прежний трек.
Loading: без старых labels/timeline. Synced: sorted timeline, ms, bisect_right O(log n), repaint/scroll только на смене active index. Plain: literal text, без timestamp highlight и auto-sync.
Not found: «Текст не найден». Error: «Не удалось загрузить текст. Повторите попытку.»; детали остаются в диагностике. Cache не удерживает ошибки.
Pause: нет независимого движения timer; последняя позиция/строка сохраняется. Seek в pause разрешён через тот же playback guard. Resume принимает новые позиции.
Forward/backward seek: прямой binary lookup, без последовательного index++.
Repeat ONE: существующий AudioEngine.restart переиспользует текст и возвращает timeline к началу, нового fetch нет. Повторный запрос той же identity и A→B→A используют positive cache, если ключ/TTL валиден.
Stop/clear source: manager.clear и widget.clear, поздний результат подавляется. EOF без следующего трека оставляет текст последнего трека; не подставляет текст следующего.
Offset: сохранён прежний контракт проекта: positive advances (lookup position + offset), negative delays. Click seek=max(0, stamp-offset); отрицательных seek нет.
Duplicate timestamps: stable source order, bisect_right выбирает последнюю строку на одном timestamp. Все строки остаются в отображении; групповой highlight не добавлялся.
Parser: mm:ss, .xx/.xxx, multiple stamps, headers, Unicode/BOM, empty/malformed rows; смешанный LRC сохраняет существующий timed-first контракт. Не использованные untimed строки смешанного LRC не превращались в новую модель.

## Cache semantics

До фазы: lyrics cache отсутствовал. Добавлен только in-memory positive LRU в LyricsManager, 32 entries, TTL 3600 s от загрузки (hits не продлевают TTL).
Key: canonical source ID + NFKC/casefold title/artist/optional album + duration rounded to seconds + local resolved path/size/mtime_ns.
Value: synced/plain result со source и offset. Глубокие копии изолируют cache от view mutation.
Negative cache: отсутствует. NOT_FOUND/ERROR/empty results не сохраняются; retry не блокируется.
Invalidation: изменение metadata/duration/source/path/stat, истечение TTL, LRU eviction, изменение Genius token. clear/cancel меняют generation, но не удаляют пригодный positive cache.
Cache не сохраняется на диск и не меняет schema/данные пользователя.

## Validation

Tests: 48 lyrics, 26 search, 26 playback, 6 cover lifecycle, 9 migration. Target run: 115 passed. Full: 211 passed / 0 failed, 14 subtests passed. compileall PASS; git diff --check PASS.
Среда: .venv; QT_QPA_PLATFORM=offscreen; LITEPLAYER_DATA_DIR=/tmp/liteplayer-phase5-tests. Файлы создавались во временных каталогах, провайдеры/HTTP подменены. Пользовательские БД и настройки не изменялись; зависимости не обновлялись.
Сохранилось baseline warning pytest «Unknown config option: env»; env задавался явно.
Native tests: настоящий QThread/queued delivery в GUI, natural worker cleanup, clear во время active fetch с уничтоженным widget. Parser test: 3000 timestamps, forward/backward/restart; Parser test: строка из 50000 символов; Qt test: invalid surrogate без падения.

## Remaining risks / manual test required

1. syncedlyrics API выдаёт raw lyrics без identity, может сам поглощать network errors; его nested providers в установленной версии не имеют общего управляемого timeout. Семантическое соответствие raw ответа не доказано и не объявляется гарантированным.
2. Отмена cooperative между провайдерами, текущий HTTP call не обрывается. Завершённые QThread удаляются, но быстрые переключения при зависшем третьестороннем запросе могут временно оставить несколько running workers. Безопасный shutdown ждёт их, поэтому его длительность не ограничена при зависании syncedlyrics. Force termination/новая cancellation architecture не вводились.
3. Консервативная title/artist equality может пропустить подходящий текст при иной записи credits; LRCLIB допускает прежний duration tolerance max(10 s, 8%). Неполная metadata не гарантирует различение близких изданий. Изменение matching/ranking сверх явных несовпадений не сделано.
4. Рендер synced по QLabel на строку; позиционные обновления O(log n), но первоначальная загрузка очень больших текстов остаётся пропорциональна размеру. Отдельная виртуализация не добавлялась.
5. Local cache stat не заменяет content hashing: изменение файла с искусственно сохранёнными size/mtime не обнаруживается.

manual test required: визуальная центровка/scroll и длинные строки на реальном экране, audible alignment при seek/pause/resume VLC/Qt, реальные LRCLIB/syncedlyrics/Genius ошибки/таймауты и закрытие под медленной сетью. Offscreen unit tests не подтверждают качество живых текстов или удобство прокрутки.

## Product decisions

None для выполненных локальных исправлений. Групповой highlight дубликатов, ручное сопоставление provider identity и смена cancellation architecture не вводились.
