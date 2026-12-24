"""Stands in for the desktop in the computer control tests."""


class Fake:
    """Records calls. Tests use this in place of the desktop."""

    def __init__(self):
        self.calls = []
        self.front = ""

    def click(self, x, y, button="left"):
        self.calls.append(("click", int(x), int(y), button or "left"))

    def scroll(self, dx, dy):
        self.calls.append(("scroll", int(dx), int(dy)))

    def type_text(self, text):
        self.calls.append(("type_text", str(text)))

    def key(self, combo):
        self.calls.append(("key", str(combo)))

    def drag(self, x, y, to_x, to_y):
        self.calls.append(("drag", int(x), int(y), int(to_x), int(to_y)))

    def move_window(self, app, x, y, width=0, height=0):
        self.calls.append(("move_window", app, int(x), int(y), int(width), int(height)))

    def window_state(self, app, state):
        self.calls.append(("window_state", app, state))

    def press(self, app, name, role="", value=None):
        self.calls.append(("press", app, name, role, value))

    def open_app(self, app, path=""):
        self.calls.append(("open_app", app, path))

    def menu(self, app, path):
        self.calls.append(("menu", app, path))

    def frontmost(self):
        return self.front

    def front_state(self):
        return self.front, "Title"
