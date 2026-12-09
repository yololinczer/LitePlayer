"""Statistics/recommendations: isolated SQLite and real Qt, no live API calls."""
import sqlite3
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.sip import delete

import test_critical_scenarios as c
import test_playback_scenarios as playback
from core.database import DatabaseManager
from core.recommendations import (
    PlayStatsStore, RecommendationEngine, RecommendationService, Recommendation,
    TrackStat, LastFmSimilarArtists, DeezerSimilarArtists, _normalise_artist,
)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.path=Path(self.temp.name)/'test.db'
        self.db=DatabaseManager(self.path); self.store=PlayStatsStore(self.path)
    def tearDown(self): self.temp.cleanup()
    def sql(self,sql,args=()):
        with sqlite3.connect(self.path) as conn: conn.execute(sql,args)
    def test_local_paths_symlink_same_titles_and_remote_are_distinct(self):
        a=Path(self.temp.name)/'a.flac'; a.write_bytes(b'fake'); link=Path(self.temp.name)/'link.flac'; link.symlink_to(a)
        for source in (a,link,Path(self.temp.name)/'b.flac'):
            self.store.record_play({'stream_url':str(source),'title':'Same','artist':'Artist'})
        self.store.record_play({'video_id':'remote','title':'Same','artist':'Artist'})
        stats=self.store.all_stats()
        self.assertEqual(len(stats),3)
        self.assertEqual(next(x.play_count for x in stats if x.video_id=='local:'+str(a)),2)
    def test_explicit_source_identity_wins_over_metadata_and_video(self):
        self.store.record_play({'track_id':'youtube:A','video_id':'wrong','title':'Original','artist':'Artist'})
        self.store.record_play({'track_id':'youtube:A','video_id':'wrong','title':'Updated','artist':'Artist'})
        self.store.record_play({'video_id':'B','title':'Updated','artist':'Other'})
        self.assertEqual([(x.video_id,x.play_count) for x in self.store.all_stats()],[('youtube:A',2),('youtube:B',1)])
    def test_backfill_history_once_favourites_not_fabricated_plays(self):
        self.db.add_to_history({'video_id':'A','title':'A','artist':'Artist'})
        self.db.toggle_favorite({'video_id':'B','title':'B','artist':'Artist'})
        self.assertEqual(self.store.backfill_from_history(),1)
        self.assertEqual(self.store.backfill_from_history(),0)
        self.assertEqual(self.store.backfill_from_history(force=True),0)
        stats={x.video_id:x for x in self.store.all_stats()}
        self.assertEqual(stats['youtube:A'].play_count,1)
        self.assertEqual(stats['youtube:B'].play_count,0)
        self.assertTrue(stats['youtube:B'].is_favourite)
        self.assertEqual(RecommendationEngine(self.store).artist_affinity()[0].play_count,1)
    def test_canonical_local_favourite_and_history_backfill(self):
        local=Path(self.temp.name)/'local.flac'
        data={'stream_url':str(local),'title':'local','artist':'Artist'}
        self.db.add_to_history(data); self.db.toggle_favorite(data)
        self.store.backfill_from_history()
        stat=self.store.all_stats()[0]
        self.assertEqual(stat.video_id,'local:'+str(local)); self.assertTrue(stat.is_favourite)
    def test_old_raw_ids_normalized_once_counts_preserved(self):
        self.sql('INSERT INTO play_stats(video_id,title,artist,play_count,last_played_at) VALUES(?,?,?,?,?)',('A','A','Artist',3,10))
        self.sql('INSERT INTO play_stats(video_id,title,artist,play_count,last_played_at) VALUES(?,?,?,?,?)',('youtube:A','A','Artist',2,20))
        store=PlayStatsStore(self.path)
        self.assertEqual([(x.video_id,x.play_count,x.last_played_at) for x in store.all_stats()],[('youtube:A',5,20)])
        self.assertEqual(PlayStatsStore(self.path).all_stats()[0].play_count,5)
    def test_old_metadata_surrogate_not_treated_as_local_path(self):
        self.sql('INSERT INTO play_stats(video_id,title,artist,play_count) VALUES(?,?,?,?)',('local:artist|song','Song','Artist',2))
        stat=PlayStatsStore(self.path).all_stats()[0]
        self.assertEqual(stat.video_id,'legacy:artist|song')
        payload=Recommendation(stat.video_id,stat.title,stat.artist).to_dict()
        self.assertEqual(payload['stream_url'],''); self.assertEqual(payload['video_id'],'')
    def test_legacy_count_merge_cannot_overflow_sqlite_integer(self):
        for key in ('A', 'youtube:A'):
            self.sql('INSERT INTO play_stats(video_id,play_count) VALUES(?,?)', (key, 2**63 - 1))
        self.assertEqual(PlayStatsStore(self.path).all_stats()[0].play_count, 2**63 - 1)
    def test_corrupt_counts_timestamps_and_cache_do_not_poison_other_rows(self):
        self.store.record_play({'video_id':'good','title':'Good','artist':'Artist'})
        self.sql('INSERT INTO play_stats(video_id,title,artist,play_count,last_played_at) VALUES(?,?,?,?,?)',('bad','Bad','Artist','broken','NaN'))
        self.sql('INSERT INTO similar_artists_cache VALUES(?,?,?)',('artist','broken json','bad time'))
        stats=self.store.all_stats(); self.assertEqual(len(stats),2)
        bad=next(x for x in stats if x.video_id=='youtube:bad')
        self.assertEqual((bad.play_count,bad.last_played_at),(0,0))
        self.assertIsNone(self.store.get_cached_similar('Artist'))
        self.assertIsInstance(RecommendationEngine(self.store).recommend_for_you(),list)
    def test_no_per_play_row_growth(self):
        for _ in range(30): self.store.record_play({'video_id':'A','title':'A','artist':'Artist'})
        self.assertEqual(len(self.store.all_stats()),1); self.assertEqual(self.store.all_stats()[0].play_count,30)
    def test_cache_ttl_and_expired_pruning(self):
        with patch('core.recommendations.time.time',return_value=1): self.store.cache_similar('Old',['A'])
        with patch('core.recommendations.time.time',return_value=700000):
            self.assertIsNone(self.store.get_cached_similar('Old')); self.store.cache_similar('New',['B'])
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM similar_artists_cache').fetchone()[0],1)
    def test_recommendation_payload_preserves_local_and_remote_source(self):
        for identity in ('youtube:A','local:/tmp/music.flac'):
            data=Recommendation(identity,'Title','Artist').to_dict()
            self.assertEqual(data['track_id'],identity)
            metadata=c.ui.MainWindow._metadata_from_data(data)
            self.assertEqual(metadata.track_id,identity)
            if identity.startswith('youtube:'): self.assertEqual(data['video_id'],'A')
            else: self.assertEqual(data['video_id'],''); self.assertTrue(data['stream_url'])


class RankingTests(unittest.TestCase):
    def engine(self,stats,provider=None):
        store=types.SimpleNamespace(all_stats=lambda:list(stats),get_cached_similar=lambda artist:None,
                                   cache_similar=lambda *args:None)
        return RecommendationEngine(store,provider)
    def test_empty_and_single_recent_history(self):
        self.assertEqual(self.engine([]).recommend_for_you(),[])
        with patch('core.recommendations.time.time',return_value=100):
            self.assertEqual(self.engine([TrackStat('A','A','Artist',play_count=1,last_played_at=100)]).recommend_for_you(),[])
    def test_recent_suppression_boundary(self):
        with patch('core.recommendations.time.time',return_value=100000):
            stats=[TrackStat('recent','Recent','Artist',play_count=1,last_played_at=99999),
                   TrackStat('old','Old','Artist',play_count=1,last_played_at=78400)]
            result=self.engine(stats).recommend_for_you()
        self.assertEqual([r.video_id for r in result],['old'])
    def test_ties_and_duplicate_sources_deterministic(self):
        stats=[TrackStat('B','Same','Artist',play_count=1,last_played_at=1),
               TrackStat('A','Same','Artist',play_count=1,last_played_at=1),
               TrackStat('youtube:A','Same','Artist',play_count=1,last_played_at=1)]
        with patch('core.recommendations.time.time',return_value=100000):
            a=self.engine(stats).recommend_for_you(); b=self.engine(list(reversed(stats))).recommend_for_you()
        self.assertEqual([r.video_id for r in a],[r.video_id for r in b])
        self.assertEqual(len(a),2)
    def test_mix_excludes_canonical_seed_and_dedups_multiple_sources(self):
        stats=[TrackStat('youtube:A','A','Artist',play_count=2,last_played_at=1),
               TrackStat('youtube:B','B','Artist',play_count=1,last_played_at=1)]
        with patch('core.recommendations.time.time',return_value=100000):
            result=self.engine(stats).build_mix({'video_id':'A','artist':'Artist'})
        self.assertEqual([r.video_id for r in result],['youtube:B'])
        self.assertEqual(self.engine(stats).build_mix({'video_id':'A','artist':'Artist'},limit=-1),[])
    def test_artist_normalization_case_spaces_and_earliest_collaboration(self):
        for artist in ('Artist',' artist ','ARTIST - Topic','Artist feat. Guest, Other','Artist & Other','Artist ft. Guest'):
            self.assertEqual(_normalise_artist(artist),'artist')
    def test_repeat_weighting_is_existing_linear_contract(self):
        with patch('core.recommendations.time.time',return_value=100):
            one=self.engine([TrackStat('A','A','Artist',play_count=1,last_played_at=100)]).artist_affinity()[0]
            twenty=self.engine([TrackStat('A','A','Artist',play_count=20,last_played_at=100)]).artist_affinity()[0]
        self.assertEqual(twenty.score,20*one.score)
    def test_invalid_tunables_rejected(self):
        store=types.SimpleNamespace(all_stats=lambda:[])
        for kwargs in ({'half_life_days':float('nan')},{'favourite_weight':float('inf')},{'cooldown_hours':-1}):
            with self.assertRaises(ValueError): RecommendationEngine(store,**kwargs)
    def test_failure_not_negative_cached_and_retry_works(self):
        cached=[]; calls=[]
        def lookup(artist,limit):
            calls.append(artist)
            if len(calls)==1: raise TimeoutError('offline')
            return ['Other']
        engine=self.engine([],types.SimpleNamespace(name='fake',similar_artists=lookup))
        engine._store.cache_similar=lambda *args:cached.append(args)
        with self.assertRaises(TimeoutError): engine.similar_artist_names('Artist')
        self.assertEqual(cached,[]); self.assertEqual(engine.similar_artist_names('Artist'),['Other'])
    def test_http_200_api_error_not_empty_success(self):
        for provider in (LastFmSimilarArtists('fake'),DeezerSimilarArtists()):
            with patch('core.recommendations._http_get_json',return_value={'error':{'message':'failed'}}):
                with self.assertRaises(RuntimeError): provider.similar_artists('Artist')


class FakePool:
    def __init__(self): self.tasks=[]
    def start(self,task): self.tasks.append(task)
    def clear(self): self.tasks=[]
    def waitForDone(self,timeout): return True


class AsyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.service=RecommendationService(types.SimpleNamespace())
        self.service._pool=FakePool(); self.ready=[]; self.errors=[]
        self.service.recommendations_ready.connect(lambda tag,rows:self.ready.append((tag,rows)))
        self.service.recommendations_failed.connect(lambda tag,error:self.errors.append((tag,error)))
    def tearDown(self):
        self.service.shutdown(0); self.app.processEvents(); delete(self.service)
    def submit(self,name):
        self.service._submit('mix',lambda:[Recommendation(name,name,'Artist')])
        return self.service._pool.tasks[-1]
    def test_b_returns_then_late_a_is_ignored(self):
        a=self.submit('A'); a._is_current=lambda:True
        b=self.submit('B'); b.run(); a.run(); self.app.processEvents()
        self.assertEqual(len(self.ready),1); self.assertEqual(self.ready[0][1][0]['video_id'],'B')
        self.assertEqual(self.service.states['mix'],'READY')
    def test_invalidation_before_next_request_and_old_error(self):
        task=self.submit('A'); token=self.service._generations['mix']
        self.service.invalidate(); task.run()
        self.service._signals.failed.emit('mix',token,'old'); self.app.processEvents()
        self.assertEqual(self.ready,[]); self.assertEqual(self.errors,[])
        self.assertEqual(self.service.states['mix'],'IDLE')
    def test_error_keeps_previous_results_and_retry(self):
        self.submit('A').run(); self.app.processEvents()
        def fail(): raise RuntimeError('offline')
        self.service._submit('mix',fail); self.service._pool.tasks[-1].run(); self.app.processEvents()
        self.assertEqual(self.service.states['mix'],'ERROR')
        self.assertEqual(self.service.results['mix'][0]['video_id'],'A')
        self.submit('B').run(); self.app.processEvents()
        self.assertEqual(self.service.states['mix'],'READY')
    def test_bad_serialization_is_error_and_empty_is_distinct(self):
        self.service._submit('mix',lambda:[object()]); self.service._pool.tasks[-1].run(); self.app.processEvents()
        self.assertEqual(self.service.states['mix'],'ERROR')
        self.service._submit('mix',lambda:[]); self.service._pool.tasks[-1].run(); self.app.processEvents()
        self.assertEqual(self.service.states['mix'],'EMPTY')
    def test_worker_result_delivered_only_in_gui_thread(self):
        received=[]; main=threading.get_ident()
        self.service.recommendations_ready.connect(lambda *args:received.append(threading.get_ident()))
        task=self.submit('A'); worker=threading.Thread(target=task.run); worker.start(); worker.join()
        self.assertEqual(received,[]); self.app.processEvents(); self.assertEqual(received,[main])
    def test_shutdown_ignores_queued_result_and_rejects_new_requests(self):
        self.submit('A').run(); self.service.shutdown(0); self.app.processEvents()
        self.assertEqual(self.ready,[])
        self.service.request_for_you(); self.assertEqual(self.service._pool.tasks,[])
    def test_seed_is_copied_and_tags_are_independent(self):
        seeds=[]
        self.service._engine=types.SimpleNamespace(build_mix=lambda seed,limit:seeds.append(seed) or [],recommend_for_you=lambda limit:[])
        seed={'video_id':'A','artist':'Artist'}; self.service.request_mix(seed); seed['video_id']='B'
        self.service.request_for_you()
        for task in self.service._pool.tasks: task.run()
        self.app.processEvents(); self.assertEqual(seeds[0]['video_id'],'A')
        self.assertEqual(set(self.service.states),{'mix','for_you'})


class PlaybackStatsTests(unittest.TestCase):
    def setUp(self):
        self.case=playback.WindowPlaybackTests(); self.case.setUp(); self.window=self.case.window
        self.temp=tempfile.TemporaryDirectory(); self.store=PlayStatsStore(Path(self.temp.name)/'stats.db')
        self.window._record_play_for_recommendations=self.store.record_play
    def tearDown(self): self.temp.cleanup()
    def test_real_store_one_start_resume_seek_and_repeat_restart(self):
        self.case.resolve_current(); engine=self.window._engine
        self.assertEqual(self.store.all_stats(),[])
        engine.source_started.emit(engine.source_generation())
        engine._set_state(c.eng.PlaybackState.PLAYING,from_backend=True)
        engine._set_state(c.eng.PlaybackState.PAUSED,from_backend=True)
        engine.seek_ms(0,immediate=True); engine._set_state(c.eng.PlaybackState.PLAYING,from_backend=True)
        self.assertEqual(self.store.all_stats()[0].play_count,1)
        self.window._repeat_mode=2; self.window._on_playback_finished()
        engine._set_state(c.eng.PlaybackState.PLAYING,from_backend=True)
        engine.source_started.emit(engine.source_generation())
        self.assertEqual(self.store.all_stats()[0].play_count,2)
    def test_history_failure_does_not_suppress_stats(self):
        def fail(data): raise sqlite3.OperationalError('locked history')
        self.window._db.add_to_history=fail
        self.case.resolve_current(); self.window._engine.source_started.emit(self.window._engine.source_generation())
        self.assertEqual(self.store.all_stats()[0].play_count,1)
    def test_resolve_failure_is_not_a_play(self):
        self.window._request_playback('A'); self.window._on_resolve_failed('A','offline')
        self.assertEqual(self.store.all_stats(),[])

    def test_manual_restart_new_generation_counts_once(self):
        self.case.resolve_current(); engine=self.window._engine
        engine.source_started.emit(engine.source_generation())
        old=engine.source_generation(); engine.restart()
        self.assertGreater(engine.source_generation(),old)
        engine.source_started.emit(old)
        self.assertEqual(self.store.all_stats()[0].play_count,1)
        engine.source_started.emit(engine.source_generation())
        engine.source_started.emit(engine.source_generation())
        self.assertEqual(self.store.all_stats()[0].play_count,2)


class NativePoolShutdownTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def test_shutdown_during_running_task_does_not_publish_or_destroy_pool_early(self):
        started=threading.Event(); release=threading.Event(); thread_ids=[]
        def compute(limit):
            thread_ids.append(threading.get_ident()); started.set(); release.wait(2)
            return [Recommendation('A','A','Artist')]
        service=RecommendationService(types.SimpleNamespace(recommend_for_you=compute))
        received=[]; service.recommendations_ready.connect(lambda *args:received.append(args))
        service.request_for_you()
        self.assertTrue(started.wait(1)); service.shutdown(0)
        release.set(); self.assertTrue(service._pool.waitForDone(1000)); self.app.processEvents()
        self.assertEqual(received,[]); self.assertNotEqual(thread_ids[0],threading.get_ident())
        delete(service)
    def test_actual_pool_success_is_delivered_on_main_thread(self):
        service=RecommendationService(types.SimpleNamespace(recommend_for_you=lambda limit:[Recommendation('A','A','Artist')]))
        received=[]; service.recommendations_ready.connect(lambda *args:received.append(threading.get_ident()))
        service.request_for_you(); self.assertTrue(service._pool.waitForDone(1000))
        self.assertEqual(received,[]); self.app.processEvents()
        self.assertEqual(received,[threading.get_ident()]); service.shutdown(0); delete(service)


class ContextInvalidationTests(unittest.TestCase):
    def test_context_invalidates_on_track_change_confirmed_start_and_favourites(self):
        case=playback.WindowPlaybackTests(); case.setUp(); window=case.window
        invalidations=[]; window._recommendations=types.SimpleNamespace(invalidate=lambda:invalidations.append(True))
        window._prepare_track_change(); self.assertEqual(len(invalidations),1)
        case.resolve_current(); before=len(invalidations)
        window._engine.source_started.emit(window._engine.source_generation())
        window._engine.source_started.emit(window._engine.source_generation())
        self.assertEqual(len(invalidations),before+1)
        window._refresh_favorites_ui(); self.assertEqual(len(invalidations),before+2)


class ExtraIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def test_ready_result_invalidated_when_context_changes(self):
        service=RecommendationService(types.SimpleNamespace())
        service._pool=FakePool()
        service._submit('mix',lambda:[Recommendation('A','A','Artist')])
        service._pool.tasks[0].run(); self.app.processEvents()
        self.assertEqual(service.states['mix'],'READY')
        service.invalidate()
        self.assertEqual(service.states['mix'],'IDLE'); self.assertNotIn('mix',service.results)
        service.shutdown(0); delete(service)
    def test_invalid_identity_row_does_not_destroy_valid_stats(self):
        with tempfile.TemporaryDirectory() as directory:
            store=PlayStatsStore(Path(directory)/'stats.db')
            store.record_play({'video_id':'A','title':'A','artist':'Artist'})
            with sqlite3.connect(store.db_path) as conn:
                conn.execute('INSERT INTO play_stats(video_id,play_count,last_played_at) VALUES(?,?,?)',('', '9'*400, 'inf'))
            self.assertEqual([s.video_id for s in store.all_stats()],['youtube:A'])
    def test_cache_valid_negative_and_corrupt_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            store=PlayStatsStore(Path(directory)/'stats.db')
            store.cache_similar('Artist',[]); self.assertEqual(store.get_cached_similar('Artist'),[])
            with sqlite3.connect(store.db_path) as conn:
                conn.execute('UPDATE similar_artists_cache SET payload=?',('partial {',))
            self.assertIsNone(store.get_cached_similar('Artist'))
    def test_limit_boundary_no_network_for_empty_request(self):
        provider=types.SimpleNamespace(name='fake',similar_artists=lambda *args,**kwargs:self.fail('unexpected network'))
        store=types.SimpleNamespace(all_stats=lambda:[],get_cached_similar=lambda artist:None)
        engine=RecommendationEngine(store,provider)
        self.assertEqual(engine.similar_artist_names('Artist',limit=0),[])
        self.assertEqual(engine.build_mix({'artist':'Artist'},limit=-1),[])


class SubmitFailureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def test_submission_error_finishes_loading_and_retry_works(self):
        service=RecommendationService(types.SimpleNamespace(recommend_for_you=lambda limit:[]))
        def fail(task): raise RuntimeError('pool unavailable')
        service._pool=types.SimpleNamespace(start=fail)
        service.request_for_you(); self.assertEqual(service.states['for_you'],'ERROR')
        service._pool=FakePool(); service.request_for_you(); service._pool.tasks[-1].run(); self.app.processEvents()
        self.assertEqual(service.states['for_you'],'EMPTY'); service.shutdown(0); delete(service)
