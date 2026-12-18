<div align="center">

<img src="docs/bofrot.png" alt="Bofrot expressions: idle, waving, happy, smug, asleep, and dizzy" width="680" />

# Bofrot

**A small robot that lives on your desktop — animated, chatty, helpful, and a bit of a thief. For Windows and Mac.**

*Talk to him, pat him, focus with him, or let him roam across your screen.*

[Download](#download) · [Quick Start](#quick-start) · [Controls](#controls--shortcuts) · [Features](#features) · [Performance](#performance) · [Privacy](#privacy--data) · [Development](#development) · [Contributing](#contributing)

`Windows 10 / 11` &nbsp;·&nbsp; `macOS` &nbsp;·&nbsp; `Python 3.11+` &nbsp;·&nbsp; [MIT Licence](LICENSE)

</div>

<br />

<table>
  <tr>
    <td align="center" width="25%">
      <h3>Voice-First</h3>
      Local <b>"Hey Bofrot"</b> wake word, push-to-talk, synced mouth, and cute robot voice.
    </td>
    <td align="center" width="25%">
      <h3>Smart &amp; Fast</h3>
      Instant offline commands, plus a free shared AI brain out of the box (or your own Groq/Gemini key).
    </td>
    <td align="center" width="25%">
      <h3>Featherweight</h3>
      Adaptive frame rate: <b>~0.4% CPU</b> idle, <b>~0.3%</b> asleep, zero when hidden.
    </td>
    <td align="center" width="25%">
      <h3>Private by Design</h3>
      Free brain stores nothing; your own key uses <b>DPAPI</b> (Windows) or <b>Keychain</b> (Mac). Window titles never leave your device.
    </td>
  </tr>
</table>

> [!NOTE]
> Bofrot floats on top of your windows in a transparent, frameless overlay. He blinks, tracks your cursor, runs Pomodoro focus sessions, controls media and apps, and remembers your notes, tasks, and reminders.

---

## Download

Get him from the [releases page](https://github.com/ramzyq/bofrot/releases/latest). You don't need Python.

- **Windows 10 or 11:** `Bofrot-Setup.exe`. Windows may say *"Windows protected your PC"* because the app isn't signed with a paid certificate. Click **More info**, then **Run anyway**.
- **Mac with an Apple chip (M1 or newer):** `Bofrot-Mac-AppleSilicon.dmg`
- **Mac with an Intel chip:** `Bofrot-Mac-Intel.dmg`

On a Mac, drag him into **Applications** and open him. macOS will say it can't check him for the same reason. Click **Done**, then go to **System Settings → Privacy & Security** and click **Open Anyway**.

The microphone stays off until you switch it on. He chats using Bofrot's free shared AI brain with nothing to set up. Developers (or anyone who talks to him a lot) can use their own free Groq or Google Gemini key instead via **right-click → AI brain…**.

### On a Mac
- Hold **`Control+Option+Space`** to talk.
- Notices calls (**macOS 14.4 or newer**), dances to **Spotify** or **Apple Music** once you've let him control it, and adjusts the brightness of built-in screens.
- Two optional permissions can be switched on in **Settings → Mac**:
  - **Accessibility:** lets `"read this"` copy highlighted text and lets him maximise other apps.
  - **Screen Recording:** lets him see window titles *(he never records the screen)*.
- The Mac version is new — please report anything odd.

---

## Quick Start

> [!NOTE]
> The rest of this page is written for Windows and for running Bofrot from source.

### Requirements
- **OS:** Windows 10 or 11
- **Python:** 3.11 or newer
- **Disk space:** ~430 MB for dependencies (`PySide6-Essentials`, `pyttsx3`, `sounddevice`, `numpy`, `sherpa-onnx`, and Windows WinRT speech/media packages)
- **Microphone** *(optional, for voice input)*
- **ffmpeg** *(optional, only for regenerating clips in `tools/`)*

### Install & Run
```powershell
git clone https://github.com/ramzyq/bofrot.git
cd bofrot
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

> [!TIP]
> Run `pythonw main.py` (or `pyw main.py`) to launch without a console window. Only one instance runs at a time.

---

## Controls & Shortcuts

| Input | Action |
|---|---|
| **Click** | Pat him — he squishes and reacts |
| **Double-click** or **`Ctrl+Shift+B`** | Open chat (`Enter` sends · `Up`/`Down` recalls history · `Esc` closes) |
| **Drag / Throw** | Move him anywhere (position saved); flick to bounce him across the screen |
| **Right-click** | Menu: Hide, Hop, Chill/Sass, Voice, AI brain, Feed, Games, Settings |
| **Hold or tap `Ctrl+Space`** | Push-to-talk from anywhere (**`Control+Option+Space`** on Mac) |
| **Say `"Hey Bofrot"`** | Hands-free wake word (say it while he's talking to interrupt) |
| **Click speech bubble** | Skip typing animation / stop speaking / close bubble |
| **Tray icon** | Left-click to show or hide · right-click for the main menu |

---

## Features

### Voice, Chat & AI Brain
- **Text-to-speech:** Reads every bubble aloud via Windows SAPI5 (`pyttsx3`) with an optional cute robot-voice filter and synced mouth animation.
- **Speech-to-text:** Uses **Groq Whisper** (via the free brain or your own Groq key — fast, accurate, nothing saved) or **Windows Online Speech Recognition** without it. The local **`"Hey Bofrot"`** wake word (`sherpa-onnx`) runs completely on your device.
- **Conversation mode** *(on by default)*: Keeps listening for ~9 seconds after answering so you can follow up naturally. Say `"bye"`, `"that's all"`, or `"never mind"` to wrap up.
- **AI brain** (**right-click → AI brain…**): Built-in commands stay instant and offline; open-ended chat, `"ask ..."`, and multi-step requests route to the AI. Remembers up to 60 lasting facts about you, adopts custom personalities (`"be a dramatic little butler"` / `"be yourself"`), and refreshes his own lines in the background (capped at 15/day on the free brain or 60/day with your own key, paused while idle).
  - **Bofrot's free brain *(default)*:** Nothing to set up. Requests go through Bofrot's own small server (`server/` in this repo), which passes them to Groq (or Gemini as a backup) and stores nothing you say. Each install sends a random ID so the server can count a daily allowance that resets the next day.
  - **My own key *(for developers)*:** Pick **Groq** or **Google Gemini**, click **Get a free key…**, paste it, and click **Save**. He checks it before saving, then talks directly to that provider with no shared limit. With a Gemini key, speech-to-text still goes through the free brain.

<details>
<summary><b>Show voice, chat &amp; AI commands</b></summary>

| Try | He... |
|---|---|
| `hi`, `good morning`, `my name is Ama`, `what's my name` | Greets you and remembers your name |
| `sass mode`, `chill mode`, `be nice`, `be mean`, `switch mode` | Switches personality (every line has both versions) |
| `mute`, `voice off` / `voice on`, `stop` | Stops or starts speaking out loud |
| `talk faster`, `slow down`, `use Zira`, `what voices do you have` | Adjusts speed or switches Windows voices |
| `use your normal voice`, `robot voice on` | Toggles the cute robot-voice filter |
| `listen for hey Bofrot`, `stop listening`, `learn my voice` | Controls wake word or enrols your voice (3 tries) |
| `conversation mode off`, `keep listening` | Toggles follow-up listening |
| `what do you know about me?`, `forget that...` | Views or clears saved facts |
| `ask <question>` | Sends a prompt straight to the AI brain |
| `tell me a joke`, `fun fact`, `flip a coin`, `roll 2d20` | Light chat and quick randomness |

</details>

### Productivity & Focus
- **Reminders, notes, tasks & countdowns:** Persistent JSON lists shown on a card beside him. Overdue reminders pop up on restart.
- **Pomodoro focus timer:** 25 min focus / 5 min break / 15 min long break after 4 sessions, with a floating progress ring that survives restarts.
- **Focus guard:** Gently nudges you after ~10 seconds on distracting apps/sites (YouTube, Instagram, Reddit, games) during focus. Never closes or blocks anything.
- **Habits, weekly focus score & briefing:** Track daily streaks, get Monday focus reports, and hear today's summary with `"brief me"`.
- **Safe calculator:** Evaluates maths without `eval()`.
- **Smart nudges:** Water & stretch reminders (paused when idle, talking, or focusing), **Git nag** (uncommitted changes after 2 hours), and **Meeting mode** (goes quiet while another app uses your mic).

<details>
<summary><b>Show productivity &amp; focus commands</b></summary>

| Try | He... |
|---|---|
| `what's 45 * 12`, `15% of 200`, `2^10`, `square root of 81` | Evaluates maths safely |
| `remind me in 20 minutes to drink water`, `show reminders` | Sets, lists, or cancels reminders (`cancel reminder 2`) |
| `note: buy charger`, `show notes`, `delete note 1` | Keeps notes |
| `add task finish report`, `show tasks`, `done 1`, `clear done` | Keeps a to-do list |
| `countdown to my exam on Jan 20`, `show countdowns` | Tracks dates (major holidays built in) |
| `track gym`, `I went to the gym`, `show my habits` | Tracks daily habits and 7-day streaks |
| `start pomodoro`, `focus for 15 minutes`, `how long left` | Runs and checks focus sessions |
| `pause`, `resume`, `skip break`, `stop pomodoro` | Controls the active timer |
| `allow youtube during focus`, `focus guard off` | Customises Focus guard |
| `water every 45 minutes`, `show nudges`, `stop nudging me` | Adjusts health nudges |
| `brief me`, `focus score`, `what time is it`, `what's the date` | Daily briefing, weekly score, time & date |

</details>

### PC, Media & Text Helpers
- **Apps, folders & web:** Opens Start menu apps, websites, searches, and standard folders (`Downloads`, `Documents`, `Desktop`, `Pictures`, `Recycle Bin`).
- **Windows & system:** Close, minimise, maximise, or switch windows; show/restore desktop; volume, brightness, screenshots, and PC lock.
- **Media:** Controls Windows media playback (`play`, `pause`, `next`, `previous`, `"what's this song?"`).
- **Highlighted text:** Select text anywhere to read, translate, summarise, explain errors, or save to `Saved clips.txt`. Optional clipboard watchers (**Clipboard helper** & **Code buddy**) stay off by default.
- **Desktop cleaner & icons:** Plans reversible file sorting (`"tidy my desktop"` / `"undo tidy"`) — nothing moves until you click approve. Also locates, steals, or moves desktop icons when *Auto arrange icons* is off.

<details>
<summary><b>Show PC, media &amp; text commands</b></summary>

| Try | He... |
|---|---|
| `open vs code`, `open downloads`, `search ...`, `youtube lofi` | Launches apps, folders, and searches |
| `close chrome`, `minimise word`, `switch to spotify` | Handles open windows |
| `minimise everything`, `bring my windows back` | Clears and restores the desktop |
| `volume 40`, `mute the pc`, `brightness 60`, `lock my pc` | Sound, display, and system controls |
| `take a screenshot`, `make a folder called Notes` | Quick desktop actions |
| `play some music`, `next song`, `what's this song?` | Media controls and current track |
| `read this`, `translate this to French`, `summarise this` | Acts on highlighted or copied text |
| `explain this error`, `save this`, `show my clips` | Explains errors or saves clips |
| `tidy my desktop`, `undo tidy` | Plans and runs reversible desktop cleanup |
| `how's my PC?`, `battery`, `CPU usage`, `how much memory` | Shows CPU, RAM & battery (with visor bars) |

</details>

### Desktop Life & Personality
- **17 expressions & 10 effects:** AI-animated idle and wave clips paired with code-drawn eyes, blinking, cursor tracking, and effects (Zzz, stars, `!`, `?`, hearts, anger mark, steam, sound waves, dizzy stars, sweat).
- **Moods, sleep & sulking:** Mood reacts to pats, chats, tasks, and insults; sleeps after 10 min away (with dream bubbles); sulks if ignored while you're active; switches to low-power **Unplugged mode** on battery.
- **Motion & PC reactions:** Walks, hops, moonwalks, peeks around windows, climbs edges, perches on title bars, dances to music, and reacts to low battery, high CPU, big downloads, Wi-Fi drops, USB drives, Recycle Bin, and waking from sleep.
- **Mini-games & extras:** *Rock, paper, scissors*, *Catch Bofrot*, and *Typing race*; feeding (`"here's a bofrot"`); birthday parties; weather mood (Open-Meteo after setting a city); visits from his friend **Pip**; XP/levels/streaks; optional **Chaos mode**; and a **nightly diary** saved to `%APPDATA%\Bofrot\Bofrot diary.txt`.

> [!TIP]
> Every behaviour, nudge, and prank can be toggled individually under **right-click → Settings…**.

---

## Performance

Adaptive frame rates keep Bofrot light on battery and CPU:

| State | Trigger | Frame rate | Typical CPU* |
|---|---|---|---|
| **Active** | Hopping, dragging, wobbling | `60 fps` | — |
| **Light** | Eyes, blinks, talking, effects | `15–30 fps` | `< 1%` |
| **Calm** | Breathing only (32 cached poses/expression) | `~10 fps` | `~0.4%` |
| **Asleep** | Idle for 10+ minutes | `10 fps` | `~0.3%` |

*\*Measured on a 12-core machine at 150% display scaling. Nothing animates while hidden.*

---

## Privacy & Data

All data is saved locally as atomically written JSON in `%APPDATA%\Bofrot\` (`settings.json`, `memory.json`, `reminders.json`, `notes.json`, `todos.json`, `countdowns.json`, `pomodoro.json`), alongside `Saved clips.txt` and `Bofrot diary.txt`.

| Feature | What stays local | What leaves your device *(only when enabled)* |
|---|---|---|
| **Free AI brain** *(default)* | Built-in commands stay offline; nothing you say is stored | Prompt, personality, saved facts, tool results & a random install ID sent to Bofrot's server (`server/`), which forwards to Groq (or Gemini as a backup) *(never window titles)* |
| **Your own API key** *(optional)* | Encrypted with **DPAPI** (Windows) or stored in the **Keychain** (Mac) | Sent only to your chosen provider (Groq or Google Gemini) |
| **Wake word** | `sherpa-onnx` runs locally; keeps only 2s in memory | Nothing until triggered |
| **Voice** | Groq Whisper audio isn't saved | Speech sent to Groq Whisper (via free brain or your Groq key) or Windows Speech Recognition |
| **Clipboard helpers** | Off by default; secrets/keys ignored | Selected text sent only after you click a button |
| **Weather** | Off until you set a city | Rounded coordinates sent to Open-Meteo every 30 min |
| **Window & desktop** | Program names, icons & diary stay local | Nothing leaves your device |

---

## Development

### Run tests
```powershell
python -m unittest discover -s tests
```

### Project layout
```text
main.py            Entry point (single-instance lock, Qt app)
app.py             Wires window, tray, menu, voice, and settings together
character/         Sprites, rig, renderer, animator, faces, expressions, effects, walker
ui/                Pet window, speech bubble, cards, chat box, hotkeys, tray, settings
brain/             Command routing (Qt-free), productivity, focus, PC/voice/text, AI client
features/          Calculator, time parser, stores, Pomodoro, nudges, mood, stats, OS hooks
mac/               macOS integrations (hotkeys, Accessibility, media, icons, voice, system)
voice/             TTS, robot filter, Groq Whisper, local wake word, WinRT listener
data/              Atomic JSON storage, settings, and memory
server/            Free shared AI brain relay server (stores nothing you say)
packaging/         PyInstaller spec, Windows installer script, and Mac packaging notes
tests/             Unit tests mirroring brain/, features/, character/, mac/, server/, and voice/
assets/            Wake-word model (Apache 2.0), reference sheets, sprites, animated clips
tools/             build_sprites.py, clip_to_frames.py, build_anim.py, anim_preview.py
```

### Regenerate artwork & clips
```powershell
python tools\build_sprites.py                                  # needs numpy
python tools\clip_to_frames.py clip.mp4 assets\anim\<name>     # needs ffmpeg
python tools\build_anim.py                                     # measures frames & paints idle eyes
```

Add new clips to `CLIPS` in `tools/build_anim.py` first. The idle clip is faceless so code-drawn eyes overlay cleanly.

### Building releases
GitHub builds and tests the Windows installer and both Mac apps on every push (`.github/workflows/build.yml`). To release, update `version.py` and push a tag such as `v1.0.0` — that creates a draft release with all three downloads ready to check and publish.

To build locally:
```powershell
pip install pyinstaller
pyinstaller packaging/bofrot.spec
```

---

## Contributing

Issues and pull requests are welcome.

1. **Fork** the repo and branch for a single focused change.
2. **Keep logic Qt-free** under `brain/` and `features/` so tests stay fast and headless.
3. **Match Bofrot's voice:** write lines in plain English with both a **chill** and a **sass** version.
4. **Run the tests:** `python -m unittest discover -s tests` before opening a PR.

---

## Credits & Licence

- **Character art:** Reference sheets in `assets/references/` made with Google Gemini and cut into sprites by `tools/build_sprites.py`.
- **Animation:** Idle and wave clips made with MiniMax Hailuo (via Higgsfield) and processed with `tools/`.
- **AI & Speech:** AI chat uses Bofrot's free shared brain (`server/`) by default, or your own Groq/Google Gemini key; speech uses Groq Whisper or Windows voices/recognition; wake word uses `sherpa-onnx` (Apache 2.0).

<div align="center">
  <br />
  Released under the <b><a href="LICENSE">MIT Licence</a></b>
</div>