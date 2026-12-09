"""Isolated behavioral regressions; no GUI, user data, downloads or native audio.

Run: python -B -m unittest discover -s tests -p test_critical_scenarios.py -v
Actual source classes are compiled with fake Qt boundaries because the minimal
CI/audit environment may have no Qt/VLC. These tests do not certify Qt delivery
ordering, native decoder behavior or audible output.
"""
from __future__ import annotations

import ast
import copy
import importlib.util
import logging
import json
import multiprocessing
import os
import threading
import sys
import tempfile
import types
import unittest
from dataclasses import dataclass, field, replace
from enum import IntEnum
from pathlib import Path
from unittest.mock import patch
import random
import re
import hashlib
import time
from core.gapless import (FactualSuccessorSnapshot, GaplessAuthorityError, TransitionOwner,
                          product_transition, queue_mutation, engine_transaction)

ROOT = Path(__file__).resolve().parents[1]


def load_file(relative, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def source_definitions(relative, names, namespace):
    """Compile complete definitions unchanged; replace only imported boundaries."""
    tree = ast.parse((ROOT / relative).read_text(encoding="utf-8-sig"))
    nodes = [copy.deepcopy(node) for node in tree.body if getattr(node, "name", None) in names]
    module = types.ModuleType("liteplayer_test_" + relative.replace("/", "_").replace(".", "_"))
    sys.modules[module.__name__] = module
    module.__dict__.update(namespace)
    code = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)] + nodes,
                      type_ignores=[])
    exec(compile(ast.fix_missing_locations(code), str(ROOT / relative), "exec"), module.__dict__)
    return module


class Signal:
    def __init__(self, *args):
        self.events, self.slots = [], []
    def __set_name__(self, owner, name):
        self.name = name
    def __get__(self, obj, owner):
        if obj is None:
            return self
        return obj.__dict__.setdefault("_signal_" + self.name, Signal())
    def connect(self, slot, *args):
        self.slots.append(slot)
    def emit(self, *args):
        self.events.append(args)
        for slot in list(self.slots):
            slot(*args)


class Object:
    def __init__(self, *args):
        self.parent = args[0] if args else None
    def setParent(self, parent):
        self.parent = parent
    def setAutoDelete(self, value):
        self.auto_delete = value


class Pool(Object):
    def __init__(self, *args):
        super().__init__(*args)
        self.tasks = []
        self.done = True
    def setMaxThreadCount(self, *args):
        pass
    def start(self, task):
        self.tasks.append(task)
    def waitForDone(self, *args):
        return self.done


class Timer(Object):
    callbacks = []
    def __init__(self, *args):
        super().__init__(*args)
        self.timeout = Signal()
        self.active = False
    def start(self, *args):
        self.active = True
    def stop(self):
        self.active = False
    def setInterval(self, *args):
        pass
    def setSingleShot(self, *args):
        pass
    def setTimerType(self, *args):
        pass
    def isActive(self):
        return self.active
    def deleteLater(self):
        self.active = False
    @classmethod
    def singleShot(cls, delay, callback):
        cls.callbacks.append(callback)


class Url:
    def __init__(self, value=""):
        self.value = value
    @classmethod
    def fromLocalFile(cls, value):
        return cls(value)
    def isValid(self):
        return bool(self.value)
    def isEmpty(self):
        return not self.value


class Output(Object):
    def __init__(self, *args):
        super().__init__(*args)
        self.level, self.muted = 0.0, False
    def setVolume(self, value):
        self.level = value
    def volume(self):
        return self.level
    def setMuted(self, value):
        self.muted = value


class QtPlayer(Object):
    PlaybackState = types.SimpleNamespace(PlayingState=1, PausedState=2, StoppedState=0)
    MediaStatus = types.SimpleNamespace(StalledMedia=1, LoadingMedia=2, BufferingMedia=3,
        BufferedMedia=4, LoadedMedia=5, EndOfMedia=6, InvalidMedia=7, NoMedia=8)
    Error = types.SimpleNamespace(NoError=0)
    def __init__(self, *args):
        super().__init__(*args)
        for name in ("positionChanged", "durationChanged", "playbackStateChanged", "mediaStatusChanged", "errorOccurred"):
            setattr(self, name, Signal())
        self._source, self.pos, self.dur, self.status = Url(), 0, 180000, 5
        self.calls = []
    def setAudioOutput(self, value):
        self.output = value
    def setSource(self, value):
        self._source = value
        self.status = 5
    def source(self):
        return self._source
    def mediaStatus(self):
        return self.status
    def playbackState(self):
        return 1
    def error(self):
        return 1
    def errorString(self):
        return "simulated Qt error"
    def bufferProgress(self):
        return 1.0
    def play(self):
        self.calls.append("play")
    def pause(self):
        self.calls.append("pause")
    def stop(self):
        self.calls.append("stop")
    def position(self):
        return self.pos
    def duration(self):
        return self.dur
    def setPosition(self, value):
        self.pos = value
        self.calls.append(("seek", value))


class Metadata(Object):
    metadata_ready = Signal(str, dict)
    def request(self, *args):
        pass


class Equalizer:
    def __init__(self):
        self.detached = 0
    def detach_vlc_backend(self):
        self.detached += 1
    def reattach_vlc_player(self, *args):
        pass
    def reset(self):
        pass


cache = load_file("core/cache.py", "liteplayer_test_cache")
paths = load_file("utils/paths.py", "liteplayer_test_paths")
qt = types.SimpleNamespace(ConnectionType=types.SimpleNamespace(QueuedConnection=0),
                           TimerType=types.SimpleNamespace(PreciseTimer=0))
base = dict(QObject=Object, QRunnable=Object, QThreadPool=Pool, QTimer=Timer,
            FactualSuccessorSnapshot=FactualSuccessorSnapshot, GaplessAuthorityError=GaplessAuthorityError,
            TransitionOwner=TransitionOwner, product_transition=product_transition,
            queue_mutation=queue_mutation, engine_transaction=engine_transaction,
            pyqtSignal=Signal, pyqtSlot=lambda *a: lambda f: f, Qt=qt,
            logger=logging.getLogger("critical-tests"))
streamer = source_definitions("services/streamer.py", {"_Bridge", "_ResolveTask", "Streamer"},
    dict(base, StreamCache=cache.StreamCache, StreamInfo=cache.StreamInfo, replace=replace,
         Path=Path, _DRAINING_STREAMERS=set(),
         sip=types.SimpleNamespace(isdeleted=lambda task: getattr(task, "deleted", False),
                                   delete=lambda task: setattr(task, "deleted", True))))
ui = source_definitions("ui/main_window.py", {"TrackMetadata", "PlaylistManager", "MainWindow", "_playback_failure_message"},
    dict(base, dataclass=dataclass, field=field, QMainWindow=Object, StreamInfo=cache.StreamInfo,
         Path=Path, random=random, time=time, re=re, hashlib=hashlib,
         STATE_STOPPED=0, STATE_PLAYING=1, STATE_PAUSED=2, STATE_BUFFERING=3,
         REPEAT_OFF=0, REPEAT_ALL=1, REPEAT_ONE=2,
         urlparse=__import__("urllib.parse", fromlist=["urlparse"]).urlparse,
         unquote=__import__("urllib.parse", fromlist=["unquote"]).unquote))
# New pure identity boundaries stay real in the extracted-definition harness.
from uuid import uuid4, UUID
from core.durable_sources import StablePersistentSource, canonical_uuid, decode_identity, durable_track_data, safe_recovery_snapshot
from core.canonical_tracks import ProviderIdentity
ui.__dict__.update(uuid4=uuid4, UUID=UUID, replace=replace, os=__import__("os"), ProviderIdentity=ProviderIdentity,
    canonical_uuid=canonical_uuid, decode_identity=decode_identity,
    StablePersistentSource=StablePersistentSource, durable_track_data=durable_track_data,
    safe_recovery_snapshot=safe_recovery_snapshot)
eng = source_definitions("audio/engine.py", {"PlaybackState", "AudioEngine"},
    dict(base, IntEnum=IntEnum, MetadataExtractor=Metadata, EqualizerManager=Equalizer,
         QMediaPlayer=QtPlayer, QAudioOutput=Output, QUrl=Url, _VLC_AVAILABLE=False,
         BACKEND_QT="qt", BACKEND_VLC="vlc", SEEK_DEBOUNCE_MS=60,
         SEEK_SETTLE_TOLERANCE_MS=750, SEEK_GUARD_MS=500, VLC_NETWORK_CACHING_MS=1500,
         time=time, _enum_value=lambda x: x, _ALLOWED_TRANSITIONS={}))
# Read production transition table and aliases, not a duplicate test state machine.
tree = ast.parse((ROOT / "audio/engine.py").read_text())
for node in tree.body:
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and 80 < node.lineno < 133:
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), "<engine constants>", "exec"), eng.__dict__)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source, self.target = self.root / "old", self.root / "new"
        self.source.mkdir()
        self.target.mkdir()
    def migrate(self):
        # These tests deliberately migrate between temporary fixture roots.
        # An external isolation override would otherwise skip migration entirely.
        with patch.dict(os.environ):
            os.environ.pop("LITEPLAYER_DATA_DIR", None)
            with patch.object(paths, "package_root", return_value=self.source), patch.object(paths, "data_root", return_value=self.target):
                paths._migration_done = False
                paths.migrate_legacy_data()
    def test_migration_fixture_restores_external_data_override(self):
        external = self.root / "external"
        (self.source / "config.json").write_bytes(b"important")
        with patch.dict(os.environ, {"LITEPLAYER_DATA_DIR": str(external)}):
            self.migrate()
            self.assertEqual(os.environ["LITEPLAYER_DATA_DIR"], str(external))
            self.assertEqual((self.target / "config.json").read_bytes(), b"important")
            self.assertFalse((self.source / "config.json").exists())
        self.assertFalse(external.exists())
    def test_copy_failure_preserves_only_original_and_no_marker(self):
        (self.source / "config.json").write_text('{"important":1}')
        with patch.object(paths.shutil, "copy2", side_effect=OSError("disk full")):
            self.migrate()
        self.assertTrue((self.source / "config.json").is_file())
        self.assertFalse((self.target / ".migrated").exists())
    def test_partial_success_retry_and_bundled_marker(self):
        (self.source / ".migrated").write_text("bundled")
        folder = self.source / "cache"
        folder.mkdir()
        for name in ("A", "B"):
            (folder / name).write_bytes(name.encode())
        original_copy = paths.shutil.copy2
        def copy_some(src, dst):
            if src.name == "B":
                raise OSError("permission denied")
            return original_copy(src, dst)
        with patch.object(paths.shutil, "copy2", side_effect=copy_some):
            self.migrate()
        self.assertFalse((folder / "A").exists())
        self.assertEqual((self.target / "cache" / "A").read_bytes(), b"A")
        self.assertEqual((folder / "B").read_bytes(), b"B")
        self.assertFalse((self.target / "cache" / "B").exists())
        self.assertFalse((self.target / ".migrated").exists())
        self.assertFalse(paths._migration_done)
        self.migrate()
        self.assertFalse(folder.exists())
        self.assertEqual((self.target / "cache" / "A").read_bytes(), b"A")
        self.assertEqual((self.target / "cache" / "B").read_bytes(), b"B")
        self.assertTrue((self.target / ".migrated").exists())
        self.assertTrue(paths._migration_done)
        self.migrate()
        self.assertEqual(len(list((self.target / "cache").iterdir())), 2)
    def test_unwritable_data_directory_fallback_preserves_original(self):
        original = self.source / "config.json"
        original.write_bytes(b"important")
        denied = self.root / "denied"
        make_dir = Path.mkdir
        def mkdir(path, *args, **kwargs):
            if path == denied:
                raise PermissionError("data root unavailable")
            return make_dir(path, *args, **kwargs)
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(paths, "package_root", return_value=self.source), \
             patch.object(paths, "_qt_app_data_dir", return_value=None), \
             patch.object(paths, "_fallback_app_data_dir", return_value=denied), \
             patch.object(paths.tempfile, "gettempdir", return_value=str(self.root / "temporary")), \
             patch.object(Path, "mkdir", mkdir):
            paths.set_data_dir(None)
            try:
                paths.migrate_legacy_data()
                self.assertTrue(paths._data_root_is_temporary)
                self.assertEqual(original.read_bytes(), b"important")
                self.assertFalse((self.root / "temporary" / "LitePlayer" / ".migrated").exists())
            finally:
                paths.set_data_dir(None)

    def test_nonpersistent_fallback_never_consumes_legacy_settings(self):
        (self.source / "config.json").write_bytes(b"important")
        with patch.object(paths, "_data_root_is_temporary", True):
            self.migrate()
        self.assertEqual((self.source / "config.json").read_bytes(), b"important")
        self.assertFalse((self.target / ".migrated").exists())
        self.assertFalse((self.target / "config.json").exists())

    def test_conflicts_preserve_both_versions_and_identical_files(self):
        old = self.source / "cache"
        new = self.target / "cache"
        old.mkdir(); new.mkdir()
        (old / "track").write_bytes(b"old")
        (new / "track").write_bytes(b"new")
        self.assertTrue(paths._merge_tree(old, new))
        self.assertEqual({p.read_bytes() for p in new.iterdir()}, {b"old", b"new"})
        old.mkdir(); (old / "track").write_bytes(b"new")
        self.assertTrue(paths._merge_tree(old, new))
        self.assertEqual(len(list(new.iterdir())), 2)
    def test_corrupt_copy_is_not_published_or_deleted(self):
        original = self.source / "config.json"
        original.write_bytes(b"important")
        with patch.object(paths.shutil, "copy2", side_effect=lambda src, dst: dst.write_bytes(b"short")):
            self.migrate()
        self.assertEqual(original.read_bytes(), b"important")
        self.assertFalse((self.target / "config.json").exists())


class StreamerTests(unittest.TestCase):
    def setUp(self):
        self.s = streamer.Streamer()
    def test_search_and_resolve_are_independent(self):
        self.s.resolve("A"); self.s.search("X")
        with patch.object(streamer, "extract_stream", lambda q: cache.StreamInfo(q, "https://audio/A"), create=True), \
             patch.object(streamer, "extract_ytmusic_search", lambda q: [q], create=True):
            for task in self.s._pool.tasks:
                task.run()
        self.assertEqual([event[0].query for event in self.s.resolved.events], ["A"])
        self.assertEqual(self.s.search_completed.events, [(["X"],)])
        self.assertEqual(self.s._inflight, 0)
        self.assertEqual(self.s.busy_changed.events, [(True,), (False,)])
    def test_reverse_completions_only_publish_C(self):
        for name in ("A", "B", "C"):
            self.s.resolve(name)
        # Delayed queued publications can survive worker cancellation.
        for task in reversed(self.s._pool.tasks):
            self.s._on_resolved(task.token, cache.StreamInfo(task.query, "https://audio/" + task.query))
            self.s._job_done(task.token, task.mode)
        self.assertEqual([e[0].query for e in self.s.resolved.events], ["C"])
        self.assertEqual(self.s._inflight, 0)
    def test_cancel_before_and_during_run_error_and_duplicate_completion(self):
        self.s.resolve("A"); task = self.s._pool.tasks[-1]
        self.s.cancel_current_resolve(); task.run()
        self.s._job_done(task.token, task.mode)
        self.assertEqual(self.s._inflight, 0)
        self.s.resolve("B"); task = self.s._pool.tasks[-1]
        def cancelled(q):
            self.s.cancel_current_resolve()
            return cache.StreamInfo(q, "https://audio/B")
        with patch.object(streamer, "extract_stream", cancelled, create=True):
            task.run()
        self.s.resolve("C"); task = self.s._pool.tasks[-1]
        with patch.object(streamer, "extract_stream", side_effect=RuntimeError("offline"), create=True):
            task.run()
        self.assertEqual(self.s._inflight, 0)
        self.assertFalse(self.s.resolved.events)
        self.assertEqual(self.s.busy_changed.events[-1], (False,))
        self.assertEqual(self.s.playback_failed.events, [("C", "offline")])
    def test_cache_identity_and_current_token_on_sync_hit(self):
        supplied = cache.StreamCache()
        s = streamer.Streamer(supplied)
        self.assertIs(s.cache, supplied)
        supplied.put(cache.StreamInfo("A", "https://audio/A"))
        s.resolve("A"); s.search("X"); s.resolve("A")
        self.assertEqual([e[0].resolve_token for e in s.resolved.events], [1, 2])
    def test_shutdown_timeout_preserves_tasks_and_blocks_late_results(self):
        self.s.resolve("A"); self.s._pool.done = False
        self.assertFalse(self.s.shutdown(0))
        count = len(self.s._pool.tasks)
        self.s.resolve("B"); self.s.search("X")
        self.assertEqual(len(self.s._pool.tasks), count)
        self.s._on_resolved(1, cache.StreamInfo("A", "https://audio/A"))
        self.assertFalse(self.s.resolved.events)
        self.assertIn(self.s, streamer._DRAINING_STREAMERS)
        task = self.s._pool.tasks[0]; task.run()
        self.assertEqual(self.s._inflight, 0)
        self.assertFalse(getattr(task, "deleted", False))
        self.s._pool.done = True
        self.s._drain_after_shutdown()
        self.assertNotIn(self.s, streamer._DRAINING_STREAMERS)
        self.assertFalse(self.s._retired_tasks)
        self.assertTrue(task.deleted)


class FakeVLC:
    def __init__(self, play_result=0):
        self.play_result = play_result
        self.calls, self.level, self.muted, self.state = [], 80, False, "Playing"
    def stop(self): self.calls.append("stop")
    def release(self): self.calls.append("release")
    def set_media(self, media): self.calls.append("media")
    def play(self): self.calls.append("play"); return self.play_result
    def pause(self): self.calls.append("pause")
    def set_pause(self, paused): self.calls.append(("set_pause", paused)); self.state = "Paused" if paused else "Playing"
    def audio_set_mute(self, value): self.muted = value
    def audio_set_volume(self, value): self.level = value
    def get_state(self): return self.state
    def get_length(self): return 180000
    def get_time(self): return 0
    def get_media(self): return object()


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.engine = eng.AudioEngine()
        self.engine._reset_dsp_state = lambda: None
    def vlc(self, result=0):
        engine = self.engine
        engine._use_vlc = True
        mp = engine._vlc_mp = FakeVLC(result)
        media = types.SimpleNamespace(add_option=lambda *a: None, release=lambda: None)
        engine._vlc_instance = types.SimpleNamespace(media_new=lambda u: media, release=lambda: None)
        engine._vlc_poll_timer = Timer()
        engine._vlc_poll_timer.start()
        return mp
    def test_vlc_exception_and_minus_one_switch_all_transport_to_qt(self):
        for failure in ("exception", "return"):
            with self.subTest(failure=failure):
                self.setUp(); mp = self.vlc(-1 if failure == "return" else 0)
                if failure == "exception":
                    self.engine._vlc_instance.media_new = lambda u: (_ for _ in ()).throw(RuntimeError("decoder"))
                self.engine.play_stream(cache.StreamInfo("A", "https://audio/A"))
                self.assertEqual(self.engine.backend, "qt")
                self.assertEqual(self.engine._equalizer.detached, 1)
                self.assertEqual(len(self.engine.error_occurred.events), 1)
                self.assertIn("release", mp.calls)
                self.engine._state = eng.PlaybackState.PLAYING
                self.engine.pause()
                self.assertEqual(self.engine._player.calls[-1], "pause")
                self.engine._state = eng.PlaybackState.PAUSED
                self.engine.seek_ms(5000, immediate=True)
                self.assertEqual(self.engine.position(), 5000)
                self.assertEqual(self.engine.duration(), 180000)
                self.engine.play()
                self.assertEqual(self.engine._player.calls[-1], "play")
                self.engine._player.status = 6
                self.engine._on_qt_media_status(6); self.engine._on_qt_media_status(6)
                self.assertEqual(len(self.engine.playback_finished.events), 1)
    def test_vlc_error_is_visible_once_and_success_keeps_vlc(self):
        mp = self.vlc()
        self.engine.play_stream(cache.StreamInfo("A", "https://audio/A"))
        self.assertEqual(self.engine.backend, "vlc")
        mp.state = "Error"
        states = types.SimpleNamespace(Error="Error", Ended="Ended", Playing="Playing", Paused="Paused")
        with patch.object(eng, "_vlc", types.SimpleNamespace(State=states), create=True), \
             patch.object(eng, "_VLC_STATE_MAP", {"Playing": eng.PlaybackState.PLAYING}, create=True):
            self.engine._poll_vlc(); self.engine._poll_vlc()
        self.engine._on_qt_error(1, "same failed source")
        self.assertEqual(len(self.engine.error_occurred.events), 1)
        self.assertEqual(self.engine.backend, "qt")
    def test_zero_mute_user_changes_and_stale_fade(self):
        mp = self.vlc()
        # Saved preferences must not touch a freshly-created VLC player: its
        # PipeWire output does not exist until playback reaches Playing.
        self.engine.set_volume(0)
        self.assertEqual(mp.level, 80)
        self.engine._current_url = "https://audio/A"
        self.engine._state = eng.PlaybackState.PLAYING
        self.engine._restore_audio_levels()
        self.engine.set_fade_multiplier(0.3)
        self.engine.cancel_fade()
        self.assertEqual(self.engine.effective_volume(), 0)
        self.assertEqual(mp.level, 0)
        self.engine.set_volume(0.6)
        self.engine.set_muted(True)
        self.engine.play_stream(cache.StreamInfo("A", "https://audio/A"), fade_in=True)
        self.engine.cancel_fade()
        self.assertTrue(self.engine.is_muted())
        self.assertEqual(mp.level, 0)
        self.assertTrue(self.engine._output.muted)
        self.engine.set_muted(False)
        self.engine.set_fade_multiplier(0.5)
        self.engine.set_volume(0.4)
        self.assertAlmostEqual(self.engine.effective_volume(), 0.2)
        generation = self.engine.fade_generation()
        self.engine.play_stream(cache.StreamInfo("B", "https://audio/B"))
        self.engine.set_fade_multiplier(0, generation=generation)
        self.assertAlmostEqual(self.engine.effective_volume(), 0.4)
    def test_fade_in_primes_both_backends_before_play(self):
        self.engine.set_volume(0.7)
        def observe_play():
            self.assertEqual(self.engine._output.volume(), 0)
        self.engine._player.play = observe_play
        self.engine.play_stream(cache.StreamInfo("A", "https://audio/A"), fade_in=True)
        self.assertEqual(self.engine.volume(), 0.7)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.window = object.__new__(ui.MainWindow)
        self.window._playlist = ui.PlaylistManager()
        self.window._repeat_mode, self.window._shuffle = 0, False
        self.window._pending_playback = False
        self.window._playing_queue_key = None
        self.window._crossfade_enabled = False
        self.window._crossfade_timer = None
        self.window._engine = eng.AudioEngine()
        self.window._streamer = streamer.Streamer()
        self.window._player_bar = types.SimpleNamespace(clear_error=lambda: None, show_error=lambda message: None)
        self.window._current_lyrics_data = {"A": "lyrics"}
        self.window._current_now_cover_url = "coverA"
        self.actions = []
        self.window._append_log = self.actions.append
        self.window._lyrics_widget = types.SimpleNamespace(clear=lambda: self.actions.append("clear"),
            show_loading=lambda: self.actions.append("loading"))
    def queue(self):
        self.window._playlist.set_tracks([ui.TrackMetadata(name, "artist", "cover", "", name) for name in "ABC"])
    def test_play_all_preserves_order_one_batch_and_starts_A(self):
        for method in (self.window._on_album_play_all, self.window._on_playlist_play_all):
            self.window._playlist.playlist_changed.events.clear()
            method([{"title": name, "video_id": name, "duration_ms": 180000} for name in "ABC"])
            self.assertEqual([t.title for t in self.window._playlist.items], list("ABC"))
            self.assertEqual(self.window._playlist.current_index, 0)
            self.assertEqual(len(self.window._playlist.playlist_changed.events), 1)
            self.assertEqual(self.window._streamer._pool.tasks[-1].query, "https://www.youtube.com/watch?v=A")
    def test_repeat_modes_and_manual_next(self):
        self.queue()
        for mode in (0, 1, 2):
            self.window._repeat_mode = mode
            self.window._playlist.play_at_index(0)
            self.window.play_next_track()
            self.assertEqual(self.window._playlist.current_index, 1)
            self.window._playlist.play_at_index(2)
            self.window.play_next_track()
            self.assertEqual(self.window._playlist.current_index, 0 if mode == 1 else 2)
        self.window._repeat_mode = 2
        self.window._playlist.play_at_index(1)
        restarted = []
        self.window._engine.has_source = lambda: True
        self.window._engine.restart = lambda: restarted.append("restart")
        self.window._pending_playback = False  # previous source has finished loading
        self.window._on_playback_finished()
        self.assertEqual(self.window._playlist.current_index, 1)
        self.assertEqual(restarted, ["restart"])
    def test_boundaries_do_not_cancel_or_clear(self):
        self.queue()
        self.window.play_prev_track()
        self.window._playlist.play_at_index(2)
        self.window.play_next_track()
        self.assertEqual(self.actions, [])
        self.assertEqual(self.window._current_now_cover_url, "coverA")
        self.assertEqual(self.window._current_lyrics_data, {"A": "lyrics"})
        self.assertFalse(self.window._streamer._pool.tasks)
    def test_local_streaminfo_and_queue_bypass_resolver(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory) / "local.flac"
            local.write_bytes(b"test fake audio")
            info = cache.StreamInfo("", str(local))
            self.assertEqual(self.window._stream_query(info), str(local))
            track = ui.TrackMetadata("local", "artist", "", str(local), "")
            self.window._playlist.set_tracks([track])
            accepted = []
            self.window._on_track_found = accepted.append
            self.window._play_queue_item(track)
            self.assertEqual(accepted[0].url, str(local))
            self.assertFalse(self.window._streamer._pool.tasks)
    def test_shuffle_and_empty_queue(self):
        self.assertIsNone(self.window._adjacent_index(1))
        self.queue(); self.window._shuffle = True
        for _ in range(10):
            self.assertNotEqual(self.window._adjacent_index(1), self.window._playlist.current_index)
    def test_navigation_uses_page_objects_even_with_service_pages(self):
        window = self.window
        pages = [object() for _ in range(9)]
        window._playlists_page, window._current_playlist_page = pages[4], None
        shown = []
        window._stacked_widget = types.SimpleNamespace(setCurrentWidget=shown.append)
        window._navigate_to_page(pages[7]); window._navigate_to_page(pages[8])
        self.assertEqual(shown, [pages[7], pages[8]])
        tree = ast.parse((ROOT / "ui/main_window.py").read_text())
        setup = next(n for c in tree.body if isinstance(c, ast.ClassDef) and c.name == "MainWindow"
                     for n in c.body if isinstance(n, ast.FunctionDef) and n.name == "_setup_ui")
        mapping = next(n for n in setup.body if isinstance(n, ast.Assign)
                       and any(isinstance(t, ast.Attribute) and t.attr == "_nav_pages" for t in n.targets))
        values = mapping.value.args[0].args[1].elts
        self.assertEqual([n.attr for n in values][-2:], ["_lyrics_page", "_settings_page"])


class AdditionalRegressionTests(unittest.TestCase):
    def test_explicit_data_override_does_not_migrate_real_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "legacy"
            original.mkdir()
            (original / "config.json").write_text('{"value":1}')
            with patch.object(paths, "package_root", return_value=original):
                paths.set_data_dir(root / "isolated")
                try:
                    paths.cache_root()
                    self.assertTrue((original / "config.json").exists())
                finally:
                    paths.set_data_dir(None)

    def test_atomic_config_failure_and_corrupt_file_keep_original(self):
        config = load_file("utils/config.py", "liteplayer_test_config")
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "config.json"
            file.write_text('{"unrelated":123}')
            before = file.read_bytes()
            with patch.object(config.os, "replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    config.update_config_file(file, {"volume": 0})
            self.assertEqual(file.read_bytes(), before)
            config.update_config_file(file, {"volume": 0})
            self.assertEqual(json.loads(file.read_text()), {"unrelated":123, "volume":0})
            file.write_bytes(b"{damaged")
            with self.assertRaises(json.JSONDecodeError):
                config.update_config_file(file, {"volume": 80})
            self.assertEqual(file.read_bytes(), b"{damaged")

    def test_config_thread_updates_preserve_independent_keys(self):
        config = load_file("utils/config.py", "liteplayer_test_config_concurrent")
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "config.json"
            errors = []
            def update(index):
                try:
                    config.update_config_file(file, {str(index): index})
                except Exception as exc:
                    errors.append(exc)
            threads = [threading.Thread(target=update, args=(i,)) for i in range(20)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(json.loads(file.read_text()), {str(i): i for i in range(20)})

    @unittest.skipUnless(os.name == "posix", "fork-based file-lock regression is POSIX only")
    def test_config_process_updates_preserve_both_players_settings(self):
        config = load_file("utils/config.py", "liteplayer_test_config_process")
        context = multiprocessing.get_context("fork")
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "config.json"
            ready = context.Event()
            def writer(prefix):
                ready.wait(5)
                for index in range(20):
                    config.update_config_file(file, {f"{prefix}_{index}": index})
            processes = [context.Process(target=writer, args=(prefix,)) for prefix in ("A", "B")]
            try:
                for process in processes:
                    process.start()
                ready.set()
                for process in processes:
                    process.join(5)
                    self.assertEqual(process.exitcode, 0)
                self.assertEqual(json.loads(file.read_text()),
                    {f"{prefix}_{index}": index for prefix in ("A", "B") for index in range(20)})
            finally:
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                        process.join(5)

    def test_config_manager_instances_reload_before_independent_updates(self):
        config = load_file("utils/config.py", "liteplayer_test_config_instances")
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "config.json"
            first = config.ConfigManager(file)
            second = config.ConfigManager(file)
            first.set("volume", 0)
            second.set("playlist.shuffle", True)
            saved = json.loads(file.read_text())
            self.assertEqual(saved["volume"], 0)
            self.assertTrue(saved["playlist"]["shuffle"])

    def test_true_restart_from_stopped_reloads_current_source(self):
        engine = eng.AudioEngine()
        engine.play_stream(cache.StreamInfo("A", "https://audio/A"))
        engine._state = eng.PlaybackState.STOPPED
        count = engine._player.calls.count("play")
        engine.restart()
        self.assertEqual(engine._player.calls.count("play"), count + 1)
        self.assertEqual(engine._player.source().value, "https://audio/A")

    def test_stale_qt_state_position_and_eof_cannot_restore_old_values(self):
        engine = eng.AudioEngine()
        engine.play_stream(cache.StreamInfo("C", "https://audio/C"))
        engine._player.pos = 42
        engine._on_qt_position(10000)
        self.assertEqual(engine.position_changed.events[-1], (42,))
        engine._state = eng.PlaybackState.PLAYING
        engine._on_qt_playback_state(0)  # fake current player reports Playing
        self.assertEqual(engine.state, eng.PlaybackState.PLAYING)
        engine._player.status = 5
        engine._on_qt_media_status(6)
        self.assertFalse(engine.playback_finished.events)

    def test_ui_fade_zero_mute_latest_user_target_and_retired_timer(self):
        case = QueueTests()
        case.setUp()
        window, engine = case.window, case.window._engine
        window._crossfade_enabled = True
        window._crossfade_duration = 1
        engine.set_volume(0)
        with patch.object(time, "monotonic", return_value=0):
            window._start_crossfade_fade_in()
        old_timer = window._crossfade_timer
        with patch.object(time, "monotonic", return_value=0.5):
            old_timer.timeout.emit()
        self.assertEqual(engine.effective_volume(), 0)
        engine.set_volume(0.4)
        self.assertAlmostEqual(engine.effective_volume(), 0.2)
        engine.set_muted(True)
        with patch.object(time, "monotonic", return_value=1.0):
            old_timer.timeout.emit()
        self.assertEqual(engine.effective_volume(), 0)
        engine.set_muted(False)
        self.assertEqual(engine.effective_volume(), 0.4)
        with patch.object(time, "monotonic", return_value=2.0):
            window._start_crossfade_fade_out()
            retired = window._crossfade_timer
            window._stop_crossfade_timer()
            window._start_crossfade_fade_in()
        current = window._crossfade_timer
        with patch.object(time, "monotonic", return_value=3.0):
            retired.timeout.emit()
        self.assertIs(window._crossfade_timer, current)
        self.assertEqual(engine.effective_volume(), 0)

    def test_pending_manual_choice_is_not_superseded_by_old_eof(self):
        case = QueueTests(); case.setUp(); case.queue()
        window = case.window
        window.play_next_track()
        self.assertTrue(window._pending_playback)
        window._on_playback_finished()
        self.assertEqual(window._playlist.current_index, 1)
        self.assertEqual(len(window._streamer._pool.tasks), 1)

    def test_play_all_resolve_eof_chain_and_failed_next_restores_actual_row(self):
        case = QueueTests(); case.setUp()
        window = case.window
        window._on_show_track_title_from_metadata = lambda metadata: None
        window._fetch_lyrics_for_current_track = lambda: None
        window._load_history_from_db = lambda: None
        window._record_play_for_recommendations = lambda data: None
        window._update_fav_button = lambda: None
        window._db = types.SimpleNamespace(add_to_history=lambda data: None)
        window._streamer.resolved.connect(window._on_track_found)
        window._streamer.playback_failed.connect(window._on_resolve_failed)
        window._engine.playback_finished.connect(window._on_playback_finished)
        ui._get_track_metadata = lambda video_id: None
        ui.clean_track_metadata = lambda title, artist: (title, artist, "")
        def downloaded(query):
            name = query.rsplit("=", 1)[-1]
            return cache.StreamInfo(query, "https://audio/" + name, title=name, video_id=name, extractor="artist")
        with patch.object(streamer, "extract_stream", downloaded, create=True):
            window._on_album_play_all([{"title": name, "video_id": name} for name in "ABC"])
            window._streamer._pool.tasks[-1].run()
            self.assertEqual(window._engine.title, "A")
            # A manual B load fails; A keeps playing and the current row returns to A.
            window.play_next_track()
            with patch.object(streamer, "extract_stream", side_effect=RuntimeError("offline"), create=True):
                window._streamer._pool.tasks[-1].run()
            self.assertEqual(window._playlist.current_index, 0)
            self.assertFalse(window._pending_playback)
            self.assertEqual(window._engine.title, "A")
            for expected in ("B", "C"):
                window._engine._player.status = 6
                window._engine._on_qt_media_status(6)
                window._streamer._pool.tasks[-1].run()
                self.assertEqual(window._engine.title, expected)
            window._engine._player.status = 6
            before = len(window._streamer._pool.tasks)
            window._engine._on_qt_media_status(6)
            self.assertEqual(len(window._streamer._pool.tasks), before)
            self.assertEqual([item.title for item in window._playlist.items], list("ABC"))
            self.assertEqual(window._streamer._inflight, 0)

    def test_repeat_cycle_and_shuffle_persist(self):
        case = QueueTests(); case.setUp()
        window = case.window
        stored, displayed = {}, []
        window._settings = types.SimpleNamespace(setValue=lambda key, value: stored.update({key: value}))
        window._player_bar = types.SimpleNamespace(set_repeat=displayed.append, set_shuffle=lambda value: None)
        for _ in range(3):
            window._on_repeat_clicked()
        self.assertEqual(displayed, [1, 2, 0])
        self.assertEqual(stored["repeat_mode"], 0)
        window._on_shuffle_toggled(True)
        self.assertTrue(window._shuffle)
        self.assertTrue(stored["shuffle"])

    def test_clear_source_cannot_resume_old_queue_entry(self):
        engine = eng.AudioEngine()
        engine.play_stream(cache.StreamInfo("A", "https://audio/A"))
        engine.clear_source()
        self.assertFalse(engine.has_source())
        before = engine._player.calls.count("play")
        engine.play(); engine.restart()
        self.assertEqual(engine._player.calls.count("play"), before)

    def test_play_retries_selected_row_instead_of_unrelated_loaded_media(self):
        case = QueueTests(); case.setUp(); case.queue()
        window = case.window
        window._engine.play_stream(cache.StreamInfo("old", "https://audio/old"))
        window._playing_queue_key = "vid:old"
        window._on_play_clicked()
        self.assertEqual(window._streamer._pool.tasks[-1].query, "https://www.youtube.com/watch?v=A")

    def test_full_exit_waits_for_native_workers_before_quitting(self):
        case = QueueTests(); case.setUp()
        window = case.window
        thread = types.SimpleNamespace(running=True)
        thread.isRunning = lambda: thread.running
        thread.wait = lambda timeout: not thread.running
        pool = Pool(); pool.done = False
        window._shutdown_threads = [thread]
        window._shutdown_pools = [pool]
        window._streamer._pool.done = False
        background = types.SimpleNamespace(idle=False)
        background.is_idle = lambda: background.idle
        window._appearance_settings = types.SimpleNamespace(background=background)
        quits = []
        with patch.object(ui, "QCoreApplication", types.SimpleNamespace(quit=lambda: quits.append("quit")), create=True):
            window._maybe_finish_quit()
            self.assertEqual(quits, [])
            thread.running = False
            pool.done = True
            window._maybe_finish_quit()
            self.assertEqual(quits, [])
            window._streamer._pool.done = True
            window._maybe_finish_quit()
            self.assertEqual(quits, [])
            background.idle = True
            window._maybe_finish_quit()
            self.assertEqual(quits, ["quit"])
            self.assertFalse(window._shutdown_threads)
            self.assertFalse(window._shutdown_pools)

    def test_image_stop_retains_timed_out_thread_until_finished(self):
        helpers = source_definitions("ui/widgets.py", {"_stop_download_threads", "_on_download_thread_finished"}, base)
        thread = types.SimpleNamespace(running=True, deleted=False)
        thread.isRunning = lambda: thread.running
        thread.requestInterruption = lambda: None
        thread.quit = lambda: None
        thread.wait = lambda timeout: not thread.running
        thread.deleteLater = lambda: setattr(thread, "deleted", True)
        host = types.SimpleNamespace(_download_threads=[thread])
        self.assertFalse(helpers._stop_download_threads(host, 0))
        self.assertEqual(host._download_threads, [thread])
        self.assertFalse(thread.deleted)
        thread.running = False
        self.assertTrue(helpers._stop_download_threads(host, 0))
        self.assertEqual(host._download_threads, [])
        self.assertTrue(thread.deleted)

    def test_settings_restore_zero_mute_and_playback_modes(self):
        case = QueueTests(); case.setUp()
        window = case.window
        for name in ("_update_completer", "_refresh_favorites_ui", "_load_history_from_db", "_load_crossfade_settings"):
            setattr(window, name, lambda: None)
        window._crossfade_duration = 3.0
        controls = types.SimpleNamespace(blockSignals=lambda value: None, setChecked=lambda value: None,
                                         setValue=lambda value: None, setText=lambda value: None)
        window._crossfade_cb = window._crossfade_duration_slider = window._crossfade_duration_value = controls
        saved = {"volume": 0, "muted": True, "shuffle": True, "repeat_mode": 2}
        shown = {}
        window._settings = types.SimpleNamespace(value=lambda key, default, **kwargs: saved.get(key, default))
        window._player_bar = types.SimpleNamespace(
            set_volume=lambda value: shown.update(volume=value),
            set_muted=lambda value: shown.update(muted=value),
            set_shuffle=lambda value: shown.update(shuffle=value),
            set_repeat=lambda value: shown.update(repeat=value))
        window._load_settings()
        self.assertEqual(shown, {"volume": 0, "muted": True, "shuffle": True, "repeat": 2})
        self.assertEqual(window._engine.volume(), 0)
        self.assertTrue(window._engine.is_muted())
        self.assertEqual(window._engine.effective_volume(), 0)
        self.assertTrue(window._shuffle)
        self.assertEqual(window._repeat_mode, 2)

    def test_missing_local_file_and_empty_input_never_go_to_youtube(self):
        case = QueueTests(); case.setUp()
        window = case.window
        with tempfile.TemporaryDirectory() as directory:
            window._request_playback(str(Path(directory) / "missing.flac"))
        window._request_playback("")
        self.assertFalse(window._streamer._pool.tasks)
        self.assertFalse(window._pending_playback)

    def test_nonplayback_failure_does_not_touch_pending_playback_context(self):
        s = streamer.Streamer()
        s.resolve("A"); s.search("X")
        s._on_failed(1, "search", "X", "offline")
        self.assertFalse(s.playback_failed.events)
        self.assertEqual(s._generations["download"], 1)
        s._on_resolved(1, cache.StreamInfo("A", "https://audio/A"))
        self.assertEqual(s.resolved.events[0][0].query, "A")



if __name__ == "__main__":
    unittest.main()
