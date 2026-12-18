"""Send physical keyboard scan codes and relative mouse events to a Windows game."""
import ctypes as ct
from ctypes import wintypes as wt

from controls import ACTION_KEYS, KEYS


# Win32 INPUT embeds a union. dwExtraInfo is pointer-sized on both 32 and 64 bit.
class KeyboardInput(ct.Structure):
    _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("extra", ct.c_size_t)]


class MouseInput(ct.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("data", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ct.c_size_t)]


class Payload(ct.Union):
    _fields_ = [("keyboard", KeyboardInput), ("mouse", MouseInput)]


class Input(ct.Structure):
    _anonymous_ = ("payload",)
    _fields_ = [("type", wt.DWORD), ("payload", Payload)]


INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
EXTENDED, KEY_UP, SCANCODE = 0x01, 0x02, 0x08
MOVE = 0x0001
BUTTON_FLAGS = {  # down, up
    "button.left": (0x0002, 0x0004),
    "button.right": (0x0008, 0x0010),
    "button.middle": (0x0020, 0x0040),
}
# Set 1 physical positions on a US keyboard. Arrows use the E0 prefix.
SCANS = {
    "esc": 0x01, "tab": 0x0F, "ctrl_l": 0x1D, "shift": 0x2A, "space": 0x39,
    "up": 0x48, "left": 0x4B, "right": 0x4D, "down": 0x50,
    **{f"f{i}": 0x3A + i for i in (1, 2, 3, 4, 6)},
}
for start, row in ((0x02, "1234567890"), (0x10, "qwertyuiop"),
                   (0x1E, "asdfghjkl"), (0x2C, "zxcvbnm")):
    SCANS.update({name: start + offset for offset, name in enumerate(row)})


def key_event(name, pressed):
    flags = SCANCODE
    if name in ("left", "right", "up", "down"):
        flags |= EXTENDED
    if not pressed:
        flags |= KEY_UP
    return Input(type=INPUT_KEYBOARD, keyboard=KeyboardInput(scan=SCANS[name], flags=flags))


def button_event(name, pressed):
    return Input(type=INPUT_MOUSE, mouse=MouseInput(flags=BUTTON_FLAGS[name][0 if pressed else 1]))


def native_sender():
    send = ct.WinDLL("user32", use_last_error=True).SendInput
    send.argtypes = (wt.UINT, ct.POINTER(Input), ct.c_int)
    send.restype = wt.UINT

    def dispatch(event):
        ct.set_last_error(0)
        if send(1, ct.byref(event), ct.sizeof(Input)) != 1:
            error = ct.get_last_error()
            raise OSError(f"Windows rejected SendInput (error {error}). "
                          "Run the game and app at the same privilege level.")

    return dispatch


class GCI:
    """Track only successful presses. Releases are allowed after focus loss."""

    def __init__(self, *, send=None, focused=None, pointer_inside=None):
        self.send = native_sender() if send is None else send
        self.focused = focused
        self.pointer_inside = pointer_inside
        self.held = {}

    def _dispatch(self, event):
        if self.focused is not None and not self.focused():
            raise RuntimeError("Target lost focus. Stopping input.")
        self.send(event)

    def _release(self, name):
        self.send(self.held[name])
        del self.held[name]

    def release_all(self):
        """Release every held input even if Windows rejects one of the events."""
        error = None
        for name in reversed(list(self.held)):
            try:
                self._release(name)
            except OSError as exc:
                error = exc
        if error:
            raise error

    def process(self, data):
        """Apply one partial GCI update, validating both devices before dispatch."""
        if not isinstance(data, dict) or data.keys() - {"keyboard", "mouse"}:
            raise ValueError("Expected a GCI state dictionary.")
        keys = data.get("keyboard", {})
        mouse = data.get("mouse", {})
        if not isinstance(keys, dict) or not isinstance(mouse, dict):
            raise ValueError("Keyboard and mouse must be dictionaries.")
        buttons = {name: value for name, value in mouse.items() if name != "move"}
        move = mouse.get("move", [0, 0])
        if keys.keys() - KEYS - ACTION_KEYS or buttons.keys() - BUTTON_FLAGS.keys():
            raise ValueError("Unknown key or mouse button.")
        if any(type(v) is not int or v not in (0, 1) for v in (*keys.values(), *buttons.values())):
            raise ValueError("Expected 0 or 1 for keys and buttons.")
        if (not isinstance(move, (list, tuple)) or len(move) != 2
                or any(type(v) is not int or abs(v) > 100 for v in move)):
            raise ValueError("Expected two integer mouse deltas within ±100 counts.")

        digital = {**keys, **buttons}
        for name in reversed(list(self.held)):
            if digital.get(name) == 0:
                self._release(name)
        if any(move):
            self._dispatch(Input(type=INPUT_MOUSE, mouse=MouseInput(dx=move[0], dy=move[1], flags=MOVE)))
        for name in sorted(digital, key=lambda k: k != "shift"):
            if digital[name] and name not in self.held:
                if name in buttons and self.pointer_inside and not self.pointer_inside():
                    raise RuntimeError("Pointer is outside the target game. No click was sent.")
                make = button_event if name in buttons else key_event
                self.held[name] = make(name, False)
                try:
                    self._dispatch(make(name, True))
                except (OSError, RuntimeError):
                    del self.held[name]
                    raise
