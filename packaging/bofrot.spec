# PyInstaller recipe: `pyinstaller packaging/bofrot.spec` makes dist/Bofrot/Bofrot.exe (or dist/Bofrot.app)
import platform
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent
sys.path.insert(0, str(ROOT))

datas = [(str(ROOT / "assets" / d), f"assets/{d}") for d in ("anim", "sprites", "wake")]
datas += [(str(ROOT / "assets" / "bofrot.ico"), "assets"), (str(ROOT / "LICENSE"), "."),
          (str(ROOT / "packaging" / "THIRD-PARTY.txt"), ".")]
binaries, hidden = [], []
for package in ("sherpa_onnx",):
    d, b, h = collect_all(package)
    datas, binaries, hidden = datas + d, binaries + b, hidden + h
for package in ("brain", "character", "data", "features", "ui", "voice"):      # many are imported only when needed
    hidden += collect_submodules(package)
if sys.platform == "darwin":
    hidden += collect_submodules("mac")
    decoder = ROOT / "build" / "offline-whisper" / "libBofrotWhisperDecode.dylib"
    if platform.machine() == "arm64" and decoder.is_file():
        binaries.append((str(decoder), "."))
        datas.append((str(ROOT / "native" / "macos" / "OpenAI-Whisper-LICENSE"), "."))
        datas.append((str(decoder.with_name("whisper.cpp-LICENSE")), "."))
if sys.platform == "win32":
    hidden += collect_submodules("winrt") + ["pyttsx3.drivers.sapi5", "comtypes.stream"]

a = Analysis([str(ROOT / "main.py")], pathex=[str(ROOT)], datas=datas, binaries=binaries, hiddenimports=hidden,
             excludes=["tkinter", "unittest.mock", "PIL", "setuptools", "pip", "PySide6.QtQml", "PySide6.QtQuick"])
# Qt parts he never uses: the software OpenGL renderer and translations.
a.binaries = [b for b in a.binaries if "opengl32sw" not in b[0].lower()]
a.datas = [d for d in a.datas if "translations" not in d[0].replace("\\", "/").split("/")]
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="Bofrot", console=False, upx=False,
          icon=str(ROOT / "assets" / "bofrot.ico"))
files = COLLECT(exe, a.binaries, a.datas, name="Bofrot", upx=False)
if sys.platform == "darwin":
    import version
    BUNDLE(files, name="Bofrot.app", icon=str(ROOT / "assets" / "bofrot.ico"), bundle_identifier="com.ramzyq.bofrot",
           version=version.VERSION, info_plist={
               "LSUIElement": True,                                  # he lives on the desktop, not in the Dock
               "NSHighResolutionCapable": True,
               "NSMicrophoneUsageDescription": "So Bofrot can hear you when you talk to him.",
               "NSAppleEventsUsageDescription": "So Bofrot can borrow your desktop icons (he only moves them, and puts "
                                                "them back) and control your music when you ask."})
