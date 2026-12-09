"""Refresh infrastructure only; production remote policy remains Legacy."""
from dataclasses import replace
import threading
import time
from types import SimpleNamespace
from unittest import TestCase

from PyQt6.QtCore import QThreadPool
from PyQt6.QtWidgets import QApplication
from core.canonical_tracks import Provider, ProviderIdentity
from services.playback_source_refresh import (
    LogicalPlaybackSource, RefreshedPlaybackSource, SourceRefreshCode,
    SourceRefreshError, refresh_playback_source,
)
from services.playback_preparation import NativeSourceRefreshBridge


def source(rep='140'):
    return LogicalPlaybackSource(ProviderIdentity(Provider.YOUTUBE, 'owned'), rep,
                                 (('codec', 'aac'), ('rate', '44100')))


def resolve(operation, item=None, cancelled=None, deadline=None):
    return refresh_playback_source(item or source(), 'Forbidden', operation,
        cancelled=cancelled or threading.Event(), deadline=deadline or time.monotonic()+5)


class RefreshContractTests(TestCase):
    def test_identity_excludes_transport_but_preserves_representation(self):
        a=RefreshedPlaybackSource(source(), 'https://example.test/a?signature=SECRET')
        b=RefreshedPlaybackSource(source(), 'https://cdn.example.test/b')
        self.assertEqual(a.source.key,b.source.key)
        self.assertNotEqual(a.source.key,source('141').key)
        self.assertEqual(len(a.source.key),32)

    def test_renewal_uses_the_existing_selected_provider_identity(self):
        from core.playback_source_resolver import PlaybackSelection, CandidateEvaluation, PlaybackEligibility, ResolutionReason
        selected=CandidateEvaluation(source().identity,PlaybackEligibility.ELIGIBLE,0,(ResolutionReason.SELECTED,))
        logical=LogicalPlaybackSource.from_selection(PlaybackSelection(selected,(selected,)), '140')
        self.assertEqual(logical.identity,source().identity)

    def test_signed_url_and_credentials_are_redacted(self):
        a=RefreshedPlaybackSource(source(), 'https://example.test/?signature=SECRET', (('Authorization','TOKEN'),('Cookie','COOKIE')))
        for secret in ['SECRET','TOKEN','COOKIE','Authorization']:
            self.assertNotIn(secret,repr(a))

    def test_same_source_new_url_or_headers_are_allowed(self):
        for url in ['https://example.test/a','https://cdn.example.test/b']:
            a=RefreshedPlaybackSource(source(),url,(('Authorization','renewed'),))
            self.assertEqual(resolve(lambda *args,**kwargs:a),a)

    def test_wrong_source_is_typed(self):
        wrong=replace(source(),identity=ProviderIdentity(Provider.YOUTUBE,'other'))
        with self.assertRaises(SourceRefreshError) as error:
            resolve(lambda *a,**k:RefreshedPlaybackSource(wrong,'https://example.test'))
        self.assertEqual(error.exception.code,SourceRefreshCode.SOURCE_MISMATCH)

    def test_different_representation_and_characteristics_are_rejected(self):
        for wrong in [source('141'),replace(source(),characteristics=(('rate','48000'),))]:
            with self.assertRaises(SourceRefreshError) as error:
                resolve(lambda *a,**k:RefreshedPlaybackSource(wrong,'https://example.test'))
            self.assertEqual(error.exception.code,SourceRefreshCode.REPRESENTATION_MISMATCH)

    def test_provider_exception_does_not_expose_url(self):
        def provider(*a,**k):raise ValueError('https://secret.test/?token=SECRET')
        with self.assertRaises(SourceRefreshError) as error:resolve(provider)
        self.assertEqual(str(error.exception),'ProviderUnavailable')
        self.assertIsNone(error.exception.__cause__)

    def test_malformed_url_and_headers_rejected(self):
        for url in ['file:///tmp/a','https://user:secret@example.test','https://example.test/#token']:
            with self.assertRaises(SourceRefreshError):RefreshedPlaybackSource(source(),url)
        with self.assertRaises(SourceRefreshError):RefreshedPlaybackSource(source(),'https://example.test',(('Cookie','x\ny'),))

    def test_cancel_and_deadline_dominate_success(self):
        event=threading.Event();event.set()
        with self.assertRaises(SourceRefreshError) as error:resolve(lambda *a,**k:None,cancelled=event)
        self.assertEqual(error.exception.code,SourceRefreshCode.CANCELLED)
        with self.assertRaises(SourceRefreshError) as error:resolve(lambda *a,**k:RefreshedPlaybackSource(source(),'https://example.test'),deadline=time.monotonic()-1)
        self.assertEqual(error.exception.code,SourceRefreshCode.TIMEOUT)

    def test_missing_or_malformed_result_is_typed(self):
        for result,code in [(None,SourceRefreshCode.NO_SOURCE),('secret',SourceRefreshCode.MALFORMED_CANDIDATE)]:
            with self.assertRaises(SourceRefreshError) as error:resolve(lambda *a,**k:result)
            self.assertEqual(error.exception.code,code)


class RefreshBridgeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.pool=QThreadPool();self.pool.setMaxThreadCount(2);self.effects=[]
        self.player=SimpleNamespace(
            try_apply_refreshed_source=lambda *a:self.effect('apply',a),
            try_reject_source_refresh=lambda *a:self.effect('reject',a))
        self.authority=SimpleNamespace(request_id=1,generation=1,source_revision=1,
            source_key=list(source().key),reason='Forbidden',resume_position_ns=100)
        self.bridge=None

    def effect(self,kind,args):
        self.effects.append((kind,args));return SimpleNamespace(poll=lambda:True)

    def tearDown(self):
        if self.bridge:self.bridge.close()
        self.assertTrue(self.pool.waitForDone(2000))
        self.app.processEvents()

    def spin(self,predicate):
        end=time.monotonic()+2
        while time.monotonic()<end:
            self.app.processEvents()
            if predicate():return
            time.sleep(.001)
        self.fail('refresh bridge timeout')

    def test_resolver_runs_off_gui_and_single_flight(self):
        threads=[]
        def provider(*a,**k):
            threads.append(threading.get_ident());time.sleep(.02)
            return RefreshedPlaybackSource(source(),'https://example.test')
        self.bridge=NativeSourceRefreshBridge(self.player,source(),provider,self.pool)
        snapshot=SimpleNamespace(refresh_request=self.authority)
        for _ in range(3000):self.bridge.observe(snapshot)
        self.spin(lambda:bool(self.effects))
        self.assertEqual(len(threads),1);self.assertNotEqual(threads[0],threading.get_ident())
        self.assertEqual(self.effects[0][0],'apply');self.assertEqual(self.bridge.telemetry['requests'],1)

    def test_replacement_and_shutdown_discard_slow_result(self):
        for close in [False,True]:
            ready=threading.Event()
            def provider(*a,**k):ready.wait(.5);return RefreshedPlaybackSource(source(),'https://example.test')
            self.bridge=NativeSourceRefreshBridge(self.player,source(),provider,self.pool)
            self.bridge.observe(SimpleNamespace(refresh_request=self.authority))
            if close:self.bridge.close()
            else:self.bridge.observe(SimpleNamespace(refresh_request=None))
            ready.set();self.assertTrue(self.pool.waitForDone(1000));self.app.processEvents()
            self.assertFalse(self.effects);self.bridge.close()

    def test_track_rebinding_reuses_one_observer_and_retires_old_operation(self):
        started=threading.Event()
        def old_provider(*args,**kwargs):
            started.set();kwargs['cancelled'].wait(1)
            return RefreshedPlaybackSource(source(),'https://example.test/old')
        self.bridge=NativeSourceRefreshBridge(self.player,source(),old_provider,self.pool)
        self.bridge.observe(SimpleNamespace(refresh_request=self.authority))
        self.spin(started.is_set)
        fresh=source('new-track-encode')
        def new_provider(*a,**k):return RefreshedPlaybackSource(fresh,'https://example.test/new')
        self.bridge.bind_source(fresh,new_provider)
        authority=SimpleNamespace(request_id=2,generation=2,source_revision=1,source_key=list(fresh.key),reason='Forbidden',resume_position_ns=0)
        snapshot=SimpleNamespace(refresh_request=authority)
        end=time.monotonic()+2
        while not self.effects and time.monotonic()<end:
            self.app.processEvents();self.bridge.observe(snapshot);time.sleep(.001)
        self.assertEqual(len(self.effects),1)
        self.assertIs(self.effects[0][1][0],authority)
        self.assertEqual(self.effects[0][1][2],'https://example.test/new')

    def test_destroyed_qobject_parent_does_not_block_explicit_close(self):
        from PyQt6.QtCore import QObject
        from PyQt6 import sip
        parent=QObject();ready=threading.Event()
        def provider(*a,**k):ready.wait(.5);return RefreshedPlaybackSource(source(),'https://example.test')
        self.bridge=NativeSourceRefreshBridge(self.player,source(),provider,self.pool,parent)
        self.bridge.observe(SimpleNamespace(refresh_request=self.authority))
        sip.delete(parent);self.bridge.close();ready.set()
        self.assertTrue(self.pool.waitForDone(1000));self.app.processEvents();self.assertFalse(self.effects)

    def test_safe_resolver_failure_reaches_native(self):
        def provider(*a,**k):raise RuntimeError('secret')
        self.bridge=NativeSourceRefreshBridge(self.player,source(),provider,self.pool)
        self.bridge.observe(SimpleNamespace(refresh_request=self.authority));self.spin(lambda:bool(self.effects))
        self.assertEqual(self.effects[0],('reject',(self.authority,'ProviderUnavailable')))
