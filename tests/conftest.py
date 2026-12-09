"""Set Qt and data isolation before importing application modules."""
import atexit
import os
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if not os.environ.get("LITEPLAYER_DATA_DIR"):
    _test_data = tempfile.TemporaryDirectory(prefix="liteplayer-tests-")
    os.environ["LITEPLAYER_DATA_DIR"] = _test_data.name
    atexit.register(_test_data.cleanup)
