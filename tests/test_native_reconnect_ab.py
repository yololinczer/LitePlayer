"""CI-safe Range validation. Native PCM trials are separately manual diagnostics."""
import importlib.util
from pathlib import Path

import pytest

OUT = Path(__file__).parent / 'artifacts/transport_diagnosis_native_reconnect'
spec = importlib.util.spec_from_file_location('transport_probe', OUT / 'transport_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


@pytest.fixture
def fixture_server(tmp_path):
    media = tmp_path / 'representation.bin'
    media.write_bytes(bytes(range(256)) * 4096)
    servers = []
    def make(**kwargs):
        server = probe.FaultServer(media, **kwargs)
        servers.append(server)
        return server, server.start()
    yield make
    for server in servers:
        server.close()


@pytest.mark.parametrize('span,received', [('0-65535', 65536), ('600000-665535', 65536),
                                         ('524288-', 524288)])
def test_actual_206_content_range_and_body_are_required(fixture_server, span, received):
    _, url = fixture_server()
    row = probe.http_probe(url, span=span)
    assert row['status'] == 206 and row['range_valid']
    assert row['bytes'] == received and row['complete']


@pytest.mark.parametrize('mode', ['ignore-range', 'bad-range'])
def test_200_or_malformed_range_is_unsafe(fixture_server, mode):
    _, url = fixture_server(response_mode=mode)
    row = probe.http_probe(url, span='600000-665535')
    assert row['range_valid'] is False


def test_416_does_not_crash_probe(fixture_server):
    _, url = fixture_server()
    row = probe.http_probe(url, span='2000000-')
    assert row['status'] == 416 and not row['range_valid']


def test_truncated_body_is_not_a_valid_resume_representation(fixture_server):
    _, url = fixture_server(scenario='rst')
    row = probe.http_probe(url, span='0-')
    assert row['range_valid'] is False and not row['complete']


def test_head_and_sequential_control_do_not_assume_accept_ranges(fixture_server):
    _, url = fixture_server()
    head = probe.http_probe(url, method='HEAD')
    whole = probe.http_probe(url)
    assert head['status'] == 200 and head['bytes'] == 0
    assert whole['bytes'] == 1048576 and whole['complete']
    assert whole['range_valid'] is None
