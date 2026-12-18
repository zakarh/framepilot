"""Capture frames directly from a Windows application in memory."""
from collections import deque
from contextlib import closing
import ctypes
from ctypes import wintypes
import math
from threading import Event
import time

import cv2
from windows_capture import WindowsCapture


user32 = ctypes.windll.user32
enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.WindowFromPoint.argtypes = (wintypes.POINT,)
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.restype = wintypes.HWND


def focused(handle):
    return user32.GetForegroundWindow() == handle and not user32.IsIconic(wintypes.HWND(handle))


def pointer_inside(handle):
    """Check the client area, including a render surface hosted by a child window."""
    point, rect = wintypes.POINT(), wintypes.RECT()
    hwnd = wintypes.HWND(handle)
    if not user32.GetCursorPos(ctypes.byref(point)):
        return False
    hit = user32.WindowFromPoint(point)
    return bool(hit and user32.GetAncestor(wintypes.HWND(hit), 2) == handle
                and user32.ScreenToClient(hwnd, ctypes.byref(point))
                and user32.GetClientRect(hwnd, ctypes.byref(rect))
                and 0 <= point.x < rect.right and 0 <= point.y < rect.bottom)


def request_focus(handle):
    """Ask Windows once at startup. The user can always switch away to stop."""
    hwnd = wintypes.HWND(handle)
    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)


def windows():
    titles = {}

    @enum_proc
    def collect(handle, _):
        hwnd = wintypes.HWND(handle)
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(user32.GetWindowTextLengthW(hwnd) + 1)
            if user32.GetWindowTextW(hwnd, buf, len(buf)):
                titles[handle] = buf.value
        return True

    if not user32.EnumWindows(collect, 0):
        raise ctypes.WinError()
    return titles


def resolve_window(title, titles=None, *, window_class=""):
    titles = windows() if titles is None else titles
    if window_class:
        # A profile open in an editor can also match the game's title.
        def matches_class(handle):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(wintypes.HWND(handle), buf, len(buf))
            return buf.value.casefold() == window_class.casefold()

        titles = {h: t for h, t in titles.items() if matches_class(h)}
    query = title.casefold()
    matches = [h for h, t in titles.items() if query == t.casefold()]
    if not matches and query:
        matches = [h for h, t in titles.items() if query in t.casefold()]
    if not matches:
        raise ValueError("No matching window. Use app.py --list to see titles.")
    if len(matches) > 1:
        raise ValueError("Multiple windows match. Specify a unique title.\n" +
                         "\n".join(titles[h] for h in matches))
    return matches[0]


def capture_once(title, *, window_class=""):
    handle = resolve_window(title, window_class=window_class)
    hwnd = wintypes.HWND(handle)
    # Minimized apps can stop producing WGC frames. Restore without
    # requesting focus, and keep them rendering until capture ends.
    restored = False

    def ensure_rendering():
        nonlocal restored
        if not user32.IsIconic(hwnd):
            return
        if not user32.ShowWindowAsync(hwnd, 4):  # SW_SHOWNOACTIVATE
            raise ctypes.WinError()
        restored = True
        deadline = time.monotonic() + 3
        while user32.IsIconic(hwnd):
            if time.monotonic() >= deadline:
                raise TimeoutError("Window did not respond to the restore request.")
            time.sleep(.02)

    try:
        ensure_rendering()
        with closing(window_frames(handle, once=True, ensure_rendering=ensure_rendering)) as frames:
            frame, stamp = next(frames)
            return handle, frame, stamp
    finally:
        if restored and user32.IsWindow(hwnd) and not user32.IsIconic(hwnd):
            user32.ShowWindowAsync(hwnd, 7)  # SW_SHOWMINNOACTIVE


def window_frames(handle, interval=0, once=False, ensure_rendering=None, stop=None):
    """Yield the latest BGR frame and acquisition timestamp from a WGC thread."""
    hwnd = wintypes.HWND(handle)
    session = WindowsCapture(window_hwnd=handle, cursor_capture=False)
    latest = deque(maxlen=1)
    ready = Event()
    closed = Event()
    capture_after = 0.

    @session.event
    def on_frame_arrived(frame, capture_control):
        if closed.is_set():
            return
        if stop and stop():
            closed.set()
            ready.set()
            return
        stamp = time.monotonic()
        if stamp < capture_after or user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
            return
        # The mapped WGC surface is only valid during this callback.
        latest.append((cv2.cvtColor(frame.frame_buffer, cv2.COLOR_BGRA2BGR), stamp))
        ready.set()

    @session.event
    def on_closed():
        closed.set()
        ready.set()

    control = session.start_free_threaded()
    deadline = time.monotonic() + 10
    try:
        while not closed.is_set() and user32.IsWindow(hwnd):
            if stop and stop():
                break
            if user32.IsIconic(hwnd):
                if ensure_rendering is None:
                    break
                latest.clear()
                ensure_rendering()
            if control.is_finished():
                break
            if once and time.monotonic() >= deadline:
                raise TimeoutError("No WGC frame received in 10 seconds.")
            if not ready.wait(.1):
                continue
            ready.clear()
            if closed.is_set() or not latest:
                continue
            frame, stamp = latest.pop()
            if stamp < capture_after or user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
                continue
            # Keep checking focus while the caller is busy. Skip pixel copies
            # until the action ends and the next request is due.
            next_due = time.monotonic() + interval
            capture_after = math.inf
            yield frame, stamp
            if once:
                return
            capture_after = max(next_due, time.monotonic())
        if once:
            raise RuntimeError("Capture ended before a frame arrived.")
    finally:
        if control.is_finished():
            control.wait()
        else:
            control.stop()
