"""The face as a floating window: avatar, dragging, gaze, notification dot and bubble."""

import datetime
import hashlib
import math
import os
import platform
import random
import threading
import time
import uuid
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from botwidget import (
    __version__,
    acplink,
    attachments,
    grokbot,
    hermesbot,
    menu_pages,
    power,
    self_desc,
    speech,
)
from botwidget.animation import IDLE_MS, FaceAnimator, frame_ms
from botwidget.avatar import (
    AVATAR_SIZE,
    CIRCLE_R,
    GAZE_NEAR,
    ON_FACE,
    avatar_profile,
    eye_aim,
    face_svg,
)
from botwidget.config import (
    DOT_COLOR,
    GROKBOT_URL,
    OPENBOT_URL,
    POLL_INTERVAL,
    UPDATE_COLOR,
    WAKE_COLOR,
    WARN_COLOR,
    WORK_POLL_INTERVAL,
    always_on_top,
    automation_ready,
    muted_bots,
    page_memory_s,
    queued_messages,
    save_widget_config,
    set_muted,
    set_queued_messages,
    widget_config,
)
from botwidget.delivery import Outbox
from botwidget.markdown import (
    actions_block,
    block_text,
    code_block,
    control_block,
    conversation_blocks,
    md_blocks,
    plain_block,
    role_panel,
    status_block,
    text_block,
    thought_blocks,
)
from botwidget.motion import STILL, Motion, offsets
from botwidget.openbot import (
    AUTOMATION_OFF,
    ApiResult,
    api_get,
    api_post,
    gbot_installed,
    latest_chat,
    openbot_installed,
)
from botwidget.qt_ui import desktops, glass, screens
from botwidget.qt_ui.bubble_window import (
    BubbleWindow,
    MarkedShow,
    mark_before_show,
    pointer_on,
    pointer_on_no_window,
    window_layer,
)
from botwidget.qt_ui.native import drop_hidden, native_id, raise_window, set_flags
from botwidget.qt_ui.render import hit_region, svg_pixmap
from botwidget.qt_ui.text_doc import color, sans
from botwidget.sound import play_sound
from botwidget.system.current import FACE_IS_TOOL, FOCUS_ON_HOVER, activate_app, send_behind_windows
from botwidget.theme import (
    BUBBLE_FONT,
    SAND_GLASS_BOTTOM,
    SAND_GLASS_EDGE,
    SAND_GLASS_TOP,
    SAND_INK_SOFT,
    SAND_RADIUS_PANEL,
)

DOT_SIZE = 14
CLICK_SLOP = 5
CUSTOM_SUFFIX = "_custom"
RETRY_NOTE = "No connection to OpenBot — retrying…"
REFUSED_NOTE = "I couldn't send that. OpenBot answered: {why}."
PLAIN_REFUSED_NOTE = "I couldn't send that. {why}."
# OpenBot only opens its local API once this switch is on, per bot.
AUTOMATION_NOTE = ("OpenBot's local API is off for {name}. In OpenBot open {name}'s settings and turn on "
                   '"Local scripts"; messages wait here until then.')
WELCOME_S = 9.0
FOCUS_DWELL_S = 0.25
HOVER_FOCUS_MOVE_S = 1.0
INACTIVE_GRACE_S = 1.0
# After a queued message went out, the next one waits at most this long for the bot to start on it.
QUEUE_HOLD_S = 30.0
BUBBLE_HOVER_MARGIN = 24  # the pointer counts as on the bubble this far outside it
HOVER_RETRY_S = 0.5
# After you closed the bubble on purpose it stays closed this long; if the pointer is still on the face it comes back.
REOPEN_AFTER_S = 3.0
# A face dragged into or out of the arc shrinks or grows over this long instead of jumping.
DRAG_RESIZE_MS = 160
# Stacking the bubbles costs X round trips: during a drag at most this often.
DRAG_RESTACK_S = 0.25
# How long a warning line stays under the chat.
REFRESH_NOTE_S = 8.0
THINKING_TEXT = "Thinking"
WAKING_TEXT = "Waking"  # the model is still loading
WATCHING_TEXT = "Watching"  # while you select what to screenshot
THINKING_FONT = 11  # quieter than the bubble's 15
THINKING_PAD_X = 8
THINKING_PAD_Y = 3
# On the wallpaper, not in the bubble, so this stays put when the bubble's glass slider is turned clear.
THINKING_GLASS = 0.62


class ThinkingRow(QWidget):
    """'Thinking' under one face while that bot works.

    A separate tool window, because the face is a fixed square the body almost fills: drawing the
    line in it would cover the face or change its size. Clicks pass through.
    """

    travels = True  # on the desktop of its face, like the bubble, see desktops.apply

    def __init__(self, face):
        super().__init__(face)
        self.face = face
        self._apply_flags()
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        font = sans(THINKING_FONT)
        self.setFont(font)
        self._ink = color(SAND_INK_SOFT)
        self._metrics = QFontMetrics(font)
        self._text = THINKING_TEXT
        self.setFixedSize(self._width_of(THINKING_TEXT), self._metrics.height() + 2 * THINKING_PAD_Y)

    def _width_of(self, text: str) -> int:
        return self._metrics.horizontalAdvance(text) + 2 * THINKING_PAD_X

    def text(self) -> str:
        return self._text

    def set_text(self, text: str):
        if text != self._text:
            self._text = text
            self.setFixedWidth(self._width_of(text))
            self.update()

    def _apply_flags(self):
        layer = window_layer(getattr(self, "face", None))
        set_flags(self, Qt.FramelessWindowHint | Qt.Tool | layer | Qt.WindowTransparentForInput
                  | Qt.WindowDoesNotAcceptFocus)

    def restack(self):
        shown = self.isVisible()
        self._apply_flags()
        if shown:
            self.show()

    def setVisible(self, visible: bool):
        if visible:
            mark_before_show(self)
        super().setVisible(visible)
        if not visible:
            drop_hidden(self)

    def showEvent(self, event):
        super().showEvent(event)
        # Where the platform ignores the bottom layer (a tool window on macOS) the face and the bubble go behind
        # the other windows by hand, so the row does too.
        if not always_on_top():
            send_behind_windows(native_id(self))

    def place(self):
        face = self.face
        self.move(face.x() + (face.width() - self.width()) // 2, face.y() + face.height())

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = min(SAND_RADIUS_PANEL, rect.height() / 2)
        fill = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        for at, name in ((0.0, SAND_GLASS_TOP), (1.0, SAND_GLASS_BOTTOM)):
            tone = QColor(name)
            tone.setAlphaF(THINKING_GLASS)
            fill.setColorAt(at, tone)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(fill))
        painter.drawRoundedRect(rect, radius, radius)
        edge = QColor(SAND_GLASS_EDGE)
        edge.setAlphaF(0.9)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(edge)
        painter.drawRoundedRect(rect, radius, radius)
        painter.setPen(self._ink)
        painter.setFont(self.font())
        painter.drawText(self.rect(), Qt.AlignHCenter | Qt.AlignVCenter, self._text)


def global_pointer() -> bool:
    """Whether the platform tells us where the pointer is anywhere on screen.

    A Wayland client only hears about its own windows, and so does XWayland: QCursor.pos() keeps its last
    value, which reads as a pointer parked on the bubble, so the bubble never closes.
    """
    if os.environ.get("XDG_SESSION_TYPE") == "wayland" and QGuiApplication.platformName() in ("wayland", "xcb"):
        return False
    return QGuiApplication.platformName() != "wayland"


def ticker(parent, ms: int, step) -> QTimer:
    """Repeating timer that stops as soon as step() returns False."""
    timer = QTimer(parent)
    timer.setInterval(ms)

    def fire():
        if not step():
            timer.stop()

    timer.timeout.connect(fire)
    return timer


_marks = []


def _show_mark(params: dict) -> None:
    """One transparent window for every bot's notes and circles, made when the first one is asked for."""
    if not _marks:
        from botwidget.qt_ui.marks import Marks
        _marks.append(Marks())
    _marks[0].show_mark(params)


class FaceWindow(MarkedShow, QWidget):
    # Result of the POST from the sending thread back to the window.
    message_done = Signal(str, bool, bool, str)
    attention_done = Signal(bool, str)  # the answer to a question or approval went through, or why not
    send_now_done = Signal(str, bool, str)  # a queued message played into the running turn, or why not
    move_widget = Signal(int, int)  # the bot asked this face to go somewhere: on the UI thread
    mark_widget = Signal(dict)  # the bot asked for a note or a circle on the screen: on the UI thread
    start_command = Signal(str)  # the bot asked for a slash command to be run, as if typed: on the UI thread
    wake = Signal()  # the agent has news (a message or a question): look now, from any thread
    grok_polled = Signal()  # Grok Bot was asked for new answers
    reset_chat = Signal()  # forget the conversation, from any thread: runs reset on the UI thread
    stop_turn = Signal()  # stop the turn that is answering, from any thread: runs _stop_turn on the UI thread
    menu_command = Signal(str)  # a menu button was clicked, from any thread: runs _menu_command on the UI thread
    offer_voice = Signal()  # the mic was pressed with something missing, from any thread: runs offer_voice_setup
    voice_toggle = Signal()  # the voice hotkey, from any thread: runs toggle_voice on the UI thread

    def __init__(self, agent_id: str, name: str,
                 spot=None, slot: int = 0, thread_id: str | None = None, faces=None,
                 hue: float | None = None, seed: str = "", avatar: dict | None = None,
                 link=None, guest: bool = False):
        super().__init__()
        from botwidget.system.control import bind_mover
        bind_mover(self.move)
        self.agent_id = agent_id
        self.bot_name = name
        self.thread_id = thread_id or ("openbot-thread-" + agent_id)
        # A Grok Bot face talks to the gbot command instead of the local OpenBot.
        self.grok = grokbot.GrokLink(name) if grokbot.is_grok(agent_id) else None
        self.hermes = hermesbot.HermesLink(name) if hermesbot.is_hermes(agent_id) else None
        # An ACP agent is one more backend behind the same calls, so nothing below has to know which one it has.
        # A bot on the arc has no agent of its own; one that was parked a moment ago hands its agent back (link).
        self.acp = None if guest else link or (acplink.AcpLink(acplink.target_for(agent_id),
                                                               **acplink.options_for(agent_id))
                                               if acplink.is_acp(agent_id) else None)
        self._jobs_seen = self.acp.jobs_finished if self.acp else 0
        if self.acp:
            self.acp.on_change = self.wake.emit
            self.acp.widget = lambda method, params: self_desc.answer(
                method, params, self.command_rows(), self.start_command.emit, self.move_widget.emit,
                self.mark_widget.emit)
            self.mark_widget.connect(self.show_mark)  # a method of this QObject, so it runs on the UI thread
            self.start_command.connect(self.on_user_message)
            self.move_widget.connect(self.move)
        self.faces = faces
        self._hue = hue
        self._seed = seed or agent_id
        self._avatar = avatar
        profile = avatar_profile(self._seed, hue, avatar)
        self.head_top = AVATAR_SIZE / 2 - profile["top"] * CIRCLE_R
        self.head_bottom = AVATAR_SIZE / 2 + profile["bottom"] * CIRCLE_R
        self._alive = True
        self._semicircle_visible = False
        self._semicircle_raised = False
        # Pointer state from Qt's own enter/leave events. On XWayland underMouse() can stay true
        # after the pointer has gone, so a leave newer than the last enter means "not over".
        self._entered_at = None
        self._left_at = None

        self.has_pending = False
        self.wake_listening = False  # "Hey Bot" heard: painted on the face, bubble or not
        self.pinned = False
        self._local = []
        self._outbox = Outbox()
        # Messages typed while the bot works: they wait here, can be edited, and go out one per finished turn.
        self._muted = agent_id in muted_bots()
        self._attention = {}
        self._answers = {}
        self._answering = set()
        self._attention_note = ""
        self.attention_done.connect(self._on_attention_done)
        self.send_now_done.connect(self._on_send_now_done)
        self._send_now_pending = set()  # queued ids with a Send now delivery in flight
        # Queued messages survive a restart, like a draft: restored, still queued, until the user acts.
        self._queue = [{"text": item["text"], "files": [Path(file) for file in item["files"]], "id": item["id"]}
                       for item in queued_messages(agent_id)]
        self._queue_restored = bool(self._queue)
        self._queue_hold = False
        self._queue_hold_until = 0.0
        self._stopped = False  # the user stopped a turn: what waits in the queue stays until they write again
        self._sending = False
        self._send_status = ""
        self._refused = False
        self.message_done.connect(self._on_message_done)
        self.wake.connect(lambda: self._alive and self._poll_timer.start(0))
        self.grok_polled.connect(self._on_grok_polled)
        self._hint_shown = False
        self._shown_text = ""
        self._welcome_until = 0.0
        self._seeded = False
        self._press_pos = None
        self._drag_origin = None
        self._drag_sample = None
        self._dvx = self._dvy = 0.0
        self._wall_kick = (0.0, 0.0)
        self._coasting = False
        self._working = False
        self._waiting = False
        self._inactive_since = 0.0
        self._answer_view = False  # a click while it thinks: the last answer instead of the cloud, until blur or click
        # Calm idle, and Grok Bot's clips when something happens (botwidget.motion).
        # Every face its own seed, so that faces started together never move in step.
        self.motion = Motion(seed=f"{agent_id}:{time.time_ns()}:{random.random()}")
        self._faces = ("neutral", "neutral")  # the face the eyes come from and go to
        self._asked = False  # a message went out: the next answer is its reply
        self._asked_at = 0.0  # when, as a time since the epoch
        self._tool = ""  # the tool that runs now, named under the face
        self._waking = False  # the model is still loading
        self._live_shown = False  # the answer being written has been on screen
        self._think_quiet = False  # the cloud closed itself: a new thought does not open it again
        # You just sent something: the cloud stays empty, also with the pointer on it, until the pointer has
        # left and comes back, or you click the face. Only then do the thought and the field open.
        self._think_held = False
        self._last_bot = None
        self._answer_pending = False
        self._happy_on = False
        self._hovered = False
        self._hover_since = 0.0
        self._pointer_seen = ((0, 0), 0.0)  # pointer position, and when it last moved
        self._bubble_reached = False  # the pointer moved onto the bubble and it took the focus; once per visit
        self._hover_blocked_until = 0.0  # closed on purpose while the pointer is on the face
        self._hover_retry = 0.0
        self._menu_page = None  # a page of the menu is in the bubble
        self._page_memory = None  # that page, after a hover-leave, until the next hover or the deadline
        self._page_memory_until = 0.0
        self._depth = 1  # how many of the latest messages the bubble shows
        self._loading_older = False
        self._refresh_note, self._refresh_note_until = "", 0.0
        self._conversation = None
        self._messages = []
        self._chat = {}
        self._moving = False
        self.anim = FaceAnimator()
        self.anim.jump(pitch=STILL[0], yaw=STILL[1], roll=STILL[2])
        self._last_tick = time.monotonic()

        self._apply_flags()
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setFixedSize(AVATAR_SIZE, AVATAR_SIZE)
        self.setWindowTitle(name)

        self._pixmap = None
        self._render()

        self.bubble = BubbleWindow(self)
        self.bubble.older.connect(self.show_older)
        self.bubble.edit_queued.connect(self._edit_queued)
        self.bubble.command.connect(self._menu_command)
        self.bubble.stop.connect(self._stop_turn)
        self.stop_turn.connect(self._stop_turn)
        self.reset_chat.connect(self.reset)
        self.menu_command.connect(self._menu_command)
        self.offer_voice.connect(self.offer_voice_setup)
        self.voice_toggle.connect(self.toggle_voice)
        self._thinking = ThinkingRow(self)

        if spot:
            self.move(int(spot[0]), int(spot[1]))
        else:
            self._position_bottom_right(slot)
        # Where the user put the face: it goes back there when the screen it was on returns.
        self._home = self.spot()
        app = QGuiApplication.instance()
        for signal in (app.screenAdded, app.screenRemoved, app.primaryScreenChanged):
            signal.connect(self._screens_changed)
        QTimer.singleShot(0, self._settle)

        self._coast_timer = ticker(self, 16, self._tick_coast)
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(IDLE_MS)
        self._anim_timer.setTimerType(Qt.PreciseTimer)
        self._anim_timer.timeout.connect(self._animate)
        self._anim_timer.start()
        self._poll_timer = QTimer(self)
        self._poll_timer.setSingleShot(True)
        self._poll_timer.timeout.connect(self._poll_pending)
        self._poll_timer.start(300)
        self._poll_thread = None  # reference to keep the poll thread alive

    # ── Drawing ─────────────────────────────────────────────────

    def _apply_flags(self):
        """Separate from the taskbar; above or below normal windows according to widget.json."""
        layer = window_layer(self)
        # Qt.Tool: no taskbar, dock or alt-tab on every OS. Linux also writes skip-taskbar before each map.
        tool = Qt.Tool if FACE_IS_TOOL else Qt.WindowType(0)
        # Mutter spends the first click on focusing a normal window, so a right-click never arrived
        # until the face already had focus. The bubble still accepts focus, which is what typing needs.
        set_flags(self, Qt.FramelessWindowHint | layer | tool | Qt.WindowDoesNotAcceptFocus)

    def show_mark(self, params: dict) -> None:
        _show_mark(params)

    def restack(self):
        """After a change of the setting: new flags ask the window to be shown again."""
        self._apply_flags()
        self.show()
        self.bubble.restack()
        self._thinking.restack()

    def showEvent(self, event):
        super().showEvent(event)
        handle = self.windowHandle()
        # Not a child of whichever window was in front, so minimizing that one leaves the face up.
        if handle is not None:
            handle.setTransientParent(None)
        if not always_on_top():
            send_behind_windows(native_id(self))
        self.apply_desktops()
        if self.faces is not None:
            self.faces.raise_bubbles()
        self._place_thinking()

    def bring_here(self) -> bool:
        """The face, and the bubble if it is open, to the desktop you are on; True when the face moved."""
        moved = desktops.bring_here(self)
        if self.bubble.isVisible():
            desktops.bring_here(self.bubble)
        if self._thinking.isVisible():
            desktops.bring_here(self._thinking)
        return moved

    def apply_desktops(self):
        """On every desktop, or only on this one; the bubble follows the face."""
        desktops.apply(self)
        if self.bubble.isVisible():
            desktops.apply(self.bubble)
        if getattr(self, "_thinking", None) is not None and self._thinking.isVisible():
            desktops.apply(self._thinking)

    def _set_semicircle(self, semicircle: dict):
        """Park this face on the arc, or send it home when the arc is gone.

        The face being dragged is left where the pointer holds it.
        """
        info = semicircle.get(self.agent_id) if semicircle else None
        if self._drag_origin is not None and info:
            return
        if not info or not info.get("visible"):
            waiting = info is not None
            if waiting:
                self._semicircle_visible = True
                self.pinned = False
                self.bubble.close_bubble("semicircle")
                # Leave the desktop spot before hiding, so the old picture does not stay behind.
                size = int(info["size"])
                self._move_icon(info["x"] - size / 2, info["y"] - size / 2)
                self.hide()
                return
            if self._semicircle_visible or getattr(self, "_arc_guest", False):
                self._semicircle_visible = False
                self._arc_mask_key = None
                self.clearMask()
                if getattr(self, "_arc_guest", False):
                    self.hide()
                    return
                self.setFixedSize(AVATAR_SIZE, AVATAR_SIZE)
                self._move_icon(*self._home)
                self.show()
            return
        self._semicircle_visible = True
        self.pinned = False
        # A right-click just opened this list and then parked the face on the arc. Closing it here
        # made the menu vanish before the pointer could reach it, and the next faces covered it.
        if not self.bubble.commands_held():
            self.bubble.close_bubble("semicircle")
        size = int(info["size"])
        if self.width() != size:
            self.setFixedSize(size, size)
        self._move_icon(info["x"] - size / 2, info["y"] - size / 2)
        if not self.isVisible():
            self.show()
        if always_on_top() or getattr(self, "_arc_guest", False):
            if not getattr(self, "_semicircle_raised", False):
                self._semicircle_raised = True
                raise_window(self)
        self._mask_arc()
        self.update()

    def _mask_arc(self):
        """Only the painted bot takes clicks while it sits on the arc. The square around it does not.
        The mask also clips the paint, so the corners where the arrow and dots sit stay in it."""
        pixmap = getattr(self, "_pixmap", None)
        key = (self.width(), pixmap.cacheKey()) if pixmap is not None else None
        if key is not None and not pixmap.isNull() and key != getattr(self, "_arc_mask_key", None):
            self._arc_mask_key = key  # a new mask on every frame of a glide makes the window server redo the shape
            region = hit_region(pixmap, self.width(), self.height())
            side = DOT_SIZE + 4
            right, bottom = self.width() - side, self.height() - side
            for x, y in ((0, 0), (right, 0), (right, bottom), (0, bottom)):
                region += QRect(x, y, side, side)
            self.setMask(region)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.drawPixmap(0, 0, self.width(), self.height(), self._pixmap)
        if self.has_pending:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(DOT_COLOR))
            painter.drawEllipse(self.width() - DOT_SIZE - 2, 0, DOT_SIZE, DOT_SIZE)
        if getattr(self.faces, "code_update", False):
            # An arrow up, edged in white so it reads on any face.
            painter.setPen(QPen(QColor("white"), 1.5))
            painter.setBrush(QColor(UPDATE_COLOR))
            s = DOT_SIZE
            painter.drawPolygon(QPolygonF([QPointF(2 + x * s, y * s) for x, y in
                                           ((.5, 0), (1, .5), (.68, .5), (.68, 1), (.32, 1), (.32, .5), (0, .5))]))
        if getattr(self, "wake_listening", False):
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(WAKE_COLOR))
            painter.drawEllipse(0, self.height() - DOT_SIZE - 2, DOT_SIZE, DOT_SIZE)
        if self.unsent():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(WARN_COLOR))
            painter.drawEllipse(self.width() - DOT_SIZE - 2, self.height() - DOT_SIZE - 2, DOT_SIZE, DOT_SIZE)

    def unsent(self) -> bool:
        """A message of yours is waiting for OpenBot, or was refused and you have not looked yet."""
        return bool(self._send_status) or self._refused

    def _set_pixmap(self, pixmap):
        self._pixmap = pixmap
        if self._semicircle_visible:
            self._mask_arc()
        self.update()

    def spot(self) -> tuple:
        return self.x(), self.y()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._place_thinking()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_thinking()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._place_thinking()

    def _thinking_cloud_open(self) -> bool:
        bubble = getattr(self, "bubble", None)
        return bool(bubble is not None and bubble.isVisible() and bubble.kind == "think")

    def _place_thinking(self):
        """Under this face while it works and its cloud is muted or closed. Hidden for a question, an approval
        or a browser takeover, and while the cloud itself is on screen. The face does not move for it."""
        row = getattr(self, "_thinking", None)
        if row is None:
            return
        watching = getattr(self, "_screenshot_active", False)
        show = self.isVisible() and (watching or (
            self._busy() and not self._has_attention() and not self._thinking_cloud_open()))
        if show:
            row.set_text(WATCHING_TEXT if watching else self._tool.replace("_", " ").capitalize()
                         or (WAKING_TEXT if self._waking else THINKING_TEXT))
            row.place()
            if not row.isVisible():
                row.show()
                desktops.apply(row)
        elif row.isVisible():
            row.hide()

    def _position_bottom_right(self, slot: int = 0):
        x, y, w, h = screens.rects()[0]
        self.move(x + w - AVATAR_SIZE - 20, y + h - AVATAR_SIZE - 60 - slot * (AVATAR_SIZE + 16))

    # ── Dragging ────────────────────────────────────────────────

    def _stay_on_screen(self, x, y, vx, vy):
        """Keep the icon fully on a screen. If it hits an edge, the speed reverses."""
        geos = screens.rects()
        if not geos or any(x >= gx and y >= gy and x + AVATAR_SIZE <= gx + gw
                           and y + AVATAR_SIZE <= gy + gh for gx, gy, gw, gh in geos):
            return x, y, vx, vy
        cx, cy = x + AVATAR_SIZE / 2, y + AVATAR_SIZE / 2

        def outside(g):
            nx = min(max(cx, g[0]), g[0] + g[2])
            ny = min(max(cy, g[1]), g[1] + g[3])
            return (cx - nx) ** 2 + (cy - ny) ** 2

        gx, gy, gw, gh = min(geos, key=outside)
        nx = min(max(x, gx), gx + gw - AVATAR_SIZE)
        ny = min(max(y, gy), gy + gh - AVATAR_SIZE)
        if nx != x:
            vx = -vx * 0.55
        if ny != y:
            vy = -vy * 0.55
        return nx, ny, vx, vy

    def _move_icon(self, x, y):
        self.move(int(x), int(y))

    def _bounce_off_faces(self, x, y, vx, vy):
        """Two heads do not share a spot: a face that runs into another bounces off it, as off a wall."""
        half = AVATAR_SIZE / 2
        for other in getattr(self.faces, "faces", {}).values():
            if other is self or not other.isVisible():
                continue
            dx, dy = x + half - (other.x() + half), y + half - (other.y() + half)
            gap = math.hypot(dx, dy)
            if gap >= AVATAR_SIZE:
                continue
            nx, ny = (dx / gap, dy / gap) if gap else (1.0, 0.0)
            x, y = other.x() + nx * AVATAR_SIZE, other.y() + ny * AVATAR_SIZE
            speed = vx * nx + vy * ny
            if speed < 0:
                vx, vy = (vx - 2 * speed * nx) * 0.55, (vy - 2 * speed * ny) * 0.55
        return self._stay_on_screen(x, y, vx, vy)

    def _make_room(self):
        """Dropped on another face: it steps aside, the way the bounce would have put it."""
        x, y, _, _ = self._bounce_off_faces(self.x(), self.y(), 0.0, 0.0)
        self._move_icon(x, y)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.bubble.isVisible():
            # A page, or the command list, goes straight back to the chat. The chat itself still closes.
            if self._menu_page is not None or self.bubble.commands_held():
                self.open_input()
            elif self.link and self._turn_running():
                self._stop_turn()
            else:
                self._forget_page()
                self.unpin()
            return
        super().keyPressEvent(event)

    def _stop_turn(self):
        """The stop square in the field, Escape, and a remote interrupt: stop the turn and any /demo sequence."""
        from botwidget.demo_chat import stop
        stop(self)
        if self.link and self._turn_running():
            self.bubble.mark_stop_sent()
            self._stopped = True
            self.link.cancel()
            # Now, not when the agent has wound down: the busy animations end with the click.
            self._asked = False
            self.bubble._voice_sent = False  # no reply is coming: a voice hold must not outlive the turn
            self.bubble._voice_seen_working = False
            if not self.bubble._transcribing and self.bubble._recording is None:
                self.bubble._entry.setReadOnly(False)
            self._sync_bubble(self._latest(), force=True)

    def _on_update_dot(self, point) -> bool:
        """Is this point on the blue arrow that says newer code is out?"""
        return getattr(self.faces, "code_update", False) is True and QRect(2, 0, DOT_SIZE, DOT_SIZE).contains(point)

    def event(self, event):
        if event.type() == QEvent.ToolTip and self._on_update_dot(event.pos()):
            QToolTip.showText(event.globalPos(), "Newer code is out. Click to update and restart.", self)
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.open_command_menu()
            return
        if event.button() != Qt.LeftButton:
            return
        if self._on_update_dot(event.position().toPoint()):
            self.open_menu("settings")  # its first line is the button that updates and restarts
            return
        self._coasting = False
        point = event.globalPosition()
        self._press_pos = (point.x(), point.y())
        self._drag_origin = [self.spot()]
        self._drag_box = self.width()
        raise_window(self)
        self._drag_sample = (time.monotonic(), *self.spot())
        self._dvx = self._dvy = 0.0
        self._wall_kick = (0.0, 0.0)
        # Happy face: the eyes become ^^ as soon as the mouse is on the head.
        self._happy_on = True
        self.anim.kick("sy", -0.8)

    def mouseMoveEvent(self, event):
        """Move the icon along, but not beyond the edge of a screen."""
        if self._drag_origin is None or not (event.buttons() & Qt.LeftButton):
            return
        point = event.globalPosition()
        ox, oy = self._drag_origin[0]
        raw_x = ox + point.x() - self._press_pos[0]
        raw_y = oy + point.y() - self._press_pos[1]
        x, y, _, _ = self._stay_on_screen(raw_x, raw_y, 0, 0)
        # A little back from the edge while the mouse pulls beyond it.
        inset_x = max(-18, min(18, (raw_x - x) * 0.3))
        inset_y = max(-18, min(18, (raw_y - y) * 0.3))
        x, y, _, _ = self._stay_on_screen(x - inset_x, y - inset_y, 0, 0)
        self._wall_kick = (
            700.0 if raw_x < x else -700.0 if raw_x > x else 0.0,
            700.0 if raw_y < y else -700.0 if raw_y > y else 0.0,
        )
        self._move_icon(x, y)
        if self.faces is not None:
            from botwidget.qt_ui.faces import arc_drag_size
            box = getattr(self, "_drag_box", AVATAR_SIZE)
            cx = x + box / 2
            cy = y + box / 2
            size = arc_drag_size(self.faces._in_hotspot(cx, cy), getattr(self, "_arc_guest", False), AVATAR_SIZE)
            if size < AVATAR_SIZE and self.bubble.isVisible():
                self.pinned = False
                self.bubble.close_bubble("drag")
            self._drag_center = (cx, cy)
            self._resize_to(size)
            self._move_icon(cx - self.width() / 2, cy - self.height() / 2)
            now = time.monotonic()
            if now - getattr(self, "_restacked_at", 0.0) >= DRAG_RESTACK_S:
                self._restacked_at = now
                self.faces.raise_bubbles()
            self.faces.offer_semicircle(cx, cy)
        now = time.monotonic()
        if self._drag_sample and now - self._drag_sample[0] >= 0.03:
            t, sx, sy = self._drag_sample
            self._dvx = (x - sx) / (now - t)
            self._dvy = (y - sy) / (now - t)
            self._drag_sample = (now, x, y)

    def _resize_to(self, size: int):
        """Grow or shrink around the centre the pointer holds, over DRAG_RESIZE_MS."""
        goal = getattr(self, "_size_goal", None)
        if size == (self.width() if goal is None else goal):
            return
        self._size_goal = size
        anim = getattr(self, "_size_anim", None)
        if anim is None:
            anim = self._size_anim = QVariantAnimation(self)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.valueChanged.connect(self._apply_drag_size)
        anim.stop()
        anim.setDuration(DRAG_RESIZE_MS)
        anim.setStartValue(float(self.width()))
        anim.setEndValue(float(size))
        anim.start()

    def _apply_drag_size(self, value):
        side = max(1, int(round(value)))
        cx, cy = getattr(self, "_drag_center", (self.x() + self.width() / 2, self.y() + self.height() / 2))
        if self.width() != side:
            self.setFixedSize(side, side)
        self._move_icon(cx - side / 2, cy - side / 2)

    def _finish_resize(self):
        """Let go: the size the drag was heading for, at once, so a drop works on the real size."""
        anim = getattr(self, "_size_anim", None)
        if anim is not None and anim.state() == QVariantAnimation.Running:
            anim.stop()
            self._apply_drag_size(self._size_goal)
        self._size_goal = None

    def mouseDoubleClickEvent(self, event):
        """Double-click: enter screenshot mode for this face. Suppresses the normal click→open_input."""
        if event.button() != Qt.LeftButton:
            return
        self.start_screenshot()

    def start_screenshot(self):
        """Enter screenshot mode: a double-click on the face, or /screenshot from the command list."""
        if getattr(self, "screenshot_face", None) is not None:
            return
        self.pinned = False
        self.bubble.close_bubble("screenshot")  # the command list it was started from goes with it
        self._press_pos = None
        self._drag_origin = None
        self._screenshot_active = True
        self.screenshot_face = self
        self._happy_on = True
        # A double-click gets its happy eyes switched off by the click that comes with it; /screenshot has no click,
        # and the eyes would stay happy instead of following the pointer.
        QTimer.singleShot(600, self._happy_off)
        self.anim.kick("sy", -0.8)
        from botwidget.qt_ui.screenshot import enter_screenshot_mode
        enter_screenshot_mode(self)
        self._place_thinking()

    def _leave_screenshot_mode(self):
        """Cancel screenshot mode: hide overlay, restore faces, clear state."""
        overlay = getattr(self, "_screenshot_overlay", None)
        if overlay is not None:
            self._screenshot_overlay = None
            overlay.close()
        self.screenshot_face = None
        self._screenshot_active = False
        self._place_thinking()
        self._happy_off()
        self._render()

    def mouseReleaseEvent(self, event):
        """A click (hardly any movement) puts the cursor in the field."""
        if event.button() != Qt.LeftButton:
            return
        # If screenshot mode was entered via double-click, suppress the click action.
        if getattr(self, "_screenshot_active", False):
            self._press_pos = None
            self._drag_origin = None
            return
        self._finish_resize()
        click = False
        if self._press_pos:
            point = event.globalPosition()
            moved = abs(point.x() - self._press_pos[0]) + abs(point.y() - self._press_pos[1])
            click = moved < CLICK_SLOP
        # Clear the drag state first: _sync_bubble skips the bubble while a drag is running.
        self._press_pos = None
        self._drag_origin = None
        if click and event.modifiers() & Qt.ShiftModifier:
            self.toggle_muted()
        elif click and getattr(self, "_arc_guest", False) and self.faces is not None:
            self.faces.adopt_arc_guest(self.agent_id)
        elif click and self._semicircle_visible:
            pass
        elif click:
            self.react("click")
            if self.pinned:
                self.unpin(close=False)  # the pointer is on the face: it goes when the pointer or the keyboard leaves
            elif self.bubble.isVisible() and self.bubble.kind == "say" and self._menu_page is None \
                    and not self.bubble.commands_held():
                self.pin()
            elif not self._toggle_answer_view():
                self.open_input()
            # The happy eyes stay a moment; then the cycle picks up again.
            QTimer.singleShot(600, self._happy_off)
        else:
            self._happy_off()
            if self.faces is not None and self.faces.drop_arc(self):
                self.faces.drag_let_go()
                return
        if self.faces is not None:
            self.faces.drag_let_go()
        if self._wall_kick != (0.0, 0.0):
            self._dvx, self._dvy = self._wall_kick
        if abs(self._dvx) > 500 or abs(self._dvy) > 500:
            self._coasting = True
            self.react("thrown")
            self.bubble.close_bubble("throw")  # it cannot keep up with a throw
            self._coast_timer.start()
        else:
            self._landed()
            self._remember_spot()

    def _tick_coast(self):
        """Keep going a bit after release, and bounce off the edge."""
        if not self._alive:
            return False
        if self._drag_origin is not None or not self._coasting:
            self._coasting = False
            return False
        self._dvx *= 0.90
        self._dvy *= 0.90
        nx, ny, self._dvx, self._dvy = self._stay_on_screen(
            self.x() + self._dvx * 0.016, self.y() + self._dvy * 0.016, self._dvx, self._dvy)
        nx, ny, self._dvx, self._dvy = self._bounce_off_faces(nx, ny, self._dvx, self._dvy)
        self._move_icon(nx, ny)
        if abs(self._dvx) < 80 and abs(self._dvy) < 80:
            self._coasting = False
            self._dvx = self._dvy = 0.0
            self._landed()
            self._remember_spot()
            return False
        return True

    def _screens_changed(self, *_):
        # The system needs a moment to arrange the windows and screens itself.
        QTimer.singleShot(400, self._settle)

    def _settle(self):
        """Back to the remembered spot if it is on a screen again, else onto the nearest screen."""
        if not self._alive or self._drag_origin is not None or self._coasting or self._semicircle_visible:
            return
        x, y = self._home
        if not screens.fits(x, y, AVATAR_SIZE):
            x, y, _, _ = self._stay_on_screen(self.x(), self.y(), 0, 0)
        if (int(x), int(y)) != self.spot():
            self._move_icon(x, y)

    def _remember_spot(self):
        if self._semicircle_visible:
            return
        self._home = self.spot()
        if self.faces is not None:
            self.faces.remember(self.agent_id, self.x(), self.y())

    # ── Face ────────────────────────────────────────────────────

    def enterEvent(self, event):
        super().enterEvent(event)
        self._entered_at = time.monotonic()
        # Coming back onto the face, or onto a bot of the arc, cancels the close.
        if self.faces is not None and getattr(self.faces, "_semicircle_phase", "idle") != "idle":
            self.faces.semicircle_pointer_here()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._left_at = time.monotonic()
        # Wayland cannot see the pointer in the gaps. The face that was right-clicked is not on the
        # arc, so leaving it has to start the hide too, not only leaving one of the bots.
        if self.isVisible() and self.faces is not None and (
                self._semicircle_visible or getattr(self.faces, "_semicircle_phase", "idle") != "idle"):
            self.faces.semicircle_pointer_left()

    def pointer_over(self) -> bool:
        """Whether the pointer is over this window, trusting a leave that came after the last enter."""
        on = pointer_on(self)
        if on is not None:
            return on
        if global_pointer():
            # A drag that ended elsewhere never delivers the leave, so underMouse() can stay true for good.
            local = self.mapFromGlobal(QCursor.pos())
            mask = self.mask()
            return self.isVisible() and self.rect().contains(local) and (mask.isEmpty() or mask.contains(local))
        if self._left_at is not None and (self._entered_at is None or self._left_at > self._entered_at):
            return False
        if pointer_on_no_window():
            return False
        return self.underMouse()

    def _pointer(self) -> tuple:
        pos = QCursor.pos()
        return pos.x(), pos.y()

    def pointer_near(self, bubble, margin: int = BUBBLE_HOVER_MARGIN) -> bool:
        """Mouse within GAZE_NEAR of the head, or over the bubble?"""
        # When the app is inactive the user is in another window; a stale underMouse() would otherwise keep
        # the bubble open forever. Where X says which window the pointer is on, that answer counts instead:
        # on GNOME our app is inactive whenever another app has the focus (the Grok Bot app, a terminal),
        # and every bubble that hover or a click opened closed again at once.
        # The app is also inactive for a moment after a switch of desktop, with the pointer still on the bot: only
        # an app that stays inactive for a while means the user is elsewhere.
        x_knows = not global_pointer() and pointer_on(self) is not None
        if not x_knows and not global_pointer() and QGuiApplication.applicationState() == Qt.ApplicationInactive:
            now = time.monotonic()
            self._inactive_since = self._inactive_since or now
            # A bubble that keeps the area of the page it replaced was just clicked: you are busy with it.
            if now - self._inactive_since > INACTIVE_GRACE_S and bubble.holding_area() is None:
                return False
        else:
            self._inactive_since = 0.0
        if not global_pointer():
            # Wayland: QCursor.pos() is unreliable (stale), so we only trust
            # Qt's own hit-testing.  underMouse() on the face window tells us
            # whether the pointer is hovering the icon, and on the bubble
            # whether it is hovering the bubble itself.
            if self.pointer_over():
                return True
            return bubble.isVisible() and bubble.pointer_over()
        px, py = self._pointer()
        cx, cy = self.x() + AVATAR_SIZE / 2, self.y() + AVATAR_SIZE / 2
        if (px - cx) ** 2 + (py - cy) ** 2 <= GAZE_NEAR ** 2:
            return True
        return bubble.isVisible() and bubble.frameGeometry().adjusted(-margin, -margin, margin, margin).contains(
            QPoint(px, py))

    def pointer_known(self) -> bool:
        """Whether the platform says where the pointer is outside our own windows."""
        return global_pointer()

    def _busy(self) -> bool:
        """A turn is under way: asked and not answered yet, being sent, or the bot is working."""
        return bool(self._working or self._sending or self._outbox.items or self._asked)

    def _show_think(self) -> bool:
        """Open after you send. Hover brings it back while this turn lasts, not when the bot is idle."""
        if not self._busy():
            return False
        if self._think_expanded():
            return True
        if self._think_quiet:
            return False
        return True

    def shrink_think(self) -> bool:
        """The pointer left the thought: back to the empty cloud while the turn lasts. False when there is nothing to shrink."""
        if self.pinned or self._chat is None or not self._show_think():
            return False
        if getattr(self, "_think_on_bot", False):
            self._sync_bubble(self._chat, force=True)
        return self.bubble.kind == "think" and not getattr(self, "_think_on_bot", False)

    def _think_expanded(self) -> bool:
        """Thought text and the field, while the pointer is on the bot or its bubble."""
        near = self._pointer_on_head() or self.pointer_near(self.bubble)
        if self._think_held:
            if not near:
                self._think_held = False
            return False
        return near

    def _pointer_on_head(self) -> bool:
        if not global_pointer():
            return self.pointer_over()
        px, py = self._pointer()
        cx, cy = self.x() + AVATAR_SIZE / 2, self.y() + AVATAR_SIZE / 2
        return (px - cx) ** 2 + (py - cy) ** 2 <= ON_FACE ** 2

    def _pointer_is_busy(self) -> bool:
        """The pointer drags another face, or already has the bubble of another face open: pointing at this one
        as well, because the faces overlap, asks for nothing."""
        others = [face for face in getattr(self.faces, "faces", {}).values() if face is not self]
        return any(face._drag_origin is not None or face._coasting or (face._pointer_on_head() and face.bubble.isVisible())
                   for face in others)

    def _check_hover(self):
        """Pointing at the face shows the bubble, also when the pointer was already there and did not move."""
        if self._semicircle_visible:
            return
        on_bot = self._think_expanded()
        pending = self._show_think() and not self._answer_view and not self._reading()
        if pending and not self.pinned and on_bot != getattr(self, "_think_on_bot", False):
            self._think_on_bot = on_bot
            if self._chat is not None:
                self._sync_bubble(self._chat, force=True)
                return
        if not global_pointer():
            on = pointer_on(self)
            hovered = on if on is not None else self.underMouse() and not pointer_on_no_window()
        else:
            px, py = self._pointer()
            cx, cy = self.x() + AVATAR_SIZE / 2, self.y() + AVATAR_SIZE / 2
            hovered = (px - cx) ** 2 + (py - cy) ** 2 <= ON_FACE ** 2
        self._hovered = hovered
        now = time.monotonic()
        here = self._pointer()
        if here != self._pointer_seen[0]:
            self._pointer_seen = (here, now)
        self._reach_bubble(now)
        if hovered:
            self.bubble.heal()
        if not hovered:
            self._hover_since = 0.0
            return
        self._keep_bubble_here()
        if (not self.bubble.isVisible() and self._drag_origin is None and not self.pinned and not self._coasting
                and now >= self._hover_blocked_until and now >= self._hover_retry and not self._pointer_is_busy()):
            self._hover_retry = now + HOVER_RETRY_S
            self._depth = 1
            self._drop_stale_page(now)
            self._sync_bubble(self._latest(), force=True)
            page = self._page_memory
            if page and not self.bubble.isVisible():
                # The pointer left a page, and the deadline has not passed. This hover opens that page.
                self._page_memory = None
                self.open_menu(page)
            else:
                self._claim_bubble()
            self.bubble.shown_by_pointer()
            self._hover_since = now if self.bubble.isVisible() else 0.0
            if self.bubble.isVisible() and self.bubble.has_draft():
                # Words wait in the field: it takes the keyboard at once, so the bubble stays while you continue.
                self._activate_here()
                self.bubble.focus_entry()
        elif (self._hover_since and now - self._hover_since >= FOCUS_DWELL_S and self._drag_origin is None
              and FOCUS_ON_HOVER):
            # Typing starts at once, but only when the pointer stays: passing over the face is not asking.
            self._hover_since = 0.0
            # A pointer that merely rests on the face (you are typing elsewhere) must not pull the focus away.
            moved_lately = now - self._pointer_seen[1] < HOVER_FOCUS_MOVE_S
            if moved_lately and self.bubble.isVisible() and self.bubble.takes_input() and self.bubble.kind == "say":
                self._activate_here()
                self.bubble.focus_by_hover()

    def _reach_bubble(self, now: float):
        """The pointer moved onto the bubble: a clear sign that you want to read or use it, so it takes the focus, which
        makes its buttons light up and its field type. Resting there does not, and nor does a platform where hover
        never focuses (FOCUS_ON_HOVER)."""
        bubble = self.bubble
        if not (FOCUS_ON_HOVER and bubble.isVisible() and self.pointer_known()):
            self._bubble_reached = False
            return
        px, py = self._pointer()
        if not bubble.frameGeometry().contains(int(px), int(py)):
            self._bubble_reached = False
        elif (not self._bubble_reached and now - self._pointer_seen[1] < HOVER_FOCUS_MOVE_S
              and QApplication.activeWindow() is not bubble):
            self._bubble_reached = True
            self._activate_here()
            if bubble.takes_input():
                bubble.focus_by_hover()
            else:
                bubble.take_keys()

    def _animate(self):
        """One frame: determine targets, step the springs, draw if something changed."""
        if not self._alive:
            self._anim_timer.stop()
            return
        now = time.monotonic()
        dt, self._last_tick = now - self._last_tick, now
        interval = frame_ms(held=self._drag_origin is not None or self._coasting or self._happy_on,
                            moving=self._moving, pointer_near=self._pointer_on_head(), playing=self.motion.active)
        if interval > frame_ms(held=True, moving=False, pointer_near=False) and power.reduced():
            interval = max(interval, power.REDUCED_FRAME_MS)  # what plays by itself on battery; never a drag
        if self._anim_timer.interval() != interval:
            self._anim_timer.setInterval(interval)
        self._aim(dt * 1000)
        self._check_hover()
        self._moving = self.anim.step(dt)
        if self._moving:
            self._render()

    def _render(self):
        v = self.anim.value
        svg = face_svg(v["dx"], v["dy"], max(v["scale"], 0.05), v["converge"], self._seed, self._hue,
                       v["lift"], min(max(v["happy"], 0.0), 1.0), lean=v["lean"],
                       squash=(v["sx"], v["sy"]), muted=self._muted, avatar=self._avatar, zoom=v["zoom"],
                       roll=v["roll"], pitch=v["pitch"], yaw=v["yaw"], shift=v["shift"],
                       expression=(*self._faces, min(max(v["morph"], 0.0), 1.0)))
        self._set_pixmap(svg_pixmap(svg))

    def set_avatar(self, avatar: dict | None):
        """Grok Bot told us the bot's own avatar: draw that face from now on."""
        if avatar == self._avatar:
            return
        self._avatar = avatar
        profile = avatar_profile(self._seed, self._hue, avatar)
        self.head_top = AVATAR_SIZE / 2 - profile["top"] * CIRCLE_R
        self.head_bottom = AVATAR_SIZE / 2 + profile["bottom"] * CIRCLE_R
        self._render()

    def show_live_status(self, state: str, summary: str):
        """A relay status line: the title says what the bot is doing, the tip says why."""
        self.live_status = state
        self.live_summary = summary
        self.setToolTip(summary)
        label = {"start": "Working", "done": "Done", "stuck": "Stuck", "needs_you": "Needs you"}[state]
        self.setWindowTitle(f"{self.bot_name} · {label}")
        self._sync_pending_dot()
        self.update()

    def _aim(self, dt_ms: float):
        """Where the face wants to go: dragging, happy, looking at the mouse, or what motion plays."""
        a = self.anim
        self.motion.set_mood(self._motion_mood())
        if self._pointer_on_head():
            self.motion.wake()
        self.motion.calm = power.reduced()
        pose = self.motion.step(dt_ms / 1000)
        lift, shift = offsets(pose, CIRCLE_R)
        moved = {"shift": shift, "lift": lift, "zoom": pose["zoom"]}
        dragging = self._drag_origin is not None
        speed = math.hypot(self._dvx, self._dvy) if (dragging or self._coasting) else 0.0
        if speed:
            # Stretch along the movement and lean in its direction.
            stretch = min(speed / 1200, 0.10) * (abs(self._dvx) - abs(self._dvy)) / (speed + 1e-6)
            a.aim(sx=pose["sx"] * (1 + stretch), sy=pose["sy"] * (1 - stretch),
                  lean=max(-12.0, min(12.0, self._dvx / 70)))
        else:
            a.aim(sx=pose["sx"], sy=pose["sy"], lean=0.0)
        if dragging or self._happy_on:
            # Happy face: ^^ as soon as the mouse is on the head, half happy while dragging.
            moving = dragging and speed > 20
            look_x = max(-8.0, min(8.0, self._dvx / speed * 8)) if moving else 0.0
            look_y = max(-8.0, min(8.0, self._dvy / speed * 8)) if moving else 0.0
            a.aim(happy=0.5 if moving else 1.0, dx=look_x, dy=look_y, converge=0.0, scale=1.0,
                  pitch=0.0, yaw=0.0, roll=0.0, **moved)
            self._show_face("neutral")
            return
        # Screenshot mode: the target face follows the mouse with its eyes (big, wide-open).
        if getattr(self, "screenshot_face", None) is not None:
            px, py = self._pointer()
            target = eye_aim(px - (self.x() + AVATAR_SIZE / 2), py - (self.y() + AVATAR_SIZE / 2),
                             far=global_pointer())
            if target is not None:
                dx, dy, converge, scale = target
                a.aim(dx=dx, dy=dy, converge=converge, scale=scale,
                      pitch=0.0, yaw=0.0, roll=0.0, **moved)
                self._show_face("neutral")
                return
        a.aim(happy=0.0)
        if self.motion.playing is None and not (self._working or self.has_pending):
            px, py = self._pointer()
            vx, vy = px - (self.x() + AVATAR_SIZE / 2), py - (self.y() + AVATAR_SIZE / 2)
            if self.pinned:
                vx = vy = 0  # a pinned bubble: the face keeps looking straight at you
            target = eye_aim(vx, vy, far=global_pointer())
            if target is not None:
                dx, dy, converge, scale = target
                # Only the eyes follow a pointer from afar; the head keeps the still pose until it comes near.
                turned = (pose["pitch"], pose["yaw"], pose["roll"]) if math.hypot(vx, vy) >= GAZE_NEAR else (0.0, 0.0, 0.0)
                a.aim(dx=dx, dy=dy, converge=converge, scale=scale * (1 - pose["lids"]),
                      pitch=turned[0], yaw=turned[1], roll=turned[2], **moved)
                self._show_face(pose["face"])
                return
        a.aim(dx=0.0, dy=0.0, converge=0.0, scale=1 - pose["lids"],
              pitch=pose["pitch"], yaw=pose["yaw"], roll=pose["roll"], **moved)
        # A full turn (Idle_A's spin) ends where it started: no turning back the long way.
        for name in ("pitch", "yaw", "roll"):
            off = a.value[name] - a.target[name]
            if abs(off) > 180:
                a.value[name] -= 360 * round(off / 360)
        self._show_face(pose["face"])

    @property
    def link(self):
        """The backend this face talks to, whichever it is; None means OpenBot."""
        return self.acp or self.grok or self.hermes

    def _failed_since_asked(self, ended: str | None) -> bool:
        """Did the failed turn end after the message went out? An older failure says nothing about this one."""
        try:
            return datetime.datetime.fromisoformat(str(ended).replace("Z", "+00:00")).timestamp() >= self._asked_at - 2
        except ValueError:
            return False

    def _motion_mood(self) -> str:
        """What the face shows while it lasts: a question waits, the bot thinks, there is no route. Offline is a
        fault only: a note such as the context meter or a background job count leaves the face as it was."""
        if self.has_pending:
            return "ask"
        if self.acp and self.acp.tool_running():
            return "working"
        if self._working or self._waiting:
            return "thinking"
        if self._send_status or (self.link.trouble() if self.link else getattr(self, "_failed_note", "")):
            return "offline"
        return "idle"

    def _show_face(self, face: str):
        """Morph the eyes to one of Grok Bot's faces."""
        if face == self._faces[1]:
            return
        self._faces = (self._faces[1], face)
        self.anim.jump(morph=0.0)
        self.anim.aim(morph=1.0)

    def react(self, event: str):
        """Something happened: play its clip (botwidget.motion.EVENTS) and draw at once."""
        self.motion.event(event)
        if hasattr(self, "_anim_timer") and self._anim_timer.interval() > IDLE_MS:
            self._anim_timer.setInterval(IDLE_MS)

    def _landed(self):
        """After dragging: a small landing, and off any face it was dropped on."""
        self._make_room()
        self.anim.kick("sy", -1.2)

    def _happy_off(self):
        """Back to the normal eyes and the normal cycle."""
        self._happy_on = False

    # ── Pinning the bubble ──────────────────────────────────────

    def open_input(self):
        """Click on the face: the bubble is there and the cursor is in the field."""
        self._forget_page()
        menu = self._menu_page is not None or self.bubble.commands_held()
        if menu or not self.bubble.isVisible():
            # Clicking the face from a page of the menu, or its command list, is asking for the chat again.
            # The field shows even when the pointer is not on the bubble: that is what "back to the chat" asked for.
            self._menu_page = None
            self._arc_for_page(None)
            self._depth = 1
            self._sync_bubble(self._latest(), force=True, replace_menu=menu, show_field=menu)
            # The pointer is on the face, not on the page: nothing of the page's area is held, or the chat would stay
            # open for as long as the pointer is anywhere in that area.
            self.bubble._release_hold()
        self._claim_bubble()
        self._activate_here()
        self.bubble.focus_entry()

    def attach_to_draft(self, files: list):
        """Files in the field as attachments, with the cursor there: nothing goes out until you send."""
        self.pinned = True  # the field is there without the pointer on the bubble, and the bubble stays
        self.open_input()
        self.bubble.edit_text("", files)

    def prompt_history(self) -> list:
        """What you sent before, oldest first, for the arrow keys in the field."""
        prompts = [m["text"] for m in (self._chat or {}).get("messages") or [] if m.get("role") == "user"]
        return [text for index, text in enumerate(prompts) if text and (index == 0 or text != prompts[index - 1])]

    def _reading(self) -> bool:
        """The bubble holds an answer you are reading, not one you just asked for."""
        asking = self._asked or self._sending or bool(self._outbox.items)
        return self.bubble.kind == "say" and not asking and self.bubble.engaged()

    def _toggle_answer_view(self) -> bool:
        """Click on a thinking face: the last answer shows, with the field. Click again: the cloud is back.
        False when nothing thinks or there is no answer yet, so the click does what it always did.
        A page that is open gives way first: this click asks for the chat, and a visible page would otherwise stay."""
        leaving = self._menu_page is not None
        if self._answer_view:
            self._answer_view = False
            self._menu_page = None
            self._sync_bubble(self._latest(), force=True, show_field=leaving)
            return True
        if not self._working or self.pinned or not self._show_think() or self._has_attention():
            return False
        if not any(m.get("role") == "bot" for m in (self._chat or {}).get("messages") or []):
            return False
        self._answer_view = True
        self._menu_page = None
        self._depth = 1
        self._sync_bubble(self._latest(), force=True, show_field=leaving)
        self._claim_bubble()
        self._activate_here()
        self.bubble.focus_entry()
        return True

    def _activate_here(self):
        """Take the keyboard for the bubble, but never by activating the app while its bubble sits on another desktop:
        macOS would take you to that desktop."""
        self._keep_bubble_here()
        if self.bubble.isVisible() and desktops.shown_here(self.bubble):
            activate_app()

    def _keep_bubble_here(self):
        """A bubble that Qt calls open but that is not on the screen, because macOS took it off or it stayed on
        the desktop you left: pull it to this desktop, and when that fails take it away so that it can open here."""
        bubble = self.bubble
        if not bubble.isVisible() or desktops.shown_here(bubble):
            return
        desktops.bring_here(bubble)
        if not desktops.shown_here(bubble):
            bubble.close_bubble("other_desktop")
            self._shown_text = ""

    def _claim_bubble(self):
        """One bubble at a time: when this face shows one on your say-so, the bubbles of the others close."""
        if self.faces is not None and self.bubble.isVisible():
            self.faces.close_bubbles_except(self.agent_id)
        if self.bubble.isVisible():
            self._grok_fetch()

    def toggle_pin(self):
        if self.pinned:
            self.unpin()
        else:
            self.pin()

    def pin(self):
        """Click on the face: the speech bubble stays, with an input field."""
        self._voice_setup = False
        self.pinned = True
        self._think_held = False
        self._menu_page = None
        self._forget_page()
        self._arc_for_page(None)
        # A click looks at a local question; the next poll puts that dot back if it still waits.
        # stuck / needs_you stay lit: opening the bubble does not unstick the bot.
        self.has_pending = getattr(self, "live_status", "") in ("stuck", "needs_you")
        self._refused = False
        self.update()
        self._sync_bubble(self._latest())
        self._claim_bubble()
        self._activate_here()
        self.bubble.focus_entry()

    def _forget_page(self):
        self._page_memory = None
        self._page_memory_until = 0.0

    def _remember_page(self, page: str):
        self._page_memory = page
        self._page_memory_until = time.monotonic() + page_memory_s()

    def _drop_stale_page(self, now: float):
        if self._page_memory and now >= self._page_memory_until:
            self._forget_page()

    def collapse(self):
        """Escape, or a click outside the bubble: hide it and forget the page.

        The chat text is marked as already shown, so the next poll does not open the chat in its place.
        """
        self._forget_page()
        self._menu_page = None
        self._arc_for_page(None)
        messages = self._with_local((self._chat or {}).get("messages") or [])
        self._shown_text = block_text(self._chat_blocks(messages, greet=False))
        self.unpin()

    def unpin(self, close: bool = True):
        self.pinned = False
        self._answer_view = False
        if not close:
            return
        if self._menu_page is not None:
            # The page is gone with the bubble. A later hover opens the chat, not this page.
            self._forget_page()
            self._menu_page = None
            self._arc_for_page(None)
            messages = self._with_local((self._chat or {}).get("messages") or [])
            self._shown_text = block_text(self._chat_blocks(messages, greet=False))
        if self._hovered:
            self._hover_blocked_until = time.monotonic() + REOPEN_AFTER_S
        if self._working:
            self._sync_bubble(self._latest())
        else:
            self.bubble.close_bubble("unpin")

    def _turn_running(self) -> bool:
        """The bot is busy: it shows activity, or its link still has a turn that shows none yet. A message sent in that
        gap would be refused, so it waits in the queue."""
        return self._working or bool(self.link and self.link.active())

    def awaiting(self) -> bool:
        """A message of yours is on its way or being answered: the bubble stays until the answer is in."""
        return self._working or self._sending or bool(self._outbox.items)

    def idle(self) -> bool:
        """Nobody is dragging, typing or waiting on this face: a restart would go unnoticed."""
        return not (self.pinned or self._sending or self._working or self._coasting
                    or self._drag_origin is not None)

    def close_face(self, keep_acp: bool = False):
        """Hide this face and stop its timers. keep_acp leaves the agent running for whoever takes it over."""
        self._alive = False
        self._poll_timer.stop()
        glass.clear(self.bubble)
        self.bubble.close()
        row = getattr(self, "_thinking", None)
        if row is not None:
            row.close()
        self.close()
        if self.acp and not keep_acp:
            self.acp.close()

    # ── Polling ─────────────────────────────────────────────────

    def _cleanup_local(self):
        """Remove expired entries from the local conversation buffer."""
        now = time.monotonic()
        self._local = [item for item in self._local if item.get("until", 0) > now]

    def _latest(self) -> dict:
        """The latest chat of this bot: from Grok Bot or from the local OpenBot."""
        self._cleanup_local()
        chat = self.link.chat() if self.link else latest_chat(thread_id=self.thread_id)
        if getattr(self, "_screenshot_active", False):
            # Screenshot mode: show "Watching…" instead of the Waking line.
            chat = {**chat, "activity": "Watching…"}
        return chat

    def _poll_pending(self):
        """Check whether a question or approval is waiting and refresh the bubble.

        The timer reschedules itself: every second while the turn runs, otherwise every
        POLL_INTERVAL seconds. One timer, no second loop next to it.
        """
        if not self._alive:
            return
        self._keep_bubble_here()
        if self.grok:
            # Grok Bot is only asked while an answer is awaited or the bubble just opened: no idle timer.
            if self.grok.due() and not self.grok.is_polling:
                if self._poll_thread is None or not self._poll_thread.is_alive():
                    self._poll_thread = threading.Thread(target=self._poll_grok, daemon=True)
                    self._poll_thread.start()
            self._sync_bubble(self._latest())
            if self.grok.active():
                self._poll_timer.start(1000)
            return
        if self.hermes:
            # Hermes Bot uses --oneshot mode, no polling needed after send.
            self._sync_bubble(self._latest())
            return
        if self.acp:
            # The agent pushes its updates, so there is nothing to poll: draw what came in, and keep
            # the timer alive only while a turn runs.
            changed = self._set_attention(self.acp.attention())
            self._sync_pending_dot()
            if self.acp.jobs_finished != self._jobs_seen:
                self._jobs_seen = self.acp.jobs_finished
                self.react("job_done")
            chat = self._latest()
            self._sync_bubble(chat, force=changed)
            if self.acp.active():
                self._poll_timer.start(1000)
            elif chat.get("activity") or self._asked or self._answer_pending:
                # chat() was copied while the turn was still in it. One more look shows the answer.
                self._poll_timer.start(40)
            return
        try:
            data = api_get(f"/v1/agents/{self.agent_id}/pending")
        except Exception:
            data = None
        changed = False
        if isinstance(data, dict):
            changed = self._set_attention(data)
            self._sync_pending_dot()
        self._sync_bubble(self._latest(), force=changed)
        self._poll_timer.start((WORK_POLL_INTERVAL if self._working else POLL_INTERVAL) * 1000)

    def _poll_grok(self):
        """Ask Grok Bot for new answers, in a thread so the face keeps moving."""
        self.grok.poll()
        if self._alive:
            self.grok_polled.emit()

    def warn(self, note: str):
        """A line under the conversation for a few seconds."""
        self._refresh_note, self._refresh_note_until = note, time.monotonic() + REFRESH_NOTE_S
        self._sync_bubble(self._latest(), force=True)

    def clear_warn(self):
        """Drop any warning line at once, so a fresh attempt does not inherit the last one's."""
        if not self._refresh_note:
            return
        self._refresh_note, self._refresh_note_until = "", 0.0
        self._sync_bubble(self._latest(), force=True)

    def _on_grok_polled(self):
        if self._alive:
            self._sync_bubble(self._latest())
            if self.grok.active() and not self._poll_timer.isActive():
                self._poll_timer.start(1000)

    def _grok_fetch(self):
        """The bubble opened: look once for what came in."""
        if self.grok and self._alive:
            self.grok.request_fetch()
            if not self._poll_timer.isActive():
                self._poll_timer.start(0)
        if (self.hermes or self.acp) and self._alive:
            self._poll_timer.start(0)

    def _attention_command(self, kind: str, rest: str):
        if kind == "approve" and self.acp:
            request_id, _, decision = rest.rpartition("/")
            choice = {"accept": True, "always": "allow_always"}.get(decision, False)
            self.acp.decide(request_id, choice)
            if choice:
                self.react("approved")
            self._attention = {"prompts": [], "approvals": [], "browserTakeovers": []}
            self._sync_bubble(self._latest(), force=True)
            return
        self._attention_command_builtin(kind, rest)

    def _waiting_note(self, error: str = "") -> str:
        """Why a message is waiting: the switch in OpenBot is off, or the link dropped."""
        if self.link:
            return self.link.note()
        if error == AUTOMATION_OFF or not automation_ready():
            return AUTOMATION_NOTE.format(name=self.bot_name)
        return RETRY_NOTE

    def _with_local(self, messages: list) -> list:
        """The conversation from the store plus whatever was just sent here or went wrong."""
        now = time.monotonic()
        stored = {m["text"] for m in messages if m.get("role") == "user"}
        self._local = [m for m in self._local
                       if m["until"] > now and not (m["role"] == "user" and m["text"] in stored)]
        # What was just typed shows at once, before OpenBot has confirmed it.
        waiting = [{"role": "user", "text": item["text"]} for item in self._outbox.items]
        waiting += [{"role": "user", "text": attachments.label_with(item["text"], item["files"]), "queued": item["id"]}
                    for item in self._queue]
        return messages + [{"role": m["role"], "text": m["text"]} for m in self._local] + waiting

    def welcome(self):
        """A short explanation on first start: starting at login can be turned off in Settings."""
        text = (f"Hi, I'm {self.bot_name}. I'll start whenever you log in. "
                "You can switch that off in Settings: right-click me.")
        self.say_briefly(text, WELCOME_S)

    def say_briefly(self, text: str, seconds: float, role: str = "bot"):
        """Words in place of whatever the bubble shows, gone again after this long or when an answer comes."""
        self.unpin()
        self._welcome_until = time.monotonic() + seconds  # a poll must not lay the chat over it
        self._shown_text = text
        self.bubble.show_blocks(conversation_blocks([{"role": role, "text": text}], self.bot_name), "say")
        QTimer.singleShot(int(seconds * 1000), lambda: self._unsay(text))

    def _unsay(self, text: str):
        if self._shown_text == text and self._menu_page is None and not self.pinned:
            self.bubble.close_bubble("unpin")

    def _hint_blocks(self) -> list:
        text = ("Hey! I'm a face without a bot yet. Type **/bots** and choose **New bot** to add one of your own, "
                "or install **OpenBot** or **Grok Bot** and I'll come alive.")
        return conversation_blocks([{"role": "bot", "text": text}], self.bot_name)

    def _menu_page_holds(self, stored: list, redraw: bool) -> bool:
        """A menu page is up or was just closed: True when the conversation must not be drawn over it now."""
        if self.bubble.isVisible():
            return True  # a page of the menu is open: the conversation waits
        reason = getattr(self.bubble, "_closed_because", "")
        if reason == "left":
            self._remember_page(self._menu_page)
        else:
            self._forget_page()
        self._menu_page = None
        self._arc_for_page(None)
        if self._page_memory or reason in ("unpin", "focus_elsewhere", "click_away") or not redraw:
            # A hover-leave keeps the page. Escape and a click outside stay collapsed until the next hover.
            if not self._page_memory:
                self._shown_text = block_text(self._chat_blocks(self._with_local(stored), greet=False))
            return True
        return False

    def _show_thinking_cloud(self, chat: dict, force: bool):
        """The thought, what waits for you and what is queued, over the field."""
        blocks = self._voice_setup_blocks() or [role_panel("bot")] + (
            thought_blocks(chat.get("activity") or "")
            or thought_blocks("Waking..." if chat.get("waking") else "Thinking..."))
        blocks += self._attention_blocks()
        blocks += self._relay_status_blocks()
        if self._send_status:
            blocks.append(status_block(self._send_status))
        elif self.link and self.link.note():
            blocks.append(status_block(self.link.note()))
        if self._queue:
            blocks.append(status_block("Queued, click one to edit it"))
            for item in self._queue:
                blocks += conversation_blocks(
                    [{"role": "user", "text": attachments.label_with(item["text"], item["files"]),
                      "queued": item["id"]}], self.bot_name, limit=1, max_chars=10 ** 9)
                blocks.append(control_block("button", "▶ Send now", f"send_now/{item['id']}", dark=True))
        if not self._has_attention():  # the bot does not think while it waits for you
            blocks += [role_panel("bot"), plain_block("busy")]
        text = block_text(blocks) + "|field" + ("|busy" if any(block.get("kind") == "busy" for block in blocks) else "")
        if force or text != self._shown_text or self.bubble.kind != "think":
            self._shown_text = text
            self.bubble.show_blocks(blocks, "think", input=True)

    def _sync_bubble(self, chat: dict, force: bool = False, replace_menu: bool = False, show_field: bool = False):
        """Cloud during a running turn, the conversation as long as the bubble is pinned or fresh."""
        # A turn the face did not start (remote ask, a finished job) shows no activity until the model's first word.
        self._working = bool(chat.get("activity")) or self._has_attention() or bool(chat.get("turn"))
        sync = getattr(self.faces, "sync_double_escape", None)
        if sync is not None:
            sync()  # the global Escape tap follows any running turn, on or off
        self._waiting = bool(chat.get("waiting"))
        self._tool = chat.get("tool") or ""
        self._waking = bool(chat.get("waking"))
        # OpenBot: the last turn failed (a spent provider, say). The face shows it like Grok Bot offline.
        self._failed_note = chat.get("failed") or ""
        if self._asked and self._failed_note and not self._working and self._failed_since_asked(chat.get("failed_at")):
            # The turn for the message that went out ended in failure: no answer is coming, so no more thinking.
            self._asked = False
            self.bubble._voice_sent = False
            self.bubble._voice_seen_working = False
            self.react("error")
        if chat.get("resend") and not self._working and chat["resend"] != getattr(self, "_resend_shown", ""):
            # A parse failure kept the message: put it back in the field to resend without retyping.
            # Mark it shown only when it actually went in: a draft already typed must not eat the resend.
            if not self.bubble._entry.text():
                self._resend_shown = chat["resend"]
                self.bubble.type_text(chat["resend"])
        self._place_thinking()
        if getattr(self, "_screenshot_active", False):
            # The screen is dark and the pointer is on the overlay: a bubble would only stay behind, empty.
            self.bubble.close_bubble("screenshot")
            return
        if not (self._working or self._waiting) or self._has_attention():
            self._answer_view = False  # a question outranks the answer view
        self.bubble.set_queueing(self._working, len(self._queue), answering=self._open_question() is not None,
                                 locked=bool(getattr(self.acp, "self_editing", False)))
        self._next_queued()
        stored = chat.get("messages") or []
        bots = [msg["text"] for msg in stored if msg.get("role") == "bot" and msg.get("text")]
        last = bots[-1] if bots else ""
        if self._last_bot is None:
            self._last_bot = last  # conversation that was already there: no beep
        elif last and last != self._last_bot:
            self._last_bot = last
            self._answer_pending = True
        if len(bots) > getattr(self, "_bot_count", 0):
            self._bot_count = len(bots)
            if getattr(self.bubble, "_voice_sent", False):
                # A new bot message: the voice-sent message has its response, the field opens again.
                self.bubble._voice_sent = False
                self.bubble._voice_seen_working = False
                if self.bubble._entry.isReadOnly() and not self.bubble._transcribing and self.bubble._recording is None:
                    self.bubble._entry.setReadOnly(False)
        visible = self._with_local(stored)
        # A reply must still open the bubble when this is the first time the conversation is drawn.
        show_now = False
        if (self._answer_pending and not self._turn_running() and visible
                and visible[-1].get("role") == "bot"):
            # The reply is in. A pause while the question is still the latest line is not the end:
            # the cloud would otherwise flip to the chat and back.
            show_now = True
            self._answer_pending = False
            self.react("reply" if self._asked else "new_message")
            self._asked = False
            play_sound()
        if self._drag_origin is not None or time.monotonic() < self._welcome_until and not show_now:
            return
        self._drop_stale_page(time.monotonic())
        if self._page_memory and not self.bubble.isVisible():
            return  # the next hover opens this page; a poll must not lay the chat over it
        if self._menu_page is not None and self._menu_page_holds(stored, force or show_now):
            return
        if self.bubble.commands_held() and self.bubble.isVisible() and not replace_menu:
            return  # the right-click menu is open: a busy bot's thinking cloud must not replace it
        # Only the placeholder bot has no bot behind it, and only the first time is it told so: a bot that has
        # a backend of its own (the harness, say) works without either.
        if not self.link and not (openbot_installed() or gbot_installed()) and not (
                widget_config().get("unlinked_hint_shown") is True and not self._hint_shown):
            if self.pinned or force or not self._hint_shown:
                self._hint_shown = True
                save_widget_config(unlinked_hint_shown=True)
                self.bubble.show_blocks(self._hint_blocks(), "hint",
                                        links=[("Get OpenBot", OPENBOT_URL), ("Get Grok Bot", GROKBOT_URL)])
            return
        messages = self._with_local(stored)
        self._chat, self._messages = chat, messages
        newest = (len(messages), messages[-1]["text"] if messages else "")
        if newest != self._conversation:
            # Something new came in: the latest message alone again, the older ones a scroll away.
            self._conversation = newest
            self._depth = 1
        # A bubble you are reading or scrolling is not swapped for the cloud by a new thought.
        reading = not force and self._reading()
        # An answer being written shows as the chat, word by word, unless you put the bubble away meanwhile.
        live = bool(chat.get("live")) and not reading
        if not chat.get("live"):
            self._live_shown = False
        elif self._live_shown and not self.bubble.isVisible() and getattr(self.bubble, "_closed_because", "") in (
                "unpin", "focus_elsewhere", "click_away"):
            live = False
        pending = self._show_think() and not self._answer_view and not reading and not live
        # Clear _asked so the conversation can appear even when the bot's answer
        # has the same text as the last one (so _answer_pending never fires).
        if self._asked and self.link and self.link.stopped:
            self._asked = False
            pending = False
            if self.acp:
                show_now = True  # the failure is the reply; the first look must not treat it as old news
        spoken = bool(stored) and stored[-1].get("role") == "bot" and bool((stored[-1].get("text") or "").strip())
        if self.acp and self._asked and not chat.get("live") and not self._sending and not self._outbox.items and not self._queue and (
                spoken or (not self.acp.active() and not self._working)):
            # Words are already in, or the turn ended before this look. The busy cloud must not hide them.
            show_now = True
            self._asked = False
            pending = False
        if pending and not self.pinned and not show_now and not replace_menu:
            # Hover shows the thought and the field. Without it there is no cloud, only "Thinking" under the face: a
            # muted face never shows the thought, until it is clicked again.
            # A question or approval is the cloud's business, with or without the pointer: it closes by itself after
            # the reading time, like an answer does.
            expanded = (self._think_expanded() and not self._muted) or self._has_attention()
            self._think_on_bot = expanded
            if not expanded:
                # What you sent leaves with it: the field and your text go, "Thinking" shows under the face.
                self._shown_text = ""
                if self._menu_page is None:
                    self.bubble.close_bubble("sent")  # at once, also with the pointer on it: it is the user's own send
                self._place_thinking()
                return
            self._show_thinking_cloud(chat, force)
            return
        if self._asked and self.link and self.link.stopped:
            self._asked = False
        # Do not clear _asked here: keep the busy cloud showing until an answer arrives or _answer_pending clears it.
        if (self._working or self._sending or self._outbox.items or self._asked) and not (self.pinned or self._answer_view or reading or show_now or live):
            # The cloud closed itself. The chat stays away until this turn is over.
            return
        blocks = self._chat_blocks(messages, greet=force or self.pinned)
        text = block_text(blocks)
        busy = any(block.get("kind") == "busy" for block in blocks)
        shown_key = text + ("|busy" if busy else "")
        older, self._loading_older = self._loading_older, False
        first, self._seeded = not self._seeded, True
        self._live_shown = self._live_shown or live
        if first and not force and not self.pinned and not show_now and not live:
            # The conversation as it was when the widget started is old news: only what comes after opens the bubble.
            self._shown_text = text
            self._prepare_bubble(blocks)
            return
        # show_field: back from a page. The field stays even when the pointer is somewhere else.
        hover_field = not show_field
        if self.pinned:
            self._shown_text = shown_key
            if not self.bubble.shows("say", text, True, busy):
                self.bubble.show_blocks(blocks, "say", input=True, older=older, hover_field=hover_field)
        elif blocks and (force or show_now or shown_key != self._shown_text):
            # A reply opens even when those words were already laid out for a later hover.
            self._shown_text = shown_key
            self.bubble.show_blocks(blocks, "say", input=True, older=older, hover_field=hover_field)
        elif not blocks and self.bubble.kind and not self.bubble.commands_held():
            # The conversation is gone (a new chat): the bubble goes too, unless the pointer is engaged with it.
            self.bubble.close_bubble("empty")
        else:
            self._prepare_bubble(blocks)

    def _prepare_bubble(self, blocks: list):
        """The bubble that pointing at the face opens next, laid out while nobody waits for it, so opening it is
        instant. Later, in an idle moment: this runs in the middle of a poll."""
        if blocks and not self.bubble.kind:
            QTimer.singleShot(0, lambda: self.bubble.prepare(blocks, "say", True))

    def open_feedback(self):
        """Open a prefilled GitHub issue in the browser. The user logs in there.

        The bubble says what happens and then how it went, and goes by itself: never an empty bubble.
        """
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from botwidget.startup import install_kind
        self._menu_page = None
        self._arc_for_page(None)
        self.pinned = False
        self.bubble.show_blocks([status_block("Opening a GitHub issue in your browser…")], "say")
        url = menu_pages.feedback_issue_url(__version__, platform.system(), install_kind())
        opened = QDesktopServices.openUrl(QUrl(url))
        note = ("Opened in your browser: describe what happened there." if opened
                else "Could not open the browser. The issue page is github.com/Menziess/bot-widget/issues.")
        self.bubble.show_blocks([status_block(note)], "say")
        self.bubble.shown_by_pointer()

    def reset(self):
        """Forget this bot's conversation and set it going again: a stuck pin, thought or hover pause is cleared,
        an agent of its own starts a fresh session, and the others are asked again."""
        self.pinned = False
        self._think_quiet = False
        self._think_held = False
        self._hover_blocked_until = 0.0
        self._hover_retry = 0.0
        self._queue.clear()
        self._queue_restored = False
        self._persist_queue()
        self._depth = 1
        self.react("reset")
        if self.acp:
            self.acp.reset()
        if self.grok:
            self.grok.request_fetch()
        self._poll_timer.start(0)

    def open_commands(self):
        """The list of commands on its own, exactly what a first right-click shows.
        Not the conversation: that is what hovering the face is for."""
        self.open_command_menu()

    def open_command_menu(self):
        """Right-click, or back from a page: the command list in the bubble. Asked for on purpose, so the other
        bubbles close and it never gives way to one of them."""
        if getattr(self, "_screenshot_active", False):
            self._leave_screenshot_mode()
        self.bubble.heal()
        self._menu_page = None
        self._forget_page()
        self.pinned = False
        if self.faces is not None:
            self.faces.close_bubbles_except(self.agent_id)
        self.bubble.show_command_menu()
        self.bubble.take_keys()
        # Hidden bots belong to /bots. A right-click, or leaving that page for this list, drops them.
        self._arc_for_page(None)

    def _arc_for_page(self, page: str | None):
        """Hidden bots sit on the arc only while /bots is open, and leave when that page does."""
        faces = self.faces
        if faces is None:
            return
        if page == "bots" and hasattr(faces, "hold_arc"):
            faces.hold_arc()
        elif hasattr(faces, "release_bots_arc"):
            faces.release_bots_arc()

    def show_page_again(self):
        """Draw the open page once more, with what was typed in it kept."""
        if self._menu_page is not None and self.bubble.isVisible():
            self.faces._take(self.bubble.control_values(), self._menu_page)
            self.open_menu(self._menu_page)

    def open_menu(self, page: str = "settings"):
        """A page of the menu in the bubble: /settings, /bots or /connections typed or picked."""
        if self.faces is None:
            return
        again = page == self._menu_page and self.bubble.isVisible()
        if not again:
            # Sure? and Done stay only while this page is still open.
            self.faces._armed = ""
            self.faces._reset_done = ""
        self._menu_page = page
        # A page goes away by itself like any bubble. Escape collapses it.
        self.pinned = False
        # The others close first: a tall page would otherwise give way to a bubble it is about to replace.
        self.faces.close_bubbles_except(self.agent_id)
        self.bubble.show_blocks(menu_pages.page_blocks(page, self.faces.menu_state()), "say", keep_scroll=again)
        # A failed save stays on this page. The reason sits by the button, so bring that end into view.
        if getattr(self.faces, "_bot_error", "") and (page == "bot" or page.startswith("bot/")):
            bar = self.bubble._scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
        self._claim_bubble()
        self._activate_here()
        # show() maps on the next turn. setFocus before that is dropped, and the hover that
        # restored the page never activates the window, so Escape stays in the other app.
        self.bubble.take_keys()
        QTimer.singleShot(0, self.bubble.take_keys)
        self._arc_for_page(page)

    def _menu_command(self, command: str):
        kind, _, rest = command.partition("/")
        if kind == "send_now":
            self._send_now_queued(rest)
            return
        if kind in ("answer", "approve"):
            self._attention_command(kind, rest)
            return
        if kind == "voice":
            self._voice_setup = False
            if rest in speech.MODELS:
                self.on_user_message(speech.setup_request(rest))
            else:
                self._sync_bubble(self._latest(), force=True)
            return
        if self.faces is None or self._menu_page is None:
            return
        if command == "page/commands":
            self.open_commands()
            return
        if command == "page/chat":
            # Same as a click on the face while a page is open: the chat, in this bubble.
            self.open_input()
            return
        page = self.faces.menu_command(command, self._menu_page, self.bubble.control_values())
        if page is not None:
            self.open_menu(page)

    def show_older(self):
        """Scrolled up past the top: one message more, which slides in."""
        if self.bubble.kind != "say" or self._depth >= len(self._messages):
            return
        self._depth += 1
        self._loading_older = True
        self._sync_bubble(self._chat, force=True)

    def _chat_blocks(self, messages: list, greet: bool) -> list:
        """The conversation, then the busy marker while a message is on its way, then why it is not going out."""
        setup = self._voice_setup_blocks()
        if setup and not self._has_attention():  # a question of the bot itself comes first
            return setup
        shown = messages[-self._depth:]
        blocks = conversation_blocks(shown, self.bot_name, limit=len(shown), max_chars=10 ** 9, send_now=True)
        if blocks and len(messages) > len(shown):
            blocks[:0] = [role_panel("more"), plain_block("more")]
        if not blocks and greet:
            blocks = conversation_blocks([{"role": "bot", "text": f"Hi, I'm {self.bot_name}. Ask me anything."}],
                                         self.bot_name)
        if not blocks:
            # A Grok face says why it stopped even with nothing in the chat yet.
            note = self.link.note() if self.link else ""
            blocks = [status_block(note)] if note else []
            return blocks + self._relay_status_blocks()
        if self._working or (self._outbox.items and not self._send_status):
            blocks += [role_panel("bot"), plain_block("busy")]
        blocks += self._attention_blocks()
        # Learn at once that sending is not possible yet.
        if self.link:
            status = self._send_status or self.link.note()
        else:
            status = (self._send_status or ("" if automation_ready() else self._waiting_note())
                      or getattr(self, "_failed_note", ""))
        if not status and self._refresh_note and time.monotonic() < self._refresh_note_until:
            status = self._refresh_note
        if status:
            blocks.append(status_block(status))
        blocks += self._relay_status_blocks()
        return blocks

    # ── Sending messages ────────────────────────────────────────

    def on_user_message(self, text: str, files: list = ()):
        """Send a message from the bubble; it only counts as sent once the POST succeeded."""
        files = list(files)
        page = None if files else menu_pages.SLASH.get(text.strip().lower())
        if page:
            self.open_menu(page)
            return
        if not files and text.strip().lower() == "/screenshot":
            self.start_screenshot()
            return
        if not files and text.strip().lower() == "/feedback":
            self.open_feedback()
            return
        stripped = text.strip()
        if not files and (stripped.lower() == "/tasks" or stripped.lower().startswith("/tasks ")):
            self._answer_tasks(stripped)
            return
        if not files and text.strip().lower() == "/pin":
            # Toggle pin: pinned keeps the bubble open, unpinned lets it close naturally.
            self.toggle_pin()
            return
        if not files and text.strip().lower() == "/pause":
            # Stop the running turn (the stop square, Escape and a remote interrupt do the same), never queued as text.
            self._stop_turn()
            self.bubble.show_blocks([status_block("Paused")], "say")
            return
        self._think_quiet = False
        self._local = [m for m in self._local if not m.get("demo")]
        open_question = None if files else self._open_question()
        if open_question:
            self._give_answer(*open_question, [text])
            return
        asking = bool(self.acp and self._attention.get("approvals"))
        if asking:
            self.acp.interrupt()
        if not files and text.strip().lower() == "/demo":
            self._start_demo()
            return
        stopped, self._stopped = self._stopped, False
        self._queue_restored = False  # the user acted: a restored queue may drain again
        if self._turn_running():
            self._queue.insert(0 if asking or stopped else len(self._queue),
                               {"text": text, "files": files, "id": uuid.uuid4().hex[:8]})
            self._persist_queue()
            self._sync_bubble(self._latest(), force=True, replace_menu=self.bubble.commands_held())
            self._poll_timer.start(300)
            return
        if self.link:
            # A new message is a fresh attempt: the link that stopped tries again.
            self.link.resume()
        self.pinned = False
        # Not for a message that waits in the queue: the cloud is open for that and shows the queue.
        self._think_held = True
        # Mark asked synchronously so the Thinking indicator shows right away,
        # before the network call finishes and _on_message_done sets it again.
        self._asked = True
        self._resend_shown = ""
        text = attachments.message_with(text, files)
        day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        cid = hashlib.sha256(f"{self.agent_id}\n{text}\n{day}".encode()).hexdigest()[:32]
        self._outbox.add(text, cid)
        self._pump_outbox()
        # The right-click list is all that is open when a skill row was picked: the cloud takes its place.
        self._sync_bubble(self._latest(), replace_menu=self.bubble.commands_held())
        self._poll_timer.start(300)

    def _answer_tasks(self, text: str) -> None:
        """/tasks stays in the bubble. It is not a turn, and a person cannot add a task from here."""
        from botwidget.tasks_cmd import tasks_command
        from harness.agent.store import agent_dir
        from harness.agent.tasks import TaskStore

        folder = self.acp.agent_dir() if self.acp is not None else agent_dir(self.bot_name)
        reply = tasks_command(text, TaskStore(folder), actor="user")
        if reply is None:
            return
        until = time.monotonic() + 120
        self._local.append({"role": "user", "text": text, "until": until})
        self._local.append({"role": "bot", "text": reply, "until": until})
        self._sync_bubble(self._latest(), force=True)

    def _start_demo(self):
        """The chat demo. Hidden unless this process was started with --dev."""
        from botwidget.demo_chat import begin, dev_running
        from botwidget.markdown import status_block
        if not dev_running():
            self.bubble.show_blocks([status_block("/demo only runs with --dev")], "say")
            return
        begin(self)

    def _persist_queue(self):
        """Save the queue as it stands, so a restart restores it; an empty queue clears the saved entry."""
        set_queued_messages(self.agent_id, self._queue)

    def _next_queued(self):
        """The turn is over: the oldest queued message goes out, and the next waits for that turn to finish."""
        if self._queue_restored:
            return  # restored on startup: stay queued until the user sends or plays one
        if self._stopped:
            return
        if self._turn_running():
            self._queue_hold = False
        elif self._queue_hold and time.monotonic() > self._queue_hold_until:
            self._queue_hold = False
        if self._turn_running() or self._queue_hold or not self._queue or self._sending or self._outbox.items:
            return
        item = self._queue.pop(0)
        self._persist_queue()
        self._queue_hold, self._queue_hold_until = True, time.monotonic() + QUEUE_HOLD_S
        self.on_user_message(item["text"], files=item["files"])

    def _send_now_queued(self, queued_id: str):
        """Play on a queued message: it goes out at once, into the running turn.

        An ACP turn takes it as steering at its next model step; every other backend takes it
        through the outbox, which sends at once instead of waiting for the turn to end. The queue
        item leaves only once delivery succeeds, so a failed steer stays queued, not lost.
        """
        item = next((i for i in self._queue if i["id"] == queued_id), None)
        if item is None or queued_id in self._send_now_pending:
            return
        text = attachments.message_with(item["text"], item["files"])
        if self.acp is not None:
            self._send_now_pending.add(queued_id)
            threading.Thread(target=self._steer_queued, daemon=True,
                             args=(queued_id, text)).start()
            return
        self._queue.remove(item)
        self._queue_restored = False
        self._persist_queue()
        day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        cid = hashlib.sha256(f"{self.agent_id}\n{text}\n{day}".encode()).hexdigest()[:32]
        self._outbox.add(text, cid)
        self._pump_outbox()
        self._sync_bubble(self._chat or self._latest(), force=True)

    def _steer_queued(self, queued_id: str, text: str):
        """Deliver one queued message as steering from a worker thread; report back on the UI thread."""
        try:
            result = self.acp.steer(text)
        except Exception as error:
            result = (False, f"{type(error).__name__}: {error}")
        ok, error = result if isinstance(result, tuple) else (bool(result), "")
        if self._alive:
            self.send_now_done.emit(queued_id, ok, error)

    def _on_send_now_done(self, queued_id: str, ok: bool, error: str):
        self._send_now_pending.discard(queued_id)
        if ok:
            item = next((i for i in self._queue if i["id"] == queued_id), None)
            if item is not None:
                self._queue.remove(item)
                self._queue_restored = False
                self._persist_queue()
            self._send_status = ""
        else:
            self._send_status = (f"Send now did not go through: {error or 'the agent did not take it'}. "
                                 "It stays queued.")
        self._sync_bubble(self._chat or self._latest(), force=True)

    def _edit_queued(self, queued_id: str):
        """Click on a queued message: it leaves the queue and is back in the field to change."""
        item = next((i for i in self._queue if i["id"] == queued_id), None)
        if item is None:
            return
        self._queue.remove(item)
        self._persist_queue()
        self._sync_bubble(self._chat or self._latest(), force=True)
        self.bubble.edit_text(item["text"], item["files"])
        self._activate_here()
        self.bubble.focus_entry()

    # ── Mute ────────────────────────────────────────────────────

    def toggle_muted(self):
        """Shift+click on a face, thinking or not: its thinking goes quiet, with a cross for a mouth,
        and stays quiet until you do it again, also after a restart."""
        self._muted = not self._muted
        set_muted(self.agent_id, self._muted)
        self._render()
        self._sync_bubble(self._chat or self._latest(), force=True)

    # ── Questions and approvals ─────────────────────────────────

    def _has_attention(self) -> bool:
        return bool(self._attention.get("prompts") or self._attention.get("approvals")
                    or self._attention.get("browserTakeovers"))

    def _sync_pending_dot(self):
        """Top-right notification dot.

        On when a local prompt, approval, or browser takeover is waiting, or when
        relay live_status is stuck or needs_you. start and done leave the dot to
        the local signal only. The orange bottom dot is unsent(), a failed send.
        """
        live = getattr(self, "live_status", "")
        self.has_pending = self._has_attention() or live in ("stuck", "needs_you")

    def _relay_status_blocks(self) -> list:
        """The relay summary in the bubble when the bot is stuck or needs you. No permission buttons."""
        if getattr(self, "live_status", "") in ("stuck", "needs_you") and getattr(self, "live_summary", ""):
            return [status_block(self.live_summary)]
        return []

    def command_rows(self) -> tuple:
        """Built-in slash commands, then this bot's ACP available commands when it has any."""
        link = self.acp
        extra = ()
        if link is not None and hasattr(type(link), "available_commands"):
            extra = link.available_commands() or ()
        from botwidget.demo_chat import dev_running
        return menu_pages.commands(extra, dev=dev_running())

    def _set_attention(self, data: dict) -> bool:
        """Remember what waits for you; True when that is something else than before."""
        known = {item.get("requestId") for kind in ("prompts", "approvals", "browserTakeovers")
                 for item in data.get(kind) or []}
        changed = known != {item.get("requestId") for kind in ("prompts", "approvals", "browserTakeovers")
                            for item in self._attention.get(kind) or []}
        if known - {item.get("requestId") for kind in ("prompts", "approvals", "browserTakeovers")
                    for item in self._attention.get(kind) or []}:
            self._think_quiet = False  # something new waits for you: the cloud that closed itself opens again
            play_sound()
        self._attention = data
        self._answers = {rid: answers for rid, answers in self._answers.items() if rid in known}
        self._answering &= known
        if changed:
            self._attention_note = ""
        return changed

    def _answerable(self) -> list:
        """Questions this bubble can answer; the ones with a secret need OpenBot itself."""
        return [prompt for prompt in self._attention.get("prompts") or []
                if prompt.get("questions") and not prompt.get("requiresOpenBot")
                and prompt["requestId"] not in self._answering]

    def _open_question(self) -> tuple | None:
        """The first question nobody answered yet, as (request id, question id)."""
        for prompt in self._answerable():
            done = self._answers.get(prompt["requestId"], {})
            ids = {question["id"] for question in prompt["questions"]}
            for question in prompt["questions"]:
                if not self._settled(question["id"], done):
                    # Typed text is the free-text twin of a question with options.
                    return prompt["requestId"], question["id"] if question["id"] + CUSTOM_SUFFIX not in ids \
                        else question["id"] + CUSTOM_SUFFIX
        return None

    @staticmethod
    def _settled(question_id: str, answers: dict) -> bool:
        """OpenBot asks "Qx" with options and "Qx_custom" for your own words; either one answers both."""
        twin = question_id.removesuffix(CUSTOM_SUFFIX) if question_id.endswith(CUSTOM_SUFFIX) \
            else question_id + CUSTOM_SUFFIX
        return question_id in answers or twin in answers

    def toggle_voice(self):
        """The voice hotkey: open the bubble, then toggle recording on it.

        Opens the bubble first, because the mic only exists while it is pinned. A
        second press stops the recording instead of starting another.
        """
        if not self.pinned:
            self.pin()
        self.bubble.toggle_voice()

    def offer_voice_setup(self):
        """The mic was pressed with something missing: the bot asks whether to install it."""
        self.pin()
        self._voice_setup = True
        self._sync_bubble(self._latest(), force=True)

    def _voice_setup_blocks(self) -> list:
        """The question stands alone in the bubble, for as long as the press that asked it keeps it pinned."""
        needs = speech.missing() if self.pinned and getattr(self, "_voice_setup", False) else []
        if not needs:
            return []
        text = f"To hear you I still need {', '.join(needs)}."
        if not self.acp:
            return [role_panel("bot"), *md_blocks(f"{text} See Voice input in the README.")]
        return [role_panel("bot"), *md_blocks(f"{text} Shall I set it up? You approve each command."),
                control_block("button", "Yes, fast (142 MB)", "voice/base"),
                control_block("button", "Yes, more accurate (466 MB)", "voice/small"),
                control_block("button", "Not now", "voice/no")]

    def _attention_blocks(self) -> list:
        """What the bot waits for: its questions with a button per option, and approvals to accept or decline."""
        blocks = []
        for prompt in self._attention.get("prompts") or []:
            if prompt["requestId"] in self._answering:
                continue
            if prompt.get("requiresOpenBot") or not prompt.get("questions"):
                blocks += [role_panel("bot"), status_block("A question for you: open OpenBot to answer it.")]
                continue
            chosen = self._answers.get(prompt["requestId"], {})
            for question in prompt["questions"]:
                blocks.append(role_panel("bot"))
                if question.get("header"):
                    blocks.append(text_block(BUBBLE_FONT, 0, "", False, [(question["header"], "b")]))
                blocks += md_blocks(question.get("question") or "")
                for index, option in enumerate(question.get("options") or []):
                    mark = "✓ " if option["label"] in chosen.get(question["id"], []) else ""
                    blocks.append(control_block(
                        "button", mark + option["label"], f"answer/{prompt['requestId']}/{question['id']}/{index}"))
                if not question.get("options"):
                    blocks.append(status_block("Type your answer below."))
        for approval in self._attention.get("approvals") or []:
            if approval["requestId"] in self._answering:
                continue
            title = {"command": "Run a command?", "file-change": "Change files?",
                     "permissions": "Give permissions?"}.get(approval.get("kind"), "Allow this?")
            blocks += [role_panel("bot"), text_block(BUBBLE_FONT, 0, "", False, [(title, "b")])]
            for field in ("reason", "grantRoot", "cwd"):
                if approval.get(field):
                    blocks.append(status_block(approval[field]))
            if approval.get("command"):
                blocks.append(code_block([approval["command"]]))
            answers = [("Accept", "accept")] + ([(approval["always"], "always")] if approval.get("always") else []) \
                + [("Decline", "decline")]
            blocks.append(actions_block([(label, f"approve/{approval['requestId']}/{answer}")
                                         for label, answer in answers]))
        if self._attention.get("browserTakeovers"):
            blocks += [role_panel("bot"), status_block("The browser needs you: open OpenBot to take over.")]
        if self._attention_note:
            blocks.append(status_block(self._attention_note))
        return blocks

    def _attention_command_builtin(self, kind: str, rest: str):
        if kind == "approve":
            request_id, _, decision = rest.rpartition("/")
            if any(a["requestId"] == request_id for a in self._attention.get("approvals") or []):
                self._send_attention(request_id, f"approvals/{request_id}/respond", {"decision": decision})
            return
        head, _, index = rest.rpartition("/")
        request_id, _, question_id = head.partition("/")
        prompt = next((p for p in self._answerable() if p["requestId"] == request_id), None)
        question = next((q for q in prompt["questions"] if q["id"] == question_id), None) if prompt else None
        options = (question or {}).get("options") or []
        if index.isdigit() and int(index) < len(options):
            self._give_answer(request_id, question_id, [options[int(index)]["label"]])

    def _give_answer(self, request_id: str, question_id: str, values: list):
        """One question answered; with all of them answered the answer goes to OpenBot."""
        prompt = next((p for p in self._answerable() if p["requestId"] == request_id), None)
        if prompt is None:
            return
        answers = self._answers.setdefault(request_id, {})
        answers[question_id] = values
        if all(self._settled(question["id"], answers) for question in prompt["questions"]):
            self._send_attention(request_id, f"prompts/{request_id}/answer", {"answers": answers})
        else:
            self._sync_bubble(self._chat, force=True)

    def _send_attention(self, request_id: str, route: str, body: dict):
        self._answering.add(request_id)
        self._sync_bubble(self._chat, force=True)
        threading.Thread(target=self._post_attention, daemon=True,
                         args=(f"/v1/agents/{self.agent_id}/{route}", body)).start()

    def _post_attention(self, path: str, body: dict):
        try:
            result = api_post(path, body)
            if self._alive:
                self.attention_done.emit(result.ok, "" if result.ok else result.error)
        except Exception:
            if self._alive:
                self.attention_done.emit(False, "the request failed")

    def _on_attention_done(self, ok: bool, error: str):
        if not ok:
            self._attention_note = f"That did not go through: {error}."
            self._answering.clear()
            self._answers.clear()
        self._poll_timer.start(200)

    # ── Sending ─────────────────────────────────────────────────

    def _pump_outbox(self):
        """POST the oldest message in a worker thread, so a timeout cannot freeze the face."""
        if self._sending or not self._alive:
            return
        item = self._outbox.current()
        if item is None:
            return
        self._sending = True
        threading.Thread(target=self._post_message, daemon=True,
                         args=(item["text"], item["cid"])).start()

    def _post_message(self, text: str, cid: str):
        if self.link:
            ok, error = self.link.send(text)
            if self._alive:
                self.message_done.emit(cid, ok, False, error)
            return
        if automation_ready():
            result = api_post(f"/v1/agents/{self.agent_id}/messages",
                              {"text": text, "clientMessageId": cid})
        else:
            # Nothing listens yet, so trying would only time out; keep the message and wait.
            result = ApiResult(None, None, AUTOMATION_OFF)
        if self._alive:
            self.message_done.emit(cid, result.ok, result.retryable, result.error)

    def _on_message_done(self, cid: str, ok: bool, retryable: bool, error: str):
        """A user line is local only after a successful POST; a blip is retried, not reported."""
        self._sending = False
        if not self._alive:
            return
        next_ready = True
        if ok:
            item = self._outbox.sent(cid)
            self._send_status = ""
            self._refused = False
            self._local = [m for m in self._local if not m.get("refusal")]
            self._asked = True
            self._asked_at = time.time()
            self.react("sent")
            # Grok Bot keeps the line the user sent itself.
            if item is not None and not self.grok and not self.hermes:
                self._local.append({"role": "user", "text": item["text"],
                                    "until": time.monotonic() + 120})
        else:
            item = next((i for i in self._outbox.items if i["cid"] == cid), None)
            wait = self._outbox.failed(cid, retryable)
            if wait is None:
                self._asked = False
                self._send_status = ""
                self._refused = True
                self.react("error")
                if item is not None:
                    self._local.append({"role": "user", "text": item["text"], "until": time.monotonic() + 60,
                                        "refusal": True})
                note = REFUSED_NOTE if not (self.grok or self.hermes or self.link) else PLAIN_REFUSED_NOTE
                self._local.append({"role": "bot", "until": time.monotonic() + 60, "refusal": True,
                                    "text": note.format(why=error)})
            else:
                next_ready = False
                if not self._send_status:
                    self.react("no_route")
                self._send_status = self._waiting_note(error)
                QTimer.singleShot(int(wait * 1000), self._pump_outbox)
        self.update()
        self._sync_bubble(self._latest())
        if self.link and self.link.active() and not self._poll_timer.isActive():
            self._poll_timer.start(300)
        if next_ready:
            self._pump_outbox()
