"""Reusable offline transport measurement guards. No real provider/network."""
import hashlib
import importlib.util
from pathlib import Path
import socket
import sys
import threading

import pytest

DIR = Path(__file__).parent / 'artifacts/ffmpeg_transport_factor_isolation'
def load(name):
    spec = importlib.util.spec_from_file_location('lp1508_'+name, DIR/(name+'.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

probe = load('transport_probe')
fixture = load('range_fixture').fixture
PAYLOAD = bytes(range(256))*1024
SHA = hashlib.sha256(PAYLOAD).hexdigest()

@pytest.mark.parametrize('mode', ['plain', 'open', 'bounded', 'chunks'])
@pytest.mark.parametrize('rate', [0, 1, 2])
def test_exact_paced_bytes(mode, rate):
    with fixture(PAYLOAD) as (url, events, _):
        row = probe.http_trial(url, len(PAYLOAD), .05, mode=mode, rate=rate, range_size=65536)
    assert row['result'] == 'NORMAL_EOF'
    assert row['bytes'] == len(PAYLOAD)
    assert row['sha256'] == SHA
    assert all(e['range_kind'] == ('bounded' if mode == 'chunks' else mode) for e in events)
    if rate:
        assert row['wall_s'] >= .05/rate
        assert row['target_bytes_s'] == len(PAYLOAD)/.05*rate

@pytest.mark.parametrize('size', [65536, 262144, 524288, 1048576])
@pytest.mark.parametrize('reuse', [False, True])
def test_bounded_connection_identity(size, reuse):
    data = PAYLOAD*5
    with fixture(data) as (url, events, connections):
        row = probe.http_trial(url, len(data), .01, mode='chunks', range_size=size, reuse=reuse)
    assert row['sha256'] == hashlib.sha256(data).hexdigest()
    assert len(connections) == (1 if reuse else len(events))
    assert len(row['connections']) == len(connections)
    assert [e['start'] for e in events] == list(range(0, len(data), size))

@pytest.mark.parametrize('reset', [False, True])
def test_forced_close_resume_integrity(reset):
    with fixture(PAYLOAD, close_after=32768, reset=reset) as (url, events, _):
        row = probe.http_trial(url, len(PAYLOAD), .01, mode='open', resume=True)
    assert row['result'] == 'NORMAL_EOF'
    assert row['sha256'] == SHA
    assert row['bytes'] == len(PAYLOAD)
    assert row['retries'] == 1
    assert events[1]['start'] == row['errors'][0]['at_bytes']
    assert events[1]['status'] == 206


def test_early_eof_not_full_success():
    with fixture(PAYLOAD, close_after=32768) as (url, _, _):
        row = probe.http_trial(url, len(PAYLOAD), .01)
    assert row['result'] == 'EARLY_EOF'
    assert row['bytes'] < len(PAYLOAD)


def test_socket_timeout_distinct_from_deadline():
    with fixture(PAYLOAD, stall=.12) as (url, _, _):
        row = probe.http_trial(url, len(PAYLOAD), .01, timeout=.02, deadline_s=1)
    assert row['result'] == 'TIMEOUT'
    assert row['STOP_REASON'] is None


def test_measurement_deadline_not_remote_error():
    with fixture(PAYLOAD) as (url, _, _):
        row = probe.http_trial(url, len(PAYLOAD), 2, rate=1, deadline_s=.03)
    assert row['result'] == 'LOCAL_TEST_ABORT'
    assert row['STOP_REASON'] == 'test_deadline'

@pytest.mark.parametrize('exception, expected', [
    (ConnectionResetError(104, 'reset'), 'TRANSPORT_RESET'),
    (socket.timeout(), 'TIMEOUT'), (probe.TestDeadline(), 'LOCAL_TEST_ABORT')])
def test_error_taxonomy(exception, expected):
    assert probe.classify_error(exception) == expected


def test_server_worker_cleanup():
    before = {t.ident for t in threading.enumerate()}
    for _ in range(3):
        with fixture(PAYLOAD) as (url, _, _):
            assert probe.http_trial(url, len(PAYLOAD), .01, mode='chunks', reuse=True)['sha256'] == SHA
    assert {t.ident for t in threading.enumerate()} == before


def test_sanitizer_blocks_signed_url(tmp_path):
    with pytest.raises(ValueError):
        probe.save(tmp_path/'bad.json', {'url': 'https://example.invalid/audio?sig=fixture'})
    assert not (tmp_path/'bad.json').exists()

@pytest.mark.parametrize('overrides', [{'read_size':0}, {'range_size':0}, {'rate':-1}, {'mode':'invalid'}])
def test_invalid_reader_contract_fails_before_network(overrides):
    with pytest.raises(ValueError):
        probe.http_trial('http://127.0.0.1:1/media', len(PAYLOAD), 1, **overrides)


def test_http_rejection_is_not_reset():
    with fixture(PAYLOAD[:128]) as (url, _, _):
        row = probe.http_trial(url, 256, .01, mode='chunks', range_size=128, reuse=False)
    assert row['result'] == 'HTTP_REJECTION'
    assert row['requests'][-1]['status'] == 416
    assert row['STOP_REASON'] is None
