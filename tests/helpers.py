"""Shared test helpers for headless unit testing of samuel_v4."""

import importlib
import importlib.util
import sys
import types


class StopLoop(BaseException):
    """Sentinel BaseException used to exit infinite sensor loops cleanly in tests.

    Inherits from BaseException (not Exception) so production `except Exception:`
    clauses do not swallow test termination.
    """


class FakeSignal:
    """Minimal stand-in for PyQt6 pyqtSignal that records emitted payloads."""

    def __init__(self):
        self.emitted = []

    def emit(self, value):
        self.emitted.append(value)


class FakeCommunicate:
    """Headless test double matching the signal interface of samuel_v4.Communicate."""

    def __init__(self):
        self.update_status = FakeSignal()
        self.update_log = FakeSignal()
        self.speak = FakeSignal()
        self.set_wave_level = FakeSignal()


def _install_pyqt6_stubs_if_missing():
    """Install minimal PyQt6 import stubs only when PyQt6 is not available."""
    if "PyQt6" in sys.modules or importlib.util.find_spec("PyQt6") is not None:
        return

    pyqt6 = types.ModuleType("PyQt6")
    qt_widgets = types.ModuleType("PyQt6.QtWidgets")
    qt_core = types.ModuleType("PyQt6.QtCore")
    qt_gui = types.ModuleType("PyQt6.QtGui")

    for name in (
        "QApplication",
        "QWidget",
        "QLabel",
        "QVBoxLayout",
        "QHBoxLayout",
        "QLineEdit",
        "QTextEdit",
        "QFrame",
        "QSizePolicy",
    ):
        setattr(qt_widgets, name, type(name, (), {}))

    for name in ("Qt", "QObject", "QTimer", "QPointF", "QRectF"):
        setattr(qt_core, name, type(name, (), {}))
    qt_core.pyqtSignal = lambda *_args, **_kwargs: None

    for name in (
        "QFont",
        "QPainter",
        "QColor",
        "QPen",
        "QBrush",
        "QRadialGradient",
        "QConicalGradient",
        "QPainterPath",
        "QFontDatabase",
    ):
        setattr(qt_gui, name, type(name, (), {}))

    pyqt6.QtWidgets = qt_widgets
    pyqt6.QtCore = qt_core
    pyqt6.QtGui = qt_gui

    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtWidgets"] = qt_widgets
    sys.modules["PyQt6.QtCore"] = qt_core
    sys.modules["PyQt6.QtGui"] = qt_gui


def load_samuel_v4():
    """Import and return samuel_v4 without requiring a GUI display or PyQt6."""
    _install_pyqt6_stubs_if_missing()
    return importlib.import_module("samuel_v4")
