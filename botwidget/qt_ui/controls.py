"""Real form elements for the menu pages: a switch with its label, and a button."""

from PySide6.QtCore import (
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QWidget,
)

from botwidget.qt_ui.text_doc import color, sans
from botwidget.theme import (
    BUBBLE_FONT,
    CONTROL_H,
    CONTROL_SWITCH_W,
    SAND_ACCENT,
    SAND_INK,
    SAND_INK_SOFT,
    SAND_SANS,
)

TRACK_W, TRACK_H, KNOB_PAD = 34, 20, 2


class PointerWatch:
    """Qt sends no hover to a window of an app that is not in front, which is the normal state of this widget, so
    the pointer is looked up while the control shows. A control gives _pointer_moved: where the pointer is on it, or
    None."""

    def _watch_pointer(self):
        self._watch = QTimer(self)
        self._watch.setInterval(50)
        self._watch.timeout.connect(self._follow_pointer)

    def _follow_pointer(self):
        point = self.mapFromGlobal(QCursor.pos())
        on = self.rect().contains(point) and self.window().isVisible()
        self._pointer_moved(point if on else None)

    def showEvent(self, event):
        super().showEvent(event)
        self._watch.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._watch.stop()


class Switch(QAbstractButton):
    """An on/off switch with its label next to it; the whole row can be clicked."""

    def __init__(self, label: str, on: bool, parent=None):
        super().__init__(parent)
        self.setText(label)
        self.setCheckable(True)
        self.setChecked(on)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        top = (self.height() - TRACK_H) / 2
        track = QRectF(0, top, TRACK_W, TRACK_H)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color(SAND_ACCENT) if self.isChecked() else QColor(28, 28, 28, 64))
        painter.drawRoundedRect(track, TRACK_H / 2, TRACK_H / 2)
        knob = TRACK_H - 2 * KNOB_PAD
        x = TRACK_W - KNOB_PAD - knob if self.isChecked() else KNOB_PAD
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(x, top + KNOB_PAD, knob, knob))
        font = sans()
        painter.setFont(font)
        painter.setPen(color(SAND_INK))
        painter.drawText(QRectF(CONTROL_SWITCH_W, 0, self.width() - CONTROL_SWITCH_W, self.height()),
                         Qt.AlignVCenter | Qt.AlignLeft, self.text())


class ItemRow(PointerWatch, QWidget):
    """One bot or one connection: its switch and name on a line, and the actions that belong to it below, so the
    name gets the whole width. A row without a name is only its actions."""

    chosen = Signal(str)

    def __init__(self, title: str, on: bool | None, toggle: str, actions: list, parent=None):
        super().__init__(parent)
        self._title = title
        self._on = on
        self._lead = 0 if on is None else CONTROL_SWITCH_W  # no state, no switch: a row of actions only
        self._toggle = toggle
        self._actions = [(str(action["label"]), str(action["command"])) for action in actions]
        self._stacked = bool(title and actions)
        self._hits: list[tuple[str, str, QRectF]] = []
        self._title_w = 0
        self._hover: str | None = None
        self._watch_pointer()
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def _place(self):
        metrics = QFontMetrics(sans())
        if self._stacked:
            x, hits = float(self._lead), []
            for label, command in self._actions:
                width = metrics.horizontalAdvance(label) + 28
                hits.append((label, command, QRectF(x, CONTROL_H, width - 6, 28)))
                x += width + 4
            self._hits = hits
            self._title_w = max(0, self.width() - self._lead - 8)
            return
        x = float(self.width())
        hits = []
        for label, command in reversed(self._actions):
            width = metrics.horizontalAdvance(label) + 28
            x -= width
            hits.append((label, command, QRectF(x, (self.height() - 28) / 2, width - 6, 28)))
            x -= 4
        hits.reverse()
        self._hits = hits
        self._title_w = max(0, x - self._lead - 8)

    def mousePressEvent(self, event):
        # Painted above the text. A press this row ignores never comes back as a release.
        if event.button() == Qt.LeftButton:
            event.accept()
        else:
            event.ignore()

    def _pointer_moved(self, point):
        self._follow(None if point is None else (point.x(), point.y()))

    def mouseMoveEvent(self, event):
        self._follow((event.position().x(), event.position().y()))

    def leaveEvent(self, event):
        self._follow(None)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.press_at(event.position().x(), event.position().y())

    def _command_at(self, x: float, y: float) -> str | None:
        if self._actions and not self._hits:
            self._place()
        for _label, command, rect in self._hits:
            if rect.left() <= x <= rect.right() and (not self._stacked or rect.top() <= y <= rect.bottom()):
                return command
        return None

    def _follow(self, at: tuple | None):
        hover = None if at is None else self._command_at(*at)
        if hover != self._hover:
            self._hover = hover
            self.update()

    def press_at(self, x: float, y: float):
        """The spot is in this row: its own click, or one the text still forwards."""
        command = self._command_at(x, y)
        command = self._toggle if command is None else command
        if command:
            self.chosen.emit(command)

    def paintEvent(self, _event):
        if self._actions and not self._hits:
            self._place()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        line_h = CONTROL_H if self._stacked else self.height()
        top = (line_h - TRACK_H) / 2
        track = QRectF(0, top, TRACK_W, TRACK_H)
        painter.setPen(Qt.NoPen)
        if self._on is not None:
            painter.setBrush(color(SAND_ACCENT) if self._on else QColor(28, 28, 28, 64))
            painter.drawRoundedRect(track, TRACK_H / 2, TRACK_H / 2)
            knob = TRACK_H - 2 * KNOB_PAD
            knob_x = TRACK_W - KNOB_PAD - knob if self._on else KNOB_PAD
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(QRectF(knob_x, top + KNOB_PAD, knob, knob))
        font = sans()
        painter.setFont(font)
        painter.setPen(color(SAND_INK))
        title = QFontMetrics(font).elidedText(self._title, Qt.ElideRight, max(1, int(self._title_w)))
        painter.drawText(QRectF(self._lead, 0, max(1, self._title_w), line_h),
                         Qt.AlignVCenter | Qt.AlignLeft, title)
        for label, command, rect in self._hits:
            # "Again" is the second click that really removes; "Unmute" means the bot is muted; "Done" says a reset ran.
            marked = label in ("Again", "Unmute", "Done")
            # Drawn by hand, so the stylesheet hover of a normal button does not apply here.
            hovered = command == self._hover and not marked
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(11, 109, 211, 26) if hovered else
                             color(SAND_ACCENT) if marked else QColor(28, 28, 28, 14))
            painter.drawRoundedRect(rect, 14, 14)
            painter.setPen(color(SAND_ACCENT) if hovered else QColor("#ffffff") if marked else color(SAND_INK))
            painter.drawText(rect, Qt.AlignCenter, label)


class ActionButton(PointerWatch, QPushButton):
    """A button for something that happens once: an update, a link, quitting."""

    # A soft pill like the track of a switch. No min-height or tall padding: the page reserves one line
    # (CONTROL_H) for it, and a taller button spilled over the switch below.
    STYLE = (f"QPushButton {{ background: rgba(28, 28, 28, 14); color: {SAND_INK}; border: none;"
             f" border-radius: 14px; padding: 0px 14px; min-height: 0px; font-family: '{SAND_SANS}';"
             f" font-size: {BUBBLE_FONT}px; }}"
             f" QPushButton[hot=\"true\"] {{ background: rgba(11, 109, 211, 26); color: {SAND_ACCENT}; }}"
             f" QPushButton:pressed {{ background: rgba(11, 109, 211, 46); }}")

    DARK_STYLE = ("QPushButton { background: rgba(255, 255, 255, 14); color: #ffffff; border: none;"
                  " border-radius: 14px; padding: 0px 14px; min-height: 0px; "
                  f"font-family: '{SAND_SANS}'; font-size: {BUBBLE_FONT}px; }}"
                  " QPushButton[hot=\"true\"] { background: rgba(11, 109, 211, 64); color: #ffffff; }"
                  " QPushButton:pressed { background: rgba(11, 109, 211, 100); color: #ffffff; }")

    def __init__(self, label: str, parent=None, dark: bool = False):
        super().__init__(label, parent)
        self.setStyleSheet(self.DARK_STYLE if dark else self.STYLE)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self._watch_pointer()

    def _pointer_moved(self, point):
        hot = point is not None
        if hot != self.property("hot"):
            self.setProperty("hot", hot)
            self.style().unpolish(self)
            self.style().polish(self)


class SlashButton(PointerWatch, QWidget):
    """A / at the far right inside the message field. A click opens the command list under the field. While the bot
    works it is a stop square in the same place, and the click stops the turn."""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.stopping = False
        self.stop_sent = False
        self.pressed = False
        self.hot = False
        self.setObjectName("slashButton")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(22, 22)
        self._watch_pointer()

    def _pointer_moved(self, point):
        hot = point is not None
        if hot != self.hot:
            self.hot = hot
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and not self.stop_sent:
            self.pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        was_pressed, self.pressed = self.pressed, False
        if event.button() == Qt.LeftButton and was_pressed and self.rect().contains(event.position().toPoint()):
            if self.stopping:
                self.stop_sent = True
            self.clicked.emit()
        self.update()
        super().mouseReleaseEvent(event)

    def set_stopping(self, stopping: bool):
        if stopping != self.stopping:
            self.stopping = stopping
            self.stop_sent = self.stop_sent and stopping
            self.update()

    def mark_stop_sent(self):
        """The stop was asked for (here or with Escape): the square dims and ignores clicks until the turn has ended."""
        if self.stopping and not self.stop_sent:
            self.stop_sent = True
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.stop_sent:
            painter.setOpacity(0.35)
        elif self.pressed:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(11, 109, 211, 64))
            painter.drawEllipse(self.rect())
        elif self.hot:  # the same soft blue as the other buttons light up with
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(11, 109, 211, 26))
            painter.drawEllipse(self.rect())
        painter.setPen(color(SAND_ACCENT))
        if self.stopping:
            painter.setBrush(color(SAND_ACCENT))
            inset = 8 if self.pressed else 7
            painter.drawRoundedRect(self.rect().adjusted(inset, inset, -inset, -inset), 2, 2)
            return
        painter.setFont(sans(bold=True))
        painter.drawText(self.rect(), Qt.AlignCenter, "/")


class MicButton(PointerWatch, QAbstractButton):
    """Hold to talk, drawn like the / beside it. While it records it is a filled disc with a pulsing ring; while
    the words are worked out the microphone pulses."""

    # The glyph, centred on (11, 11) in the 22x22 box, as heavy as the / and the stop square.
    CAPSULE = QRectF(8, 4.5, 6, 8)
    STAND = QRectF(6, 8.5, 10, 7)
    STEM_TOP, STEM_BOTTOM = 14.5, 17.5
    PEN_W = 2.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setToolTip("Hold to talk")
        self.state = ""  # "", "recording" or "busy"
        self.hot = False
        self.shown = True
        self._opacity = 1.0
        self._step = 0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(180)
        self._fade.valueChanged.connect(self._faded)
        self._fade.finished.connect(lambda: self.setVisible(self.shown))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(22, 22)
        self._watch_pointer()
        self._pulse = QTimer(self)
        self._pulse.setInterval(60)
        self._pulse.timeout.connect(self._beat)
        self.set_state("")

    def set_state(self, state: str):
        self.state = state
        self._step = 0
        if state:
            self._pulse.start()
        else:
            self._pulse.stop()
        self.update()

    def fade(self, shown: bool):
        """In or out; on its way out it takes no clicks."""
        if shown == self.shown:
            return
        self.shown = shown
        self.setAttribute(Qt.WA_TransparentForMouseEvents, not shown)
        if shown:
            self.show()
        self._fade.stop()
        self._fade.setStartValue(self._opacity)
        self._fade.setEndValue(1.0 if shown else 0.0)
        self._fade.start()

    def _faded(self, opacity):
        self._opacity = opacity
        self.update()

    def _beat(self):
        self._step = (self._step + 1) % 20
        self.update()

    def _pointer_moved(self, point):
        hot = point is not None
        if hot != self.hot:
            self.hot = hot
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        wave = abs(self._step - 10) / 10
        painter.setOpacity(self._opacity)
        ink = color(SAND_ACCENT)
        painter.setPen(Qt.NoPen)
        if self.state == "recording":
            painter.setBrush(QColor(214, 58, 43, 40 + int(70 * wave)))
            painter.drawEllipse(self.rect())
            painter.setBrush(QColor(214, 58, 43))
            painter.drawEllipse(self.rect().adjusted(2, 2, -2, -2))
            ink = QColor("white")
        elif self.isDown() or self.hot:
            painter.setBrush(QColor(11, 109, 211, 64 if self.isDown() else 26))
            painter.drawEllipse(self.rect())
        if self.state == "busy":
            painter.setOpacity(self._opacity * (0.3 + 0.7 * wave))
        # A filled capsule: an outline alone reads as two pillars at this size.
        painter.setPen(Qt.NoPen)
        painter.setBrush(ink)
        painter.drawRoundedRect(self.CAPSULE, 3, 3)
        painter.setPen(QPen(ink, self.PEN_W, Qt.SolidLine, Qt.RoundCap))
        painter.setBrush(Qt.NoBrush)
        painter.drawArc(self.STAND, 180 * 16, 180 * 16)
        painter.drawLine(QPointF(11, self.STEM_TOP), QPointF(11, self.STEM_BOTTOM))


class SlashList(PointerWatch, QWidget):
    """The commands that fit what is typed after a slash, as a list below the field. Longer than limit, it scrolls."""

    ROW_H = 36
    chosen = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.index = 0
        self.limit = 10 ** 6  # the most height it may take, in pixels; the bubble sets it from the screen
        self.offset = 0  # how far the rows are scrolled, in pixels
        self._pointer_at = None  # where the pointer was at the last look: only a move picks a row
        self._watch_pointer()
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()

    def height_for(self, count: int) -> int:
        return min(count * self.ROW_H, max(self.ROW_H, self.limit - 8)) + 8

    def _overflow(self) -> int:
        return max(0, len(self.rows) * self.ROW_H + 8 - self.height_for(len(self.rows)))

    def _scroll_to(self, offset: float):
        offset = min(max(0, round(offset)), self._overflow())
        if offset != self.offset:
            self.offset = offset
            self.update()

    def _reveal(self):
        """Scroll just far enough that the selected row is in view."""
        top = self.index * self.ROW_H
        visible = self.height_for(len(self.rows)) - 8
        self._scroll_to(min(max(self.offset, top + self.ROW_H - visible), top))

    def show_rows(self, rows: list, index: int = 0):
        self.rows, self.index = rows, min(index, max(0, len(rows) - 1))
        self.offset = 0
        self._reveal()
        self.setVisible(bool(rows))
        self.update()

    def move_selection(self, step: int):
        if self.rows:
            self.index = (self.index + step) % len(self.rows)
            self._reveal()
            self.update()

    def current(self) -> str:
        return self.rows[self.index][0] if self.rows else ""

    def _row_at(self, y: float) -> int:
        return min(max(int((y - 4 + self.offset) // self.ROW_H), 0), max(0, len(self.rows) - 1))

    def wheelEvent(self, event):
        pixels = event.pixelDelta().y() or event.angleDelta().y() / 120 * 40  # one notch, as in the bubble
        self._scroll_to(self.offset - pixels)
        self.index = self._row_at(event.position().y())
        event.accept()

    def _hover(self, y: float):
        index = self._row_at(y)
        if index != self.index:
            self.index = index
            self.update()

    def _pointer_moved(self, point):
        """The widget is rarely the app in front, so Qt sends it no mouse moves: the row under the pointer is looked
        up like the buttons do. A pointer that stands still leaves the arrow keys alone."""
        at = None if point is None else (point.x(), point.y())
        if at is not None and at != self._pointer_at:
            self._hover(point.y())
        self._pointer_at = at

    def mouseMoveEvent(self, event):
        self._hover(event.position().y())

    def mouseReleaseEvent(self, event):
        if self.rows:
            self.chosen.emit(self.rows[self._row_at(event.position().y())][0])

    PAD_X = 12  # text inset; the highlight runs 4px from the edge
    GAP = 14  # between a command and its note

    @staticmethod
    def _fonts() -> tuple:
        return sans(bold=True), sans(BUBBLE_FONT - 1)

    def command_w(self) -> int:
        """The command column fits the longest command, so /connections is not cut."""
        command_font, _note_font = self._fonts()
        metrics = QFontMetrics(command_font)
        return max((metrics.horizontalAdvance(command) for command, _note in self.rows), default=0) + self.GAP

    def wanted_width(self) -> int:
        """Wide enough for every command and its whole note."""
        _command_font, note_font = self._fonts()
        notes = QFontMetrics(note_font)
        widest = max((notes.horizontalAdvance(note) for _command, note in self.rows), default=0)
        return 2 * self.PAD_X + self.command_w() + widest

    def paintEvent(self, _event):
        """Flat rows on the bubble's own white: the bubble is the only outline."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        command_font, note_font = self._fonts()
        command_w = self.command_w()
        note_x = self.PAD_X + command_w
        notes = QFontMetrics(note_font)
        first = self.offset // self.ROW_H
        for i, (command, note) in enumerate(self.rows[first:first + self.height() // self.ROW_H + 2], first):
            top = 4 + i * self.ROW_H - self.offset
            if i == self.index:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(11, 109, 211, 26))
                painter.drawRoundedRect(QRectF(4, top, self.width() - 8, self.ROW_H), 7, 7)
            painter.setFont(command_font)
            painter.setPen(color(SAND_ACCENT))
            painter.drawText(QRectF(self.PAD_X, top, command_w, self.ROW_H), Qt.AlignVCenter | Qt.AlignLeft, command)
            painter.setFont(note_font)
            painter.setPen(color(SAND_INK_SOFT))
            room = max(0, self.width() - note_x - self.PAD_X - (6 if self._overflow() else 0))
            painter.drawText(QRectF(note_x, top, room, self.ROW_H), Qt.AlignVCenter | Qt.AlignLeft,
                             notes.elidedText(note, Qt.ElideRight, room))
        if self._overflow():
            # The same hairline thumb as the bubble's own scroll bar.
            track = self.height() - 8
            thumb = max(24, track * track / (track + self._overflow()))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(28, 28, 28, 115))
            at = 4 + (track - thumb) * self.offset / self._overflow()
            painter.drawRoundedRect(QRectF(self.width() - 5, at, 3, thumb), 1.5, 1.5)


class Labelled(QWidget):
    """A widget with its label painted at the left and its control next to it."""

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self._label = label

    def _label_w(self) -> int:
        return QFontMetrics(sans()).horizontalAdvance(self._label)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setFont(sans())
        painter.setPen(color(SAND_INK))
        painter.drawText(QRectF(0, 0, self.width(), self.height()), Qt.AlignVCenter | Qt.AlignLeft, self._label)


class ValueSlider(Labelled):
    """A label with a slider from 0 to 100 next to it; changed says the value at every step."""

    changed = Signal(int)
    STYLE = (f"QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: rgba(28, 28, 28, 38); }}"
             f" QSlider::sub-page:horizontal {{ background: {SAND_ACCENT}; border-radius: 2px; }}"
             f" QSlider::handle:horizontal {{ background: #ffffff; border: 1px solid rgba(28, 28, 28, 56);"
             f" width: 16px; height: 16px; margin: -7px 0; border-radius: 9px; }}")

    def __init__(self, label: str, value: int, parent=None):
        super().__init__(label, parent)
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setRange(0, 100)
        self.slider.setValue(int(value))
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.setCursor(Qt.PointingHandCursor)
        self.slider.setStyleSheet(self.STYLE)
        self.slider.valueChanged.connect(self.changed.emit)

    def resizeEvent(self, _event):
        label_w = self._label_w()
        self.slider.setGeometry(label_w + 14, 0, max(40, self.width() - label_w - 14), self.height())


FIELD_STYLE = (f"QLineEdit, QPlainTextEdit {{ background: rgba(28, 28, 28, 14); color: {SAND_INK}; border: none;"
               f" border-radius: 8px; padding: 0px 8px; font-family: '{SAND_SANS}'; font-size: {BUBBLE_FONT}px; }}")


class TextField(Labelled):
    """A labelled line. The page reads it when you save, so a click on Save still sees the last letter.

    With a submit button (↵), that button or Enter emits submitted."""

    submitted = Signal()

    def __init__(self, label: str, value: str, parent=None, submit: bool = False):
        super().__init__(label, parent)
        self.command = ""
        self.edit = QLineEdit(value, self)
        self.edit.setStyleSheet(FIELD_STYLE)
        self.edit.setFocusPolicy(Qt.StrongFocus)
        self._initial = value
        self.enter = None
        if submit:
            self.enter = ActionButton("↵", self)
            self.enter.setStyleSheet(ActionButton.STYLE + " QPushButton { padding: 0px 8px; }")
            self.enter.clicked.connect(self.submitted)
            self.edit.returnPressed.connect(self.submitted)

    def text_value(self) -> str:
        return self.edit.text()

    def in_use(self) -> bool:
        """Changed, or being typed in: the page around it must not go away."""
        return self.edit.hasFocus() or self.edit.text() != self._initial

    def resizeEvent(self, _event):
        label_w = self._label_w()
        button_w = self.enter.sizeHint().width() + 6 if self.enter else 0
        self.edit.setGeometry(label_w + 14, 4, max(40, self.width() - label_w - 14 - button_w), max(16, self.height() - 8))
        if self.enter:
            self.enter.setGeometry(self.width() - button_w + 6, 4, button_w - 6, max(16, self.height() - 8))


class TextEditor(QPlainTextEdit):
    """The widget.json text. Taller than one row; the page reads it on Save."""

    def __init__(self, value: str, parent=None):
        super().__init__(value, parent)
        self.command = "editor"
        self.setStyleSheet(FIELD_STYLE)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setTabChangesFocus(True)
        self._initial = value

    def text_value(self) -> str:
        return self.toPlainText()

    def in_use(self) -> bool:
        return self.hasFocus() or self.toPlainText() != self._initial
