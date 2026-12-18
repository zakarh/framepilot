# framepilot

Experimental project - May not work as expected.

framepilot sends a game screenshot and a goal to the OpenAI Responses API
to choose the next move. It checks the response against your allowed controls
and prints the proposed keyboard and mouse inputs as JSON.

**Preview is the default.** Only `--apply` sends input to the game. Live
capture and input require Windows. You can [preview a saved screenshot](#preview-a-saved-screenshot)
on other platforms too.

Each model request uploads the image and objective to OpenAI and may incur
charges, even in preview. framepilot sets `store=False` on each request.

| Mode | Flags | Calls OpenAI | Sends game input |
| --- | --- | --- | --- |
| Preview a window once | No extra flags | Yes | No |
| Preview a saved screenshot | `--image PATH` | Yes | No |
| Preview repeated decisions | `--auto` | Yes | No |
| Apply one decision | `--apply` | Yes | Yes |
| Autoplay | `--auto --apply` | Yes | Yes |
| Check controls locally | `--input-test --apply` | No | Yes |

## Quick start

### Set up on Windows

Open PowerShell in the project directory. Create a Python 3 virtual
environment, install the dependencies and list visible windows. These
steps work without an API key.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py --list
```

### Set your API key

If `OPENAI_API_KEY` is unset, enter your [OpenAI API key](https://platform.openai.com/api-keys)
at the masked prompt. This sets the key for the current PowerShell session.
framepilot reads environment variables directly and does not load `.env` files.
You can skip this step for the [local input test](#test-the-controls-locally).

```powershell
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "OpenAI API key" -AsSecureString)).Password
```

### Preview a live window

With Oblivion Classic running and a game loaded, preview the next move.
Use `--prompt` to override the [profile's default objective](#game-profiles).

```powershell
.\.venv\Scripts\python.exe app.py --profile oblivion-classic --prompt "Look around for the cell door"
```

### Preview a saved screenshot

Replace `gameplay.png` with the path to your own gameplay screenshot.
The game can be closed. Use `--image` for a single preview without a
window title, `--auto` or `--apply`.

```powershell
.\.venv\Scripts\python.exe app.py --image gameplay.png --profile elden-ring
```

On macOS or Linux, use the same profile with a local Python environment.
Set `OPENAI_API_KEY` in your shell before running the preview.

```sh
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python app.py --image gameplay.png --profile elden-ring
```

### Read the output

This Elden Ring preview shows W and Space with a small camera adjustment.
Both a forward roll and a sprint use these keys. Check stderr for
`Dodge requested.` or `Sprint requested for 1000 ms.` The example is
formatted for readability.

```json
{
  "keyboard": {
    "w": 1, "a": 0, "s": 0, "d": 0, "shift": 0,
    "e": 0, "f": 0, "space": 1, "x": 0, "q": 0, "r": 0,
    "up": 0, "down": 0, "left": 0, "right": 0, "g": 0, "esc": 0
  },
  "mouse": {"move": [3, -1], "button.left": 0, "button.right": 0}
}
```

Each decision produces one JSON line on stdout. Parse it to get the
dictionary accepted by [`GCI.process(data)`](gci.py).
A `1` means pressed and a `0` means released. Mouse movement is relative
`[dx, dy]`, with positive values moving right and down. Status messages and
errors go to stderr.

## Game profiles

Choose a profile with `--profile` and check its bindings against your game
settings before enabling input. All three profiles use WASD for movement.

| Game | Profile | Default objective | Interact | Jump | Mouse limit per axis |
| --- | --- | --- | --- | --- | --- |
| Oblivion (2006) | [oblivion-classic](profiles/oblivion-classic.json) | Follow the active quest or find an exit | Space | E | 100 counts |
| Oblivion Remastered | [oblivion](profiles/oblivion.json) | Approach the gate | E | Space | 18 counts |
| Elden Ring | [elden-ring](profiles/elden-ring.json) | Approach the nearest visible landmark safely | E | F | 18 counts |

All three profiles allow up to one named action alongside movement and aiming.
framepilot maps the action to its physical input before printing the JSON.
For example, `interact` sets `space` to `1` in Classic and `e` to `1` in
Remastered and Elden Ring.

### Elden Ring on foot

The profile uses the [default PC bindings](https://www.shacknews.com/article/128968/elden-ring-controls-and-pc-keybindings).
With the game running, preview a sprint toward a visible destination.
Add `--apply` to send the selected inputs.

```powershell
.\.venv\Scripts\python.exe app.py --profile elden-ring --sprint-ms 1000 --prompt "Sprint toward the Site of Grace if the path is clear"
```

- **Sprint** — The `sprint` action holds Space and a WASD direction together
  for 1000 ms by default. Set `--sprint-ms` from 500 to 1500 to change the
  duration. Each sprint ends before the next decision. Autoplay skips a
  sprint if the remaining session time is too short.
- **Dodge** — The `dodge` action taps Space for 120 ms to roll with a
  direction or backstep while standing still. X toggles crouch.
- **Combat** — Q toggles target lock. Left click attacks and right click uses
  the left-hand equipment. Shift with left click performs a strong attack.
  Shift with right click activates a skill.
- **Equipment** — The arrow keys cycle spells (Up), items (Down) and weapons
  (Left and Right). R uses the selected item. G opens the map and Esc opens
  the menu. The profile asks the model to use these actions only on request.

### Create a custom profile

Save this example as `my-game.json`. Replace `Game Window` with the title
from `--list`. This profile lets the model move with WASD, aim and press E
to interact.

```json
{
  "title": "Game Window",
  "prompt": "Approach the door and open it.",
  "bindings": {"w": "w", "a": "a", "s": "s", "d": "d"},
  "actions": {"interact": "e"},
  "look": 18
}
```

```powershell
.\.venv\Scripts\python.exe app.py --profile .\my-game.json
```

`bindings` maps the model's keys to physical keys. For example, `"w": "up"`
maps W to the up arrow. Set `look` to limit mouse movement per axis (0–100
counts). A value of `0` disables aiming.

To enable sprinting, add `"sprint": "shift"` to `actions` if Shift is free.
A sprint requires at least one WASD or arrow direction and allows camera
movement. Extra keys and mouse buttons must be released. Each action needs
its own physical input, except that `dodge` and `sprint` may share a key.
The [Elden Ring profile](profiles/elden-ring.json) shows how to bind both to Space.

## Live input on Windows

**Switch away from the game to stop input.** You can also press Ctrl+C in
PowerShell. With `--apply`, framepilot requests focus once and gives you
10 seconds to focus the game if needed. It checks focus before sending
input and requires the pointer to be inside the game for button presses.

### Test the controls locally

Load a game, close menus and stand somewhere with room to move sideways.
This test sends real input and keeps the frames in memory on your PC.

```powershell
.\.venv\Scripts\python.exe app.py --profile oblivion-classic --input-test --apply
```

The test turns the camera right and left, then holds D and A for 300 ms
each. Your position may change. Look for **opposite motion detected** for
both Camera and Keyboard. If either result is **inconclusive**, try a more
detailed view, check for obstacles and verify your bindings.

### Start autoplay

This runs for up to one minute. Omit `--apply` to preview the same session
without sending input.

```powershell
.\.venv\Scripts\python.exe app.py --profile oblivion-classic --auto --apply --seconds 60
```

- `--auto` runs for 30 seconds by default, at most one request per second.
  API latency and input duration affect the actual pace. framepilot releases
  held inputs before requesting another decision and on interruption.
- `--move-ms` sets the normal hold time for WASD, the arrow keys, Shift and
  the right mouse button (default 450 ms, range 120–1500). The `sprint` action
  uses `--sprint-ms` for both movement and the sprint key. Other keys and
  buttons get a 120 ms tap. Each mouse movement is sent once.
- framepilot uses Windows [SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
  with US QWERTY scan codes. Idle decisions send no input. framepilot rejects
  actions based on frames more than five seconds old.

## Other windows and models

For a quick preview without a profile, replace `Game Window` with an exact
title or a unique substring from `--list`. Use `--help` for the full list of
options.

```powershell
.\.venv\Scripts\python.exe app.py "Game Window" --prompt "Move toward the door" --keys w,a,s,d --look 18
```

Without a profile, only the four arrow keys are enabled by default. Use
`--keys` for letters, digits, arrows, `space` or `shift`, `--buttons left,right,middle`
for mouse buttons and `--look N` for aiming (0–100 counts per axis). When
using `--profile`, configure these controls in the JSON file.

To choose a model with image input and Structured Outputs, use `--model MODEL_ID`
or set `OPENAI_MODEL`. The command-line option takes precedence. The configured
fallback is `gpt-6.3-astra` with low reasoning effort.

## Troubleshooting

- **No matching window or multiple matches** — Run
  `.\.venv\Scripts\python.exe app.py --list` and use the full title. The
  Classic profile also checks the `Oblivion` window class to exclude editors
  with the profile open.
- **No WGC frame or blank image** — Keep the game visible and rendering.
  Try windowed mode and check the title with `--list`. Profiles skip blank frames.
- **Windows rejected SendInput** — Run PowerShell and the game at the same
  privilege level, then repeat the local input test.
- **HTTP 429** — Follow the reported wait time for a temporary rate limit.
  For quota errors, check your API credit balance and spending limits.
  framepilot does not retry old frames.

## Tests

The Windows test suite generates its own screenshots and simulates the API,
window capture and desktop input. It runs without a game or API key.

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

## License

[MIT](LICENSE)
