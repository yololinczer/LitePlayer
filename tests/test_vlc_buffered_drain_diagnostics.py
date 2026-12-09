"""Offline diagnostic contracts: no VLC, Qt, PipeWire, credentials or CDN."""
from pathlib import Path
import importlib.util
import http.client
import socket

import pytest

OUT = Path(__file__).parent/'artifacts/vlc_buffered_drain_vs_stall'


def module(name):
    spec = importlib.util.spec_from_file_location(name, OUT/(name+'.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


math = module('input_evidence')
FixtureServer = module('fixture_http').FixtureServer


@pytest.mark.parametrize('exact,approximate,expected', [
    (100, 90, ('EXACT', 100)), (None, 90.5, ('APPROXIMATE', 90.5)),
    (None, None, ('UNKNOWN', None)), (True, None, ('UNKNOWN', None)),
    (-1, 0, ('UNKNOWN', None)), ('100', None, ('UNKNOWN', None)),
    (None, float('nan'), ('UNKNOWN', None)),
    (None, float('inf'), ('UNKNOWN', None)),
])
def test_length_classification(exact, approximate, expected):
    assert math.classify_length(exact, approximate) == expected


@pytest.mark.parametrize('options', [dict(), dict(requests=2), dict(range_start=1),
                                    dict(seeked=True), dict(reconnected=True)])
def test_equality_without_proven_single_body_is_not_completion(options):
    arguments = dict(counter_semantics='VERIFIED_SINGLE_BODY') if options else {}
    arguments.update(options)
    assert math.completeness(100, 100, **arguments) == 'NOT_ESTABLISHED'


@pytest.mark.parametrize('counter,result', [(99, 'NOT_ESTABLISHED'),
                                          (100, 'COMPLETE'), (101, 'NOT_ESTABLISHED')])
def test_verified_contiguous_body_contract(counter, result):
    assert math.completeness(100, counter, counter_semantics='VERIFIED_SINGLE_BODY') == result


def test_repeated_range_bytes_can_equal_file_size_with_missing_input():
    spans = [(0, 60), (20, 60)]
    assert sum(end-start for start, end in spans) == 100
    assert math.covered_bytes(spans, 100) == 60
    assert math.completeness(100, 100, counter_semantics='VERIFIED_SINGLE_BODY',
                             requests=2) == 'NOT_ESTABLISHED'


def test_unique_coverage_is_order_independent():
    spans = [(50, 100), (0, 40), (40, 70), (20, 60)]
    assert math.covered_bytes(spans, 100) == 100
    assert math.covered_bytes(list(reversed(spans)), 100) == 100


@pytest.mark.parametrize('mode', ['normal', 'full_hold', 'unknown_length', 'chunked'])
def test_full_body_and_cleanup(mode):
    with FixtureServer(b'x'*100, 1, mode) as fixture:
        client = http.client.HTTPConnection('127.0.0.1', fixture.port, timeout=.3)
        client.request('GET', '/')
        response = client.getresponse()
        assert response.read() == b'x'*100
        assert fixture.body_ready.wait(.3)
        assert fixture.requests[0]['sent'] == 100
        if mode == 'full_hold':
            assert any(e['event']=='hold_begins' for e in fixture.events)
            assert not any(e['event']=='server_fin' for e in fixture.events)
        client.close()
    assert not fixture.thread.is_alive()


def test_partial_declared_body_stays_open_until_cleanup():
    with FixtureServer(b'x'*100, 1, 'partial_hold', .4) as fixture:
        client = http.client.HTTPConnection('127.0.0.1', fixture.port, timeout=.1)
        client.request('GET', '/')
        response = client.getresponse()
        assert response.read(40) == b'x'*40
        assert fixture.body_ready.wait(.3)
        assert response.getheader('Content-Length') == '100'
        with pytest.raises(socket.timeout):
            response.read(1)
        assert not any(e['event'] in ('server_fin', 'server_rst') for e in fixture.events)
        client.close()
    assert not fixture.thread.is_alive()


@pytest.mark.parametrize('mode', ['truncated_fin', 'rst'])
def test_truncated_terminal_is_explicit(mode):
    with FixtureServer(b'x'*100, 1, mode, .4) as fixture:
        client = http.client.HTTPConnection('127.0.0.1', fixture.port, timeout=.3)
        client.request('GET', '/')
        with pytest.raises((http.client.IncompleteRead, ConnectionResetError,
                            http.client.RemoteDisconnected)):
            response = client.getresponse()
            response.read()
        assert fixture.body_ready.wait(.3)
        expected = 'server_fin' if mode=='truncated_fin' else 'server_rst'
        assert any(e['event']==expected for e in fixture.events)
        client.close()


def test_chunk_headers_are_not_media_payload():
    chunks = [dict(payload=4, wire=9), dict(payload=8, wire=18)]
    assert math.payload_from_wire(3, chunks) == 0
    assert math.payload_from_wire(5, chunks) == 2
    assert math.payload_from_wire(9, chunks) == 4
    assert math.payload_from_wire(18+5, chunks) == 8
