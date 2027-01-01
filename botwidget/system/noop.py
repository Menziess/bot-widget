"""What Linux and Windows do not do; each of them imports these unchanged."""

HOTKEY_LABEL = ""

CAN_BLUR = False
# Windows: a real blur is possible, but not as blur behind a region: DwmEnableBlurBehind is ignored since Windows 8,
# and SetWindowCompositionAttribute / DWMWA_SYSTEMBACKDROP_TYPE blur the whole window rect, which loses the bubble's
# shape. Until that is worth it, the glass is painted (see glass.frost).


def set_backdrop(win_id: int, x: float, y: float, w: float, h: float, mask_png: bytes) -> bool:
    """No blur behind a window here."""
    return False


def clear_backdrop(win_id: int) -> None:
    pass


def on_active_space(win_id: int) -> bool:
    return True


def is_shown_here(win_id: int) -> bool:
    return True


def raise_window(win_id: int) -> bool:
    return False


def move_to_active_space(win_id: int) -> None:
    pass


def activate_app() -> None:
    pass


def hide_from_dock() -> None:
    pass


def register_hotkey(callback) -> bool:
    """No global key combination here yet."""
    return False


def install_voice_hotkey() -> bool:
    """No desktop keybinding here: the voice hotkey is a GNOME-only binding."""
    return False


def uninstall_voice_hotkey() -> bool:
    """Nothing was installed here."""
    return False
