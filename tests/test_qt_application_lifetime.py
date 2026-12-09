"""Keep the historical Core-to-GUI lifetime regression in a child process."""
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_dispatch_and_gui_share_one_session_application(tmp_path):
    # Assert the application contract *before* entering native code. Without
    # the dispatch test's qapp dependency this fails as an ordinary assertion,
    # rather than leaving the parent pytest process exposed to a native crash.
    plugin = tmp_path / "app_invariant_probe.py"
    plugin.write_text('''
import json
import os
from pathlib import Path
from PyQt6.QtWidgets import QApplication

observations = []
application = None

def pytest_runtest_call(item):
    global application
    app = QApplication.instance()
    assert isinstance(app, QApplication), "GUI session application must exist before dispatch"
    if application is None:
        application = app
    assert app is application, "Qt application must not be replaced between tests"
    observations.append(item.nodeid)

def pytest_sessionfinish(session, exitstatus):
    Path(os.environ["LP_APP_INVARIANT_RESULT"]).write_text(json.dumps(observations))
''')
    result_file = tmp_path / "observations.json"
    environment = dict(os.environ)
    environment.update(
        QT_QPA_PLATFORM="offscreen",
        PYTHONFAULTHANDLER="1",
        LITEPLAYER_DATA_DIR=str(tmp_path / "profile"),
        PYTHONPATH=os.pathsep.join((str(tmp_path), str(ROOT / "tests"))),
        LP_APP_INVARIANT_RESULT=str(result_file),
    )
    environment.pop("PYTEST_PLUGINS", None)
    nodes = [
        "tests/test_playback_scenarios.py::QtDispatchTests::test_native_notification_waits_for_qt_thread_dispatch",
        "tests/test_remote_recovery.py::test_one_failure_fresh_url_resumes_without_queue_or_stats",
        "tests/test_remote_recovery.py::test_same_failed_url_never_restarts",
        "tests/test_remote_recovery.py::test_second_failure_is_bounded",
    ]
    process = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "app_invariant_probe", *nodes],
        cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    assert json.loads(result_file.read_text()) == nodes
