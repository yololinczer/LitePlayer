"""AE2.14 additive contracts: bounded level intents and source capability authority."""
from types import SimpleNamespace as NS
from unittest.mock import patch
import pytest
from test_native_bridge import Player, applied, rejected, Receipt, open_fake, pump
from audio.native_backend import NativeRustBackend

class LevelsPlayer(Player):
    def __init__(self):
        super().__init__();self.volume=1.;self.muted=False;self.delay=False;self.receipts=[]
    def _level(self,op,value):
        if self.full:return rejected('QueueFull')
        self.commands.append((op,value));setattr(self,op,value)
        r=Receipt() if self.delay else applied(self.s);self.receipts.append(r);return r
    def try_set_volume(self,value):return self._level('volume',value)
    def try_set_muted(self,value):return self._level('muted',value)

@pytest.fixture
def b(qapp):
    backend=NativeRustBackend();backend._timer.stop()
    yield backend
    backend.shutdown()

@pytest.mark.parametrize('value',[float('nan'),float('inf'),float('-inf'),-.01,1.01])
def test_volume_range_rejects_before_queuing(b,value):
    with pytest.raises(ValueError,match='VolumeOutOfRange'):b.set_levels(value,False)
    assert not b._shared

def test_levels_apply_before_open_and_restore_latest_muted_volume(b):
    p=LevelsPlayer();b.set_levels(.3,True);open_fake(b,p)
    assert [c[0] for c in p.commands[:3]]==['volume','muted','open']
    b.set_levels(.7,True);b.poll();b.poll();b.set_levels(.7,False);b.poll();b.poll()
    assert (p.volume,p.muted)==(.7,False)

def test_ten_thousand_intents_are_two_native_commands_and_fixed_slots(b):
    p=LevelsPlayer();open_fake(b,p)
    for n in range(10000):b.set_levels((n%101)/100,bool(n%2))
    b.set_levels(.63,True);assert not any(c[0]=='volume' for c in p.commands)
    b.poll();b.poll()
    assert [c for c in p.commands if c[0] in ('volume','muted')]==[('volume',.63),('muted',True)]
    assert b.queue_full==0 and len(b._pending)<=5

def test_pending_levels_keep_only_latest_intent(b):
    p=LevelsPlayer();open_fake(b,p);p.delay=True;b.set_levels(.2,False);b.poll()
    for _ in range(100):b.set_levels(.9,True);b.poll()
    assert len([c for c in p.commands if c[0]=='volume'])==1
    for r in p.receipts:r.result=NS(error_code=None,detail=None,snapshot=p.s)
    b.poll();assert (p.volume,p.muted)==(.9,True)

def test_queue_full_level_retry_has_no_false_convergence(b):
    p=LevelsPlayer();open_fake(b,p);p.full=True;b.set_levels(.4,True);b.poll()
    assert b.queue_full==2 and 'levels_sent' not in b._shared
    p.full=False;b.poll();b.poll();assert (p.volume,p.muted)==(.4,True)

def test_replacement_reapplies_levels_before_open(b):
    p=LevelsPlayer();b.set_levels(.42,True);open_fake(b,p)
    with patch('audio.native_backend.supported_local',return_value=True):
        b.open_local('/tmp/B.m4a',2);pump(lambda:not b._job_active)
    assert p.commands[-3:]==[('volume',.42),('muted',True),('open','/tmp/B.m4a')]

def test_zero_gain_does_not_submit_pause(b):
    p=LevelsPlayer();open_fake(b,p);b.set_levels(0,False);b.poll();b.poll()
    assert p.volume==0 and not p.muted and not any(c[0]=='pause' for c in p.commands)

def test_shutdown_with_active_volume_receipts(b):
    p=LevelsPlayer();open_fake(b,p);p.delay=True;b.set_levels(.5,True);b.poll()
    assert 'volume' in b._pending;b.shutdown();assert p.closed and not b._pending

def test_level_failure_is_visible_and_does_not_emit_stale_receipt_snapshot(b):
    p=LevelsPlayer();open_fake(b,p);events=[];b.failed.connect(lambda token,code:events.append(code))
    p.try_set_volume=lambda value:rejected('NativeVolumeFailed')
    b.set_levels(.2,False);b.poll();b.poll();assert events==['NativeVolumeFailed'] and b.snapshot is None
