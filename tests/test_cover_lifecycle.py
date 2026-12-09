"""Focused regressions for asynchronous cover callback lifetime handling."""
from __future__ import annotations

import ast
import logging
from pathlib import Path
import types
import unittest


ROOT = Path(__file__).resolve().parents[1]


def production_method(relative_path: str, class_name: str, method_name: str, namespace: dict):
    source = (ROOT / relative_path).read_text(encoding="utf-8-sig")
    tree = ast.parse(source)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == method_name)
    module = ast.Module(
        body=[
            ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
            method,
        ],
        type_ignores=[],
    )
    scope = dict(namespace)
    exec(compile(ast.fix_missing_locations(module), str(ROOT / relative_path), "exec"), scope)
    return scope[method_name]


class FakePixmap:
    def isNull(self):
        return False


class FakeNetworkReply:
    class NetworkError:
        NoError = 0


class FakeImage:
    def loadFromData(self, _data):
        return False

    def isNull(self):
        return True


class FakeLabel:
    def __init__(self, deleted=False):
        self.deleted = deleted
        self.width_calls = 0

    def width(self):
        self.width_calls += 1
        if self.deleted:
            raise RuntimeError("wrapped C/C++ object of type QLabel has been deleted")
        return 48

    def height(self):
        return 48


class FakeWidget:
    def __init__(self, cover, current_url="url-B", active=True, deleted=False):
        self._cover = cover
        self._current_cover_url = current_url
        self._cover_callback_active = active
        self.deleted = deleted

    def __getattribute__(self, name):
        if name not in {"deleted", "__dict__", "__class__", "__getattribute__"}:
            if object.__getattribute__(self, "deleted"):
                raise RuntimeError("wrapped C/C++ object of type QWidget has been deleted")
        return object.__getattribute__(self, name)


def _isdeleted(obj):
    return bool(object.__getattribute__(obj, "deleted"))


class CoverCallbackLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.applied = []
        cls.callback = staticmethod(production_method(
            "ui/widgets.py",
            "TrackItemWidget",
            "_on_cover_loaded",
            {"isdeleted": _isdeleted, "apply_cover": lambda *args: cls.applied.append(args)},
        ))

    def setUp(self):
        self.applied.clear()

    def test_callback_after_widget_destruction_returns_without_accessing_widgets(self):
        widget = FakeWidget(FakeLabel(), deleted=True)
        self.callback(widget, FakePixmap(), source_url="url-B")
        self.assertEqual(self.applied, [])

    def test_callback_after_label_destruction_returns_before_size_or_pixmap_calls(self):
        cover = FakeLabel(deleted=True)
        widget = FakeWidget(cover)
        self.callback(widget, FakePixmap(), source_url="url-B")
        self.assertEqual(cover.width_calls, 0)
        self.assertEqual(self.applied, [])

    def test_stale_callback_cannot_replace_current_cover(self):
        cover = FakeLabel()
        widget = FakeWidget(cover, current_url="url-B")
        self.callback(widget, FakePixmap(), source_url="url-A")
        self.assertEqual(cover.width_calls, 0)
        self.assertEqual(self.applied, [])

    def test_cover_loader_continues_dispatch_after_deleted_callback(self):
        resolve = production_method(
            "utils/cover_loader.py",
            "CoverLoader",
            "_resolve",
            {"logger": logging.getLogger("cover-test")},
        )
        received = []

        def deleted_callback(_pixmap):
            raise RuntimeError("deleted QLabel")

        loader = types.SimpleNamespace(
            _cache={},
            _pending={"cover-url": [deleted_callback, received.append]},
            cover_ready=types.SimpleNamespace(emit=lambda *args: None),
        )
        pixmap = FakePixmap()
        resolve(loader, "cover-url", pixmap)
        self.assertEqual(received, [pixmap])
        self.assertNotIn("cover-url", loader._pending)

    def test_reply_is_scheduled_for_deletion_even_if_reading_fails(self):
        finished = production_method(
            "utils/cover_loader.py",
            "CoverLoader",
            "_on_finished",
            {
                "QNetworkReply": FakeNetworkReply,
                "QPixmap": FakeImage,
                "logger": logging.getLogger("cover-test"),
            },
        )

        class Reply:
            def error(self):
                return FakeNetworkReply.NetworkError.NoError

            def readAll(self):
                raise RuntimeError("reply disappeared while reading")

            def deleteLater(self):
                self.deleted_later = True

        reply = Reply()
        placeholder = FakePixmap()
        resolved = []
        loader = types.SimpleNamespace(
            _placeholder=placeholder,
            _resolve=lambda *args: resolved.append(args),
            _pending={},
            _fetch=lambda *args: None,
        )
        finished(loader, reply, "cover-url", None)
        self.assertTrue(reply.deleted_later)
        self.assertEqual(resolved, [("cover-url", placeholder)])

    def test_shared_fallback_keeps_callbacks_from_both_hd_requests(self):
        finished = production_method(
            "utils/cover_loader.py",
            "CoverLoader",
            "_on_finished",
            {
                "QNetworkReply": FakeNetworkReply,
                "QPixmap": FakeImage,
                "logger": logging.getLogger("cover-test"),
            },
        )

        class Reply:
            def error(self):
                return 1

            def deleteLater(self):
                self.deleted_later = True

        callback_a, callback_b = lambda _pixmap: None, lambda _pixmap: None
        pending = {"hd-A": [callback_a], "original": [callback_b]}
        fetches = []
        loader = types.SimpleNamespace(
            _placeholder=FakePixmap(),
            _resolve=lambda *args: None,
            _pending=pending,
            _fetch=lambda *args: fetches.append(args),
        )
        finished(loader, Reply(), "hd-A", "original")
        self.assertEqual(pending["original"], [callback_b, callback_a])
        self.assertEqual(fetches, [])


if __name__ == "__main__":
    unittest.main()
