"""The bubble: a separate window above the face.

Two shapes: the thinking cloud (kind "think") and the speech bubble (kind "say"
and "hint"). A speech bubble can get an input field and a row of links.
"""

import html
import math
import os
import sys
import tempfile
import threading
import time

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QEasingCurve,
    QEvent,
    QIODevice,
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QGuiApplication,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRegion,
    QShortcut,
    QTextCursor,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QTextBrowser,
    QWidget,
)

from botwidget import attachments, menu_pages, power, speech
from botwidget.acplink import SELF_EDIT_NOTE
from botwidget.avatar import AVATAR_SIZE, CIRCLE_R, avatar_svg
from botwidget.bubble import (
    bubble_body_svg,
    bubble_deco_svg,
    bubble_height_cap,
    bubble_shadow_svg,
    bubble_width,
    chat_height_cap,
    cloud_arcs,
    cloud_body_svg,
    cloud_shadow_svg,
    content_height,
    leave_open,
    line_height,
    menu_height_cap,
    panel_pad,
    panel_rects,
    reading_seconds,
)
from botwidget.config import always_on_top, draft, set_draft


def window_layer(face=None):
    """Stay on top when the setting says so, or while the arc is open so a bubble can sit above guests."""
    if always_on_top():
        return Qt.WindowStaysOnTopHint
    host = getattr(face, "faces", None)
    if host is not None and getattr(host, "_semicircle_phase", "idle") != "idle":
        return Qt.WindowStaysOnTopHint
    return Qt.WindowStaysOnBottomHint

from botwidget.bubble_layout import bubble_panels
from botwidget.markdown import block_text, md_blocks, plain_text
from botwidget.qt_ui import desktops, glass, screens
from botwidget.qt_ui.controls import (
    ActionButton,
    ItemRow,
    MicButton,
    SlashButton,
    SlashList,
    Switch,
    TextEditor,
    TextField,
    ValueSlider,
)
from botwidget.qt_ui.measure import measure
from botwidget.qt_ui.native import drop_hidden, native_id, raise_window, set_flags
from botwidget.qt_ui.render import blurred, cut_out, stacked, svg_pixmap
from botwidget.qt_ui.text_doc import fill_document, sans, selected_text
from botwidget.system.current import before_show, pointer_window, send_behind_windows
from botwidget.theme import (
    BUBBLE_MAX_SCREEN_SHARE,
    BUBBLE_MAX_W,
    BUBBLE_WAIT_MAX,
    BUBBLE_WIDER,
    BUSY_CYCLE_S,
    BUSY_MS,
    BUSY_SHARE,
    BUSY_WIDTH,
    GLASS_FADE,
    PAD_BODY,
    PAD_PANEL_X,
    PAD_SVG,
    SAND_ACCENT,
    SAND_GLASS_BOTTOM,
    SAND_GLASS_TOP,
    SAND_INK,
    SAND_ON_USER,
    SAND_PANEL_USER_BOTTOM,
    SAND_PANEL_USER_TOP,
    SAND_RADIUS,
    SAND_RADIUS_PANEL,
    SHADOW_BLUR,
    TAIL_ROOM,
)

STYLE = f"""
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QTextBrowser, QTextBrowser > QWidget {{ background: transparent; border: none; padding: 0; }}
QScrollBar:vertical {{ background: transparent; width: 6px; margin: 0; }}
QScrollBar::handle:vertical {{ background: transparent; border-radius: 3px; min-height: 24px; }}
QScrollArea:hover QScrollBar::handle:vertical, QScrollArea[bar="true"] QScrollBar::handle:vertical {{ background: rgba(28, 28, 28, 115); }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; border: none; height: 0; }}
QPlainTextEdit {{
    background: rgba(255, 255, 255, 180); color: {SAND_INK};
    border: 1px solid rgba(255, 255, 255, 140); border-radius: 10px; padding: 8px;
}}
QPlainTextEdit:focus {{ background: rgba(255, 255, 255, 220); border-color: rgba(22, 128, 243, 180); }}
QLabel#links {{ color: {SAND_ACCENT}; }}
QLabel#attachments {{ color: {SAND_INK}; }}
"""
ENTRY_H = 34
ENTRY_MAX_LINES = 5
ATTACH_H = 26
COMMANDS_GAP = 4
FOLLOW_SLACK = 6  # a thought counts as read to its end when it is scrolled this close to the bottom
ENTRY_PAD = 18  # the field's padding and border, above and below its lines
ENTRY_GAP = 8
LINKS_H = 26
MIN_INTERACTIVE_W = 240
MESSAGE_MAX_CHARS = 100_000  # what the widget sends; OpenBot took 200 000 in a test and refused 2 000 000
SCROLLBAR_W = 6
NOTICE_MS = 1600
GROW_MS = 240
OPEN_SLIDE = 14  # a new bubble starts this many pixels toward its face
OPEN_TOWARD = {"above": (0, 1), "below": (0, -1), "right": (-1, 0), "left": (1, 0)}
OLDER_PAUSE_S = 0.3
OLDER_END_SHARE = 0.4  # a message that came in above is shown from its end, with this share of the view below it
# The line for the message before shows when you scroll up at the top, or the pointer is in the top MORE_ZONE_PX of
# the bubble, and then it stays. Scrolling on at the top pulls it: it swells with the distance you scrolled (PULL_PX
# pixels loads the message), shrinks again when you scroll back down, and when you let go it shoots back up. A click
# loads the message at once. On a page of the menu the same line is the way back, but it is not drawn until you
# scroll, or the pointer or a press comes near it. It fades out again after a short idle.
MORE_ZONE_PX = 28
# A pointer that left the bubble does not close it at once: a moment of grace, and longer while the pointer still
# moves fast (on its way somewhere, probably back), up to a limit. Tests set LEAVE_MAX_S to 0.
LEAVE_GRACE_S = 0.4
LEAVE_MOVING_PX_S = 300
LEAVE_MAX_S = 1.5
FIELD_LINGER_S = 0.8  # the field for a message stays this long after the pointer left
PULL_PX = 140
WHEEL_PX = 40  # one notch of a mouse wheel, which has no pixel distance of its own
LET_GO_S = 0.15  # without a finger on a trackpad, the wheel stopping this long is letting go
RECOIL_RATE = 0.0003  # what is left of the pull after a second of letting go, and ...
RECOIL_PX_S = 260  # ... how fast it also shrinks in a straight line
TAIL_LENGTH = 7
THINK_GAP = 12  # the extra distance of a thinking cloud from the face, for the balls on their arc

# A button of a menu page: the pill sits in the middle of its line.
BUTTON_H = 28
# How long the words that were spoken stay up after they went out.
HEARD_S = 4

def mark_before_show(widget) -> None:
    """Called right before a top-level window of ours is mapped; see system before_show."""
    flags = widget.windowFlags()
    layer = "above" if flags & Qt.WindowStaysOnTopHint else "below" if flags & Qt.WindowStaysOnBottomHint else ""
    before_show(native_id(widget), layer)


class MarkedShow:
    """A top-level window of ours: marked before every show. List it before the Qt class."""

    def setVisible(self, visible: bool):
        if visible:
            mark_before_show(self)
        super().setVisible(visible)


def pointer_on_no_window() -> bool:
    """XWayland: the pointer is over no X window at all, so it is on another app or the desktop.

    The enter/leave events of our windows can get lost when the pointer goes straight onto a Wayland window;
    the X server's own answer does not. Only 0 counts: another X window under the pointer is left to the
    leave event.
    """
    return pointer_window() == 0


def pointer_on(widget) -> bool | None:
    """X: is the pointer on this very window? None where the X server cannot tell.

    The answer of the X server is the top window under the pointer, so it holds when enter/leave events got
    lost (a bubble that shrank away from under the pointer after the back arrow, a jump onto another app),
    and a bubble hidden behind another window does not count as pointed at.
    """
    if QGuiApplication.platformName() != "xcb":
        return None
    child = pointer_window()
    if child is None:
        return None
    return child == native_id(widget)


def pasted_files(source) -> list:
    """Files and pictures on the clipboard, copied under the shared folder; none when it holds only text."""
    paths = [p for p in (
        [attachments.store_file(url.toLocalFile()) for url in source.urls()
         if url.isLocalFile() and os.path.isfile(url.toLocalFile())]
        if source.hasUrls() else []) if p is not None]
    if not paths and source.hasImage():
        image = source.imageData()
        if isinstance(image, QImage) and not image.isNull():
            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.WriteOnly)
            image.save(buffer, "PNG")
            paths.append(attachments.store_bytes("image.png", bytes(data)))
    return paths


class BubbleEntry(QPlainTextEdit):
    """The input field: Enter sends, Shift+Enter starts a new line, files and pictures can be pasted,
    and the field grows with its lines."""

    returnPressed = Signal()
    dismissed = Signal()
    resized = Signal()
    attached = Signal(list)  # paths of pasted files and pictures
    moved = Signal(int)  # up or down in the list of slash commands
    completed = Signal()  # Tab: the command that is selected goes into the field
    chosen = Signal()  # Return: the command that is selected runs
    closed = Signal()  # Escape: only the list of commands goes away
    used = Signal()  # a click or a key: the user is at the field themselves
    slash_asked = Signal()  # the / button: the list under the field
    stop_asked = Signal()  # the same button while the bot works: stop the turn

    def __init__(self, parent=None):
        super().__init__(parent)
        self.commands_open = False
        self.slash_button = SlashButton(self)
        self.slash_button.clicked.connect(
            lambda: (self.stop_asked if self.slash_button.stopping else self.slash_asked).emit())
        # Hold to talk: press starts a recording, release transcribes it into this field and sends it.
        self.mic_button = MicButton(self)
        # Before the first resize: margins set later leave the text wrapped to the wider viewport.
        self.setViewportMargins(0, 0, self.slash_button.width() + self.mic_button.width() + 14, 0)
        self.history = lambda: []  # earlier prompts, oldest first
        self._recall = None  # index into the history while Up/Down walk through it
        self._draft = ""
        self._recalling = False
        self.textChanged.connect(self._typed)
        self.textChanged.connect(self.show_mic)
        self.document().setDocumentMargin(0)
        self.setTabChangesFocus(True)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        # Spaces at the end of a line hang outside the width by default, and the cursor behind them then pulls the
        # text sideways and hides its left part. Counted in the width they wrap like any letter.
        option = self.document().defaultTextOption()
        option.setFlags(option.flags() | QTextOption.IncludeTrailingSpaces)
        self.document().setDefaultTextOption(option)
        self.horizontalScrollBar().valueChanged.connect(self._stay_left)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().documentLayout().documentSizeChanged.connect(self._document_resized)

    def set_commands_open(self, on: bool):
        """With the list of commands up, the field's buttons go."""
        self.commands_open = on
        self.slash_button.setVisible(not on)
        self.show_mic()

    def show_mic(self):
        """Talking is for an empty field; a recording under way keeps its button."""
        self.mic_button.fade(not self.commands_open and bool(self.mic_button.state or not self.text()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        side = self.slash_button.width()
        self.slash_button.move(self.width() - side - 6, max(0, (self.height() - side) // 2))
        self.mic_button.move(self.slash_button.x() - self.mic_button.width() - 6,
                             max(0, (self.height() - self.mic_button.height()) // 2))
        reserved = side + self.mic_button.width() + 14
        if self.viewportMargins().right() != reserved:
            self.setViewportMargins(0, 0, reserved, 0)

    def mousePressEvent(self, event):
        # A click into the field asks for the keyboard, also where the window manager does not focus on click.
        self.window().activateWindow()
        self.used.emit()
        super().mousePressEvent(event)

    def _document_resized(self, _size):
        # A scrollbar only once the lines no longer fit: before that it would flash up for the moment
        # a new line has wrapped and the field has not grown yet.
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if self.line_count() > ENTRY_MAX_LINES
                                        else Qt.ScrollBarAlwaysOff)
        self.resized.emit()
        # The field grows a moment later: until then the cursor may sit below what is shown.
        QTimer.singleShot(0, self._show_cursor)

    def _stay_left(self, value: int):
        """The text wraps, so it never needs to scroll sideways."""
        if value:
            self.horizontalScrollBar().setValue(0)

    def line_count(self) -> int:
        """The lines on screen, wrapped ones too: a paragraph that wraps over six lines is six lines, not one block.
        Counted from the layout of each block; the height of the document is in lines or in pixels, depending on
        the system."""
        total, block = 0, self.document().begin()
        while block.isValid():
            total += max(1, block.lineCount())
            block = block.next()
        return max(1, total)

    def _show_cursor(self):
        if self.line_count() <= ENTRY_MAX_LINES:
            self.verticalScrollBar().setValue(0)
        else:
            self.ensureCursorVisible()

    def canInsertFromMimeData(self, source) -> bool:
        return source.hasUrls() or source.hasImage() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        paths = pasted_files(source)
        if paths:
            self.attached.emit(paths)
        elif source.hasText():
            super().insertFromMimeData(source)

    def focusNextPrevChild(self, forward: bool) -> bool:
        # Tab never gets to keyPressEvent in a field that lets it move the focus.
        if self.commands_open and forward:
            self.completed.emit()
            return True
        return super().focusNextPrevChild(forward)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str):
        self.setPlainText(text)

    def wanted_height(self) -> int:
        lines = min(ENTRY_MAX_LINES, self.line_count())
        return max(ENTRY_H, lines * self.fontMetrics().lineSpacing() + ENTRY_PAD + 2)

    def _typed(self):
        if not self._recalling:
            self._recall = None

    def _walk_history(self, step: int) -> bool:
        """Up: the prompt before. Down: the one after, and at the end what was typed before Up. False when the key
        is just a cursor move."""
        cursor = self.textCursor()
        if step < 0 and cursor.blockNumber() > 0 or step > 0 and cursor.blockNumber() < self.document().blockCount() - 1:
            return False
        prompts = self.history()
        if step < 0:
            if not prompts or self._recall == 0:
                return self._recall is not None
            if self._recall is None:
                self._draft, self._recall = self.text(), len(prompts)
            self._recall -= 1
        else:
            if self._recall is None:
                return False
            self._recall += 1
        self._recalling = True
        self.setText(self._draft if self._recall >= len(prompts) else prompts[self._recall])
        self._recalling = False
        if self._recall >= len(prompts):
            self._recall = None
        self.moveCursor(QTextCursor.End)
        return True

    def keyPressEvent(self, event):
        """Escape closes the bubble without sending anything and keeps what was typed; with the list of commands open it
        closes that."""
        self.used.emit()
        if self.commands_open and not event.modifiers() & Qt.ShiftModifier:
            handled = {Qt.Key_Up: lambda: self.moved.emit(-1), Qt.Key_Down: lambda: self.moved.emit(1),
                       Qt.Key_Tab: self.completed.emit, Qt.Key_Escape: self.closed.emit}
            if event.key() in handled:
                handled[event.key()]()
                return
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.chosen.emit()
                return
        if event.key() == Qt.Key_Escape:
            self.dismissed.emit()
            return
        if (event.key() in (Qt.Key_Up, Qt.Key_Down) and not event.modifiers() & ~Qt.KeypadModifier
                and self._walk_history(-1 if event.key() == Qt.Key_Up else 1)):
            return
        if (sys.platform == "darwin" and event.key() == Qt.Key_Backspace
                and event.modifiers() == Qt.ControlModifier):
            # Cmd+Backspace: the line up to the cursor, as in any other Mac text field; Qt does not do it itself.
            cursor = self.textCursor()
            if not cursor.hasSelection():
                # The paragraph start, not the visual line: a wrapped line would stop mid-sentence.
                cursor.setPosition(cursor.block().position(), cursor.MoveMode.KeepAnchor)
                if not cursor.hasSelection():
                    cursor.movePosition(cursor.MoveOperation.PreviousCharacter, cursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
            self.returnPressed.emit()
            return
        super().keyPressEvent(event)


class CopyNotice(QWidget):
    """"Copied" in the middle of a message: the words fade out behind it, then it fades away itself."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.text, self.dark, self.level = "", False, 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(NOTICE_MS)
        for at, level in ((0.0, 0.0), (0.12, 1.0), (0.7, 1.0), (1.0, 0.0)):
            self._fade.setKeyValueAt(at, level)
        self._fade.valueChanged.connect(self._set_level)
        self._fade.finished.connect(self.hide)
        self.hide()

    def show_over(self, rect: QRect, text: str, dark: bool):
        self.level = 0.0
        self.text, self.dark = text, dark
        self.setGeometry(rect)
        self.show()
        self.raise_()
        self._fade.stop()
        self._fade.start()

    def dismiss(self):
        self._fade.stop()
        self.hide()

    def _set_level(self, level):
        self.level = float(level)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        # The dark glass of the message you wrote, on any message: a white label would sit on the glass as a lump.
        gradient = QLinearGradient(0, 0, 0, self.height())
        for at, name in ((0.0, SAND_PANEL_USER_TOP), (1.0, SAND_PANEL_USER_BOTTOM)):
            colour = QColor(name)
            colour.setAlphaF(0.94 * self.level)
            gradient.setColorAt(at, colour)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(gradient))
        painter.drawRoundedRect(self.rect(), SAND_RADIUS_PANEL, SAND_RADIUS_PANEL)
        edge = QColor("#ffffff")
        edge.setAlphaF(0.18 * self.level)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(edge)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), SAND_RADIUS_PANEL, SAND_RADIUS_PANEL)
        ink = QColor(SAND_ON_USER)
        ink.setAlphaF(self.level)
        painter.setPen(ink)
        painter.setFont(sans(bold=True))
        painter.drawText(self.rect(), Qt.AlignCenter, self.text)


class Growth:
    """A bubble changing size: it starts at this width and height and grows to the real ones."""

    def __init__(self, width: int, height: int, added: int = 0, opening: bool = False):
        self.width, self.height, self.added, self.opening = width, height, added, opening
        self.progress = 0.0
        self.room = None  # QRect the window covers for the whole growth, see _growth_room


class OlderScroll(QScrollArea):
    """Scrolling at the top says so (pulled, with the distance in pixels, up being positive; whether it is only the
    momentum after a lifted finger; whether a finger is still on the pad); what the bubble does with that is up to
    the bubble."""

    pulled = Signal(float, bool, bool, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pull_active = lambda: False
        self._last_wheel = 0.0

    def wheelEvent(self, event):
        bar = self.verticalScrollBar()
        phase = event.phase()
        pixels = event.pixelDelta().y() or event.angleDelta().y() / 120 * WHEEL_PX
        now = time.monotonic()
        # A new scroll: a new finger on the pad, or the wheel was still. Any wheel event counts, not only those at the
        # top: scrolling up through a long message must not look like a new scroll when it reaches the top again.
        fresh = phase == Qt.ScrollBegin or now - self._last_wheel > LET_GO_S
        self._last_wheel = now
        if bar.value() <= bar.minimum() and (pixels > 0 or self.pull_active()):
            self.pulled.emit(float(pixels), phase == Qt.ScrollMomentum, phase in (Qt.ScrollBegin, Qt.ScrollUpdate), fresh)
            event.accept()
            return
        super().wheelEvent(event)


class BubbleText(QTextBrowser):
    """The words in the bubble as real text: a click copies the message, a drag selects and copies."""

    clicked = Signal(float, float, bool)  # where in the text, and whether shift was held
    command = Signal(str)  # a menu row was clicked
    SLOP = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.message_at = lambda x, y: None
        self._press = None
        self._shift = False
        self._dragging = False
        self.setFrameShape(QTextBrowser.NoFrame)
        # Not openLinks: that would navigate this read-only view. The window opens the link itself.
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.anchorClicked.connect(self._open)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.setFocusPolicy(Qt.ClickFocus)
        self.viewport().setAutoFillBackground(False)
        self.viewport().setMouseTracking(True)

    def _open(self, url: QUrl):
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)
        elif url.scheme() == "file":
            QDesktopServices.openUrl(url)
        elif url.scheme() == "bw":
            self.command.emit(url.path())

    def wheelEvent(self, event):
        """The text is never taller than its frame: the bubble scrolls, not the text."""
        event.ignore()

    def createMimeDataFromSelection(self):
        """Copy (Cmd+C or Ctrl+C) puts a wrapped paragraph on the clipboard as one line, not one per wrapped row."""
        cursor = self.textCursor()
        mime = QMimeData()  # not the default one: it builds its plain text itself and ignores setText
        mime.setText(selected_text(self.document(), cursor.selectionStart(), cursor.selectionEnd()))
        mime.setHtml(cursor.selection().toHtml())
        return mime

    def _cursor_for(self, pos):
        """A hand over a message (a click copies it), the text cursor while selecting."""
        if self._dragging:
            shape = Qt.IBeamCursor
        elif self.anchorAt(pos) or self.message_at(pos.x(), pos.y()) is not None:
            shape = Qt.PointingHandCursor
        else:
            shape = Qt.ArrowCursor
        self.viewport().setCursor(shape)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            near = getattr(self, "pressed_near", None)
            if near is not None:
                pos = event.position()
                near(pos.x(), pos.y())
            self._press = event.position().toPoint()
            self._shift = bool(event.modifiers() & Qt.ShiftModifier)
            self._dragging = False
            if self._shift:
                # Shift is for copying markdown; the text control would take it as "extend the selection".
                cursor = self.textCursor()
                cursor.clearSelection()
                self.setTextCursor(cursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if self._shift and self._press is not None:
            self._cursor_for(pos)
            return
        super().mouseMoveEvent(event)
        if self._press is not None and event.buttons() & Qt.LeftButton and not self._dragging:
            if (pos - self._press).manhattanLength() > self.SLOP:
                self._dragging = True
        self._cursor_for(pos)

    def mouseReleaseEvent(self, event):
        if not self._shift:
            super().mouseReleaseEvent(event)
        pos = event.position().toPoint()
        if event.button() == Qt.LeftButton and self._press is not None:
            if self._dragging:
                pass
            elif not self.anchorAt(self._press):
                cursor = self.textCursor()
                cursor.clearSelection()
                self.setTextCursor(cursor)
                self.clicked.emit(pos.x(), pos.y(), self._shift)
        self._press, self._dragging = None, False
        self._cursor_for(pos)

class Trail(QWidget):
    """The balls between a thinking cloud and its bot, a chain: each is a spring toward its own place, and no ball may
    stray far from the next. The one next to the bot follows the bot closely, the one next to the cloud follows the
    cloud closely, the one between lags behind both. Their own see-through window, because they reach from the cloud
    to the bot and move every frame."""

    travels = True
    RADII = (5.2, 3.5, 2.2)  # the biggest, next to the cloud, first
    STIFFNESS = (240.0, 140.0, 280.0)
    DAMPING = (1.0, 0.9, 1.0)
    BOW = 8.0  # how far the middle of the chain bows sideways
    GAP = 1.0  # between two balls that hang together
    SLACK = 2.5  # how far a link may stretch
    BULGE = 7.0  # the puffs of the cloud stick out of its rectangle
    PAD = 6

    def __init__(self, bubble):
        super().__init__()
        self.bubble = bubble
        # Trail always stays on top: it bridges the cloud and bot, and on Linux
        # a WindowStaysOnBottomHint window leaves black artefacts during drag.
        set_flags(self, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
                  | Qt.NoDropShadowWindowHint
                  | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._balls = []  # [x, y, vx, vy] per ball, in screen px
        self._at = 0.0

    def setVisible(self, visible: bool):
        if visible:
            mark_before_show(self)
        super().setVisible(visible)
        if not visible:
            self._balls = []
            drop_hidden(self)

    def ends(self, cloud: QRectF, bot: QPointF) -> tuple:
        """Where the chain is fastened: on the edge of the cloud and on the edge of the bot, and the way between."""
        centre = cloud.center()
        dx, dy = bot.x() - centre.x(), bot.y() - centre.y()
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        reach = min(cloud.width() / 2 / abs(ux) if ux else math.inf, cloud.height() / 2 / abs(uy) if uy else math.inf)
        reach += self.BULGE
        return ((centre.x() + ux * reach, centre.y() + uy * reach),
                (bot.x() - ux * (CIRCLE_R + 2), bot.y() - uy * (CIRCLE_R + 2)), (ux, uy))

    def targets(self, cloud: QRectF, bot: QPointF) -> list:
        """Where each ball would hang: the first against the cloud, the last against the bot, the middle one between
        them with a little bow."""
        (ax, ay), (bx, by), (ux, uy) = self.ends(cloud, bot)
        r0, r2 = self.RADII[0], self.RADII[2]
        first, last = (ax + ux * r0, ay + uy * r0), (bx - ux * r2, by - uy * r2)
        bow = min(self.BOW, math.hypot(last[0] - first[0], last[1] - first[1]) / 4)
        middle = ((first[0] + last[0]) / 2 - uy * bow, (first[1] + last[1]) / 2 + ux * bow)
        return [first, middle, last]

    def _hold(self, balls: list, ends: tuple):
        """Keep it a chain: the two ends stay fastened, but neighbours never overlap and never drift far apart, and
        that comes last: when the bot is thrown the chain trails behind it in one piece instead of tearing."""
        for ball, (px, py), r in ((balls[0], ends[0], self.RADII[0]), (balls[2], ends[1], self.RADII[2])):
            dx, dy = px - ball[0], py - ball[1]
            d = math.hypot(dx, dy)
            if d > r + 4:
                ball[0] += dx * (d - r - 4) / d
                ball[1] += dy * (d - r - 4) / d
        for _ in range(12):
            for i, j in ((0, 1), (1, 2)):
                a, b = balls[i], balls[j]
                dx, dy = b[0] - a[0], b[1] - a[1]
                d = math.hypot(dx, dy) or 1e-6
                touching = self.RADII[i] + self.RADII[j]
                if d > touching + self.GAP + self.SLACK:
                    k = (d - touching - self.GAP - self.SLACK) / d / 2
                elif d < touching:
                    k = (d - touching) / d / 2
                else:
                    continue
                a[0] += dx * k
                a[1] += dy * k
                b[0] -= dx * k
                b[1] -= dy * k

    def step(self, cloud: QRectF, bot: QPointF):
        goals = self.targets(cloud, bot)
        ends = self.ends(cloud, bot)[:2]
        now = time.monotonic()
        dt = min(now - self._at, 1 / 30) if self._at else 0.0
        self._at = now
        if not self._balls:
            self._balls = [[x, y, 0.0, 0.0] for x, y in goals]
        before = [(b[0], b[1]) for b in self._balls]
        for ball, (gx, gy), k, z in zip(self._balls, goals, self.STIFFNESS, self.DAMPING, strict=False):
            for _ in range(4):
                h = dt / 4
                ball[2] += (k * (gx - ball[0]) - 2 * z * math.sqrt(k) * ball[2]) * h
                ball[3] += (k * (gy - ball[1]) - 2 * z * math.sqrt(k) * ball[3]) * h
                ball[0] += ball[2] * h
                ball[1] += ball[3] * h
        self._hold(self._balls, ends)
        if dt:
            for ball, (x, y) in zip(self._balls, before, strict=False):
                ball[2], ball[3] = (ball[0] - x) / dt, (ball[1] - y) / dt  # what the chain forced is speed, too
        edge = max(self.RADII) + self.PAD
        left = min(b[0] for b in self._balls) - edge
        top = min(b[1] for b in self._balls) - edge
        right = max(b[0] for b in self._balls) + edge
        bottom = max(b[1] for b in self._balls) + edge
        area = QRect(int(left), int(top), int(right - left) + 1, int(bottom - top) + 1)
        if self.geometry() != area:
            self.setGeometry(area)
        if not self.isVisible():
            desktops.apply(self)  # before it shows: it opens on this desktop
            self.show()
            desktops.apply(self)
        # Only raise when first shown: WindowStaysOnTopHint keeps it above everything.
        # Raising every frame causes black artefacts on Linux/X11 during drag.
        if not getattr(self, "_raised", False):
            self._raised = True
            raise_window(self)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(-self.x(), -self.y())
        alpha = round(255 * glass.alpha())
        for (x, y, _vx, _vy), r in zip(self._balls, self.RADII, strict=False):
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 38))
            painter.drawEllipse(QPointF(x, y + 1.5), r + 1, r + 1)
            fill = QLinearGradient(x, y - r, x, y + r)
            for at, colour in ((0.0, SAND_GLASS_TOP), (1.0, SAND_GLASS_BOTTOM)):
                tone = QColor(colour)
                tone.setAlpha(alpha)
                fill.setColorAt(at, tone)
            painter.setBrush(QBrush(fill))
            painter.setPen(QColor(28, 28, 28, 40))
            painter.drawEllipse(QPointF(x, y), r, r)
        painter.end()


class TapWatcher(QObject):
    """One filter for the whole app: a press that came from a finger marks the bubble it landed on."""

    def eventFilter(self, watched, event):
        try:
            kind = event.type()  # PySide raises on event types it has no name for
        except (ValueError, SystemError):
            return False
        if isinstance(watched, QWidget) and kind == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            window = watched.window()
            face = getattr(window, "face", None)
            # A field on a page accepts Escape itself. The page still goes straight back to the chat.
            entry = getattr(window, "_entry", None)
            typing_command = getattr(window, "_input", False) and getattr(entry, "commands_open", False)
            # A slash list in the field closes itself. A page goes back to the chat.
            if face is not None and not typing_command and getattr(face, "_menu_page", None):
                face.open_input()
                return True
        pressed = kind == QEvent.MouseButtonPress
        if not pressed or not isinstance(watched, QWidget):
            return False
        window = watched.window()
        if event.source() != Qt.MouseEventNotSynthesized and isinstance(window, BubbleWindow):
            window._tapped = True
        # A press on the face or inside its bubble is that window's own click. Anywhere else collapses it.
        if getattr(window, "travels", False) or hasattr(window, "bubble"):
            return False
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, BubbleWindow) and widget.isVisible() and not widget.holding():
                widget.face.collapse()
        return False


_tap_watcher = None


def _watch_taps() -> TapWatcher:
    global _tap_watcher
    if _tap_watcher is None:
        _tap_watcher = TapWatcher()
        QApplication.instance().installEventFilter(_tap_watcher)
    return _tap_watcher


def outline_path(kind: str, body_w: int, body_h: int) -> QPainterPath:
    """The edge of the glass in the coordinates of the chrome: the cloud's puffs, or a rounded rectangle."""
    path = QPainterPath()
    if kind != "think":
        path.addRoundedRect(QRectF(PAD_SVG, PAD_SVG, body_w, body_h), SAND_RADIUS, SAND_RADIUS)
        return path
    points, radius = cloud_arcs(body_w, body_h)
    path.moveTo(*points[0])
    for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1], strict=True):
        dx, dy = bx - ax, by - ay
        chord = math.hypot(dx, dy) or 1.0
        rise = math.sqrt(max(0.0, radius * radius - chord * chord / 4))
        cx, cy = (ax + bx) / 2 - dy / chord * rise, (ay + by) / 2 + dx / chord * rise
        start = math.degrees(math.atan2(cy - ay, ax - cx))
        sweep = (math.degrees(math.atan2(cy - by, bx - cx)) - start) % -360
        path.arcTo(QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius), start, sweep)
    return path


class BusyEdge(QWidget):
    """A stretch of light that runs along the bubble's outline while the bot works."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.path, self.phase = QPainterPath(), 0.0
        self.hide()

    def paintEvent(self, _event):
        length = self.path.length()
        if not length:
            return
        pen = QPen(QColor(SAND_ACCENT), BUSY_WIDTH)
        pen.setCapStyle(Qt.RoundCap)
        # Dashes are counted in pen widths; one dash and one space make exactly one lap.
        pen.setDashPattern([length * BUSY_SHARE / BUSY_WIDTH, length * (1 - BUSY_SHARE) / BUSY_WIDTH])
        pen.setDashOffset(-self.phase * length / BUSY_WIDTH)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(pen)
        painter.drawPath(self.path)


class BubbleWindow(QWidget):
    travels = True  # it belongs to the desktop of its face, wherever that is now, see desktops.apply
    older = Signal()
    command = Signal(str)
    edit_queued = Signal(str)  # the id of a queued message that was clicked
    stop = Signal()  # the stop square in the field was clicked
    transcribed = Signal(str)  # a push-to-talk clip became text, from the transcriber thread
    transcription_failed = Signal(str)  # a clip could not be transcribed: show why, send nothing

    def __init__(self, face):
        super().__init__()
        self.face = face
        # ClickFocus, not NoFocus: setFocus is ignored on a window that refuses the keyboard, and a
        # page opened by a hover would then never see Escape.
        self.setFocusPolicy(Qt.ClickFocus)
        self._apply_flags()
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        # Tool windows hide themselves on macOS as soon as the app is not active; the bubble must
        # stay.
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setStyleSheet(STYLE)

        self.kind = ""
        self.full_text = ""
        self.blocks = []
        self.changed = 0.0
        self._shadow_key = None
        self._shadow_pix = None
        self._trail = None
        self._blur_mask = b""
        self._keep_draft = False  # opened with words in the field: stays until the field has had the keyboard
        self._input = False
        self._links = []
        self._geom = None
        self._built = None
        self._chrome_key = self._chrome_pix = None
        self._was_near = False
        self._focus_from_hover = False  # the field has the keyboard because the pointer rested on the face, not by the user
        self._left_since = 0.0  # when the pointer left a bubble it had been on
        self._pointer_seen = None  # (time, x, y) of the last tick, for the speed
        self._pointer_speed = 0.0
        # Qt's enter/leave for this window. A leave newer than the last enter means the pointer is
        # gone, whatever underMouse() still says on XWayland.
        self._entered_at = None
        self._left_at = None
        self._had_focus = False
        self._wants_keys = False
        self._wait_since = 0.0
        self._growth = None
        self._older_until = 0.0
        self._glass_mask = b""  # the shape of the card as a picture, for the blur behind it
        self._has_older = False  # earlier messages wait above
        self._more_open = False  # their arrow is showing
        self._toggling = False
        self._pull_last = 0.0  # the latest wheel event at the top
        self._more_progress = 0.0
        self._hover_field = False  # the field for a message comes and goes with the pointer
        self._field_off_since = 0.0
        self._pull_px = 0.0  # how far the line is pulled
        self._pull_spent = False  # it loaded a message: the scrolling that is still going on pulls nothing
        self._pull_held = False  # a finger is still on the pad
        self._pull_tick = 0.0
        self._more_hover = False  # the pointer is on the arrow
        self._placing_scroll = 0  # nested while our own code moves the bar; that is not the user scrolling
        self._tip = None
        self._vx = self._vy = 0.0
        self._physics_on = False
        self._busy_on = False
        self._busy_phase = 0.0
        self._busy_lines = []

        # Everything that shows sits on the card; the window around it can be bigger (see _hold_after).
        self._card = QWidget(self)
        self._card_at = QPoint(0, 0)  # where the card is on the screen
        self._chrome = QLabel(self._card)
        self._edge = BusyEdge(self._card)
        self._text = QLabel()
        self._text.setAttribute(Qt.WA_TranslucentBackground)
        self._doc = BubbleText(self._text)
        self._doc.message_at = self._message_at
        self._doc.pressed_near = self._on_line_press
        self._doc.clicked.connect(self._on_click)
        self._doc.command.connect(self.command)
        self._scroll = OlderScroll(self._card)
        self._scroll.pulled.connect(self._on_pulled)
        self._scroll.pull_active = lambda: self._pull_px > 0
        self._scroll.setWidget(self._text)
        # Text that scrolls out of the bubble fades away at the edge, where there is more of it.
        self._fade = QGraphicsOpacityEffect(self._scroll)
        self._fade.setOpacity(1.0)
        self._scroll.setGraphicsEffect(self._fade)
        self._scroll.verticalScrollBar().valueChanged.connect(self._update_fade)
        self._scroll.verticalScrollBar().valueChanged.connect(self._remember_place)
        self._scroll.verticalScrollBar().rangeChanged.connect(self._update_fade)
        self._scroll.setFrameShape(QScrollArea.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.viewport().setAutoFillBackground(False)
        self._link_row = QLabel(self._card)
        self._link_row.setObjectName("links")
        self._link_row.setOpenExternalLinks(True)
        self._link_row.setTextFormat(Qt.RichText)
        self._notice = CopyNotice(self._scroll.viewport())
        self._notice_from_end = 0
        self._scroll.verticalScrollBar().valueChanged.connect(self._move_notice)
        self._entry = BubbleEntry(self._card)
        self._placeholder = None
        self._set_placeholder("Send a message…")
        self._entry.history = self.face.prompt_history
        self._entry.setText(draft(self.face.agent_id))
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(400)
        self._draft_timer.timeout.connect(self._save_draft)
        self._entry.textChanged.connect(self._draft_timer.start)
        self._entry.returnPressed.connect(self._send)
        self._entry.resized.connect(self._entry_resized)
        self._entry.attached.connect(self._attach)
        self._entry.used.connect(lambda: setattr(self, "_focus_from_hover", False))
        self._slash = SlashList(self._card)
        self._slash.chosen.connect(self._run_command)
        self._entry.textChanged.connect(self._update_commands)
        self._entry.textChanged.connect(self._edited)
        self._entry.moved.connect(self._slash.move_selection)
        self._entry.completed.connect(self._complete_command)
        self._entry.chosen.connect(lambda: self._run_command(self._slash.current()))
        self._entry.closed.connect(self._close_commands)
        self._entry.slash_asked.connect(self.open_command_list)
        self._entry.stop_asked.connect(self.stop.emit)
        self._recording = None
        self._record_path = None
        self._last_record_path = None
        self._transcribing = False
        self._voice_sent = False  # a transcribed message is out: the field stays disabled until the bot replies
        self._voice_seen_working = False  # the turn was seen running: an idle poll after that releases the field
        self._voice_mouse_down = False  # the mouse button is held, even after the bubble moved the mic away
        self._wake_capturing = False  # "Hey Bot" was heard: an utterance is being recorded
        self._voice_release_watcher = QTimer(self)
        self._voice_release_watcher.setInterval(40)
        self._voice_release_watcher.timeout.connect(self._voice_mouse_released)
        self._entry.mic_button.pressed.connect(self._start_voice)
        self._entry.mic_button.released.connect(self._stop_voice)
        self.transcribed.connect(self._on_transcribed)
        self.transcription_failed.connect(self._on_transcription_failed)
        # WindowShortcut: Escape still arrives when a line on the page has the cursor.
        self._escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._escape.setContext(Qt.WindowShortcut)
        self._escape.activated.connect(self._on_escape)
        self._commands_forced = False
        self._attachments = []
        self._attachment_row = QLabel(self._card)
        self._attachment_row.setTextFormat(Qt.RichText)
        self._attachment_row.setObjectName("attachments")
        self._attachment_row.linkActivated.connect(self._unattach)
        self._attachment_row.hide()
        self._control_widgets = []
        self._controls_key = None
        self._opened = 0.0
        self._spot = (0, 0, 0, 0)
        self._yielding = False
        self._scroll_target = 0
        self._scroll_page = ("", "")  # which page the place below belongs to
        self._scroll_place = 0  # where you left that page: a hidden scroll area is pinned back to its top
        self._follow = False
        self._entry.dismissed.connect(face.unpin)

        self._held = None  # QRect on the screen the window still covers after the card shrank under the pointer
        self._tapped = False  # a finger touched this bubble: there is no hover to keep it open, so it stays
        _watch_taps()
        self._physics = QTimer(self)
        self._physics.setInterval(16)
        self._physics.timeout.connect(self._tick)
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(GROW_MS)
        self._slide.setStartValue(0.0)
        self._slide.setEndValue(1.0)
        self._slide.setEasingCurve(QEasingCurve.OutCubic)
        self._slide.valueChanged.connect(self._growth_step)
        self._slide.finished.connect(self._growth_done)
        self._busy = QTimer(self)
        self._busy.setInterval(BUSY_MS)
        self._busy.timeout.connect(self._tick_busy)

    # ── Input ───────────────────────────────────────────────────

    def _edited(self):
        self.changed = time.monotonic()

    def _save_draft(self):
        set_draft(self.face.agent_id, self._entry.text())

    def _send(self):
        self.changed = time.monotonic()
        text, files = self._entry.text().strip(), self._attachments
        if len(text) > MESSAGE_MAX_CHARS:
            self.face.warn(f"Too long to send: {len(text):,} of {MESSAGE_MAX_CHARS:,} characters.")
            return  # what you wrote stays in the field
        if text or files:
            self._entry.clear()
            self._draft_timer.stop()
            self._save_draft()
            self._attachments = []
            self._show_attachments()
            self.face.on_user_message(text, files=files)

    # ── Push-to-talk ────────────────────────────────────────────

    def toggle_voice(self):
        """The hotkey: start recording, or stop it if one is already running.

        The mic button is a press-and-release hold; a keybinding cannot hold, so the
        hotkey toggles. The press/release path above stays untouched.
        """
        if self._transcribing:
            return
        if self._recording is not None:
            self._stop_voice()
            return
        self._start_voice()

    def _start_voice(self):
        if self._wake_capturing:
            self.cancel_wake_capture()  # pressing the mic cancels a wake-word utterance, instead of holding
            return
        if self._transcribing:
            return
        self._voice_mouse_down = True
        self._voice_release_watcher.start()
        if self._recording is not None:
            self._stop_voice()  # the release got lost (the bubble was rebuilt under the pointer): a press ends it
            return
        self.face.clear_warn()  # a new attempt must not carry the previous warning into its recording
        if speech.missing():
            self._voice_release_watcher.stop()
            self._voice_mouse_down = False
            self.face.offer_voice_setup()
            return
        fd, path = tempfile.mkstemp(prefix="botwidget-voice-", suffix=".wav")
        os.close(fd)
        recorder = speech.Recorder()
        try:
            recorder.start(path)
        except speech.SpeechError as error:
            try:
                os.remove(path)
            except OSError:
                pass
            self._voice_release_watcher.stop()
            self._voice_mouse_down = False
            self.face.warn(str(error))
            return
        self._recording, self._record_path = recorder, path
        # Read-only, not disabled: the mic button is a child of the field and must stay pressable to release.
        self._entry.setReadOnly(True)  # no poll runs while recording: hold at once, not via set_queueing
        self._voice_state("recording", "Listening… release to send")

    def _stop_voice(self):
        if self._recording is None:
            return
        self._voice_mouse_down = False
        self._voice_release_watcher.stop()
        recorder, path = self._recording, self._record_path
        self._recording, self._record_path = None, None
        self._last_record_path = path
        self._transcribing = True
        self._entry.setReadOnly(True)
        self._voice_state("busy", "Transcribing…")
        recorder.stop()
        threading.Thread(target=self._transcribe_now, args=(path,), daemon=True, name="speech").start()

    def _cancel_recording(self):
        """A closed bubble drops an unfinished hold: stop the recorder and delete its clip, without transcribing it.

        Without this the release watcher keeps polling a dead bubble and transcribes the clip into it later.
        """
        self._voice_release_watcher.stop()
        self._voice_mouse_down = False
        if self._recording is None:
            return
        recorder, path = self._recording, self._record_path
        self._recording, self._record_path = None, None
        recorder.stop()
        try:
            os.remove(path)
        except OSError:
            pass

    def close(self):
        self._cancel_recording()
        return super().close()

    def _voice_mouse_released(self):
        """The mouse button went up while the bubble had moved the mic out from under the pointer: end the hold."""
        if QApplication.mouseButtons() & Qt.LeftButton:
            return
        if self._recording is not None:
            self._stop_voice()
        elif self._voice_mouse_down:
            self._voice_mouse_down = False
            self._voice_release_watcher.stop()

    def _transcribe_now(self, path: str):
        """The transcriber thread: hand the result back through a signal, so the field updates on the UI thread."""
        try:
            text = speech.transcribe_wav(path)
        except Exception as error:  # any transcriber failure: warn and send nothing
            self.transcription_failed.emit(str(error) or "Transcription failed.")
        else:
            self.transcribed.emit(text)

    def _set_placeholder(self, text: str):
        """Set the placeholder only on a real change, and repaint the whole viewport: Qt otherwise leaves the
        first glyph of the previous placeholder behind (e.g. a stray 'T' next to 'Send a message…')."""
        if self._placeholder == text:
            return
        self._placeholder = text
        self._entry.setPlaceholderText(text)
        self._entry.viewport().update()
        self._entry.update()

    def _busy_active(self) -> bool:
        """The loading border runs during a bot turn and while a recording is transcribed."""
        return bool(self._busy_lines) or self._transcribing

    def _sync_busy_border(self):
        if self._busy_active():
            if not self._busy_on:
                self._busy_on = True
                self._busy.start()
            self._draw_busy()
        else:
            self._busy_on = False
            self._busy.stop()
            self._edge.hide()

    def _voice_state(self, state: str, hint: str = ""):
        self._entry.mic_button.set_state(state)
        self._entry.show_mic()
        self._set_placeholder(hint)
        self._sync_busy_border()
        if not state and not self._voice_sent:
            self._entry.setReadOnly(False)  # a failed or empty transcription holds nothing

    def _on_transcribed(self, text: str):
        self._transcribing = False
        self._voice_state("")
        spoken = text.strip()
        if not spoken:
            self._discard_record()
            return
        draft_text = self._entry.text().strip()
        self._entry.setText(f"{draft_text} {spoken}".strip())
        sent = self._entry.text()
        self._voice_sent = True
        self._entry.setReadOnly(True)  # hold the field until the face sees a new bot message
        self._send()
        self.face.say_briefly(sent, HEARD_S, role="user")  # spoken words were never seen in the field
        self._discard_record()

    def _on_transcription_failed(self, message: str):
        self._transcribing = False
        self._voice_state("")
        self.face.warn(message)
        self._discard_record()

    def _discard_record(self):
        path = getattr(self, "_last_record_path", None)
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
            self._last_record_path = None

    def _update_commands(self):
        """A message that starts with a slash gets the commands that fit it, in a list below the field. Once a skill's
        name is typed and something behind it, only that skill stays, with what was typed behind it as its note."""
        self._commands_forced = False
        typed = self._entry.text().strip()
        text = typed.lower()
        rows = self.face.command_rows()
        if text.startswith("/") and " " not in text:
            fitting = [row for row in rows if row[0].startswith(text)]
        else:
            head, _, tail = typed.partition(" ")
            builtin = {name.lower() for name, _note in menu_pages.COMMANDS}
            fitting = [(command, " ".join(tail.split())) for command, _note in rows
                       if text.startswith("/") and head.lower() == command.lower() and head.lower() not in builtin]
        self._show_commands(fitting)

    def _complete_command(self):
        """Tab: the command that is picked, unless arguments are already typed behind it."""
        if " " not in self._entry.text().strip():
            self._entry.setText(self._slash.current())

    def open_command_list(self):
        """The list of commands, without touching what was typed. A slash already in the field filters the list."""
        text = self._entry.text()
        if text.startswith("/") and " " not in text:
            self._update_commands()
            return
        self._commands_forced = True
        self._show_commands(list(self.face.command_rows()))

    def show_command_menu(self):
        """Right-click: the same list as the / button, under the field. The chat text waits until it closes."""
        old = self._area_under_pointer()
        self._show_command_menu()
        self._hold_after(old)

    def commands_held(self) -> bool:
        """The list was asked for and is still open, so a poll must not swap in the thinking cloud."""
        return self._commands_forced and bool(self._slash.rows)

    def _commands_cover(self) -> bool:
        """The list under the field is up: the chat text stays in the bubble and is not drawn."""
        return bool(self._input and self._slash.rows)

    def _shown_inner(self) -> int:
        if self._geom is None or self._commands_cover():
            return 0
        return self._geom[2]

    # ── The card and the window around it ──────────────────────────
    #
    # The bubble is drawn on a card. Normally the window is exactly the card. When a change of content makes the
    # card smaller or moves it away from under the pointer (the back arrow, a page swap), the window keeps the area
    # it had: the rest of it is see-through but still this window, so the X server keeps naming it as the window
    # under the pointer and leaving it closes the bubble as ever. No second window, nothing to map late, no timer.

    def card(self) -> QRect:
        """Where the bubble is drawn on the screen."""
        return QRect(self._card_at, self._card.size())

    def _put(self, x, y):
        """The card to this spot; the window follows."""
        self._card_at = QPoint(int(x), int(y))
        self._fit_window()

    def _fit_window(self):
        card = self.card()
        area = card.united(self._held) if self._held is not None else card
        area = area.united(self._growth_room())
        if self.geometry() != area:
            self.setGeometry(area)
        self._card.move(card.topLeft() - area.topLeft())
        self._shape(area, card)
        if self._glass_mask:
            # The card moves in its window when the bubble trails its face or the held area changes: the blur has to
            # go with it, or it stays behind as a second, smaller bubble.
            glass.update(self, card, area, self._glass_mask)

    def _growth_room(self) -> QRect:
        """A screen can show the new part of a resized window before it is painted (a black edge on X11). So
        while the bubble grows, the window has room for its first and last size from the start, and only the card
        moves inside it."""
        growth = self._growth
        if growth is None or not self.kind:
            return QRect()
        if growth.room is not None:
            return growth.room
        room = QRect(self.card())
        sizes = ((room.width(), room.height()), self._final_size())
        for progress, (width, height) in enumerate(sizes):
            tx, ty, tip = self._goal((width, height))
            if growth.opening:
                toward_x, toward_y = OPEN_TOWARD.get(tip[1], (0, 0))
                tx += toward_x * OPEN_SLIDE * (1 - progress)
                ty += toward_y * OPEN_SLIDE * (1 - progress)
            spot = QRect(int(tx), int(ty), width, height)
            room = spot if progress == 0 and not self.isVisible() else room.united(spot)
        if self.isVisible():
            growth.room = room  # before that the card is not where it opens yet
        return room

    def _shape(self, area: QRect, card: QRect):
        """A held area takes no clicks meant for a face: those spots are cut out of the window."""
        region = QRegion()
        if area != card:
            faces = getattr(getattr(self.face, "faces", None), "faces", None) or {}
            for face in {id(f): f for f in [self.face, *faces.values()]}.values():
                if not face.isVisible():
                    continue
                rect = face.frameGeometry().intersected(area)
                if not rect.isEmpty():
                    region = region.united(QRegion(rect).subtracted(QRegion(card)))
        if region.isEmpty():
            if not self.mask().isEmpty():
                self.clearMask()
            return
        mask = QRegion(area.translated(-area.topLeft())).subtracted(region.translated(-area.topLeft()))
        if mask != self.mask():
            self.setMask(mask)

    def holding_area(self) -> QRect | None:
        """The area the window still holds for a card that shrank, None when the window is just the card."""
        return QRect(self._held) if self._held is not None else None

    def _area_under_pointer(self) -> QRect | None:
        """The whole window, when the pointer is on it: what a smaller card keeps as hover area.

        A frame that misses the X query still keeps it when the pointer was already on the bubble.
        """
        if not (self.isVisible() and self.kind):
            return None
        if not (self.face.pointer_near(self) or self._was_near):
            return None
        return QRect(self.frameGeometry())

    def _hold_after(self, old: QRect | None):
        """A page change made the card smaller (the back arrow) or moved it (a tall page that no longer fits
        above the face goes beside it): the window keeps covering the area it had, until the pointer leaves the
        window or comes onto the card.

        The pointer was on the bubble. Leaving still closes at once, but only after a later frame
        has seen the pointer: the frame of the change itself often has no X window under it, and
        treating that miss as leaving closed the page the click had just opened.
        """
        self._release_hold()
        if old is None or not self.isVisible() or not self.kind:
            return
        width, height = self._final_size()
        tx, ty, _tip = self._goal()
        final = QRect(int(tx), int(ty), width, height)
        if final.contains(old) and self.card().contains(old):
            return  # it grows over where it was: the pointer stays on it
        self._held = QRect(old)
        self._fit_window()

    def _release_hold(self):
        """The window becomes the card again."""
        if self._held is None:
            return
        self._held = None
        self._fit_window()

    def _pointer_on_card(self) -> bool:
        """The window may become the card again only where the pointer position is known everywhere.

        On XWayland the cursor reading is not the pointer. It can sit on the new card while the pointer is
        still in the area this window holds, and shrinking then closes the page.
        """
        if not self.face.pointer_known():
            return False
        px, py = self.face._pointer()
        # The card it shrinks to, not the one on screen: that is animated, and still as big as the page it replaced.
        # While it animates even that is a guess: the place is worked out from the size it still has.
        if self._growth is not None:
            return False
        width, height = self._final_size()
        tx, ty, _tip = self._goal()
        return QRect(int(tx), int(ty), width, height).contains(QPoint(int(px), int(py)))

    def _show_command_menu(self):
        """The chat, with the field, and the command list under it. One list, the same one a slash types."""
        face = self.face
        latest = face._latest() if hasattr(face, "_latest") else {"messages": [], "activity": ""}
        face._sync_bubble(latest, force=True, show_field=True, replace_menu=True)
        self._slide.stop()
        self._growth = None
        self.setWindowOpacity(1.0)
        if not self._input:
            self._input = True
        self.open_command_list()
        self.focus_entry()

    def _show_commands(self, rows: list):
        """The list sits in the bubble right below the field, which makes room for it and hides the chat text."""
        before = len(self._slash.rows)
        self._entry.set_commands_open(bool(rows) and self._input)
        self._slash.show_rows(rows if self._input else [])
        if self._geom is not None:
            if self._slash.rows:
                panels, box_w, inner = self._geom
                want = max(box_w, MIN_INTERACTIVE_W, min(self._slash.wanted_width(), BUBBLE_MAX_W + 60))
                if want != box_w:
                    self._geom = (panels, want, inner)
            elif before and self.blocks:
                self._geom = self._parts()
        if len(self._slash.rows) != before and self._geom is not None and self.kind:
            self._layout_children(self._paint_chrome())

    def _close_commands(self):
        """Escape: a slash command that was typed goes away with its list; a message that was already there stays."""
        if not self._commands_forced:
            self._entry.clear()
        self._show_commands([])

    def _wake_heard(self):
        """Feedback when "Hey Bot" matches: the mic shows listening until the utterance arrives or is cancelled."""
        self._wake_capturing = True
        self._voice_state("recording", "Heard \u201cHey Bot\u201d \u2014 listening\u2026")

    def _wake_deliver(self, text: str):
        """Send a wake-word utterance through the same path as a mic release."""
        self._wake_capturing = False
        self._on_transcribed(text)

    def _wake_drop(self):
        """Drop a wake utterance a mic hold or transcription prevented delivering: clear only the
        wake feedback, restoring the running voice state, and leave the listener alone."""
        if not self._wake_capturing:
            return
        self._wake_capturing = False
        if self._recording is not None:
            self._voice_state("recording", "Listening… release to send")
        elif self._transcribing:
            self._voice_state("busy", "Transcribing…")
        else:
            self._voice_state("", "Send a message…")

    def cancel_wake_capture(self):
        """Cancel a wake-word utterance: stop the listener's recording and clear the feedback."""
        if not self._wake_capturing:
            return
        self._wake_capturing = False
        faces = getattr(self.face, "faces", None)
        if faces is not None and hasattr(faces, "cancel_wake"):
            faces.cancel_wake()
        self._voice_state("")

    def _on_escape(self):
        """A page or the command list returns to the chat. The chat closes. A typed command list only closes itself."""
        if self._wake_capturing:
            self.cancel_wake_capture()
            return
        if self._input and self._entry.commands_open:
            self._close_commands()
            return
        if getattr(self.face, "_menu_page", None):
            self.face.open_input()
            return
        self.face._forget_page()
        self.face.unpin()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and not self._input:
            self._on_escape()
            return
        super().keyPressEvent(event)

    def _commands_h(self) -> int:
        if not self._slash.rows:
            return 0
        self._slash.limit = self._height_cap()  # a longer list scrolls inside this
        return self._slash.height_for(len(self._slash.rows)) + COMMANDS_GAP

    def _run_command(self, command: str):
        self.changed = time.monotonic()
        # A slash being typed is the command. A message that was already there stays, also after a right-click.
        typed = self._entry.text().strip()
        sent = command
        builtin = command.lower() in {name.lower() for name, _note in menu_pages.COMMANDS}
        if not builtin:
            # A skill row keeps arguments already typed after its name. A built-in stays the command itself.
            head, _, tail = typed.partition(" ")
            if tail and head.lower() not in ("", "/") and (
                    head.lower() == command.lower() or command.lower().startswith(head.lower())):
                sent = f"{command} {tail}"
        if not self._commands_forced or (typed.startswith("/") and " " not in typed) or sent != command:
            self._entry.clear()
        self._show_commands([])
        self._commands_forced = False
        self.face.on_user_message(sent)

    def _attach(self, paths: list):
        self.changed = time.monotonic()
        self._attachments += paths
        self._show_attachments()

    def _unattach(self, link: str):
        index = int(link)
        if 0 <= index < len(self._attachments):
            del self._attachments[index]
            self._show_attachments()

    def _show_attachments(self):
        self._attachment_row.setText("   ".join(
            f'📎 {html.escape(path.name)} <a href="{i}" style="color:{SAND_ACCENT}">✕</a>'
            for i, path in enumerate(self._attachments)))
        self._attachment_row.setVisible(bool(self._attachments))
        self._entry_resized()

    def _message_at(self, x: float, y: float) -> dict | None:
        """The panel a click at this spot in the text does something with: a message to copy, or the arrow."""
        if self.kind not in ("say", "think") or not self._geom:
            return None
        content_y = y + self._doc.y()
        for (top, height), panel in zip(panel_rects(self._geom[0]), self._geom[0], strict=False):
            if not top <= content_y < top + height:
                continue
            if panel["role"] == "more":
                return panel
            elif panel.get("queued") or (panel.get("copy") and self.kind == "say"):
                return panel
        return None

    def _control_at(self, x: float, y: float):
        """The form widget under this spot. The text's window sits over those widgets, so the click arrives here."""
        point = QPoint(int(self._doc.x() + x), int(self._doc.y() + y))
        for widget in self._control_widgets:
            if widget.isVisible() and widget.geometry().contains(point):
                return widget
        return None

    def _on_click(self, x: float, y: float, shift: bool):
        """Click on the arrow loads the message before; on a message it copies it, shift+click as markdown."""
        widget = self._control_at(x, y)
        if widget is not None:
            # The text sits over the form. A button has click(); a field only needs the cursor.
            press = getattr(widget, "press_at", None)
            if press is not None:
                press(self._doc.x() + x - widget.geometry().x(), self._doc.y() + y - widget.geometry().y())
            elif getattr(widget, "click", None) is not None:
                widget.click()
            else:
                target = getattr(widget, "edit", None) or getattr(widget, "slider", None) or widget
                window = widget.window()
                if window is not None:
                    window.activateWindow()
                target.setFocus()
            return
        panel = self._message_at(x, y)
        if panel and panel["role"] == "more":
            self._arrow_clicked()
        elif panel and panel.get("queued"):
            self.edit_queued.emit(panel["queued"])
        elif panel:
            self._copied_to_clipboard(panel["copy"] if shift else plain_text(panel["copy"]),
                                      "Copied markdown" if shift else "Copied", y)

    def _copied_to_clipboard(self, text: str, notice: str, y: float):
        """Copy, and say so over the message: its words fade out behind the notice, which fades away too."""
        QApplication.clipboard().setText(text)
        self.changed = time.monotonic()
        content_y = y + self._doc.y()
        rects = panel_rects(self._geom[0])
        for index, ((top, height), panel) in enumerate(zip(rects, self._geom[0], strict=False)):
            if top <= content_y < top + height:
                # Counted from the end: an older message loaded above does not move it.
                self._notice_from_end = len(rects) - index
                self._notice.show_over(self._notice_rect(), notice, panel["role"] == "user")
                return

    def _notice_rect(self) -> QRect:
        """The part of the copied message that is in view: the notice is read in the middle of the bubble."""
        rects = panel_rects(self._geom[0])
        index = len(rects) - self._notice_from_end
        if not 0 <= index < len(rects):
            return QRect()
        top, height = rects[index]
        scrolled, view = self._scroll.verticalScrollBar().value(), self._scroll.viewport().height()
        shown_top, shown_bottom = max(0, top - scrolled), min(view, top - scrolled + height)
        return QRect(0, shown_top, self._shown_w(self._geom[1]), max(0, shown_bottom - shown_top))

    def _move_notice(self):
        """The notice stays on its message when the bubble scrolls."""
        if self._notice_from_end and self._notice.isVisible():
            self._notice.setGeometry(self._notice_rect())

    def has_draft(self) -> bool:
        return self._input and bool(self._entry.text())

    def take_keys(self):
        """The window manager only delivers keys to an active window. A page opened by hover asks for that.

        WA_ShowWithoutActivating makes activateWindow a no-op, which is why a restored page never got Escape.
        """
        if not self.isVisible():
            return
        handle = self.windowHandle()
        if handle is not None and QGuiApplication.focusWindow() is not handle:
            # WA_ShowWithoutActivating makes activateWindow a no-op. requestActivate is xdg-activation
            # on Wayland and an X focus request on XWayland. This focus is not typing.
            self.setAttribute(Qt.WA_ShowWithoutActivating, False)
            handle.requestActivate()
            self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        focus = QApplication.focusWidget()
        if focus is None or not (focus is self or self.isAncestorOf(focus)):
            self.setFocus(Qt.OtherFocusReason)

    def focus_entry(self):
        """The cursor into the field, asked for by the user. A field that is not there yet (the bubble is still
        growing) gets it as soon as it shows: Qt drops focus given to a hidden widget."""
        if self._input:
            self._focus_from_hover = False
            if desktops.shown_here(self):  # activating a window on another desktop takes you there
                self.activateWindow()
            self._entry.setFocus()
            self._wants_keys = self.focusWidget() is not self._entry

    def focus_by_hover(self):
        """The keyboard into the field because the pointer rested on the face: it is there to type, but that alone
        does not keep the bubble open."""
        self.focus_entry()
        self._focus_from_hover = True

    def shows(self, kind: str, text: str, input: bool, busy: bool | None = None) -> bool:
        """Is exactly this already showing in the bubble? Then nothing needs to be redrawn. busy=None ignores the
        loading border; otherwise a turn starting or ending counts as a change."""
        return self.kind == kind and self.full_text == text and self._input == input and self.isVisible() \
            and (busy is None or bool(self._busy_lines) == busy)

    def _show_scrollbar(self, on: bool) -> None:
        """The handle shows while the pointer is on the bubble. :hover alone waits for a mouse move, which a pointer
        that stays where the bubble opened never makes."""
        if self._scroll.property("bar") != on:
            self._scroll.setProperty("bar", on)
            self._scroll.style().unpolish(self._scroll)
            self._scroll.style().polish(self._scroll)

    def holding(self) -> bool:
        """The field has the keyboard, or words are selected to copy, or a file waits to be sent, or a form has
        been typed in: the bubble stays for as long as one of those lasts. Words typed in a field you left stay as a draft; the bubble may go."""
        typing = self._entry.hasFocus() and (not self._focus_from_hover or bool(self._entry.text()))
        return (self.face.pinned or self._tapped or (self._input and (typing or self._keep_draft)) or self._selecting()
                or self._recording is not None or self._transcribing
                or bool(self._attachments) or any(getattr(widget, "in_use", bool)() for widget in self._control_widgets))

    def _selecting(self) -> bool:
        return self._doc.hasFocus() and self._doc.textCursor().hasSelection()

    def _follow_speed(self, now: float):
        """How fast the pointer moves, in pixels a second, smoothed over a few ticks."""
        if not self.face.pointer_known():
            self._pointer_seen, self._pointer_speed = None, 0.0
            return
        x, y = self.face._pointer()
        if self._pointer_seen is not None and now > self._pointer_seen[0]:
            then, ox, oy = self._pointer_seen
            instant = ((x - ox) ** 2 + (y - oy) ** 2) ** 0.5 / (now - then)
            self._pointer_speed = self._pointer_speed * 0.7 + instant * 0.3
        self._pointer_seen = (now, x, y)

    def _leave_grace(self, now: float) -> bool:
        """True while a pointer that left the bubble may still come back: briefly, and while it moves fast."""
        if not self.face.pointer_known():
            return False  # the position is stale there: the bubble goes the moment the pointer is not on it
        self._left_since = self._left_since or now
        away = now - self._left_since
        return leave_open(away, self._pointer_speed, LEAVE_GRACE_S, LEAVE_MOVING_PX_S, LEAVE_MAX_S)

    def shown_by_pointer(self):
        """The pointer is on the face, so it has been near: leaving takes the bubble with it, also when it was
        not yet read to the end."""
        self._was_near = True

    def enterEvent(self, event):
        """Mouse over the bubble: it stays. A page asks for the keyboard, or Escape still goes to the previous window."""
        self._entered_at = time.monotonic()
        self.changed = time.monotonic()
        if getattr(self.face, "_menu_page", None) or self.commands_held():
            self.take_keys()

    def leaveEvent(self, event):
        """Mouse left the bubble: the pointer is away, even when underMouse() stays true.

        The grace that lets the pointer cross the gap lives in _tick, so _was_near is left alone here.
        """
        self._left_at = time.monotonic()

    def pointer_over(self) -> bool:
        """Whether the pointer is over the bubble, trusting a leave that came after the last enter."""
        on = pointer_on(self)
        if on is not None:
            return on
        if self._left_at is not None and (self._entered_at is None or self._left_at > self._entered_at):
            return False
        if pointer_on_no_window():
            return False
        return self.underMouse()

    # ── Content ─────────────────────────────────────────────────

    def _parts(self):
        """Panels, width of the text area and height of the content."""
        blocks = self.blocks or md_blocks("…")
        # The arrow for the message before only takes room while it shows.
        self._has_older = len(blocks) > 1 and blocks[0].get("role") == "more"
        if self._has_older and not self._more_open:
            blocks = blocks[2:]
        panels = self._panels(blocks) or bubble_panels(measure, md_blocks("…"))
        self._busy_lines = [line for panel in panels for line in panel["lines"]
                            if line["kind"] == "busy"]
        box_w = bubble_width(panels)
        if self._input or self._links:
            box_w = max(box_w, MIN_INTERACTIVE_W)
        return panels, box_w, content_height(panels)

    def _panels(self, blocks: list) -> list:
        """The text broken into lines; wider, step by step, while it would not fit the height."""
        panels = bubble_panels(measure, blocks)
        fx, fy = self.face.spot()
        screen_w = screens.rect_at(fx + AVATAR_SIZE // 2, fy + AVATAR_SIZE // 2)[2]
        room = self._ceiling() - PAD_SVG - TAIL_ROOM - 2 * PAD_BODY - self._extras()
        for width in BUBBLE_WIDER:
            if (content_height(panels) <= room and not self._cramped(panels)) \
                    or width > screen_w * BUBBLE_MAX_SCREEN_SHARE:
                break
            panels = bubble_panels(measure, blocks, width)
        return panels

    @staticmethod
    def _cramped(panels: list) -> bool:
        """A table whose cells had to wrap: the bubble gets wider for it, as far as it may."""
        return any(line.get("natural", 0) > line["width"] for panel in panels for line in panel["lines"])

    def _entry_h(self) -> int:
        return self._entry.wanted_height()

    def _entry_resized(self):
        """The field gained or lost a line: the bubble grows or shrinks with it, the tail keeps pointing."""
        if self._geom is not None and self._input and self._growth is None:
            self._layout_children(self._paint_chrome())

    def user_owned(self) -> bool:
        """The user is busy with this bubble: a bubble that opened by itself gives way to it."""
        return self.face.pinned or self.holding() or self.face.pointer_near(self)

    def rank(self) -> int:
        """How much the user is with this bubble: pointing at its face asks for it (it wins from everything, and the
        other bubbles then close), typing or a pin comes next, then the pointer near it, then a bubble that opened
        by itself."""
        if self.face._pointer_on_head():
            return 3
        if self.face.pinned or self.holding():
            return 2
        return 1 if self.user_owned() else 0

    def _others(self) -> list:
        faces = getattr(self.face.faces, "faces", {})
        return [face.bubble for face in faces.values() if face.bubble is not self and face.bubble.seen()]

    def seen(self) -> bool:
        """Open where you can see it. A bubble left see-through with no growth to fade it in is not: it must
        not push the others aside or make them give way."""
        return self.isVisible() and (self._growth is not None or self.windowOpacity() > 0.01)

    def _body_rect(self, x, y, w, h) -> QRect:
        return QRect(round(x + PAD_SVG), round(y + PAD_SVG), max(1, w - 2 * PAD_SVG), max(1, h - PAD_SVG - TAIL_ROOM))

    def _clear_spot(self, x, y, w, h, bounds=None) -> tuple:
        """Off the other bubbles: pushed aside on the side where they overlap least, so two never sit on each
        other. bounds is the screen it has to stay on, if it can."""
        for _ in range(4):
            moved = False
            for other in self._others():
                dx = other.x() + other.width() / 2 - (x + w / 2)
                dy = other.y() + other.height() / 2 - (y + h / 2)
                over_x = (w + other.width()) / 2 - abs(dx)
                over_y = (h + other.height()) / 2 - abs(dy)
                if over_x <= 0 or over_y <= 0:
                    continue
                if over_x <= over_y:
                    x += -over_x if dx > 0 else over_x
                else:
                    y += -over_y if dy > 0 else over_y
                moved = True
            if not moved:
                break
        if bounds:
            gx, gy, gw, gh = bounds
            x = max(gx + 4, min(x, gx + gw - w - 4))
            y = max(gy + 4, min(y, gy + gh - h - 4))
        return x, y

    def _covering(self, x, y, w, h) -> list:
        rect = self._body_rect(x, y, w, h)
        return [o for o in self._others() if rect.intersects(self._body_rect(o.x(), o.y(), o.width(), o.height()))]

    def _must_yield(self) -> bool:
        """Every place covers another bubble: the one the user is busy with wins, else the older one."""
        if not desktops.face_here(self.face):
            return True  # the face is on another desktop: its sound is enough until you go there
        mine = self.rank()
        return any(o.rank() > mine or o.rank() == mine and o._opened <= self._opened
                   for o in self._covering(*self._spot))

    def takes_input(self) -> bool:
        return self._input

    def type_text(self, text: str):
        """Words in the field, as if typed, with the cursor behind them."""
        self._entry.setText(text)
        cursor = self._entry.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self._entry.setTextCursor(cursor)

    def edit_text(self, text: str, files: list = ()):
        """A message back in the field: in front of what was already typed."""
        self._attachments += list(files)
        self._show_attachments()
        draft = self._entry.text()
        self._entry.setText(text + ("\n" + draft if draft else ""))
        cursor = self._entry.textCursor()
        cursor.setPosition(len(text))
        self._entry.setTextCursor(cursor)

    def mark_stop_sent(self):
        self._entry.slash_button.mark_stop_sent()

    def set_queueing(self, queueing: bool, waiting: int = 0, answering: bool = False, locked: bool = False):
        """While the bot works, what is typed waits in line instead of going out at once; with a question
        open, it is the answer. The / button is a stop square while the bot works. Locked: the bot is rewriting its
        own code, so nothing can be typed until it is done."""
        self._entry.slash_button.set_stopping(queueing)
        # Locked disables the whole field (mic included); a voice hold is read-only only, so the mic can release.
        # The face clears _voice_sent on a new bot message; here it also clears once the turn has been seen
        # running and goes idle again (interrupt/stop ends the turn without a reply).
        if queueing and self._voice_sent:
            self._voice_seen_working = True
        elif not queueing and self._voice_sent and self._voice_seen_working:
            # The turn ran and went idle again: a typed message after a voice message is sendable right away.
            # The poll right after a send still sees no turn yet, so that idle state alone does not release it.
            self._voice_sent = False
            self._voice_seen_working = False
        if self._entry.isEnabled() == locked:
            self._entry.setEnabled(not locked)
        voice_hold = self._transcribing or self._recording is not None or self._voice_sent
        if self._entry.isReadOnly() != voice_hold:
            self._entry.setReadOnly(voice_hold)
        # A voice hint ("Listening…" / "Transcribing…") owns the placeholder until the voice state clears it;
        # overwriting it here leaves the two strings mixed in the field.
        if self._transcribing or self._recording is not None:
            return
        if locked:
            self._set_placeholder(SELF_EDIT_NOTE)
        elif answering:
            self._set_placeholder("Type your answer…")
        elif not queueing:
            self._set_placeholder("Send a message…")
        else:
            self._set_placeholder(f"Queue a message… ({waiting} waiting)" if waiting else "Queue a message…")

    def _extras(self) -> int:
        """Height below the text for the link row and the input field."""
        attached = ATTACH_H if self._attachments else 0
        return (LINKS_H if self._links else 0) + (
            attached + self._commands_h() + self._entry_h() + ENTRY_GAP if self._input else 0)

    def _body_h(self, inner: int) -> int:
        """Height of the white area; never taller than the ceiling."""
        natural = inner + 2 * PAD_BODY + self._extras()
        cap = self._ceiling() - PAD_SVG - TAIL_ROOM
        body = max(2 * PAD_BODY + 12 + self._extras(), min(natural, cap))
        if self._growth is not None:
            body = round(self._growth.height + (body - self._growth.height) * self._growth.progress)
        return body

    def _shown_w(self, box_w: int) -> int:
        """The text area width right now: the real one, or on its way there."""
        if self._growth is None:
            return box_w
        return round(self._growth.width + (box_w - self._growth.width) * self._growth.progress)

    def _ceiling(self) -> int:
        """Tied to this face: one extra face of chat, then scroll. Width can still grow.

        Input, slash list and chips sit in extras on top of that band so they still fit.
        """
        return self._height_cap() + self._extras()

    def _height_cap(self) -> int:
        """The face's band for chat; a page of the menu may use most of the screen."""
        cap = bubble_height_cap(self.face.height())
        fx, fy = self.face.spot()
        screen_h = screens.rect_at(fx + AVATAR_SIZE // 2, fy + AVATAR_SIZE // 2)[3]
        if getattr(self.face, "_menu_page", None) is None:
            return chat_height_cap(cap, screen_h)
        return menu_height_cap(cap, screen_h)

    def _apply_flags(self):
        """Same stacking as the face: above normal windows only when the bot is always-on-top.

        The bubble can still raise above other bot faces; it must not sit above ordinary apps
        when its face is behind them.
        """
        layer = window_layer(getattr(self, "face", None))
        # It takes focus, or nothing can be typed in its field: the window manager gives the keyboard only to a
        # window that accepts focus. Opening by itself takes none (WA_ShowWithoutActivating); a click does.
        set_flags(self, Qt.FramelessWindowHint | Qt.Tool | layer | Qt.NoDropShadowWindowHint)

    def restack(self):
        """After always-on-top changes: new flags need a show if the bubble is already open."""
        shown = self.isVisible()
        self._apply_flags()
        if shown:
            self.show()

    def _paint_chrome(self):
        if self._geom is None:
            self._geom = self._parts()
        _panels, box_w, _stored = self._geom
        inner = self._shown_inner()
        tip, side = self._tip or (None, "above")
        args = (self._shown_w(box_w) + 2 * PAD_BODY, self._body_h(inner), tip, side)
        if self.kind == "think":
            args = (*args[:2], None, "above")  # the cloud has no tail: where its bot is does not change the picture
        alpha = glass.alpha()
        if (self.kind, args, alpha) == self._chrome_key:
            return self._chrome_pix
        cloud = self.kind == "think"
        body_svg = cloud_body_svg(*args, alpha=alpha) if cloud else bubble_body_svg(*args, alpha=alpha)
        if cloud:
            shadow = self._shadow(args)
        else:
            self._shadow(args)  # the mask for the blur, made once per size
            shadow = cut_out(blurred(svg_pixmap(bubble_shadow_svg(*args)), SHADOW_BLUR * 3),
                             svg_pixmap(bubble_body_svg(*args, mask=True)))  # with the shadow of the tail
        pix = stacked(shadow, svg_pixmap(body_svg))
        if not glass.blurs():
            # Nothing behind the window can be blurred here: the grain is what makes it read as frosted glass.
            mask_svg = cloud_body_svg(*args, mask=True) if cloud else bubble_body_svg(*args, mask=True)
            pix = glass.frost(pix, svg_pixmap(mask_svg))
        self._chrome.setPixmap(pix)
        if glass.blurs():
            self._glass_mask = self._blur_mask
        self._chrome_key, self._chrome_pix = (self.kind, args, alpha), pix
        return pix

    def hideEvent(self, event):
        if self._trail is not None:
            self._trail.hide()
        super().hideEvent(event)

    def _move_trail(self):
        """The balls between a thinking cloud and its bot follow both, every frame."""
        if self.kind != "think" or not self.isVisible() or self._yielding:
            if self._trail is not None and self._trail.isVisible():
                self._trail.hide()
            return
        if self._trail is None:
            self._trail = Trail(self)
        face = self.face
        cloud = QRectF(self.card().adjusted(PAD_SVG, PAD_SVG, -PAD_SVG, -PAD_SVG))
        self._trail.step(cloud, QPointF(face.x() + AVATAR_SIZE / 2, face.y() + AVATAR_SIZE / 2))

    def _shadow(self, args: tuple):
        """The shadow of a cloud, and the shape the system blurs behind (without the tail), made once per size.
        Re-encoding the mask picture and handing it to the system for every step of the tail is what made a big
        bubble stutter on the Mac."""
        cloud = self.kind == "think"
        key = (self.kind, args[0], args[1])
        if self._shadow_key != key:
            width, height = args[0], args[1]
            shape = svg_pixmap(cloud_body_svg(width, height, mask=True) if cloud
                               else bubble_body_svg(width, height, mask=True, tail=False))
            self._shadow_key = key
            self._shadow_pix = (cut_out(blurred(svg_pixmap(cloud_shadow_svg(width, height)), SHADOW_BLUR * 3), shape)
                                if cloud else None)
            self._blur_mask = glass.png(shape) if glass.blurs() else b""
        return self._shadow_pix

    def _layout_children(self, pix):
        """Chrome, text area, link row and input field in their places."""
        _panels, full_w, _stored = self._geom
        box_w = self._shown_w(full_w)
        inner = self._shown_inner()
        size = pix.deviceIndependentSize().toSize()
        self._chrome.setGeometry(0, 0, size.width(), size.height())
        self._card.resize(size)
        self._fit_window()
        x, y = PAD_SVG + PAD_BODY, PAD_SVG + PAD_BODY
        view_h = 0 if self._commands_cover() else max(1, self._body_h(inner) - 2 * PAD_BODY - self._extras())
        # Resizing the scroll area clamps its bar. That is layout, not the user.
        self._placing_scroll += 1
        try:
            self._scroll.setGeometry(x, y, box_w + SCROLLBAR_W, view_h)
        finally:
            self._placing_scroll -= 1
        self._update_fade()
        below = y + view_h
        if self._links:
            self._link_row.setGeometry(x, below + 4, box_w, LINKS_H - 4)
            below += LINKS_H
        if self._input:
            if self._attachments:
                self._attachment_row.setGeometry(x, below + ENTRY_GAP, box_w, ATTACH_H)
                below += ATTACH_H
            self._entry.setGeometry(x, below + ENTRY_GAP, box_w, self._entry_h())
            if self._slash.rows:
                self._slash.setGeometry(x, below + ENTRY_GAP + self._entry_h() + COMMANDS_GAP, box_w,
                                        self._commands_h() - COMMANDS_GAP)
        self._scroll.setVisible(not self._commands_cover())
        self._link_row.setVisible(bool(self._links) and not self._commands_cover())
        # Not while the bubble is still tiny: a field alone looks odd.
        # Not while the bubble is still tiny, but never taken away from a field that is already there:
        # hiding it would drop the cursor at every new thought.
        self._entry.setVisible(self._input and (self._growth is None or self._growth.opening
                                                or self._growth.progress >= 0.35 or self._entry.isVisible()))
        if self._wants_keys and self._entry.isVisible():
            self._wants_keys = False
            self._entry.setFocus()
        self._move_notice()
        self._place_controls()
        self._draw_busy()  # the outline changes with the size, also while the bubble grows

    def _remember_place(self, value: int):
        """Keep where this page was left. Hiding the bubble pins its scroll area back to the top, so the place has to
        live outside the scroll area to survive a close."""
        if self.kind and self.isVisible() and self._growth is None:
            self._scroll_page, self._scroll_place = (self.kind, self.full_text), value

    def _update_fade(self, *_args):
        """Fade the text over the first and last stretch of the view, on the sides where it goes on."""
        height = self._scroll.height()
        if height <= 2 * GLASS_FADE:
            return
        bar = self._scroll.verticalScrollBar()
        # The effect redraws the whole view on every repaint: it only runs where there is an edge to fade, and
        # not while the busy light runs (that was a quarter of a core).
        scrolls = bar.maximum() > bar.minimum() and not self._busy_lines
        self._fade.setEnabled(scrolls)
        if not scrolls:
            return
        edge = GLASS_FADE / height
        top = 255 if bar.value() <= bar.minimum() else 0
        bottom = 255 if bar.value() >= bar.maximum() else 0
        gradient = QLinearGradient(0, 0, 0, height)
        for at, level in ((0.0, top), (edge, 255), (1 - edge, 255), (1.0, bottom)):
            gradient.setColorAt(at, QColor(0, 0, 0, level))
        self._fade.setOpacityMask(QBrush(gradient))

    def restyle(self):
        """The look changed (glass on or off): draw it again."""
        self._chrome_key = None
        if self.kind and self._geom:
            if not glass.blurs():
                glass.clear(self)
            self._layout_children(self._paint_chrome())

    def _set_text(self):
        """The shapes behind the text; the words themselves are the text document."""
        # A new picture can resize the text, and the bar then jumps. That is not the user scrolling.
        self._placing_scroll += 1
        try:
            self._set_text_picture()
        finally:
            self._placing_scroll -= 1

    def _set_text_picture(self):
        panels, box_w, inner = self._geom
        pix = svg_pixmap(bubble_deco_svg(panels, box_w))
        self._text.setPixmap(pix)
        size = pix.deviceIndependentSize().toSize()
        if size != self._text.size():
            # Resizing puts the text back in the corner of the scroll area, which would undo a bounce.
            self._text.resize(size)
        # One panel padding lower: the shapes keep the text of the first panel at that spot.
        top = panel_pad(panels[0]) if panels else 0
        self._doc.setGeometry(0, top, box_w, max(1, inner - top))
        self._doc.setVisible(self.kind != "")
        self._draw_busy()
        self._place_controls()

    def _draw_busy(self):
        """Lay the light along the outline the bubble has now; the timer only moves it."""
        if not (self._busy_active() and self._geom):
            self._edge.hide()
            return
        _panels, box_w, _inner = self._geom
        body_w, body_h = self._shown_w(box_w) + 2 * PAD_BODY, self._body_h(self._shown_inner())
        self._edge.path = outline_path(self.kind, body_w, body_h)
        self._edge.phase = self._busy_phase
        self._edge.setGeometry(self._card.rect())
        self._edge.show()
        self._edge.raise_()
        self._edge.update()

    def _place_controls(self):
        """Real switches and buttons over the lines the menu page reserved for them."""
        if self._geom is None:
            return
        panels, box_w, _inner = self._geom
        shown_w = self._shown_w(box_w)
        wanted = []
        for (top, _height), panel in zip(panel_rects(panels), panels, strict=False):
            y = top + panel_pad(panel)
            for line in panel["lines"]:
                if line["kind"] == "control":
                    wanted.append((line, QRect(PAD_PANEL_X + line["indent"], y, shown_w - 2 * PAD_PANEL_X,
                                               line_height(line))))
                y += line_height(line)
        key = tuple((line["control"], line["label"], line["command"], line.get("on"), line.get("value"),
                     line.get("dark"), tuple((action["label"], action["command"]) for action in line.get("actions") or []))
                    for line, _rect in wanted)
        if key != self._controls_key:
            for widget in self._control_widgets:
                widget.hide()
                widget.deleteLater()
            self._control_widgets = [self._make_control(line) for line, _rect in wanted]
            self._controls_key = key
        for widget, (line, rect) in zip(self._control_widgets, wanted, strict=False):
            if line["control"] == "button":
                rect.setWidth(min(rect.width(), widget.sizeHint().width()))
                rect.setHeight(BUTTON_H)
                rect.moveTop(rect.top() + (line_height(line) - BUTTON_H) // 2)
            widget.setGeometry(rect)
            widget.raise_()
            widget.show()

    def control_values(self) -> dict:
        """What the text fields hold right now, keyed by their command. Save reads this, not a copy."""
        values = {}
        for widget in self._control_widgets:
            if hasattr(widget, "text_value"):
                values[widget.command] = widget.text_value()
        return values

    def _make_control(self, line: dict):
        if line["control"] == "preview":
            face, colour, seed = (str(line.get("value") or "") + "||").split("|", 2)
            avatar = {"shape": face, "color": colour} if (face or colour) else None
            label = QLabel(self._text)
            label.setAttribute(Qt.WA_TranslucentBackground)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            label.setPixmap(svg_pixmap(avatar_svg(seed=seed or "new", avatar=avatar)))
            return label
        if line["control"] == "field":
            widget = TextField(line["label"], str(line.get("value") or ""), self._text, bool(line.get("submit")))
            widget.command = line["command"]
            if line.get("submit"):
                widget.submitted.connect(lambda command=line["submit"]: self.command.emit(command))
            return widget
        if line["control"] == "editor":
            widget = TextEditor(str(line.get("value") or ""), self._text)
            widget.command = line["command"]
            return widget
        if line["control"] == "slider":
            widget = ValueSlider(line["label"], int(line["on"]), self._text)
            widget.changed.connect(lambda value, command=line["command"]: self.command.emit(f"{command}/{value}"))
            return widget
        if line["control"] == "item":
            widget = ItemRow(line["label"], line["on"], line["command"], line.get("actions") or [],
                             self._text)
            widget.chosen.connect(self.command.emit)
            return widget
        if line["control"] == "toggle":
            widget = Switch(line["label"], bool(line["on"]), self._text)
        else:
            widget = ActionButton(line["label"], self._text, dark=bool(line.get("dark")))
        widget.clicked.connect(lambda _checked=False, command=line["command"]: self.command.emit(command))
        return widget

    def _set_doc(self):
        panels, box_w, _inner = self._geom
        fill_document(self._doc.document(), panels, box_w)
        self._place_controls()

    def _field_wanted(self) -> bool:
        """Is the pointer with this bubble, or the user busy with it: then its field for a message shows."""
        face = self.face
        if face.pinned or self.holding() or self._entry.hasFocus() or face._pointer_on_head():
            return True
        return self.isVisible() and bool(face.pointer_near(self))

    def _sync_field(self, now: float):
        """The field comes when the pointer comes and goes a moment after it left, the words you typed stay."""
        if not (self._hover_field and self.kind == "say" and self.isVisible() and self._growth is None
                and self.blocks and not self._toggling):
            return
        want = self._field_wanted()
        if want:
            self._field_off_since = 0.0
        elif self._input:
            self._field_off_since = self._field_off_since or now
            if now - self._field_off_since < FIELD_LINGER_S:
                return
        if want == self._input:
            return
        self._field_off_since = 0.0
        self._toggling = True
        try:
            self.show_blocks(self.blocks, "say", want, self._links, keep_scroll=True, hover_field=True)
        finally:
            self._toggling = False

    def _content_key(self, blocks: list, kind: str, input: bool, links: list | None) -> tuple:
        # block_text drops the busy marker, so the key must say whether one is present: a turn starting or
        # ending changes only that, and the same words must still be laid out again to start or stop the light.
        return (kind, block_text(blocks), input, tuple(links or []), self._height_cap(), self._more_open,
                any(block.get("kind") == "busy" for block in blocks))

    def prepare(self, blocks: list, kind: str = "say", input: bool = True) -> bool:
        """Lay out a closed bubble in advance: the text, the glass and the shadow, for the spot it will open at. Showing
        the same blocks later is then only the opening. False when it was already there, or could not be."""
        if self.isVisible() or self.kind or self._yielding or self.commands_held() or not blocks:
            return False
        if any(block.get("kind") == "busy" for block in blocks) or self._content_key(blocks, kind, input, None) \
                == self._built:
            return False
        self._toggling = False
        self._hover_field = True
        try:
            self._show_blocks(blocks, kind, input, silent=True)
            self.kind = kind
            self._paint_chrome()
            _x, _y, tip = self._goal()
            if tip != self._tip:
                self._tip = tip
            self._layout_children(self._paint_chrome())
        finally:
            self.kind = ""
        return True

    def show_blocks(self, blocks: list, kind: str, input: bool = False, links: list | None = None,
                    older: bool = False, keep_scroll: bool = False, hover_field: bool = False):
        """New content; a bubble that gets smaller under the pointer keeps the area it covered, see _hold_after.
        With hover_field the field for a message is only there while the pointer is on the bubble (or on its face, or
        it has the focus or words in it), and comes and goes with it."""
        old = self._area_under_pointer()
        self._hover_field = hover_field
        input = input and (not hover_field or self._field_wanted())
        try:
            self._show_blocks(blocks, kind, input, links, older, keep_scroll)
        finally:
            self._hold_after(old)

    def _show_blocks(self, blocks: list, kind: str, input: bool = False, links: list | None = None,
                     older: bool = False, keep_scroll: bool = False, silent: bool = False):
        """Put blocks in the bubble, read from the top. With older, a message was added above;
        with keep_scroll the same page is shown again, where it was. A thought is followed down as it
        grows, until you scroll up in it."""
        bar = self._scroll.verticalScrollBar()
        text = block_text(blocks)
        visible = self.isVisible()
        # The same words again (the field came or went, a poll, the bubble reopened after it slid away): stay where
        # you were reading. A closed bubble has no scroll area to ask, so the place is kept aside.
        same_page = ((kind, text) == self._scroll_page and not self._busy_lines) or keep_scroll
        # While the cloud is still growing the bar says little about where you are: keep what was.
        self._follow = kind == "think" and (self.kind != "think" or not visible
                                            or (self._follow and self._growth is not None)
                                            or bar.value() >= bar.maximum() - FOLLOW_SLACK)
        if same_page:
            self._scroll_target = self._scroll_place
        elif kind == "think" and not self._follow and visible:
            self._scroll_target = bar.value()  # a thought you scrolled up in stays where you left it
        else:
            self._scroll_target = 0
        if visible and self.kind and ((kind == "think") != (self.kind == "think")
                                      or (kind == "think" and input != self._input)):
            # A speech bubble and a thinking cloud do not grow into each other, nor do the busy marker and the thought with
            # its field: the old one goes, the new one opens.
            self.hide()
            visible = False
        # The size it has on screen now, the command list included: a new page grows from there. Measured after
        # _list_only went off it was a sliver, which left the pointer outside and closed the bubble at once.
        start = (self._shown_w(self._geom[1]), self._body_h(self._shown_inner())) if self._geom and visible else None
        if self._commands_forced:
            # A page or a new cloud takes the list's place. Its rows must not stay drawn over that.
            self._slash.show_rows([])
            self._entry.set_commands_open(False)
            self._commands_forced = False
            # The list hid the text, and the same text is built again: without a new layout the text stays hidden.
            self._built = None
        if not self._toggling:
            self._more_open = False  # new content: the arrow for the message before shows again when asked for
        key = self._content_key(blocks, kind, input, links)
        if key == self._built and not self._busy_lines:
            # The same bubble as before, only hidden: showing it again needs no new layout or shadow.
            self.changed = time.monotonic()
            if not visible and not self._yielding:
                self._growth = self._opening_growth()
                self.setWindowOpacity(0.0)
                self.place(kind)
                self._slide.start()
            return
        old_inner = self._geom[2] if self._geom else 0
        # stop() does not finish an animation that has not started, so the bubble would stay invisible.
        self._slide.stop()
        self._growth = None
        self.setWindowOpacity(1.0)
        self._built = key
        self._was_near = False
        self._links = links or []
        self._input = input
        self._link_row.setText(" &nbsp;·&nbsp; ".join(
            f'<a href="{url}" style="color:{SAND_ACCENT}">{label} ↗</a>' for label, url in self._links))
        self.blocks = blocks
        self.full_text = text
        # A new thought updates the cloud that is already open. It does not start the open again.
        same_think = visible and self.kind == "think" and kind == "think"
        if not same_think:
            self.changed = time.monotonic()
        restyle = kind != self.kind
        self.kind = kind
        self._geom = self._parts()
        self._sync_busy_border()
        # same_think skips a fresh open. A longer thought still grows the cloud that is already there.
        if silent:
            pass
        elif not visible and not self._yielding:
            self._growth = self._opening_growth()
            self.setWindowOpacity(0.0)
        elif start != (self._geom[1], self._body_h(self._geom[2])) and not self._yielding:
            added = max(0, self._geom[2] - old_inner) if older and visible else 0
            self._growth = Growth(*start, added=added)
        pix = self._paint_chrome()
        self._layout_children(pix)
        self._set_text()
        self._set_doc()
        if older:
            # The message that came in is read from its end, the way you came to it: its last lines are in view,
            # with the start of what followed it below.
            inserted = max(0, self._geom[2] - old_inner) if visible else 0
            self._scroll_target = max(0, inserted - round(self._scroll.height() * OLDER_END_SHARE))
            self._move_notice()
        else:
            self._notice_from_end = 0
            self._notice.dismiss()
        if silent:
            return
        if restyle or not visible:
            self.place(kind)
        if self._growth is not None:
            self._growth.older = older and visible
            self._growth.target = self._scroll_target
            self._slide.start()
            return
        self._scroll_to_top()
        QTimer.singleShot(0, self._scroll_to_top)

    def _back_command(self) -> str:
        """The command of the line on top of a page of the menu, which goes back; empty in the chat."""
        first = self.blocks[0] if self.blocks else {}
        return first.get("back", "") if first.get("role") == "more" else ""

    def _on_pulled(self, pixels: float, momentum: bool, held: bool, fresh: bool | None = None):
        """Scrolling at the top. In the chat it shows the line for the message before, pulls it by the distance, and
        far enough loads it; on a page of the menu the line is always there, and far enough goes back."""
        now = time.monotonic()
        if self.kind != "say" or not self._has_older or self._commands_cover():
            return
        if self._pull_spent:
            # The message came in: what is left of this scrolling, coasting included, does nothing. A new scroll
            # (after the wheel has been quiet for a moment, or with a new finger) pulls the next one.
            if fresh is None:  # the command list has no gestures to tell: the wheel being quiet is a new scroll
                fresh = now - self._pull_last > LET_GO_S
                self._pull_last = now
            if not fresh:
                return
            self._pull_spent = False
        if not self._more_open and pixels > 0:
            self._set_more(True)
        self._pull_held = held
        if momentum:
            self._pull_last = 0.0  # let go: the rest is the coasting of a finger that is gone
            return
        self._pull_px = min(float(PULL_PX), max(0.0, self._pull_px + pixels))
        self._pull_last = now
        self._show_pull()
        if self._pull_px >= PULL_PX and self._growth is None and now >= self._older_until:
            self._pull_done()

    def _leave_menu(self) -> bool:
        """The line on the command list goes back to the chat. True when that line was pulled or tapped."""
        if self._back_command() != "close":
            return False
        self._pull_px = 0.0
        self.face.open_input()
        return True

    def _pull_done(self):
        """Pulled all the way: the message before comes in, or the page goes back."""
        if self._leave_menu():
            return
        back = self._back_command()
        if not back:
            self._load_older()
            return
        self._pull_px = 0.0
        self._pull_last = time.monotonic()
        self._pull_spent = True
        self._older_until = time.monotonic() + OLDER_PAUSE_S
        self._set_progress(0.0)
        self.command.emit(back)

    def _show_pull(self):
        progress = self._pull_px / PULL_PX
        if abs(progress - self._more_progress) >= 0.01 or (progress == 0.0 and self._more_progress):
            self._set_progress(progress)

    def _recoil(self, now: float):
        """Let go: the line shoots back up, fast at first."""
        dt = min(0.1, now - self._pull_tick) if self._pull_tick else 0.016
        self._pull_px = max(0.0, self._pull_px * RECOIL_RATE ** dt - RECOIL_PX_S * dt)
        self._show_pull()

    def _arrow_clicked(self):
        if self._leave_menu():
            return
        back = self._back_command()
        if back:
            if self._growth is None and time.monotonic() >= self._older_until:
                self._older_until = time.monotonic() + OLDER_PAUSE_S
                self.command.emit(back)
        elif self.kind == "say" and self._growth is None:
            self._load_older()

    def _load_older(self):
        """The message before comes in above, sliding down from the top; the arrow has done its job."""
        self._pull_px = 0.0
        self._pull_last = time.monotonic()
        self._pull_spent = True
        self._set_progress(0.0)
        self.older.emit()

    def _set_more(self, on: bool):
        """Show or hide the arrow for the message before: the bubble grows or shrinks by its row."""
        if on == self._more_open or not self._has_older or self.kind != "say" or not self.isVisible():
            return
        self._more_open = on
        self._more_hover = False
        self._pull_px = self._pull_last = 0.0
        self._toggling = True
        try:
            self.show_blocks(self.blocks, self.kind, self._input, self._links, keep_scroll=True)
        finally:
            self._toggling = False

    def _set_progress(self, progress: float):
        """How far the hold on the arrow has come, drawn as an arc round it."""
        self._more_progress = progress
        self._set_arrow(progress=progress)

    def _set_arrow(self, **look):
        for panel in self._geom[0] if self._geom else []:
            if panel["role"] == "more":
                for line in panel["lines"]:
                    if line["kind"] == "more":
                        line.update(look)
        if self._geom:
            self._set_text()

    def _pointer_on_arrow(self) -> bool:
        if not self.face.pointer_known():
            return False
        px, py = self.face._pointer()
        spot = self._doc.mapFromGlobal(QPoint(int(px), int(py)))
        panel = self._message_at(spot.x(), spot.y())
        return bool(panel and panel["role"] == "more")

    def _place_scroll(self, value: int):
        """Move the page from our own code. That is not the user scrolling, so the menu line stays as it is."""
        self._placing_scroll += 1
        try:
            self._scroll.verticalScrollBar().setValue(value)
        finally:
            self._placing_scroll -= 1

    def _on_line_press(self, x: float, y: float):
        """A click or a touch (it arrives as a press) at the top of a page brings its line in. In the chat the top is
        a message, and a press on it copies it."""
        if self._back_command() and y <= MORE_ZONE_PX:
            self._set_more(True)

    def _watch_arrow(self, now: float):
        """The pointer in the top of the bubble brings the line in, or a scroll up does (on the chat for the message
        before, on a page or the command list for the way back). It takes no room until then, and once it is there it
        stays until new content takes it away."""
        if self.kind != "say" or not self._has_older or self._growth is not None or self._commands_cover():
            return
        if not self._more_open:
            bar = self._scroll.verticalScrollBar()
            card = self.card()
            near = False
            if bar.value() <= 0 and self.face.pointer_known():
                px, py = self.face._pointer()
                near = card.left() <= px <= card.right() and card.top() - 6 <= py <= card.top() + MORE_ZONE_PX
            if near or self._pull_px > 0:
                self._set_more(True)
        if self._more_open:
            let_go = not self._pull_held and now - self._pull_last > LET_GO_S
            if self._pull_px > 0 and let_go:
                self._recoil(now)
            hover = self._pointer_on_arrow()
            if hover != self._more_hover:
                self._more_hover = hover
                self._set_arrow(hover=hover)
        self._pull_tick = now

    def _opening_growth(self) -> Growth:
        """A bubble that opens has its full size at once: the text does not wrap again at every step and the shadow
        is drawn once. It fades in and slides out from the face."""
        self._growth = None
        return Growth(self._geom[1], self._body_h(self._shown_inner()), opening=True)

    def _growth_step(self, progress):
        """The bubble grows to its size: upward from the face, the older message sliding in from the top."""
        growth = self._growth
        if growth is None or not self.kind:
            return
        growth.progress = float(progress)
        # The tail is drawn for the size the window is about to have, so it points at the face all the way.
        size = (self._shown_w(self._geom[1]) + 2 * PAD_BODY + 2 * PAD_SVG,
                self._body_h(self._shown_inner()) + PAD_SVG + TAIL_ROOM)
        tx, ty, self._tip = self._goal(size)
        if growth.opening:
            toward_x, toward_y = OPEN_TOWARD.get(self._tip[1], (0, 0))
            tx += toward_x * OPEN_SLIDE * (1 - growth.progress)
            ty += toward_y * OPEN_SLIDE * (1 - growth.progress)
        self._layout_children(self._paint_chrome())
        self._vx = self._vy = 0.0
        self._put(tx, ty)
        bar = self._scroll.verticalScrollBar()
        if getattr(growth, "older", False):
            target = getattr(growth, "target", 0)
            self._place_scroll(min(bar.maximum(), round(growth.added - (growth.added - target) * progress)))
        else:
            self._place_scroll(self._scroll_value())
        if growth.opening:
            self.setWindowOpacity(min(1.0, progress * 1.25))

    def _growth_done(self):
        if self._growth is None:
            return
        self._growth = None
        self.setWindowOpacity(1.0)
        if self.kind:
            self._layout_children(self._paint_chrome())
            self._place_scroll(self._scroll_value())
            # The range of the scroll bar follows the new size a moment later.
            QTimer.singleShot(0, self._scroll_to_top)

    def _scroll_value(self) -> int:
        """Where the text sits: at the top of a message, or at the end of a thought that is being followed."""
        return self._scroll.verticalScrollBar().maximum() if self._follow and self._growth is None \
            else self._scroll_target

    def _scroll_to_top(self):
        self._place_scroll(self._scroll_value())

    def _tick_busy(self):
        """Move the light on for as long as the bot is working or a recording is transcribed."""
        if not self._busy_active():
            self._busy_on = False
            self._busy.stop()
            self._edge.hide()
            self._update_fade()
            return
        self._fade.setEnabled(False)
        calm = 2 if power.reduced() else 1
        if self._busy.interval() != BUSY_MS * calm:
            self._busy.setInterval(BUSY_MS * calm)
        self._busy_phase = (self._busy_phase + self._busy.interval() / 1000 / BUSY_CYCLE_S) % 1
        self._edge.phase = self._busy_phase
        self._edge.update()

    # ── Position and movement ───────────────────────────────────

    def _goal(self, size: tuple | None = None):
        """Where the window goes, and how its tail points. size is the window size it is about to get.

        Above the face if it fits there, else to the right of it, else to the left, and below only
        when that is the one place left; the thinking cloud goes beside the face first, then above. A bubble is judged by the size it will grow to, so it does
        not swing to another side while it is still growing.
        """
        fx, fy = self.face.spot()
        bw, bh = size or (self._card.width() or 80, self._card.height() or 48)
        final_w, final_h = self._final_size()
        if size is None and not self.isVisible():
            bw, bh = final_w, final_h
        gx, gy, gw, gh = screens.rect_at(fx + AVATAR_SIZE // 2, fy + AVATAR_SIZE // 2)
        cx, cy = fx + AVATAR_SIZE / 2, fy + AVATAR_SIZE / 2
        # A thought keeps more distance: the balls between it and the face need the room.
        keep = THINK_GAP if self.kind == "think" else 0
        reach = CIRCLE_R + 4 + TAIL_LENGTH + keep  # from the middle of the face to where the white area may begin
        body_h = bh - PAD_SVG - TAIL_ROOM
        final_body_h = final_h - PAD_SVG - TAIL_ROOM
        right = cx + reach
        left = cx - reach
        fits = {"above": fy - final_h + 6 + self.face.head_top >= gy + 4,
                "right": right - PAD_SVG + final_w <= gx + gw - 4 and final_body_h <= gh - 8,
                "left": left - (final_w - PAD_SVG) >= gx + 4 and final_body_h <= gh - 8}

        def spot(side):
            if side in ("above", "below"):
                tx = round(fx + (AVATAR_SIZE - bw) / 2)
                ty = (fy - bh + 6 + self.face.head_top - keep if side == "above"
                      else fy + self.face.head_bottom - 8 + keep)
            else:
                tx = round(right - PAD_SVG if side == "right" else left - (bw - PAD_SVG))
                ty = round(cy - PAD_SVG - body_h / 2)
            return max(gx + 4, min(tx, gx + gw - bw - 4)), max(gy + 4, min(ty, gy + gh - bh - 4))

        # A thought drifts up beside the head. Speech stays above the bot when the screen allows it.
        order = ("right", "left", "above") if self.kind == "think" else ("above", "right", "left")
        sides = [place for place in order if fits[place]] or ["below"]
        if self.kind != "think" and "above" in sides:
            side = "above"
        else:
            side = next((place for place in (*sides, *(["below"] if "below" not in sides else []))
                         if not self._covering(*spot(place), final_w, final_h)), sides[0])
        tx, ty = self._clear_spot(*spot(side), final_w, final_h, bounds=(gx, gy, gw, gh))
        self._spot = (tx, ty, final_w, final_h)
        return tx, ty, (round(cx - tx) if side in ("above", "below") else round(cy - ty), side)

    def _show_at(self, tx, ty):
        self._vx = self._vy = 0.0
        self._put(tx, ty)
        desktops.apply(self)  # before it shows: it opens on this desktop, it does not take you to its last one
        self.show()
        desktops.apply(self)

    def setVisible(self, visible: bool):
        if visible:
            mark_before_show(self)
        super().setVisible(visible)
        if not visible:
            drop_hidden(self)

    def showEvent(self, event):
        super().showEvent(event)
        handle = self.windowHandle()
        if handle is not None:
            handle.setTransientParent(None)
        if not always_on_top():
            send_behind_windows(native_id(self))
        faces = getattr(self.face, "faces", None)
        if faces is not None:
            faces.raise_bubbles()
        else:
            raise_window(self)

    def _final_size(self) -> tuple:
        """The window size once it has grown to its size."""
        if not self._geom or (self._growth is None and self.isVisible()):
            return self._card.width() or 80, self._card.height() or 48
        growth, self._growth = self._growth, None
        try:
            return (self._geom[1] + 2 * PAD_BODY + 2 * PAD_SVG,
                    self._body_h(self._geom[2]) + PAD_SVG + TAIL_ROOM)
        finally:
            self._growth = growth

    def _tick(self):
        """Spring: the bubble trails behind the icon."""
        if not self.kind:
            self._physics_on = False
            self._physics.stop()
            return
        now = time.monotonic()
        want = 33 if power.reduced() else 16  # on battery the bubble moves at half the frames
        if self._physics.interval() != want:
            self._physics.setInterval(want)
        self._wait_since = (self._wait_since or now) if self.face.awaiting() else 0.0
        awaiting = bool(self._wait_since) and now - self._wait_since < BUBBLE_WAIT_MAX
        if self._input and self._entry.hasFocus():
            self._had_focus = True
            self._keep_draft = False  # the field has the keyboard now; losing it again lets the bubble go
        elif (self._had_focus and self._input and not self._entry.text() and not awaiting
              and QApplication.activeWindow() not in (self, self.face) and not self.engaged()):
            # Clicked into another window with nothing typed: the bubble goes, pinned or not. Clicking on its own
            # words or on the face is not leaving, and nor is focus taken away while the pointer is still here.
            self.face.unpin()
            self.close_bubble("focus_elsewhere")
            return
        tx, ty, tip = self._goal()
        was_yielding, self._yielding = self._yielding, self._must_yield()
        if self._yielding:
            # Out of the way of a bubble the user is busy with: it comes back when that one is gone.
            self.changed = now
            self._release_hold()
            self.hide()
            return
        if was_yielding:
            # There is room now: it opens the way a new bubble does, not with a jump.
            self._growth = self._opening_growth()
            self.setWindowOpacity(0.0)
            self._show_at(tx, ty)
            self._slide.start()
            return
        pointer = self.face.pointer_near(self)
        self._show_scrollbar(bool(pointer))
        self._follow_speed(now)
        if pointer and self._held is not None and self._pointer_on_card():
            self._release_hold()  # on the card: the window can be the card again, the pointer stays inside
        # A bubble the pointer really was on goes once it left, a thinking cloud of a busy bot too.
        # Only a bubble kept up for another reason waits for its answer before it counts as seen.
        # The hover margin (the transparent edge of the window, BUBBLE_HOVER_MARGIN where the pointer is known
        # everywhere) is the slack. Leaving it starts a short grace (_leave_grace), longer while the pointer moves
        # fast; where the pointer is not known, leaving closes at once.
        if pointer or self.holding():
            self.changed = now
            self._left_since = 0.0
            self._was_near = self._was_near or bool(pointer) or (not awaiting and self._selecting())
        elif self._was_near and self._leave_grace(now):
            self.changed = now
        elif self._was_near:
            # The pointer left the bubble: close it straight away. A thinking cloud of a bot that is still busy
            # shrinks back to the running light instead, which go by themselves after a while.
            # Moving from the face onto its own bubble is already handled by
            # face.pointer_near(self) being true, which is caught above.
            if self.kind == "think" and self.face.shrink_think():
                self.changed = now
                self._was_near = False
                return
            if self.close_bubble("left"):
                return
        elif self.changed and now - self.changed > reading_seconds(self.full_text):
            # Nobody pointed at it and nothing new came: it goes away after a while.
            if self.close_bubble("unread"):
                return
        self._watch_arrow(now)
        self._sync_field(now)
        if tip != self._tip:
            self._tip = tip
            self._layout_children(self._paint_chrome())
            tx, ty, _tip = self._goal()
        self._move_trail()
        if self._growth is not None:
            return
        x, y = self._card_at.x(), self._card_at.y()
        self._vx = (self._vx + (tx - x) * 0.16) * 0.7
        self._vy = (self._vy + (ty - y) * 0.16) * 0.7
        nx, ny = x + self._vx, y + self._vy
        if abs(tx - nx) < 0.6 and abs(self._vx) < 0.35 and abs(ty - ny) < 0.6 and abs(self._vy) < 0.35:
            nx, ny, self._vx, self._vy = tx, ty, 0.0, 0.0
        self._put(nx, ny)

    # ── Open and closed: one state, one rule, one door out ─────────────
    #
    # The state is kind ("" is closed) plus _yielding; the window follows it, never the other way round:
    #   closed    kind == ""                      window hidden (and on X without a native window)
    #   open      kind set, not yielding          window shown
    #   yielding  kind set, yielding              window hidden, physics on, back when there is room
    # place(kind) is the only way in and place("") the only way out; _tick hides and shows for yielding.
    # Everything that wants a bubble gone calls close_bubble(reason). Reasons in CLOSE_UNLESS_ENGAGED happen by
    # themselves (time, a poll, focus elsewhere) and never take a bubble the pointer is engaged with; the others are
    # things the user did (Escape, another face, a drag) and close at once.

    CLOSE_UNLESS_ENGAGED = frozenset({"left", "unread", "empty", "focus_elsewhere", "quiet"})

    def state(self) -> str:
        if not self.kind:
            return "closed"
        return "yielding" if self._yielding else "open"

    def consistent(self) -> bool:
        """Does the window match the state?"""
        visible = self.isVisible()
        return {"closed": not visible, "open": visible and self._physics.isActive(),
                "yielding": not visible and self._physics.isActive()}[self.state()]

    def engaged(self) -> bool:
        """The one rule for the pointer being with this bubble: on the face, on the bubble or within its hover
        margin, or in the area a bigger bubble covered before a page change (see _hold_after). Words typed
        or selected count too."""
        return self.isVisible() and (bool(self.face.pointer_near(self)) or self.holding())

    def _release_bots_arc(self):
        """A bubble that was showing /bots took the arc with it."""
        faces = getattr(self.face, "faces", None)
        if faces is not None and hasattr(faces, "release_bots_arc"):
            faces.release_bots_arc()

    def close_bubble(self, reason: str) -> bool:
        """Close the bubble, unless it closes by itself and the pointer is still engaged. True when it closed."""
        if not self.kind and not self.isVisible():
            return False
        if reason in self.CLOSE_UNLESS_ENGAGED and self.engaged():
            return False
        if reason in ("left", "unread"):
            self.face.pinned = False
            self.face._answer_view = False
        self._closed_because = reason
        self.place("")
        self._release_bots_arc()
        return True

    def heal(self) -> bool:
        """Backstop: the bubble's state and its window disagree (open without a window, a window without being
        open, open without the physics that closes it).

        set_flags destroys the native window and hides the widget so it can be remapped. That looks
        like "open without a window". A menu page (or any open bubble) must be shown again, not closed,
        or opening the bot edit form — and other pages — dismisses the panel.
        """
        if self.consistent():
            return False
        if self.state() == "open" and not self.isVisible():
            self.show()
            if self.consistent():
                return False
        self.place("")
        self._release_bots_arc()
        return True

    def place(self, kind: str):
        """Show or hide the bubble. The face stays."""
        self._opened = (self._opened or time.monotonic()) if kind else 0.0
        if self.kind == "think" and kind != "think":
            self.face._think_quiet = True
        if not self.kind:
            self._keep_draft = bool(kind) and bool(self._entry.text())
        self.kind = kind
        if kind == "":
            self._release_hold()
            self._yielding = False
            self._slide.stop()
            self._growth = None
            self.setWindowOpacity(1.0)
            self._was_near = False
            self._left_since = 0.0
            self._tapped = False
            self._had_focus = False
            self._wants_keys = False
            self._physics.stop()
            self._physics_on = False
            self._commands_forced = False
            self._show_commands([])
            self._cancel_recording()  # hiding is the usual dismissal, not close(): drop a hold in progress
            self.hide()
            self._placed()
            return
        self.changed = time.monotonic()
        if not self._busy_on and self._busy_active():
            self._busy_on = True
            self._busy.start()
        pix = self._paint_chrome()
        tx, ty, tip = self._goal()
        if tip != self._tip:
            self._tip = tip
            pix = self._paint_chrome()
            tx, ty, _tip = self._goal()
        self._layout_children(pix)
        self._yielding = self._must_yield()
        if self._yielding:
            self._slide.stop()
            self._growth = None
            self._commands_forced = False
            self._show_commands([])
            self._release_hold()
            self.hide()
        elif not self.isVisible():
            self._show_at(tx, ty)
        if not self._physics_on:
            self._physics_on = True
            self._physics.start()
        self._placed()

    def _placed(self):
        """The cloud came or went: the Thinking row under the face follows it."""
        place = getattr(self.face, "_place_thinking", None)
        if place is not None and getattr(self.face, "_thinking", None) is not None:
            place()
