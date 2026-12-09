"""Small source-menu composition owner; no queue traversal or media hot path."""
from dataclasses import replace
from contextlib import closing
from pathlib import Path
import threading
import time
from PyQt6.QtCore import QObject, QRunnable, Qt, pyqtSignal
from PyQt6.QtWidgets import QMenu
from audio.source_shift import SourceShiftBinding, SourceShiftController, SourceShiftState
from core.canonical_tracks import Provider, has_playback_association, native_playback_identity
from core.playback_orchestration import transport_query
from core.source_shift import CandidateState, SourceShiftCandidateService, SourceShiftError
from services.playback_source_refresh import LogicalPlaybackSource, RefreshedPlaybackSource


class _ReadStore:
    def __init__(self,path):self.path=Path(path)
    def get(self,canonical_id):
        import sqlite3
        from core.canonical_store import CanonicalTrackStore
        try:
            with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.05)) as conn:
                conn.row_factory=sqlite3.Row
                conn.execute('PRAGMA query_only=ON');conn.execute('BEGIN')
                return CanonicalTrackStore._get(conn,canonical_id)
        except sqlite3.Error:
            raise SourceShiftError('SourceShiftMappingUnavailable') from None

    def unsafe_sources(self,track):
        import sqlite3
        from core.canonical_tracks import ProviderIdentity
        try:
            with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.05)) as conn:
                conn.execute('PRAGMA query_only=ON')
                rows=conn.execute('''SELECT provider,provider_id,entity_type FROM canonical_mapping_metadata
                    WHERE canonical_id=? AND (had_contradictions=1 OR override_warning=1)
                    UNION SELECT provider,provider_id,entity_type FROM canonical_mapping_rejections
                    WHERE canonical_id=?''',(track.canonical_id,track.canonical_id)).fetchall()
                return frozenset(native_playback_identity(ProviderIdentity(*row)) for row in rows)
        except sqlite3.Error:
            raise SourceShiftError('SourceShiftMappingUnavailable') from None

    def validate_source_shift_pair(self,authority):
        unsafe=self.unsafe_sources(authority.track)
        if authority.current in unsafe or authority.target in unsafe:
            raise SourceShiftError('SourceShiftKnownMappingContradiction')


class _Signals(QObject):
    done=pyqtSignal(object,object)


class _Resolve(QRunnable):
    def __init__(self,token,source,signals):
        super().__init__();self.token=token;self.source=source;self.signals=signals
        self.cancelled=threading.Event()
    def run(self):
        result=None
        try:
            if not self.cancelled.is_set():
                from services.streamer import resolve_playable_stream
                info=resolve_playable_stream(transport_query(self.source.identity),
                    representation_id=(None if self.source.representation=='pending-native-aac-v1'
                                       else self.source.representation),cancelled=self.cancelled,fresh=True,
                    deadline=time.monotonic()+12)
                if info.remote_source is not None:
                    import re
                    expiry=re.search(r'(?:[?&](?:expire|expires)=|/expire/)(\d+)',info.url,re.I)
                    expires_at=(time.monotonic()+float(expiry[1])-time.time()) if expiry else None
                    result=RefreshedPlaybackSource(info.remote_source,info.url,tuple(info.http_headers.items()),expires_at)
        except Exception:
            pass # Provider text may contain credentials. Publish only a typed failure.
        try:self.signals.done.emit(self,result)
        except (RuntimeError,ReferenceError):pass


class SourceShiftViewModel(QObject):
    def __init__(self,window,preparation):
        super().__init__(window)
        self.window=window;self.preparation=preparation;self.controller=None
        self._retiring=None;self._deferred=None
        self.store=_ReadStore(window._db.db_path)
        self.job=None;self._resolve_token=None;self._wanted=None;self.closed=False
        self._transport=None;self._last_state=None
        self._last_selected=None
        self.signals=_Signals(self);self.signals.done.connect(self._resolved,Qt.ConnectionType.QueuedConnection)
        self.menu=QMenu(window._player_bar.source_selector)
        self.menu.aboutToShow.connect(self.populate)
        window._player_bar.source_selector.setMenu(self.menu)
        window._engine.native_observed.connect(self.observe)
        window._engine.source_started.connect(self._source_started)
        window._engine.backend_changed.connect(lambda _:self.cancel())

    def _source_started(self,generation):
        entry=getattr(self.window,'_playing_queue_entry',None)
        identity=getattr(entry,'selected_source_identity',None)
        if self.window._engine.backend=='native' and identity is not None:
            label='Local' if identity.provider==Provider.LOCAL else 'YouTube'
            self.window._player_bar.source_selector.setText('Источник: '+label)

    def _context(self):
        w=self.window;backend=getattr(w._engine,'_native',None)
        snap=getattr(backend,'snapshot',None)
        entry=getattr(w,'_playing_queue_entry',None);plan=w._orchestration.plan
        if (w._engine.backend!='native' or backend is None or snap is None
                or snap.state not in ('Playing','Paused') or entry is None
                or plan is None or plan.track is None or entry.canonical_id!=plan.track.canonical_id
                or not self._contains(entry.queue_entry_id,entry.canonical_id)):
            raise SourceShiftError('SourceShiftBackendUnsupported')
        if self.controller and self.controller.active:
            active=self.controller.active
            if active.queue_entry_id==entry.queue_entry_id:
                return backend,snap,active
        source=getattr(w._engine._current_info,'remote_source',None)
        identity=entry.selected_source_identity or w._orchestration.current_identity
        if source is None:
            if identity is None:
                raise SourceShiftError('SourceShiftActiveBindingRequired')
            identity=native_playback_identity(identity)
            if identity.provider==Provider.LOCAL:
                source=LogicalPlaybackSource(identity,'native-aac-v1')
            else:
                # Completed provider media keeps its provider identity. The
                # engine's retained lease proves which cache file is active;
                # neither the path nor this identity grants exact alignment.
                from utils.audio_cache import Lease
                info=w._engine._current_info
                lease=getattr(w._engine,'_audio_cache_lease',None)
                if (identity.provider!=Provider.YOUTUBE or info.video_id!=identity.provider_id
                        or not isinstance(lease,Lease) or lease.closed
                        or lease.path!=Path(info.url).resolve()):
                    raise SourceShiftError('SourceShiftActiveBindingRequired')
                source=LogicalPlaybackSource(identity,'native-cache-aac-v1')
        if len(plan.track.provider_identities)>32:
            raise SourceShiftError('SourceShiftTooManyCandidates')
        if not has_playback_association(plan.track,source.identity):
            raise SourceShiftError('SourceShiftRecordingAuthorityRequired')
        if plan.selection.selected.identity != source.identity:
            if native_playback_identity(plan.selection.selected.identity) != source.identity:
                raise SourceShiftError('SourceShiftActiveBindingRequired')
            from core.playback_source_resolver import PlaybackSelection
            selected=replace(plan.selection.selected,identity=source.identity,position=0)
            plan=replace(plan,selection=PlaybackSelection(selected,(selected,)))
        # This is a representation identity, never asserted exact byte equality.
        active=SourceShiftBinding(plan,entry.queue_entry_id,source,source.key)
        return backend,snap,active

    def _contains(self,queue_id,canonical_id):
        w=self.window;entry=getattr(w,'_playing_queue_entry',None)
        return (entry is not None and entry.queue_entry_id==queue_id and entry.canonical_id==canonical_id
                and any(item is entry for item in w._playlist.items))

    def populate(self):
        self.menu.clear()
        try:
            backend,snap,active=self._context()
            sources=tuple(LogicalPlaybackSource(i,'native-aac-v1' if i.provider==Provider.LOCAL else 'pending-native-aac-v1')
                          for i in active.playback.track.provider_identities)
            candidates=SourceShiftCandidateService().discover(active.playback.track,active.source,
                sources=sources,unsafe_sources=self.store.unsafe_sources(active.playback.track),
                available=lambda i:i.provider!=Provider.LOCAL or Path(i.provider_id).is_file())
        except (SourceShiftError,OSError,ValueError):
            action=self.menu.addAction('Переключение источника недоступно');action.setEnabled(False)
            return
        counts={}
        for candidate in candidates:
            provider=candidate.source.identity.provider
            counts[provider]=counts.get(provider,0)+1
            label={'local':'Local AAC','youtube':'YouTube AAC','ytmusic':'YT Music AAC','spotify':'Spotify'}.get(provider.value,provider.value)
            if provider==Provider.LOCAL:label+=' '+str(counts[provider])
            state=candidate.state
            if (self.controller and self.controller._pending
                    and self.controller._pending.candidate.source.identity==candidate.source.identity):
                label+=' — подготовка'
            elif state not in (CandidateState.CURRENT,CandidateState.AVAILABLE):
                label+=' — недоступно'
            elif (state!=CandidateState.CURRENT and self.controller and self.controller.error_code
                  and self._last_selected==candidate.source.identity):
                reason={'PreparedAlignmentNotCertified':'выравнивание не подтверждено',
                        'PreparedResourceBudgetExceeded':'превышен лимит памяти',
                        'ProviderUnavailable':'провайдер недоступен',
                        'PreparedLayoutUnsupported':'формат не поддерживается'}.get(self.controller.error_code,'переключение не удалось')
                label+=' — '+reason
            action=self.menu.addAction(label);action.setCheckable(True)
            action.setChecked(state==CandidateState.CURRENT)
            action.setEnabled(state in (CandidateState.CURRENT,CandidateState.AVAILABLE))
            action.triggered.connect(lambda checked=False,c=candidate:self.select(c))
        if self.controller and self.controller.request_id:
            self.menu.addSeparator();self.menu.addAction('Отменить переключение',self.cancel)

    def select(self,candidate):
        gapless = getattr(self.window, '_gapless', None)
        if gapless is not None and gapless.controller is not None:
            controller = gapless.controller
            if controller.holds_authority and not controller.in_transaction:
                return gapless.transaction(lambda: self.select(candidate))
        if candidate.state==CandidateState.CURRENT:
            self.cancel()
            return
        if self.job is not None:
            self.job.cancelled.set()
        if self._retiring is not None:
            self._deferred=candidate
            return
        try:
            backend,snap,active=self._context()
            if self.controller is None:
                self.controller=SourceShiftController(backend._shared['player'],self.store,self._contains,
                                                       committed=self._committed)
                self.controller.bind(snap,active,
                    original_requested_source=self.window._playing_queue_entry.original_source_identity)
            self._wanted=candidate
            self._last_selected=candidate.source.identity
            # Wait for native Bind acknowledgment via existing snapshots.
            self.observe(snap)
        except (SourceShiftError,OSError,ValueError):
            self._status('Не удалось переключить источник. Текущий источник сохранён.')

    def observe(self,snap):
        if self._retiring is not None:
            self._retiring.observe(snap)
            if self._retiring._pending is None and self._retiring._receipt is None:
                self._retiring=None
                if self._deferred is not None and not self.closed:
                    candidate,self._deferred=self._deferred,None
                    self.select(candidate)
        c=self.controller
        if c is None:return
        try:
            c.observe(snap)
            if (self._wanted is not None and c._receipt is None
                    and snap.preparation.active is not None):
                candidate,self._wanted=self._wanted,None
                c.request(snap,candidate)
            p=c._pending
            backend=self.window._engine._native
            if p is not None:
                backend.register_source_shift(p.authority,p.candidate.source)
            if c.state==SourceShiftState.RESOLVING and p is not None and self.job is None:
                token=c.resolution_token
                self.job=_Resolve(token,p.candidate.source,self.signals)
                self.preparation.pool.start(self.job, -1)
            if self._last_state!=c.state:
                self._last_state=c.state
                if c.error_code:self._status('Не удалось переключить источник. Текущий источник сохранён.')
                elif c.request_id:self._status('Подготовка другого источника…')
        except (SourceShiftError,OSError,ValueError):
            c.cancel();self._status('Переключение источника отменено.')

    def _resolved(self,job,result):
        if self.job is not job:return
        self.job=None
        c=self.controller
        if c is None or self.closed or job.cancelled.is_set():return
        if result is None:c.resolution_failed(job.token)
        elif c.resolved(job.token,result):self._transport=result

    def _committed(self,authority,active,snapshot,transport):
        w=self.window;entry=getattr(w,'_playing_queue_entry',None)
        if (entry is None or entry.queue_entry_id!=authority.queue_entry_id
                or entry.canonical_id!=authority.canonical_id
                or w._engine.backend!='native' or w._engine._current_info is None):
            return # A historical boundary cannot publish over Stop/replacement.
        w._engine.accept_source_shift(active.source,transport)
        w._current_track_info=w._engine._current_info
        if entry is not None and entry.queue_entry_id==authority.queue_entry_id:
            entry.selected_source_identity=active.source.identity
        w._orchestration.current_identity=active.source.identity
        w._orchestration.current_query=transport_query(active.source.identity)
        w._save_queue_state()
        label='Local' if active.source.identity.provider==Provider.LOCAL else 'YouTube'
        w._player_bar.source_selector.setText('Источник: '+label)
        self._status('Источник переключён.')
        self._transport=None

    def _status(self,text):self.window.statusBar().showMessage(text,8000)

    def cancel(self):
        self._wanted=None
        self._deferred=None
        if self.job:self.job.cancelled.set()
        if self.controller:self.controller.cancel()

    def reset(self):
        self.cancel()
        self._deferred=None
        if self.controller:
            self.controller.close()
            self._retiring=self.controller
        self.controller=None;self._transport=None
        self._last_selected=None
        self.window._player_bar.source_selector.setText('Источник')

    def close(self):
        self.closed=True;self.reset()
