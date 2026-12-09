"""Opt-in production-window probes. No mocks, providers or engine substitutions.

All measurements stay in memory until startup milestones complete. Resource
sampling is performed out of process. Timer intervals are loop proxies only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import random
import time

from PyQt6.QtCore import QCoreApplication, QEvent, QObject, QPointF, Qt, QTimer
from PyQt6.QtGui import QMouseEvent


class Probe(QObject):
    def __init__(self, app):
        super().__init__(app)
        if not os.environ.get('LITEPLAYER_DATA_DIR'):
            raise RuntimeError('PERF0 requires an isolated data profile')
        self.app = app
        self.config = json.loads(Path(os.environ['LITEPLAYER_PERF_CONFIG']).read_text())
        self.output = Path(self.config['output'])
        self.data = dict(milestones_ns={}, measurements=[], errors=[], scenario=self.config['scenario'],
                         gui_platform=app.platformName(), unavailable={
                             'frame_time': 'no compositor presentation timestamps',
                             'physical_first_audio': 'no output capture',
                             'wakeups_per_second': 'not attributable with proc counters',
                             'network_bytes': 'shared namespace cannot attribute per-process bytes'})
        self.window = None
        self.ready = False
        self.finished = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._tick)
        self.task = None
        self.input_posted = False
        self.waiting = None
        QTimer.singleShot(0, self._loop_started)
        self.watchdog = QTimer(self)
        self.watchdog.setSingleShot(True)
        self.watchdog.timeout.connect(lambda: self.fail('GUI scenario timeout'))
        self.watchdog.start(int(self.config.get('timeout', 180) * 1000))

    def _loop_started(self):
        self.data['milestones_ns']['T1'] = time.monotonic_ns()
        self._post_input()

    def attach(self, window):
        self.window = window
        window.installEventFilter(self)
        window._library_service.updated.connect(self._library_ready)
        window._library_service.search_failed.connect(lambda *args: self.fail(f'local search failed: {args}'))
        window._engine.error_occurred.connect(lambda error: self.fail(f'audio error: {error}'))
        window._library_button.clicked.connect(self._input_accepted)

    def eventFilter(self, obj, event):
        if obj is self.window and event.type() == QEvent.Type.Show:
            self.data['milestones_ns'].setdefault('T2', time.monotonic_ns())
        return False

    def _post_input(self):
        if self.window is None or not self.window._library_button.isVisible():
            self.fail('Library input target not visible at first event-loop callback')
            return
        button = self.window._library_button
        self.data['input_posted_ns'] = time.monotonic_ns()
        self.input_posted = True
        position = QPointF(button.rect().center())
        for kind, buttons in ((QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                              (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
            event = QMouseEvent(kind, position, Qt.MouseButton.LeftButton,
                                buttons, Qt.KeyboardModifier.NoModifier)
            QCoreApplication.postEvent(button, event)

    def _input_accepted(self):
        if 'T3' in self.data['milestones_ns']:
            return
        if self.window._stacked_widget.currentWidget() is not self.window._library_page:
            self.fail('posted Library input did not navigate to library')
            return
        self.data['milestones_ns']['T3'] = time.monotonic_ns()
        self._maybe_ready()

    def _library_ready(self, snapshot):
        if self.ready:
            return
        if 'error' in snapshot:
            self.fail(f'library load: {snapshot["error"]}')
            return
        count = len(snapshot.get('tracks', []))
        if count != self.config['dataset']:
            self.fail(f'library count {count} != expected {self.config["dataset"]}')
            return
        self.data['indexed_count'] = count
        self.data['library_snapshot_ns'] = time.monotonic_ns()
        self._maybe_ready()

    def _maybe_ready(self):
        if self.ready or 'T3' not in self.data['milestones_ns'] or 'library_snapshot_ns' not in self.data:
            return
        self.ready = True
        self.data['milestones_ns']['T4'] = max(self.data['milestones_ns']['T3'], self.data['library_snapshot_ns'])
        self._save('READY')
        QTimer.singleShot(0, self._begin)

    def _save(self, status):
        self.data['status'] = status
        temporary = self.output.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        temporary.replace(self.output)

    def fail(self, error):
        if self.finished:
            return
        self.data['errors'].append(str(error))
        self.finish()

    def finish(self):
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        self.watchdog.stop()
        if self.window is not None:
            self.data['timers'] = [dict(interval_ms=t.interval(), active=t.isActive(),
                                       single_shot=t.isSingleShot(), object_name=t.objectName(),
                                       parent_type=type(t.parent()).__name__)
                                   for t in self.window.findChildren(QTimer)]
            self.data['backend'] = self.window._engine.backend_identity
        from perf.terminal import publish_terminal
        self.data['status'] = 'ERROR' if self.data['errors'] else 'DONE'
        code = publish_terminal(self.config, self.data)
        if code:
            self.app.exit(code)
            return
        QTimer.singleShot(0, self.window._cleanup_and_quit if self.window else self.app.quit)

    def _begin(self):
        try:
            scenario = self.config['scenario']
            if scenario == 'startup':
                self.finish()
                return
            if scenario in ('idle_visible', 'idle_hidden', 'playback_visible', 'playback_hidden',
                            'hidden_soak', 'playback_soak', 'power'):
                self._resources(scenario)
                return
            factories = {'search': self._search, 'navigation': self._navigation,
                         'queue': self._queue, 'scroll': self._scroll,
                         'reload': self._reload}
            self.task = factories[scenario]()
            self.timer.start(0)
        except Exception as exc:
            self.fail(f'{type(exc).__name__}: {exc}')

    def _tick(self):
        try:
            delay = next(self.task)
            if delay is not None:
                self.timer.start(delay)
        except StopIteration:
            self.finish()
        except Exception as exc:
            self.fail(f'{type(exc).__name__}: {exc}')

    def _resume(self):
        if not self.finished:
            self.timer.start(0)

    def _search(self):
        w = self.window
        corpus = json.loads(Path(self.config['manifest']).read_text())['queries']
        for path in ('backend', 'global_ui', 'library_filter'):
            for index, row in enumerate(corpus):
                query = row['query']
                start = time.monotonic_ns()
                if path == 'backend':
                    results = w._library_store.tracks(query, limit=20)
                    count = len(results)
                elif path == 'library_filter':
                    # Explicitly emit even repeated values through the real slot.
                    w._library_page.filter.setText('')
                    start = time.monotonic_ns()
                    w._library_page.filter.setText(query)
                    count = w._library_page.model.rowCount()
                else:
                    w._dashboard_search.setText('')
                    completed = []
                    def done(value, results, expected=' '.join(query.split())):
                        if value == expected:
                            completed.append((len(results), time.monotonic_ns()))
                            self._resume()
                    w._library_service.search_ready.connect(done)
                    start = time.monotonic_ns()
                    w._dashboard_search.setText(query)
                    yield None
                    w._library_service.search_ready.disconnect(done)
                    if not completed:
                        raise RuntimeError('UI search resumed without matching result publication')
                    count, end = completed[-1]
                end = end if path == 'global_ui' else time.monotonic_ns()
                expected = row['expected_total' if path == 'library_filter' else 'expected_limit20']
                if count != expected:
                    raise RuntimeError(f'{path} query {index}: count {count} != {expected}')
                self.data['measurements'].append(dict(metric=f'search_{path}_ms',
                    value=(end-start)/1e6, query=query, kind=row['kind'], count=count, index=index))
                yield 0
        w._dashboard_search.clear()

    def _navigation(self):
        w = self.window
        # Local paths only; never turn this into a remote provider benchmark.
        eligible = [key for key, values in w._library_page.albums.items() if len(values) <= 200]
        if not eligible:
            raise RuntimeError('no supported local album navigation target')
        key = eligible[0]
        artist_name = w._library_page.albums[key][0]['artist']
        operations = [
            ('library', lambda: w._navigate_to_page(w._library_page), lambda: w._library_page),
            ('library_artist', lambda: w._open_local_artist(artist_name), lambda: w._artist_view_page),
            ('artist_album', lambda: w._open_local_album(key), lambda: w._album_view_page),
            ('back', w._navigate_back, lambda: w._artist_view_page),
            ('queue_open', lambda: w._navigate_to_page(w._queue_page), lambda: w._queue_page),
            ('queue_close', lambda: w._navigate_to_page(w._library_page), lambda: w._library_page)]
        self.data['unavailable']['navigation_search_result_album'] = 'not implemented; coverage pending'
        for index in range(self.config.get('operations', 204)):
            name, operation, target = operations[index % len(operations)]
            start = time.monotonic_ns()
            operation()
            handler = time.monotonic_ns()
            yield 0
            end = time.monotonic_ns()
            if w._stacked_widget.currentWidget() is not target():
                raise RuntimeError(f'navigation target mismatch: {name}')
            self.data['measurements'].extend([
                dict(metric='navigation_handler_ms', value=(handler-start)/1e6, operation=name),
                dict(metric='navigation_loop_return_ms', value=(end-start)/1e6, operation=name)])

    def _queue(self):
        from dataclasses import replace
        from uuid import UUID
        from ui.main_window import TrackMetadata
        w = self.window
        q = w._playlist
        size = self.config.get('queue_size', 100)
        tracks = [TrackMetadata(f'PERF0 {i}', 'Fixture', '', f'/perf0/queue/{i}.m4a', '',
                                queue_entry_id=str(UUID(int=i+1))) for i in range(size)]
        extra = [replace(tracks[0], title=f'Extra {i}', stream_url=f'/perf0/extra/{i}.m4a',
                         queue_entry_id=str(UUID(int=size+i+1))) for i in range(100)]
        w._navigate_to_page(w._queue_page)
        random.seed(1701)
        operations = [
            ('append_1', lambda: q.add_track(extra[0])),
            ('append_100', lambda: q.append_batch(extra)),
            ('play_next_1', lambda: q.insert_next(extra[0])),
            ('play_next_100', lambda: q.insert_next_batch(extra)),
            ('remove', lambda: q.remove_at(size-1)),
            ('remove_current', lambda: q.remove_at(q.current_index)),
            ('reorder', lambda: q.move(0, size-1)),
            ('shuffle', lambda: w._on_shuffle_toggled(True)),
            ('restore_persisted', w._restore_queue_state),
            ('clear_upcoming', lambda: q.clear_upcoming(shuffle=False)),
            ('stop_clear', w._on_clear_queue)]
        self.data['unavailable']['queue_batch_reorder'] = 'no production batch reorder API'
        self.data['queue_size'] = size
        resets = []
        w._queue_model.modelReset.connect(lambda: resets.append(time.monotonic_ns()))
        for index in range(self.config.get('operations', 550)):
            w._on_shuffle_toggled(False)
            q.set_tracks([replace(t) for t in tracks])
            w._save_queue_state()
            yield 0
            name, operation = operations[index % len(operations)]
            start_resets = len(resets)
            start = time.monotonic_ns()
            operation()
            handler = time.monotonic_ns()
            yield 0
            end = time.monotonic_ns()
            expected = size + (100 if name.endswith('_100') else 1) if name.startswith(('append', 'play_next')) else None
            if name.startswith('remove'):
                expected = size-1
            if name == 'clear_upcoming':
                expected = 1
            if name == 'stop_clear':
                expected = 0
            if expected is not None and len(q.items) != expected:
                raise RuntimeError(f'queue correctness count: {name}: {len(q.items)} != {expected}')
            if w._queue_model.rowCount() != len(q.items):
                raise RuntimeError('queue model publication differs from queue')
            if name == 'reorder' and q.items[-1].title != tracks[0].title:
                raise RuntimeError('queue reorder identity failed')
            if name == 'restore_persisted' and [t.title for t in q.items] != [t.title for t in tracks]:
                raise RuntimeError('persisted queue identity/order failed')
            if name == 'shuffle' and set(q.traversal(shuffle=True)['upcoming']) != set(range(1, size)):
                raise RuntimeError('shuffle lost queue entries')
            self.data['measurements'].extend([
                dict(metric='queue_handler_ms', value=(handler-start)/1e6, operation=name,
                     model_resets=len(resets)-start_resets),
                dict(metric='queue_loop_return_ms', value=(end-start)/1e6, operation=name)])

    def _scroll(self):
        w = self.window
        w._navigate_to_page(w._library_page)
        w._library_page.filter.clear()
        bar = w._library_page.table.verticalScrollBar()
        # Fixed 17ms schedule, documented as a loop proxy, never frame rate.
        from PyQt6.QtWidgets import QAbstractItemView
        pixel_mode = w._library_page.table.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
        step = 120 if pixel_mode else 2
        direction = 1
        start = previous = time.monotonic_ns()
        while time.monotonic_ns()-start < self.config.get('duration', 10)*1e9:
            current = bar.value()
            if current >= bar.maximum():
                direction = -1
            elif current <= bar.minimum():
                direction = 1
            bar.setValue(current+direction*step)
            yield 17
            now = time.monotonic_ns()
            interval = (now-previous)/1e6
            self.data['measurements'].append(dict(metric='scroll_loop_interval_ms', value=interval,
                delta_scroll_units=bar.value()-current, pixel_mode=pixel_mode,
                logical_pixels_per_row=w._library_page.table.verticalHeader().defaultSectionSize(),
                over_16_7ms=interval>16.7, over_33ms=interval>33))
            previous = now

    def _reload(self):
        for _ in range(self.config.get('operations', 20)):
            completed = []
            def ready(snapshot):
                completed.append(time.monotonic_ns())
                self._resume()
            self.window._library_service.updated.connect(ready)
            start = time.monotonic_ns()
            self.window._library_service.refresh()
            yield None
            self.window._library_service.updated.disconnect(ready)
            if len(self.window._library_page.tracks) != self.config['dataset']:
                raise RuntimeError('reload library count mismatch')
            self.data['measurements'].append(dict(metric='library_reload_ms', value=(completed[-1]-start)/1e6))

    def _resources(self, scenario):
        w = self.window
        playing = scenario.startswith('playback') or scenario in ('hidden_soak', 'power')
        hidden = scenario.endswith('hidden') or scenario in ('hidden_soak', 'power')
        self.data['resource_scenario'] = dict(playing=playing, hidden=hidden)
        if hidden:
            w.hide()
        if playing:
            from mutagen.mp4 import MP4
            from core.cache import StreamInfo
            source = str(Path(self.config['manifest']).parent / 'playback/tone.m4a')
            if MP4(source).info.length < self.config.get('duration', 65)+5:
                raise RuntimeError('playback corpus shorter than scenario; regenerate with --playback-seconds')
            self.started_at = time.monotonic_ns()
            w._engine.source_started.connect(self._playback_started)
            w._engine.play_stream(StreamInfo(url=source, query=source, title='PERF0 deterministic tone'))
        else:
            self._resource_ready()

    def _playback_started(self, generation):
        identity = self.window._engine.backend_identity
        self.data['backend'] = identity
        if identity != 'NATIVE':
            self.fail(f'playback must use native, observed {identity}')
            return
        self.data['measurements'].append(dict(metric='backend_playing_proxy_ms',
            value=(time.monotonic_ns()-self.started_at)/1e6, generation=generation))
        self._resource_ready()

    def _resource_ready(self):
        self.data['resources_ready_ns'] = time.monotonic_ns()
        self._save('RESOURCE_READY')
        self.resource_timer = QTimer(self)
        self.resource_timer.timeout.connect(self._resource_observation)
        self.resource_timer.start(1000)
        duration = self.config.get('duration', 65)
        QTimer.singleShot(int(duration*1000), self.finish)

    def _resource_observation(self):
        if self.finished:
            return
        w = self.window
        playing = self.data['resource_scenario']['playing']
        hidden = self.data['resource_scenario']['hidden']
        state = w._engine.get_state()
        observation = dict(timestamp_ns=time.monotonic_ns(), visible=w.isVisible(),
                           backend=w._engine.backend_identity, state=state)
        self.data.setdefault('playback_observations', []).append(observation)
        if w.isVisible() == hidden:
            self.fail('window visibility no longer matches scenario')
        if playing:
            if not state['is_playing'] or w._engine.backend_identity != 'NATIVE':
                self.fail('native playback did not remain active throughout resource window')
            prior = self.data['playback_observations']
            if len(prior)>1 and state['position_ms'] <= prior[-2]['state']['position_ms']:
                self.fail('native playback progress stalled')
