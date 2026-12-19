"""A transparent window over the desktop where the bot's notes and circles are drawn. Clicks pass through it."""

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from botwidget.marks import parse_mark
from botwidget.qt_ui import desktops
from botwidget.qt_ui.bubble_window import mark_before_show
from botwidget.qt_ui.native import raise_window, set_flags


class Marks(QWidget):
    travels = True  # it belongs to the desktop you are on, see desktops.apply

    def __init__(self):
        super().__init__()
        set_flags(self, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
                  | Qt.WindowTransparentForInput | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)  # else macOS hides it the moment another app is in front
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.marks = []
        self._timer = QTimer(self, singleShot=True, timeout=self.clear)

    def show_mark(self, params: dict) -> None:
        mark = parse_mark(params)
        if mark["kind"] == "clear":
            self.clear()
            return
        self.marks.append(mark)
        self.setGeometry(QGuiApplication.primaryScreen().virtualGeometry())
        mark_before_show(self)
        self.show()
        desktops.apply(self)  # on the desktop you are on, also over a full-screen app, like a bubble
        raise_window(self)
        self.update()
        self._timer.start(mark["seconds"] * 1000)

    def clear(self) -> None:
        self.marks.clear()
        self.hide()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        origin = self.geometry().topLeft()
        for mark in self.marks:
            x, y = mark["x"] - origin.x(), mark["y"] - origin.y()
            if mark["kind"] == "circle":
                painter.setPen(QPen(QColor("#FF3B30"), 4))
                painter.setBrush(Qt.NoBrush)
                radius = mark["radius"]
                painter.drawEllipse(x - radius, y - radius, 2 * radius, 2 * radius)
            if mark["text"]:
                font = QFont()
                font.setPointSize(16)
                painter.setFont(font)
                box = QFontMetrics(font).boundingRect(QRect(0, 0, 600, 400), Qt.TextWordWrap, mark["text"])
                top = y + (mark["radius"] + 8 if mark["kind"] == "circle" else 0)
                frame = QRect(x, top, box.width() + 24, box.height() + 16)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(20, 20, 20, 220))
                painter.drawRoundedRect(frame, 10, 10)
                painter.setPen(QColor("white"))
                painter.drawText(frame.adjusted(12, 8, -12, -8), Qt.TextWordWrap, mark["text"])
