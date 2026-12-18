"""Exercise screenshot decisions with real SDK serialization and no desktop input."""
import base64
import json
import sys
import time
from unittest.mock import Mock

import cv2
import httpx
import numpy as np
from openai import OpenAI
import pytest

import app
import capture
from capture import window_frames
import gci
from gci import native_sender
import input_test
import openai_controller


def scene():
    image = np.zeros((360, 640, 3), np.uint8)
    cv2.circle(image, (100, 180), 35, (0, 0, 255), -1)
    cv2.circle(image, (320, 290), 35, (255, 0, 0), -1)
    return image


@pytest.fixture(autouse=True)
def events(monkeypatch):
    """Intercept the Win32 boundary even if a test inadvertently enables --apply."""
    sent = []
    monkeypatch.setattr(gci, "native_sender", lambda: sent.append)
    monkeypatch.setattr(capture, "request_focus", Mock(side_effect=AssertionError))
    monkeypatch.setattr(capture, "focused", lambda hwnd: True)
    monkeypatch.setattr(capture, "pointer_inside", lambda hwnd: True)
    monkeypatch.setattr(capture, "windows", lambda: {42: "Demo"})
    monkeypatch.setattr(capture, "window_frames", lambda *args, **kw: iter_frames())
    monkeypatch.setattr(capture.user32, "SetProcessDPIAware", Mock())
    return sent


def iter_frames():
    yield scene(), time.monotonic()


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake-test-key")
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    requests = []
    replies = []

    def handle(request):
        assert request.method == "POST" and str(request.url) == "https://api.openai.com/v1/responses"
        requests.append(json.loads(request.content))
        reply = replies.pop(0)
        if isinstance(reply, httpx.Response):
            return reply
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return httpx.Response(200, json={
            "id": "resp_test", "object": "response", "status": "completed",
            "output": [{"type": "message", "role": "assistant", "id": "msg_test",
                        "status": "completed", "content": [
                            {"type": "output_text", "text": text, "annotations": []}]}],
        })

    def client(**kwargs):
        transport = httpx.MockTransport(handle)
        return OpenAI(http_client=httpx.Client(transport=transport), **kwargs)

    monkeypatch.setattr(openai_controller, "OpenAI", client)
    return requests, replies


def test_one_shot(monkeypatch, capsys, api, events):
    requests, replies = api
    state = {"keyboard": {"left": 1, "right": 0, "up": 0, "down": 0}}
    replies.extend([state, state])

    monkeypatch.setattr(capture, "windows", lambda: {42: "Demo Game"})
    monkeypatch.setattr(capture.user32, "IsIconic", Mock(return_value=False))
    monkeypatch.setattr(sys, "argv", ["app.py", "Demo Game", "--prompt", "follow red"])
    app.main()
    assert not events
    assert json.loads(capsys.readouterr().out) == {**state, "mouse": {}}
    request, = requests
    assert request["model"] == "gpt-6.3-astra"
    assert request["reasoning"] == {"effort": "low"}
    assert request["store"] is False
    goal, picture = request["input"][0]["content"]
    assert goal == {"type": "input_text", "text": "follow red"}
    assert picture["type"] == "input_image"
    prefix, encoded = picture["image_url"].split(",")
    assert prefix == "data:image/jpeg;base64"
    frame = cv2.imdecode(np.frombuffer(base64.b64decode(encoded), np.uint8), cv2.IMREAD_COLOR)
    assert frame.shape == scene().shape and frame[180, 100, 2] > 240
    assert request["text"]["format"]["strict"] is True
    sys.argv.append("--apply")
    app.main()
    assert [(e.keyboard.scan, e.keyboard.flags) for e in events] == [(0x4B, 9), (0x4B, 11)]


def test_saved_image_with_profile(monkeypatch, tmp_path, capsys, api):
    requests, replies = api
    image = tmp_path / "frame.png"
    image.write_bytes(cv2.imencode(".png", scene())[1])
    profile = tmp_path / "demo.json"
    profile.write_text(json.dumps({
        "title": "Demo", "prompt": "move towards the gate",
        "bindings": {"w": "up"}, "look": 12, "buttons": ["left"],
    }))
    mouse = {"button.left": 1, "move": [-10, 4]}
    replies.append({"keyboard": {"w": 1}, "mouse": mouse})
    monkeypatch.setattr(capture, "capture_once", Mock(side_effect=AssertionError))
    monkeypatch.setattr(gci, "GCI", Mock(side_effect=AssertionError))
    monkeypatch.setattr(sys, "argv", ["app.py", "--image", str(image), "--profile", str(profile),
                                     "--model", "gpt-6.2-astra"])
    app.main()
    assert json.loads(capsys.readouterr().out) == {"keyboard": {"up": 1}, "mouse": mouse}
    request, = requests
    assert request["model"] == "gpt-6.2-astra" and "reasoning" not in request
    assert request["input"][0]["content"][0]["text"] == "move towards the gate"
    schema = request["text"]["format"]["schema"]["$defs"]
    assert schema["Keyboard"]["required"] == ["w"]
    movement = schema["Mouse"]["properties"]["move"]
    assert movement["minItems"] == movement["maxItems"] == 2
    assert movement["items"]["minimum"] == -12 and movement["items"]["maximum"] == 12


def test_failed_capture(monkeypatch, api):
    monkeypatch.setattr(capture, "windows", lambda: {42: "Another Window"})
    monkeypatch.setattr(sys, "argv", ["app.py", "missing"])
    with pytest.raises(SystemExit):
        app.main()
    assert not api[0]


def test_wrong_window(events):
    controller = gci.GCI(focused=lambda: False)
    with pytest.raises(RuntimeError, match="focus"):
        app.apply_action(controller, {"keyboard": {"right": 1}}, lambda: False)
    assert not events


def test_mouse_tap_and_movement_once(monkeypatch, api, events):
    _, replies = api
    replies.append({"mouse": {"button.right": 1, "move": [-8, 2]}})
    monkeypatch.setattr(sys, "argv", ["app.py", "Demo", "--prompt", "look left and block",
                                     "--keys", "", "--buttons", "right", "--look", "8", "--apply"])
    app.main()
    assert [(e.mouse.flags, e.mouse.dx, e.mouse.dy) for e in events] == [
        (1, -8, 2), (8, 0, 0), (16, 0, 0)
    ]


@pytest.mark.parametrize("move", [[11, 0], [5.5, 1], [True, 1], [1], [1, 2, 3]])
def test_invalid_mouse_delta(api, move):
    _, replies = api
    replies.append({"mouse": {"move": move}})
    with openai_controller.open_client() as client:
        policy = openai_controller.OpenAIController(client, app.Controls(look=10))
        with pytest.raises(ValueError, match="invalid control state"):
            policy.predict(scene(), "look around")


@pytest.mark.parametrize("reply, error", [
    ("{", "invalid control"),
    ({"keyboard": {"a": True, "d": 0}}, "invalid control"),
    ({"keyboard": {"a": 2, "d": 0}}, "invalid control"),
    ({"keyboard": {"a": 1, "d": 1}}, "opposing"),
    ({"keyboard": {"a": 0, "d": 0, "x": 1}}, "invalid control"),
    ({"keyboard": {"a": 1, "d": 0}, "mouse": {"move": [1000, -1]}}, "invalid control"),
    (httpx.Response(200, json={"status": "incomplete", "output": []}), "incomplete"),
    (httpx.Response(200, json={"status": "completed", "output": [
        {"type": "message", "role": "assistant", "content": [
            {"type": "refusal", "refusal": "No."}]}]}), "declined"),
    (httpx.Response(401, json={"error": {"message": "fake-test-key"}}), "HTTP 401"),
    (httpx.ReadTimeout("timeout"), "timed out"),
])
def test_no_action_on_bad_response(monkeypatch, capsys, api, reply, error, events):
    requests, replies = api
    replies.append(reply)
    monkeypatch.setattr(sys, "argv", ["app.py", "Demo", "--keys", "a,d", "--apply"])
    with pytest.raises(SystemExit) as exc:
        app.main()
    assert exc.value.code == 1 and len(requests) == 1 and not events
    output = capsys.readouterr()
    assert not output.out and error in output.err and "fake-test-key" not in output.err


@pytest.mark.parametrize("code, kind, expected", [
    ("credit_balance_exhausted", "insufficient_quota", "credits are exhausted"),
    ("project_spend_limit_exceeded", "insufficient_quota", "project's API spend limit"),
    ("api_key_spend_limit_exceeded", "insufficient_quota", "monthly spend limit"),
    ("organization_spend_limit_exceeded", "insufficient_quota", "organization's API spend limit"),
    ("organization_usage_limit_exceeded", "insufficient_quota", "approved usage limit"),
    (None, "insufficient_quota", "credit balance"),
    ("rate_limit_exceeded", "tokens", "Wait at least 12.5 seconds"),
    ("slow_down", "rate_limit_error", "Wait at least 12.5 seconds"),
    (None, None, "Cause unspecified"),
])
def test_429_diagnostics(api, code, kind, expected):
    requests, replies = api
    replies.append(httpx.Response(429, headers={"Retry-After": "12.5"}, json={
        "error": {"code": code, "type": kind, "message": "private fake-test-key"}
    }))
    with openai_controller.open_client() as client:
        policy = openai_controller.OpenAIController(client, app.Controls.load("oblivion-classic"))
        with pytest.raises(RuntimeError) as error:
            policy.predict(scene(), "Open the gate")
    message = str(error.value)
    assert "HTTP 429" in message and expected in message
    assert "private" not in message and "fake-test-key" not in message
    assert ("Wait" in message) == expected.startswith("Wait")
    assert len(requests) == 1


def test_no_key_before_capture(monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(capture, "capture_once", Mock(side_effect=AssertionError))
    monkeypatch.setattr(sys, "argv", ["app.py", "Demo"])
    with pytest.raises(SystemExit):
        app.main()
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_profile_skips_blank_image(monkeypatch, capsys, api):
    monkeypatch.setattr(capture, "capture_once", lambda title, **kw: (42, np.zeros_like(scene()), time.monotonic()))
    monkeypatch.setattr(sys, "argv", ["app.py", "--profile", "oblivion"])
    with pytest.raises(SystemExit):
        app.main()
    assert not api[0] and "No request" in capsys.readouterr().err


def test_late_prediction_never_acts():
    controller = Mock()
    stamp = time.monotonic() - app.MAX_ACTION_AGE - 1
    with pytest.raises(RuntimeError, match="too late"):
        app.emit_prediction({"keyboard": {"w": 1}}, stamp, controller, lambda: False)
    controller.process.assert_not_called()


def test_session_deadline_during_request(monkeypatch, capsys):
    from argparse import Namespace
    args = Namespace(title="Demo", apply=False, seconds=3, profile=None, auto=True, input_test=False)
    clock = Mock()
    clock.monotonic.return_value = 10
    monkeypatch.setattr(app, "time", clock)
    monkeypatch.setattr(capture, "resolve_window", lambda title, **kw: 42)

    def frames(hwnd, **kwargs):
        yield scene(), 10

    def slow_request(image, prompt, timeout):
        assert timeout == 3
        clock.monotonic.return_value = 13
        raise TimeoutError

    monkeypatch.setattr(capture, "window_frames", frames)
    app.run_window(args, app.Controls(look=10), Mock(predict=slow_request), "follow red")
    assert not capsys.readouterr().out


@pytest.mark.parametrize("flags", [["--apply"], ["--auto"], ["--game", "demo"], ["Demo"]])
def test_saved_images_are_preview_only(monkeypatch, flags, api):
    monkeypatch.setattr(sys, "argv", ["app.py", "--image", "capture.jpg", *flags])
    with pytest.raises(SystemExit) as exc:
        app.main()
    assert exc.value.code == 2 and not api[0]


def test_auto_discards_old_frames_and_stops_on_focus_loss(monkeypatch, capsys, api, events):
    requests, replies = api
    replies.extend([{"keyboard": {"w": 1}}] * 2)
    monkeypatch.setattr(capture, "focused", lambda hwnd: len(requests) < 2)

    def frames(hwnd, interval, stop, once):
        assert hwnd == 42 and interval >= 1
        yield scene(), time.monotonic() - 1
        stamp = time.monotonic()
        yield scene(), stamp
        yield scene(), stamp
        yield scene(), time.monotonic()
        pytest.fail("Kept capturing after focus loss")

    monkeypatch.setattr(capture, "window_frames", frames)
    monkeypatch.setattr(sys, "argv", ["app.py", "Demo", "--auto", "--keys", "w", "--apply"])
    app.main()
    assert len(requests) == 2
    assert json.loads(capsys.readouterr().out) == {"keyboard": {"w": 1}, "mouse": {}}
    assert [(e.keyboard.scan, e.keyboard.flags) for e in events] == [(17, 8), (17, 10)]


@pytest.mark.parametrize("flags", [
    ["--keys", "ctrl"], ["--keys", "w,w"], ["--buttons", "unknown"],
    ["--look", "101"], ["--keys", ""], ["--profile", "oblivion", "--keys", "a"],
])
def test_invalid_configuration_stops_before_request(monkeypatch, api, flags):
    monkeypatch.setattr(sys, "argv", ["app.py", "--image", "capture.jpg", *flags])
    with pytest.raises(SystemExit):
        app.main()
    assert not api[0]


def test_gci_validates_before_sending_input(events):
    controller = gci.GCI()
    with pytest.raises(ValueError):
        controller.process({"keyboard": {"w": 1, "unknown": 0}, "mouse": {"move": [1, 0]}})
    assert not events
    data = {"keyboard": {"w": 1}, "mouse": {"move": [1, 0]}}
    controller.process(data)
    controller.process(data)
    assert [event.type for event in events] == [0, 1, 0]
    assert events[1].keyboard.scan == 17


def wasd_action(action, **keys):
    return {"action": action, "keyboard": {**dict.fromkeys("wasd", 0), "shift": 0, **keys},
            "mouse": {"move": [0, 0]}}


@pytest.mark.parametrize("action", ["dodge", "sprint"])
def test_elden_ring_saved_preview(monkeypatch, tmp_path, capsys, api, events, action):
    requests, replies = api
    image = tmp_path / "frame.jpg"
    image.write_bytes(cv2.imencode(".jpg", scene())[1])
    reply = wasd_action(action, w=1)
    reply["mouse"]["move"] = [3, -1]
    replies.append(reply)
    monkeypatch.setattr(sys, "argv", ["app.py", "--image", str(image), "--profile", "elden-ring"])
    app.main()
    assert not events
    output = capsys.readouterr()
    assert action in output.err.lower()
    state = json.loads(output.out)
    assert set(state) == {"keyboard", "mouse"}
    assert {key for key, pressed in state["keyboard"].items() if pressed} == {"w", "space"}
    assert state["mouse"] == {"move": [3, -1], "button.left": 0, "button.right": 0}
    request, = requests
    assert request["input"][0]["content"][0]["text"] == app.Controls.load("elden-ring").prompt
    choices = request["text"]["format"]["schema"]["properties"]["action"]["enum"]
    assert {"dodge", "sprint"} <= set(choices)


@pytest.mark.parametrize("action,options,space_up,move_up", [
    ("sprint", [], 1., 1.),
    ("sprint", ["--sprint-ms", "850", "--move-ms", "200"], .85, .85),
    ("dodge", ["--sprint-ms", "850", "--move-ms", "600"], .12, .60),
])
def test_elden_ring_space_timing(monkeypatch, api, clock, action, options, space_up, move_up):
    _, replies = api
    replies.append(wasd_action(action, w=1))
    records = []

    def record(event):
        records.append((event.keyboard.scan, event.keyboard.flags, clock.now))

    monkeypatch.setattr(gci, "native_sender", lambda: record)
    monkeypatch.setattr(capture, "windows", lambda: {42: "ELDEN RING"})
    monkeypatch.setattr(sys, "argv", ["app.py", "--profile", "elden-ring", "--apply", *options])
    app.main()
    assert [(key, flags) for key, flags, _ in records] == [
        (0x11, 8), (0x39, 8), (0x39, 10), (0x11, 10)
    ]
    assert [t for _, _, t in records] == pytest.approx([0, 0, space_up, move_up])


@pytest.mark.parametrize("keys", [{}, {"shift": 1}, {"w": 1, "shift": 1}, {"w": 1, "s": 1}])
def test_invalid_sprint_never_sends_input(monkeypatch, api, events, keys):
    _, replies = api
    replies.append(wasd_action("sprint", **keys))
    monkeypatch.setattr(capture, "windows", lambda: {42: "ELDEN RING"})
    monkeypatch.setattr(sys, "argv", ["app.py", "--profile", "elden-ring", "--apply"])
    with pytest.raises(SystemExit) as exc:
        app.main()
    assert exc.value.code == 1 and not events


def test_sprint_skipped_near_deadline(monkeypatch, api, clock, events, capsys):
    requests, replies = api
    replies.append(wasd_action("sprint", w=1))
    monkeypatch.setattr(capture, "windows", lambda: {42: "ELDEN RING"})
    monkeypatch.setattr(sys, "argv", ["app.py", "--profile", "elden-ring", "--apply",
                                     "--auto", "--seconds", "0.3"])
    app.main()
    output = capsys.readouterr()
    assert len(requests) == 1 and not events and not output.out
    assert "Skipping sprint" in output.err


def test_sprint_releases_all_keys_on_focus_loss(clock, events):
    controls = app.Controls.load("elden-ring")
    state = controls.physical(wasd_action("sprint", w=1, d=1))
    controller = gci.GCI(focused=lambda: clock.now < .25)
    app.apply_action(controller, state, lambda: clock.now >= .25)
    assert clock.now == pytest.approx(.25)
    assert [(e.keyboard.scan, e.keyboard.flags) for e in events] == [
        (0x11, 8), (0x20, 8), (0x39, 8), (0x39, 10), (0x20, 10), (0x11, 10)
    ]
    assert not controller.held


@pytest.mark.parametrize("action,button", [("attack", "button.left"), ("guard", "button.right")])
def test_elden_ring_shift_modifier(action, button, events, clock):
    controls = app.Controls.load("elden-ring")
    state = controls.physical(wasd_action(action, shift=1))
    app.apply_action(gci.GCI(), state, lambda: False)
    assert [e.type for e in events] == [gci.INPUT_KEYBOARD, gci.INPUT_MOUSE,
                                        gci.INPUT_MOUSE, gci.INPUT_KEYBOARD]
    assert events[0].keyboard.scan == events[-1].keyboard.scan == gci.SCANS["shift"]
    assert (events[1].mouse.flags, events[2].mouse.flags) == gci.BUTTON_FLAGS[button]


@pytest.mark.parametrize("profile,game,activate,jump", [
    ("oblivion", "Oblivion", "e", "space"),
    ("oblivion-classic", "Oblivion", "space", "e"),
    ("elden-ring", "Elden Ring", "e", "f"),
])
def test_profile_actions_reach_gci(api, profile, game, activate, jump, events):
    requests, replies = api
    controls = app.Controls.load(profile)
    assert controls.actions["interact"] == activate
    assert controls.actions["jump"] == jump
    controller = gci.GCI()
    with openai_controller.open_client() as client:
        policy = openai_controller.OpenAIController(client, controls)
        for action, target in controls.actions.items():
            movement = {"w": 1} if action == "sprint" else {}
            replies.append(wasd_action(action, **movement))
            state = policy.predict(scene(), "Open the gate")
            assert set(state) == {"keyboard", "mouse"}
            pressed = {k for device in state.values() for k, v in device.items() if v == 1}
            assert pressed == {target, *movement}
            controller.process(state)
            controller.release_all()
            assert not controller.held
        replies.append(wasd_action("none"))
        idle = policy.predict(scene(), "Wait here")
        assert not any(idle["keyboard"].values())
        assert idle["mouse"] == {"move": [0, 0], "button.left": 0, "button.right": 0}

    request = requests[0]
    assert game in request["instructions"]
    schema = request["text"]["format"]["schema"]
    assert set(schema["required"]) == {"action", "keyboard", "mouse"}
    assert schema["properties"]["action"]["enum"] == ["none", *controls.actions]
    assert [e.mouse.flags for e in events if e.type == 0] == [2, 4, 8, 16]
    expected_keys = set(controls.actions.values()) & gci.SCANS.keys()
    if "sprint" in controls.actions:
        expected_keys.add(controls.bindings["w"])
    assert {e.keyboard.scan for e in events if e.type == 1} == {gci.SCANS[k] for k in expected_keys}


def test_custom_sprint_holds_remapped_movement(clock):
    controls = app.Controls(bindings={"w": "z"}, actions={"sprint": "shift"})
    state = controls.physical({"action": "sprint", "keyboard": {"w": 1}})
    records = []
    controller = gci.GCI(send=lambda e: records.append((e.keyboard.scan, clock.now)))
    app.apply_action(controller, state, lambda: False)
    assert records == [
        (gci.SCANS["shift"], 0), (gci.SCANS["z"], 0),
        (gci.SCANS["z"], 1), (gci.SCANS["shift"], 1),
    ]


def test_shared_shift_still_taps_for_dodge(clock):
    controls = app.Controls(bindings={"w": "w"}, actions={"sprint": "shift", "dodge": "shift"})
    state = controls.physical({"action": "dodge", "keyboard": {"w": 1}})
    records = []
    controller = gci.GCI(send=lambda e: records.append((e.keyboard.scan, clock.now)))
    app.apply_action(controller, state, lambda: False)
    assert records == [
        (gci.SCANS["shift"], 0), (gci.SCANS["w"], 0),
        (gci.SCANS["shift"], .12), (gci.SCANS["w"], .45),
    ]


def test_sprint_requires_movement_bindings_and_released_buttons():
    with pytest.raises(ValueError, match="directional"):
        app.Controls(bindings={"e": "e"}, actions={"sprint": "space"})
    controls = app.Controls(bindings={"w": "w"}, actions={"sprint": "space"}, buttons=["left"])
    with pytest.raises(ValueError, match="no other keys or buttons"):
        controls.physical({"action": "sprint", "keyboard": {"w": 1}, "mouse": {"button.left": 1}})


def test_oblivion_movement_and_attack(api):
    _, replies = api
    reply = wasd_action("attack", w=1, d=1)
    reply["mouse"]["move"] = [-18, 9]
    replies.append(reply)
    with openai_controller.open_client() as client:
        policy = openai_controller.OpenAIController(client, app.Controls.load("oblivion"))
        data = policy.predict(scene(), "Advance and attack")
    assert data["keyboard"]["w"] == data["keyboard"]["d"] == 1
    assert data["mouse"] == {"button.left": 1, "button.right": 0, "move": [-18, 9]}


@pytest.mark.parametrize("reply", [
    wasd_action("quickload"), wasd_action("journal", shift=1),
    wasd_action("toggle_sneak", w=1), wasd_action("jump", w=1, s=1),
    wasd_action("none", e=1),
])
def test_oblivion_unsupported_actions_and_combinations(api, reply):
    _, replies = api
    replies.append(reply)
    with openai_controller.open_client() as client:
        policy = openai_controller.OpenAIController(client, app.Controls.load("oblivion"))
        with pytest.raises(ValueError):
            policy.predict(scene(), "Open the gate")


@pytest.mark.parametrize("actions", [
    {"none": "e"}, {"jump": "f5"}, {"jump": "w"}, {"attack": "button.extra"},
    {"jump": "e", "interact": "e"},
    {"sprint": "button.left"}, {"sprint": "ctrl_l"}, {"sprint": "w"},
    {"jump": "space", "sprint": "space"},
    {"dodge": "space", "sprint": "space", "jump": "space"},
])
def test_action_bindings_reject_invalid_targets(actions):
    with pytest.raises(ValueError):
        app.Controls(bindings={"w": "w"}, actions=actions)


def test_native_input_layout_and_rejection(monkeypatch):
    assert set(gci.SCANS) == gci.KEYS | gci.ACTION_KEYS
    assert gci.ct.sizeof(gci.Input) == (40 if gci.ct.sizeof(gci.ct.c_void_p) == 8 else 28)
    user32 = Mock()
    user32.SendInput.return_value = 0
    monkeypatch.setattr(gci.ct, "WinDLL", Mock(return_value=user32))
    controller = gci.GCI(send=native_sender())
    with pytest.raises(OSError, match="Windows rejected SendInput"):
        controller.process({"keyboard": {"w": 1}})
    assert not controller.held
    count, _, size = user32.SendInput.call_args.args
    assert count == 1 and size == gci.ct.sizeof(gci.Input)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 0.

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            assert 0 < seconds <= .01
            self.now += seconds

    fake = Clock()
    monkeypatch.setattr(app, "time", fake)
    return fake


def test_modifier_and_step_outlast_tap(clock):
    records = []
    controller = gci.GCI(send=lambda e: records.append((e.keyboard.scan, e.keyboard.flags, clock.now)))
    app.apply_action(controller, {"keyboard": {"w": 1, "shift": 1, "e": 1}}, lambda: False, .65)
    assert [(key, flags) for key, flags, _ in records] == [
        (0x2A, 8), (0x11, 8), (0x12, 8), (0x12, 10), (0x11, 10), (0x2A, 10)
    ]
    assert [t for _, _, t in records] == pytest.approx([0, 0, 0, .12, .65, .65])
    assert not controller.held


def test_stop_releases_movement_and_guard_early(clock, events):
    controller = gci.GCI(focused=lambda: clock.now < .05)
    app.apply_action(controller, {"keyboard": {"w": 1}, "mouse": {"button.right": 1}},
                     lambda: clock.now >= .05)
    assert clock.now == pytest.approx(.05)
    assert [e.keyboard.flags for e in events if e.type == 1] == [8, 10]
    assert [e.mouse.flags for e in events if e.type == 0] == [8, 16]
    assert not controller.held


def test_pointer_outside_game_blocks_click_and_cleans_up(events):
    controller = gci.GCI(pointer_inside=lambda: False)
    with pytest.raises(RuntimeError, match="outside"):
        app.apply_action(controller, {"keyboard": {"d": 1}, "mouse": {"button.left": 1}}, lambda: False)
    assert [(e.type, e.keyboard.flags) for e in events] == [(1, 8), (1, 10)]
    assert not controller.held


def test_failed_key_down_releases_only_successful_presses(events):
    def send(event):
        if event.keyboard.scan == 0x11:
            raise OSError("input rejected")
        events.append(event)

    controller = gci.GCI(send=send)
    with pytest.raises(OSError, match="rejected"):
        app.apply_action(controller, {"keyboard": {"w": 1, "shift": 1}}, lambda: False)
    assert [(e.keyboard.scan, e.keyboard.flags) for e in events] == [(0x2A, 8), (0x2A, 10)]
    assert not controller.held


def test_classic_window_class_skips_editor(monkeypatch):
    def identify(hwnd, buffer, length):
        buffer.value = "Oblivion" if hwnd.value == 42 else "Editor"
        return len(buffer.value)

    monkeypatch.setattr(capture.user32, "GetClassNameW", identify)
    classic = app.Controls.load("oblivion-classic")
    titles = {43: "Oblivion", 42: "Oblivion"}
    assert capture.resolve_window(classic.title, titles, window_class=classic.window_class) == 42
    del titles[42]
    with pytest.raises(ValueError, match="No matching"):
        capture.resolve_window(classic.title, titles, window_class=classic.window_class)


@pytest.mark.parametrize("args", [
    ["--input-test"], ["--input-test", "--auto", "--apply"], ["--move-ms", "119"],
    ["--sprint-ms", "499"], ["--sprint-ms", "1501"],
    ["--move-ms", "1501"], ["--input-test", "--apply", "--image", "capture.jpg"]
])
def test_invalid_live_options(monkeypatch, args, events):
    monkeypatch.setattr(sys, "argv", ["app.py", *args])
    with pytest.raises(SystemExit) as error:
        app.main()
    assert error.value.code == 2 and not events


def test_local_input_test_without_api(monkeypatch, events, capsys, clock):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(app, "open_client", Mock(side_effect=AssertionError))
    monkeypatch.setattr(capture, "resolve_window", lambda *args, **kw: 42)
    image = np.random.default_rng(8).integers(0, 256, (360, 640, 3), dtype=np.uint8)

    def frames(hwnd, stop):
        yield np.zeros_like(image), time.monotonic() + 1
        for dx in (0, -6, 0, -10, 0):
            yield np.roll(image, dx, axis=1), time.monotonic() + 1

    monkeypatch.setattr(capture, "window_frames", frames)
    monkeypatch.setattr(sys, "argv", ["app.py", "--profile", "oblivion-classic", "--input-test", "--apply"])
    app.main()
    assert capsys.readouterr().out.count("opposite motion detected") == 2
    assert [e.mouse.dx for e in events if e.type == 0] == [24, -24]
    assert [(e.keyboard.scan, e.keyboard.flags) for e in events if e.type == 1] == [
        (0x20, 8), (0x20, 10), (0x1E, 8), (0x1E, 10)
    ]
    assert input_test.horizontal_shift(np.zeros_like(image), image) is None
    assert input_test.horizontal_shift(image, image[1:]) is None


def test_capture_waits_for_action_then_collects_fresh_frame(monkeypatch, clock):
    monkeypatch.setattr(capture, "time", clock)
    monkeypatch.setattr(capture.user32, "IsWindow", Mock(return_value=True))
    monkeypatch.setattr(capture.user32, "IsIconic", Mock(return_value=False))
    monkeypatch.setattr(capture.user32, "IsWindowVisible", Mock(return_value=True))
    session = Mock()
    callbacks = {}
    session.event.side_effect = lambda callback: callbacks.update({callback.__name__: callback})
    monkeypatch.setattr(capture, "WindowsCapture", Mock(return_value=session))
    control = session.start_free_threaded.return_value
    stop = Mock(return_value=False)

    def deliver():
        frame = Mock(frame_buffer=np.full((8, 8, 4), int(clock.now * 10), np.uint8))
        callbacks["on_frame_arrived"](frame, control)
        return False

    control.is_finished.side_effect = deliver
    frames = window_frames(42, interval=1, stop=stop)
    image, stamp = next(frames)
    assert stamp == 0 and image.shape == (8, 8, 3)
    clock.now = 1.2
    stop.reset_mock()
    callbacks["on_frame_arrived"](Mock(frame_buffer=None), control)
    stop.assert_called_once()
    clock.now = 1.5
    image, stamp = next(frames)
    assert stamp == 1.5 and np.all(image == 15)
    control.is_finished.side_effect = None
    control.is_finished.return_value = False
    frames.close()
    control.stop.assert_called_once()
