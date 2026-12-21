"""User settings, persisted to %APPDATA%\\Bofrot\\settings.json."""
from __future__ import annotations

import copy
from typing import Any

from data.storage import load_json, save_json

FILE = "settings.json"

# Character height in screen pixels, antenna tip to feet.
SIZES = {"small": 90, "medium": 140, "large": 200}

DEFAULTS: dict[str, Any] = {
    "size": "medium",
    "mode": "chill",          # "chill" | "sass"
    "position": None,         # [x, y] of Bofrot's feet in screen coords
    "sounds": True,           # dings for reminders (settings window in stage 12)
    "nudges": {"water": 60, "stretch": 60},   # minutes between nudges; 0 or less = off
    "voice_out": True,        # read every bubble aloud
    "voice_id": None,         # a SAPI voice id; None = Windows' default voice
    "walk_around": True,      # stage 13: wanders and plays along the floor
    "time_of_day": True,      # v2: morning hello, lunch reminder, late-night nagging
    "focus_report": True,     # v2: a weekly focus score on Mondays (if you use focus sessions)
    "focus_report_week": None,
    "meeting_mode": True,     # v2: goes quiet while another app uses the microphone (a call)
    "git_nag": True,          # v2: remind me to commit (repos you're working in, read-only git)
    "morning_briefing": True, # v2: after good morning, what's on today
    "music_dance": True,      # v2: dances while music plays (watches the Windows media session)
    "friend_visits": True,    # v2: his friend Pip drops by every few hours
    "friend_next_at": None,   # v2: when Pip is next due (epoch seconds)
    "catch_best": 0,
    "typing_wpm": 35,         # v2: how fast he types in the typing race (adapts to you)
    "typing_best": 0,         # v2: your best typing race speed          # v2: best score in catch Bofrot
    "weather_mood": True,     # v2: sweats when it's hot, shivers when it's cold (once you set a city)
    "weather_place": None,    # v2: {"name", "lat", "lon"} from "my city is ..."
    "tidy_offers": True,      # v2: offers (at most weekly) to sort a messy desktop; asks before moving anything
    "tidy_offered_at": 0,
    "away_notes": True,       # v2: leaves a sticky note when you come back after a long time away
    "pc_reactions": True,     # v2: reacts to the PC (waking up, Wi-Fi, USB, downloads, volume...)
    "streaks_on": True,       # v2: focus sessions and tasks level him up and unlock tricks
    "streaks": {},            # v2: XP, streak, best streak
    "diary": True,            # v2: writes a funny diary entry about the day each evening
    "climb": True,            # v2: climbs the screen edges and hangs from the top now and then
    "peek": True,             # v2: hides behind the window you're using and peeks out
    "perch": True,            # v2: sits on the title bar of the window you're using
    "window_aware": True,     # v2: reacts to the app you're in (reads its name and title, locally)
    "hide_fullscreen": True,  # v2: steps aside while a game or video fills the screen
    "hunger_on": True,        # v2: gets hungry and asks for a bofrot
    "hunger": {},             # v2: when he was last fed
    "free_will": True,        # v2: with an AI key, writes his own lines and has thoughts of his own
    "free_will_used": None,   # v2: [date, background AI requests today]
    "free_will_sees_app": False,   # v2: his thoughts may know what sort of app you're in (sent to the AI)
    "mischief": True,         # v2: small harmless pranks
    "move_icons": True,       # v2: may really move desktop icons when he "steals" them (always puts them back)
    "borrowed_icons": {},     # v2: icons he has moved: {path: [home x, home y, now x, now y]}
    "focus_guard": True,      # v2: nags if you drift off in a focus session (uses window_aware's readings)
    "guard_extra": [],        # v2: apps and sites you said are distracting
    "guard_allowed": [],      # v2: ones you said are fine
    "clipboard_helper": False,  # v2: offers help with long text you copy (looks at the clipboard)
    "code_buddy": False,      # v2: offers to explain Python errors you copy (looks at the clipboard)
    "translate_to": "English",  # v2: for "translate this" without a language
    "chaos_mode": False,      # v2: random silliness (dancing, fake errors, hide and seek)
    "unplugged_mode": True,   # v2: shouts when the charger is pulled, then saves power on battery
    "daytime": {},            # v2: which time-of-day lines have fired (so restarts don't repeat)
    "robot_voice": True,      # robot filter over the Windows voice
    "voice_rate": 185,        # words per minute
    "wake_word": True,        # listen all the time (offline) for "Hey Bofrot"
    "wake_learned": [],       # how the wake word model writes your "Hey Bofrot" ("learn my voice")
    "conversation": True,     # after answering something you said, keep listening for a reply
    "voice_draft_only": False, # put voice transcripts in the chat box to edit instead of sending right away
    "mood": 15.0,             # -100 grumpy .. 100 over the moon (features/mood.py)
    "reduce_motion": False,   # skip character animation and bubble typing/fades
    "welcomed": True,         # False on a brand new install, until the welcome window is closed
    "mac_offline_voice": False,  # Mac: use only local speech recognition, never hosted dictation
    "mac_keys": False,        # Mac: may use Accessibility ("read this" copies, maximising windows)
    "mac_titles": False,      # Mac: may read window titles (macOS files that under Screen Recording)
    "mac_music_ok": False,    # Mac: you've allowed music control once, so he may watch what's playing
    "ai_source": "shared",    # "shared": Bofrot's free brain (brain/shared.py); "own": your own key
    "install_id": "",         # random, so the shared brain can count each install's daily allowance
    "ai_provider": "groq",
    "ai_key": "",             # encrypted with Windows DPAPI (brain/secrets.py); never plain text
}


class Settings:
    def __init__(self) -> None:
        stored = load_json(FILE, {})
        self._data = copy.deepcopy(DEFAULTS)
        if not stored:                           # someone new: the microphone stays off until they say so
            self._data.update(welcomed=False, wake_word=False)
        if isinstance(stored, dict) and stored.get("ai_key") and "ai_source" not in stored:
            self._data["ai_source"] = "own"      # had a key before the shared brain existed: keep using it
        if isinstance(stored, dict):
            self._data.update({k: v for k, v in stored.items() if k in DEFAULTS})

    def get(self, key: str) -> Any:
        return self._data.get(key, DEFAULTS.get(key))

    def set(self, key: str, value: Any, save: bool = True) -> None:
        self._data[key] = value
        if save:
            self.save()

    def save(self) -> None:
        save_json(FILE, self._data)

    @property
    def size_px(self) -> int:
        return SIZES.get(self.get("size"), SIZES["medium"])
