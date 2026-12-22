"""Sizes and colours of the speech bubble (Grok Bot's 'sand' set)."""



# ── Grok Bot design ─────────────────────────────────────────────────
# Tokens from Grok Bot's own "sand" set (/opt/Grok Bot/resources/app.asar,
# dist/renderer/assets/index-DkV65EBE.css): light, ink #1c1c1c, accent #1680f3, bubble radius 18.
# Grok's own fonts (X-VF, XMono-VF) are inside the app and not installed system-wide; we take the
# system fonts Grok falls back to.
SAND_SANS = "Noto Sans"
SAND_MONO = "DejaVu Sans Mono"
SAND_INK = "#1c1c1c"
SAND_INK_SOFT = "#1c1c1c8f"
SAND_ACCENT = "#0b6dd3"
SAND_HAIRLINE = "#1c1c1c1f"
SAND_BUBBLE = "#ffffff"
# The glass of the bubble: a white that turns faintly cool towards the bottom, with a bright inner edge. How
# much of it shows through to what is behind depends on whether that is blurred (GLASS_ALPHA) or not.
SAND_GLASS_TOP = "#ffffff"
SAND_GLASS_BOTTOM = "#eef3fb"
SAND_GLASS_EDGE = "#ffffff"
GLASS_ALPHA = 0.74  # over a blurred background, with the setting where it starts
GLASS_CLEAR_DEFAULT = 40  # the setting, 0 to 100: how see-through the glass is
GLASS_ALPHA_CLEAR = 0.2  # the paint left at 100
GLASS_ALPHA_FLAT = 0.78  # where nothing can be blurred, the text must still be read
GLASS_ALPHA_FLAT_CLEAR = 0.45  # the paint left at 100 where nothing can be blurred
# Where nothing can be blurred the glass gets the pastel tint of the website instead: blue at the top left, pink
# at the bottom right, and a bright sheen across the top. (colour, alpha 0-255)
GLASS_TINT_FROM = ("#c9dcff", 90)
GLASS_TINT_TO = ("#ffd3e2", 80)
GLASS_SHEEN = 110
FROST_GRAIN = 0.04  # how strong the grain of the painted frost is, 0 to 1: what reads as frost instead of plastic
GLASS_FADE = 16  # the text fades away over this many pixels where it scrolls out of the bubble
SAND_PANEL_USER = "#2a2a2a"
SAND_PANEL_USER_TOP = "#3a3a42"
SAND_PANEL_USER_BOTTOM = "#222226"
SAND_ON_USER = "#ffffff"
SAND_ON_USER_SOFT = "#ffffffa8"
SAND_LINE_USER = "#ffffff33"
SAND_CHIP = "#1c1c1c0f"
SAND_CHIP_USER = "#ffffff1f"
SAND_RADIUS = 20
SAND_RADIUS_PANEL = 12
SAND_RADIUS_CODE = 8
BUBBLE_FONT = 15
BUBBLE_CODE_FONT = 13
TABLE_FONT = 14  # a table is set a little smaller, so it fits more
TABLE_GAP = 18  # between the columns of a table
BUBBLE_CODE_LINES = 6
BUBBLE_MAX_W = 300
# A long answer gets a wider bubble, in these steps, so it scrolls less; never wider than this share of the screen.
BUBBLE_WIDER = (380, 460, 540)
BUBBLE_MAX_SCREEN_SHARE = 0.45
# Librsvg draws text a few percent wider than Pango measures; this margin keeps the line inside the
# text area.
MEET_SLACK = 1.06
MD_HEAD_SIZE = {1: 18, 2: 16, 3: 15}
CHIP_PAD_X = 4
CHIP_RX = 4
CODE_INDENT = 8
PAD_SVG = 18
PAD_BODY = 8  # the field's distance from the bubble's edge
PAD_PANEL_X = 9  # the field's own padding and border, so messages start where typed words do
PAD_PANEL_Y = 8
PAD_BUSY_Y = 0  # the busy marker of a cloud is the light on its edge: it takes no room
GAP_PANEL = 8
# The arrow that says there are earlier messages: a slim strip that sits close to the message below it.
MORE_PAD = 2
MORE_GAP = -8  # a white message under it can sit closer ...
MORE_GAP_DARK = -1  # ... a dark panel starts right below the arrow
MORE_H = 18
MORE_OVAL_HALF_W = 40  # how far the swell in the middle of the line reaches to each side, at rest
# A form element in the bubble: its row, and what it needs next to its label (switch, or button padding).
CONTROL_H = 36
ITEM_ACTIONS_H = 32  # the line of buttons under a named element
CONTROL_SWITCH_W = 46
CONTROL_SLIDER_W = 130  # the track of a slider, next to its label
CONTROL_BUTTON_PAD = 28
# While the bot works a stretch of light runs along the bubble's outline.
BUSY_W = 62  # how narrow a cloud with nothing to say yet may be
BUSY_MS = 40
BUSY_CYCLE_S = 2.0  # one lap
BUSY_SHARE = 0.22  # of the outline that is lit
BUSY_WIDTH = 2.5
# A new answer appears word by word.
REVEAL_MS = 40
REVEAL_MAX_TICKS = 150  # a long answer shows several words a tick, so it is never longer than this

# A bubble nobody points at goes away after the time to read it: this many seconds plus a bit per
# word, never longer than the maximum. One that was pointed at closes as soon as the pointer leaves.
BUBBLE_LINGER = 4.0
BUBBLE_PER_WORD = 0.3
BUBBLE_LINGER_MAX = 40.0
# While an answer is awaited the bubble stays; a bot that never answers does not keep it forever.
BUBBLE_WAIT_MAX = 600.0
# Room below (or above) the white area for the tail or the cloud circles.
TAIL_ROOM = 22
SHADOW_GROW = 3
SHADOW_BLUR = 4.0
SHADOW_ALPHA = 0.24
# Line heights in the bubble (bubble.py line_height): gap, rule, busy marker, and per-line padding.
LINE_GAP_H = 10
LINE_RULE_H = 14
LINE_BUSY_H = 0
LINE_CODE_PAD = 12
LINE_TEXT_PAD = 10
# Bubble layout constants (bubble_layout.py): sizing for layout calculations and small UI text.
MIN_TEXT_W = 16
MIN_TEXT_ROOM = 60
SMALL_FONT = 15
MORE_W = 16
MIN_CONTENT_W = 80
# Tail tip margin: the tail stays this far from the bubble's corners.
TAIL_TIP_MARGIN = 20
