"""`Bofrot --check report.txt`: is everything he needs inside the download? Used when building
releases. Opens no windows, mic or network, and doesn't touch your settings."""
from __future__ import annotations

import sys
import traceback
from pathlib import Path


def _sprites() -> str:
    from character.sprites import ANIM_DIR, SPRITE_DIR
    n = len(list(SPRITE_DIR.glob("*.png"))), len(list(ANIM_DIR.glob("*/*.png")))
    assert n[0] > 5 and n[1] > 100, n
    return f"{n[0]} poses, {n[1]} frames"


def _wake() -> str:
    import numpy as np
    from voice import wake
    assert wake.available()
    wake.WakeWord.write_down(np.zeros(16000, np.int16))
    return "model runs"


def _modules() -> str:
    import app  # noqa: F401
    import sounddevice
    import ui.ai_dialog, ui.settings_window, ui.welcome  # noqa: F401, E401
    return f"app loads, {len(sounddevice.query_hostapis())} audio systems"


def _https() -> str:
    import ssl
    n = ssl.create_default_context().cert_store_stats()["x509_ca"]
    assert n or sys.platform == "win32"
    return f"{n} certificates"


def _system() -> str:
    if sys.platform == "darwin":
        from mac import hotkeys, icons, music, pc, system, voice  # noqa: F401
        assert system.memory()[2] > 1 and system.applications()
        return f"{voice.render('hello', None, 185, 3, True).size} samples of speech"
    import comtypes.client, pythoncom, pyttsx3  # noqa: F401, E401
    import winrt.windows.media.control, winrt.windows.media.speechrecognition  # noqa: F401, E401
    voice = comtypes.client.CreateObject("SAPI.SpVoice")
    return f"{voice.GetVoices().Count} voices"


def run(report: str) -> int:
    lines, bad = [], 0
    checks = [_sprites, _wake, _modules, _https, _system]
    if sys.platform == "darwin":
        from mac.whisper_local import decoder_available, find_dylib

        def _offline_decoder() -> str:
            assert decoder_available(), "bundled offline decoder could not be loaded"
            return "signed offline decoder loads without a model or microphone"

        if find_dylib() is not None:
            checks.append(_offline_decoder)
    for check in checks:
        try:
            lines.append(f"ok    {check.__name__[1:]}: {check()}")
        except Exception:
            bad += 1
            lines.append(f"FAIL  {check.__name__[1:]}\n{traceback.format_exc()}")
    Path(report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return bad
