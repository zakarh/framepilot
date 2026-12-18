"""Check visible response to a turn and a sidestep, using only local game frames."""
from contextlib import closing
import sys
from threading import Event
import time

import cv2
import numpy as np

import capture


def horizontal_shift(before, after):
    """Estimate scene movement above the HUD, excluding the window border."""
    if before.shape != after.shape or min(before.shape[:2]) < 32:
        return None
    h, w = before.shape[:2]
    a, b = [cv2.cvtColor(f[h//7:h*3//5, w//10:9*w//10], cv2.COLOR_BGR2GRAY)
            for f in (before, after)]
    points = cv2.goodFeaturesToTrack(a, 150, .01, 8)
    if points is None:
        return None
    tracked, found, error = cv2.calcOpticalFlowPyrLK(a, b, points, None)
    valid = (found.ravel() == 1) & (error.ravel() < 22)
    if valid.sum() < 8:
        return None
    return float(np.median((tracked - points)[valid, 0, 0]))


def run_test(hwnd, controller, controls, apply_action):
    keys = controls.bindings
    pair = ("d", "a") if "d" in keys and "a" in keys else ("right", "left")
    if not controls.look or not all(k in keys for k in pair):
        raise ValueError("Input test needs mouse look and either A/D or left/right.")
    dx = min(24, controls.look)
    checks = [
        ("Camera", {"mouse": {"move": [dx, 0]}}, {"mouse": {"move": [-dx, 0]}}),
        ("Keyboard", {"keyboard": {keys[pair[0]]: 1}}, {"keyboard": {keys[pair[1]]: 1}}),
    ]
    print("Live input test. Turning and stepping right, then left. Switch away to stop.",
          file=sys.stderr, flush=True)
    deadline = time.monotonic() + 12
    stopped = Event()

    def stop():
        if time.monotonic() >= deadline or not capture.focused(hwnd):
            stopped.set()
        return stopped.is_set()

    def observe(frames, settle=.35):
        settled = time.monotonic() + settle
        for image, stamp in frames:
            if stamp >= settled and not stop() and image[::8, ::8, 1].std() > 2:
                return image
        raise RuntimeError("Input test interrupted. Keep the game focused with a visible scene.")

    with closing(capture.window_frames(hwnd, stop=stop)) as frames:
        # Allow the game to resume rendering after a focus change.
        image = observe(frames, settle=.7)
        for label, right, left in checks:
            apply_action(controller, right, stop, .30)
            moved = observe(frames)
            apply_action(controller, left, stop, .30)
            returned = observe(frames)
            shifts = (horizontal_shift(image, moved), horizontal_shift(moved, returned))
            detected = (None not in shifts and min(map(abs, shifts)) > 2
                        and shifts[0] * shifts[1] < 0)
            result = "opposite motion detected" if detected else "inconclusive"
            pixels = ", ".join("unknown" if n is None else f"{n:+.1f} px" for n in shifts)
            print(f"{label} — {result} ({pixels})", flush=True)
            image = returned
