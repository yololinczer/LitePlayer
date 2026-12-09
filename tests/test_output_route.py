"""Product publication and intent retirement, independent of graph mechanics."""
from dataclasses import dataclass
from types import SimpleNamespace
import sys
import pytest
from audio.output_route import OutputRouteController

@dataclass(frozen=True)
class Endpoint:
    serial: int
    server_cookie: int = 7

class Route(SimpleNamespace):
    pass

@pytest.fixture
def native(monkeypatch):
    monkeypatch.setitem(sys.modules, 'liteplayer_native', SimpleNamespace(OutputEndpoint=Endpoint, OutputRouteSnapshot=Route, PlaybackSnapshot=SimpleNamespace))

def snapshot(*, generation=1, revision=2, publication=1, effective=10, sequence=3, lost=False, event='OutputRouteCommitted'):
    fact = SimpleNamespace(to_output=effective, native_output_epoch=1, native_stream_identity=100, server_cookie=7,
                           playback_generation=generation, media_timeline_epoch=1, source_revision=1)
    route = Route(revision=revision, publication=publication, effective=effective, committed=fact,
                  native_stream_identity=100, server_cookie=7, event_sequence=sequence, event=event,
                  requested=10, switching=False, pending=None, failure=None,
                  state='OutputLost' if lost else 'Stable', lost=lost, lost_transaction_id=9 if lost else None)
    return SimpleNamespace(output_route=route, generation=generation, native_epoch=1, media_epoch=1, source_revision=1)

def test_duplicate_native_commit_publishes_exactly_once(native):
    events=[];c=OutputRouteController(lambda:None,lambda *v:events.append(v));s=snapshot()
    assert c.observe(s)
    for _ in range(1000):assert not c.observe(s)
    assert c.publications==1 and len(events)==1

@pytest.mark.parametrize('stale', [dict(generation=1,revision=1),dict(generation=1,revision=3),dict(generation=2,publication=0)])
def test_stale_facts_cannot_revert_current_route(native, stale):
    c=OutputRouteController(lambda:None);c.observe(snapshot(generation=2))
    assert not c.observe(snapshot(**stale))
    assert c.model.effective==10 and c.publications==1

def test_loss_fact_survives_later_pending_transaction_terminal_event(native):
    events=[];c=OutputRouteController(lambda:None,lambda e,m:events.append(e));c.observe(snapshot())
    loss=snapshot(revision=3,effective=None,sequence=5,lost=True,event='OutputRouteTargetLost')
    assert c.observe(loss) and c.model.effective is None and c.model.state=='OutputLost'
    assert events.count('ActiveOutputLost')==1
    assert not c.observe(loss)


def test_same_device_noop_includes_server_identity(native):
    calls=[]
    p=SimpleNamespace(try_request_output_route=lambda e:calls.append(e) or object())
    c=OutputRouteController(lambda:p);c.observe(snapshot())
    assert c.request(Endpoint(10)) is False
    assert c.request(Endpoint(10,8)) is True
    assert len(calls)==1 and c.publications==1


def test_stop_or_open_retires_old_receipt_and_late_fact(native):
    c=OutputRouteController(lambda:None);c.observe(snapshot());c.retire()
    assert c.model.effective is None and not c.observe(snapshot(revision=3,publication=2))
    assert c.publications==1
    c.activate();assert c.observe(snapshot(generation=2,revision=4,publication=2,effective=11,sequence=6))


def test_route_busy_remains_a_route_result(native):
    answer=SimpleNamespace(error_code='RouteBusy')
    p=SimpleNamespace(try_request_output_route=lambda e:SimpleNamespace(poll=lambda:answer))
    c=OutputRouteController(lambda:p);c.observe(snapshot());c.request(Endpoint(11));c.poll()
    assert c.model.busy and c.model.state=='Busy' and c.model.effective==10 and c.publications==1


def test_delayed_commit_remains_observable_after_source_context_advances(native):
    c=OutputRouteController(lambda:None);c.observe(snapshot())
    old=snapshot(revision=3,publication=2,effective=11,sequence=6)
    current=snapshot(revision=4,publication=2,effective=11,sequence=6)
    current.source_revision=2  # Native retained the stream after Source Shift.
    assert c.observe(current) and c.model.effective==11 and c.publications==2
    assert not c.observe(old) and c.publications==2


def test_context_only_revision_fences_older_route_observations(native):
    c=OutputRouteController(lambda:None);c.observe(snapshot())
    current=snapshot(revision=5);current.source_revision=2
    assert not c.observe(current)  # Same publication/event, newer live context.
    assert not c.observe(snapshot(revision=4,sequence=4,effective=11))
    assert c.model.effective==10


def test_busy_then_current_route_noop_settles_only_on_receipt(native):
    events=[];answers=[]
    p=SimpleNamespace(try_request_output_route=lambda e:SimpleNamespace(poll=lambda:answers.pop(0)))
    c=OutputRouteController(lambda:p,lambda e,m:events.append(e));s=snapshot();c.observe(s)
    c.request(Endpoint(11));answers.append(SimpleNamespace(error_code='RouteBusy'));c.poll()
    assert c.model.state=='Busy'
    c.request(Endpoint(10));assert c.model.state=='Requested'
    c.observe(s);assert c.model.state=='Requested'  # Poll cannot acknowledge intent.
    answers.append(SimpleNamespace(error_code=None,snapshot=s));c.poll()
    assert c.model.state=='Stable' and c.model.effective==10 and c.publications==1
    assert events.count('OutputRouteCommitted')==1 and events.count('OutputRouteNoOp')==1
