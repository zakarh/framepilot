"""Send game frames to OpenAI and optionally apply the validated GCI actions."""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sys
from threading import Event
import time

import cv2
import numpy as np

from controls import ControlState, Controls, DIRECTIONS
from openai_controller import DEFAULT_MODEL, OpenAIController, open_client


MAX_ACTION_AGE = 5.0
TAP_SECONDS = .12
DEFAULT_SPRINT_SECONDS = 1.
MOVEMENT = DIRECTIONS | {"shift"}


def read_image(path):
    raw = path.read_bytes()
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
    if image is None:
        raise ValueError(f"Could not decode image: {path}")
    return image


def blank(image):
    return cv2.resize(image, (64, 36), interpolation=cv2.INTER_AREA).std(axis=(0, 1)).max() < 2


def status(message):
    print(message, file=sys.stderr, flush=True)


def wait_for_focus(hwnd):
    import capture
    if not capture.focused(hwnd):
        capture.request_focus(hwnd)
        if not capture.focused(hwnd):
            status("Focus the game within 10 seconds.")
    deadline = time.monotonic() + 10
    while not capture.focused(hwnd):
        if time.monotonic() >= deadline:
            raise RuntimeError("Window did not receive focus. No input was sent.")
        time.sleep(.05)


def is_sprint(data):
    return isinstance(data, ControlState) and data.action == "sprint"


def apply_action(controller, data, stop, move_seconds=.45, *, sprint_seconds=DEFAULT_SPRINT_SECONDS):
    """Release taps separately from movement. Never wait for the API while held."""
    keys = {key for key, value in data.get("keyboard", {}).items() if value}
    mouse = data.get("mouse", {})
    buttons = {name for name, value in mouse.items() if name.startswith("button.") and value}
    move = mouse.get("move", [0, 0])
    if not keys and not buttons and not any(move):
        status("Idle decision. No input requested.")
        return
    if stop():
        return

    if is_sprint(data):
        # Sprint validation allows only the sprint key and mapped directions.
        sustained = keys
        move_seconds = sprint_seconds
    else:
        sustained = (keys & MOVEMENT) | (buttons & {"button.right"})
        if isinstance(data, ControlState) and data.action == "dodge":
            sustained.discard(data.target)
    tapped = set()
    taps = {"keyboard": dict.fromkeys(keys - sustained, 0),
            "mouse": dict.fromkeys(buttons - sustained, 0)}

    def wait_until(deadline):
        while not stop():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(.01, remaining))
        return False

    try:
        controller.process(data)
        start = time.monotonic()
        if any(taps.values()) and wait_until(start + TAP_SECONDS):
            controller.process(taps)
            tapped = (keys | buttons) - sustained
        if sustained:
            wait_until(start + move_seconds)
    finally:
        controller.release_all()
    if any(move):
        status(f"Sent relative mouse movement {move}.")
    if tapped:
        status(f"Tapped {'+'.join(sorted(tapped))}.")
    if held := (keys | buttons) - tapped:
        pressed = "+".join(sorted(held))
        status(f"Released {pressed} after {(time.monotonic()-start)*1000:.0f} ms.")


def emit_prediction(data, stamp=None, controller=None, stop=None, move_seconds=.45,
                    *, sprint_seconds=DEFAULT_SPRINT_SECONDS):
    if is_sprint(data):
        status(f"Sprint requested for {sprint_seconds * 1000:.0f} ms.")
    elif isinstance(data, ControlState) and data.action == "dodge":
        status("Dodge requested.")
    if controller is not None:
        if time.monotonic() - stamp > MAX_ACTION_AGE:
            raise RuntimeError("Prediction arrived too late. The frame is over five seconds old. No input was sent.")
        apply_action(controller, data, stop, move_seconds, sprint_seconds=sprint_seconds)
    print(json.dumps(data), flush=True)


def run_window(args, controls, policy, prompt):
    import capture
    from gci import GCI

    hwnd = capture.resolve_window(args.title, window_class=controls.window_class)
    controller = None
    if args.apply:
        wait_for_focus(hwnd)
        controller = GCI(focused=lambda: capture.focused(hwnd),
                         pointer_inside=lambda: capture.pointer_inside(hwnd))
    else:
        status("Preview only. Use --apply to send inputs.")
    if args.input_test:
        from input_test import run_test
        return run_test(hwnd, controller, controls, apply_action)
    if args.apply:
        status("Game focused. Waiting for OpenAI decisions. Switch away to stop.")

    deadline = time.monotonic() + args.seconds if args.auto else math.inf
    lost_focus = Event()

    def stop():
        # The capture callback also checks focus while the API call is in flight.
        if args.apply and not capture.focused(hwnd):
            lost_focus.set()
        return lost_focus.is_set() or time.monotonic() >= deadline

    next_frame = 0.
    decisions = 0
    with closing(capture.window_frames(hwnd, interval=1, once=not args.auto, stop=stop)) as frames:
        for image, stamp in frames:
            if stop():
                break
            if args.auto and (stamp < next_frame or time.monotonic() - stamp > .15):
                continue
            if args.profile and blank(image):
                if not args.auto:
                    raise ValueError("Blank image. No request was sent.")
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                data = policy.predict(image, prompt, timeout=remaining)
            except TimeoutError:
                if stop():
                    break
                raise
            if stop():
                break
            # A short press at the session deadline could be interpreted as a dodge.
            sprint_seconds = args.sprint_ms / 1000
            if args.apply and is_sprint(data) and deadline - time.monotonic() < sprint_seconds:
                status("Skipping sprint because too little session time remains.")
                return
            emit_prediction(data, stamp, controller, stop, args.move_ms / 1000,
                            sprint_seconds=sprint_seconds)
            decisions += 1
            if not args.auto:
                break
            # Ignore frames captured before the last input was released.
            next_frame = time.monotonic()
    if lost_focus.is_set():
        status("Stopped because the target lost focus.")
    elif not decisions:
        status("No decisions completed. Keep the game visible and check the session duration.")


def run(args):
    controls = (Controls.load(args.profile) if args.profile else
                Controls.from_cli(args.keys, args.buttons, args.look))
    prompt = (args.prompt or controls.prompt).strip() or "Move toward the visible objective."
    if not args.image:
        args.title = args.title or controls.title
        if not args.title:
            raise ValueError("Specify a window title, --profile or --image PATH.")
    if args.input_test:
        return run_window(args, controls, None, "")
    with open_client() as client:
        policy = OpenAIController(client, controls, args.model)
        if args.auto or args.apply:
            return run_window(args, controls, policy, prompt)
        if args.image:
            image = read_image(args.image)
        else:
            from capture import capture_once
            _, image, _ = capture_once(args.title, window_class=controls.window_class)
        if args.profile and blank(image):
            raise ValueError("Blank image. No request was sent.")
        status("Preview only. No desktop input will be sent.")
        emit_prediction(policy.predict(image, prompt), sprint_seconds=args.sprint_ms / 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("title", nargs="?", help="Unique window title or substring")
    parser.add_argument("--list", action="store_true", help="List visible Windows applications and exit")
    parser.add_argument("--image", type=Path, help="Preview a saved image")
    parser.add_argument("--model", help=f"OpenAI model ID (default OPENAI_MODEL or {DEFAULT_MODEL})")
    parser.add_argument("--profile", help="Game preset name or JSON file")
    parser.add_argument("--prompt", default="", help="Game objective")
    parser.add_argument("--keys", help="Comma-separated keys (default left,right,up,down)")
    parser.add_argument("--buttons", default="", help="Allowed mouse buttons, e.g. left,right")
    parser.add_argument("--look", type=int, default=0, help="Maximum mouse movement per axis (0–100)")
    parser.add_argument("--auto", action="store_true", help="Repeat at up to one API request per second")
    parser.add_argument("--seconds", type=float, default=30, help="Duration of --auto (default 30)")
    parser.add_argument("--move-ms", type=int, default=450, help="Movement/guard hold in ms (120–1500)")
    parser.add_argument("--sprint-ms", type=int, default=int(DEFAULT_SPRINT_SECONDS * 1000),
                        help="Sprint hold in ms (500–1500, default %(default)s)")
    parser.add_argument("--input-test", action="store_true", help="Test real turning and strafing without API calls")
    parser.add_argument("--apply", action="store_true", help="Send real input to the focused window")
    args = parser.parse_args()
    if args.input_test and (not args.apply or args.auto or args.image or args.list):
        parser.error("--input-test requires --apply and a live window without --auto.")
    if not 120 <= args.move_ms <= 1500:
        parser.error("--move-ms must be between 120 and 1500.")
    if not 500 <= args.sprint_ms <= 1500:
        parser.error("--sprint-ms must be between 500 and 1500.")
    if args.image and (args.title or args.auto or args.apply):
        parser.error("--image is a single preview and cannot be combined with a title, --auto or --apply.")
    if args.profile and (args.keys is not None or args.look or args.buttons):
        parser.error("Set controls in the game profile or omit --profile for CLI controls.")
    if args.keys is None:
        args.keys = "left,right,up,down"
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be finite and positive.")
    if not args.image and sys.platform != "win32":
        parser.error("Window capture requires Windows. Use --image PATH for a saved image.")
    try:
        if not args.image:
            import capture
            capture.user32.SetProcessDPIAware()
        if args.list:
            from capture import windows
            for title in windows().values():
                print(title)
            return
        run(args)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError, cv2.error) as exc:
        parser.exit(1, f"app.py: {exc}\n")


if __name__ == "__main__":
    main()
