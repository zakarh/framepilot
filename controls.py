"""Available controls and physical key bindings for one OpenAI request."""
from pathlib import Path
import string
from typing import Literal

from pydantic import BaseModel, Field, model_validator


KEYS = set(string.ascii_lowercase + string.digits) | {
    "left", "right", "up", "down", "space", "shift",
}
ACTION_KEYS = {"ctrl_l", "tab", "esc", "f1", "f2", "f3", "f4", "f6"}
MOUSE_BUTTONS = {"button.left", "button.middle", "button.right"}
OPPOSITES = (("w", "s"), ("a", "d"), ("up", "down"), ("left", "right"))
DIRECTIONS = {key for pair in OPPOSITES for key in pair}


class ControlState(dict):
    """Keep the action for timing while exposing only the two GCI devices in JSON."""

    def __init__(self, keyboard, mouse, action, target):
        super().__init__(keyboard=keyboard, mouse=mouse)
        self.action = action
        self.target = target


def names(text):
    return [name.strip().lower() for name in text.split(",") if name.strip()]


class Controls(BaseModel, extra="forbid", strict=True):
    title: str = ""
    window_class: str = ""
    prompt: str = ""
    bindings: dict[str, str] = Field(default_factory=dict)
    buttons: list[Literal["left", "right", "middle"]] = Field(default_factory=list)
    actions: dict[str, str] = Field(default_factory=dict)
    instructions: str = ""
    look: int = Field(default=0, ge=0, le=100)

    @classmethod
    def from_cli(cls, keys, buttons, look):
        keys = names(keys)
        if len(keys) != len(set(keys)):
            raise ValueError("Choose distinct keyboard keys.")
        return cls(bindings={k: k for k in keys}, buttons=names(buttons), look=look)

    @classmethod
    def load(cls, name):
        path = Path(name)
        if not path.suffix:
            path = Path(__file__).parent / "profiles" / path.with_suffix(".json")
        return cls.model_validate_json(path.read_text(encoding="utf-8-sig"))

    @model_validator(mode="after")
    def check_layout(self):
        physical = set(self.bindings.values())
        if not (self.bindings or self.buttons or self.look or self.actions):
            raise ValueError("Enable at least one key, mouse button or movement.")
        if not (set(self.bindings) | physical) <= KEYS or len(physical) != len(self.bindings):
            raise ValueError("Use distinct letters, digits, arrows, space or shift.")
        if len(self.buttons) != len(set(self.buttons)):
            raise ValueError("Choose distinct mouse buttons.")
        if any(not name.isidentifier() or name == "none" for name in self.actions):
            raise ValueError("Use action identifiers other than the reserved name 'none'.")
        targets = set(self.actions.values())
        if targets - KEYS - ACTION_KEYS - MOUSE_BUTTONS:
            raise ValueError("Unsupported action key or button.")
        direct = physical | {"button." + b for b in self.buttons}
        sprint = self.actions.get("sprint")
        if sprint is not None and (sprint not in KEYS or DIRECTIONS.isdisjoint(self.bindings)):
            raise ValueError("Sprint requires a keyboard key and directional movement bindings.")
        # Dodge and sprint can share a key because only sprint holds it down.
        shared = sprint is not None and sprint == self.actions.get("dodge")
        if len(targets) != len(self.actions) - int(shared) or targets & direct:
            raise ValueError("Each action needs its own physical key or button.")
        return self

    def physical(self, data):
        keys = data.get("keyboard", {})
        if any(keys.get(a) and keys.get(b) for a, b in OPPOSITES):
            raise ValueError("OpenAI requested opposing directions.")
        keyboard = {self.bindings[k]: value for k, value in keys.items()}
        mouse = data.get("mouse", {}).copy()
        selected = data.get("action", "none")
        target = self.actions.get(selected)
        if selected != "none" and target is None:
            raise ValueError("Action is not enabled in this profile.")
        buttons_pressed = any(mouse.get(b) for b in MOUSE_BUTTONS)
        if selected == "sprint":
            pressed = {key for key, value in keys.items() if value}
            if not pressed or not pressed <= DIRECTIONS or buttons_pressed:
                raise ValueError("Sprint requires movement with no other keys or buttons pressed.")
        # A sneak or menu tap must never turn into Ctrl+W, Shift+Tab, etc.
        if target in ACTION_KEYS and (any(keyboard.values()) or buttons_pressed):
            raise ValueError("Sneak and menu keys require a separate tap.")
        for key in self.actions.values():
            device = mouse if key in MOUSE_BUTTONS else keyboard
            device[key] = int(key == target)
        return ControlState(keyboard, mouse, selected, target)
