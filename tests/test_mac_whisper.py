"""Unit tests for the optional macOS offline Whisper model and MacListener backend."""
from __future__ import annotations

from hashlib import sha256
import io
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

if sys.platform != "darwin":
    raise unittest.SkipTest("macOS only")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication, QMessageBox
import numpy as np

from mac import speech_model as M
from mac.speech_model_dialog import SpeechModelDialog
from mac.voice import MacListener
from mac.whisper_local import DYLIB_NAME, LocalDecoder, LocalRecorder, decoder_available, find_dylib
from data.settings import DEFAULTS
from voice.controller import VoiceController
from voice.whisper import BLOCK, MAX_S, RATE, WhisperEars


def _fixture_model(payload: bytes) -> M.Model:
    return M.Model(
        "ggml-fixture.bin",
        "https://huggingface.co/ggerganov/whisper.cpp/resolve/deadbeef/ggml-fixture.bin",
        len(payload),
        sha256(payload).hexdigest(),
    )


class _FakeResponse(io.BytesIO):
    def __init__(self, data: bytes, length: int | None = None) -> None:
        super().__init__(data)
        self.status = 200
        self.headers = {"Content-Length": str(len(data) if length is None else length)}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class SpeechModelTests(unittest.TestCase):
    def test_untrusted_hosts_and_schemes_rejected(self):
        for bad in (
            "http://huggingface.co/model.bin",
            "https://evil.example/model.bin",
            "https://user:pass@huggingface.co/model.bin",
            "https://huggingface.co:8443/model.bin",
        ):
            with self.assertRaises(M.InstallError):
                M._allow_url(bad)

    def test_install_verify_open_and_tamper_detection(self):
        payload = b"whisper-fixture-bytes" * 64
        model = _fixture_model(payload)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Speech Models"
            seen_progress: list[int] = []
            cancel = threading.Event()
            stamp = M.install(
                folder,
                model,
                cancel,
                seen_progress.append,
                opener=lambda _url: _FakeResponse(payload),
            )
            self.assertEqual(seen_progress[-1], len(payload))
            self.assertEqual((folder / model.name).read_bytes(), payload)
            self.assertEqual(M.verify(folder, model, cancel), stamp)

            fd = M.open_verified(folder, model, stamp)
            try:
                self.assertEqual(os.read(fd, len(payload)), payload)
            finally:
                os.close(fd)

            # Cancel leaves no partial or installed model.
            other = Path(tmp) / "Canceled"
            stop = threading.Event()
            stop.set()
            with self.assertRaises(M.Cancelled):
                M.install(other, model, stop, lambda _n: None, opener=lambda _url: _FakeResponse(payload))
            self.assertFalse((other / model.name).exists())

            # Tampered content fails verification.
            bad_folder = Path(tmp) / "Tampered"
            with self.assertRaises(M.InstallError):
                M.install(
                    bad_folder,
                    model,
                    cancel,
                    lambda _n: None,
                    opener=lambda _url: _FakeResponse(b"X" * len(payload)),
                )
            self.assertFalse((bad_folder / model.name).exists())

    def test_rejects_world_readable_model_dir(self):
        payload = b"abc"
        model = _fixture_model(payload)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Public"
            folder.mkdir(mode=0o755)
            with self.assertRaises(M.InstallError):
                M.install(folder, model, threading.Event(), lambda _n: None, opener=lambda _url: _FakeResponse(payload))


class _FakeDecoder:
    def __init__(self, ready: bool = True, text: str = "hello world", error: Exception | None = None, *,
                 prepare_error: Exception | None = None) -> None:
        self._ready = ready
        self._text = text
        self._error = error
        self._prepare_error = prepare_error
        self.calls: list[int] = []

    def available(self) -> bool:
        return self._ready

    def prepare(self, _cancel) -> None:
        if self._prepare_error is not None:
            raise self._prepare_error

    def decode(self, samples_int16: np.ndarray, _cancel=None) -> str:
        self.calls.append(int(samples_int16.size))
        if self._error is not None:
            raise self._error
        return self._text


class _FakeStream:
    def __init__(self, feed, blocks: list[np.ndarray]) -> None:
        self._feed = feed
        self._blocks = blocks
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        for block in self._blocks:
            self._feed(block)

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    app = QCoreApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class MacListenerOfflineWhisperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_default_is_opt_out_and_does_not_start_even_with_installed_model(self):
        self.assertIs(DEFAULTS['mac_offline_voice'], False)
        stream = Mock(side_effect=AssertionError("must not open a microphone"))
        listener = MacListener(local_recorder=LocalRecorder(_FakeDecoder(), stream_factory=stream))
        errors: list[str] = []
        listener.error.connect(errors.append)
        self.assertFalse(listener.available)
        listener.begin_hold()
        listener.listen_once()
        self.assertEqual(errors, ["needs_key", "needs_key"])
        stream.assert_not_called()

    def test_unavailable_model_or_decoder_never_starts_a_microphone(self):
        stream = Mock(side_effect=AssertionError("must not open a microphone"))
        listener = MacListener(offline_enabled=lambda: True, local_recorder=LocalRecorder(
            _FakeDecoder(ready=False), stream_factory=stream))
        errors: list[str] = []
        listener.error.connect(errors.append)
        listener.listen_once()
        self.assertEqual(errors, ["offline_model"])
        stream.assert_not_called()

    def test_hold_to_talk_transcribes_speech_locally(self):
        quiet = np.zeros(BLOCK, dtype=np.int16)
        loud = np.full(BLOCK, 4000, dtype=np.int16)
        # Calibrate noise floor, then speak for ~0.45s.
        blocks = [quiet] * 12 + [loud] * 15
        streams: list[_FakeStream] = []
        decoder = _FakeDecoder(ready=True, text="Please move left.")
        rec = LocalRecorder(decoder, stream_factory=lambda feed: (s := _FakeStream(feed, blocks), streams.append(s))[0])
        listener = MacListener(offline_enabled=lambda: True, local_recorder=rec)

        states: list[bool] = []
        heard: list[str] = []
        errors: list[str] = []
        listener.listening.connect(states.append)
        listener.heard.connect(heard.append)
        listener.error.connect(errors.append)

        self.assertTrue(listener.available)
        listener.begin_hold()
        self.assertTrue(_wait_until(lambda: True in states))
        listener.end_hold()
        self.assertTrue(_wait_until(lambda: bool(heard)))
        self.assertEqual(heard, ["Please move left."])
        self.assertEqual(errors, [])
        self.assertEqual(states, [True, False])
        self.assertTrue(streams[0].stopped and streams[0].closed)
        self.assertTrue(decoder.calls and decoder.calls[0] > 0)

    def test_silence_returns_empty_without_calling_decoder(self):
        quiet = np.zeros(BLOCK, dtype=np.int16)
        decoder = _FakeDecoder(ready=True, text="should not run")
        rec = LocalRecorder(decoder, stream_factory=lambda feed: _FakeStream(feed, [quiet] * 15))
        listener = MacListener(offline_enabled=lambda: True, local_recorder=rec)
        heard: list[str] = []
        listener.heard.connect(heard.append)

        listener.begin_hold()
        self.assertTrue(_wait_until(lambda: rec.busy))
        listener.end_hold()
        self.assertTrue(_wait_until(lambda: len(heard) == 1))
        self.assertEqual(heard, [""])
        self.assertEqual(decoder.calls, [])

    def test_cancel_emits_no_text_and_does_not_decode(self):
        loud = np.full(BLOCK, 4000, dtype=np.int16)
        decoder = _FakeDecoder(ready=True, text="should not emit")
        rec = LocalRecorder(decoder, stream_factory=lambda feed: _FakeStream(feed, [loud] * 15))
        listener = MacListener(offline_enabled=lambda: True, local_recorder=rec)
        heard: list[str] = []
        listener.heard.connect(heard.append)

        listener.begin_hold()
        self.assertTrue(_wait_until(lambda: rec.busy))
        listener.cancel()
        self.assertTrue(_wait_until(lambda: not rec.busy))
        self.assertEqual(heard, [])
        self.assertEqual(decoder.calls, [])

    def test_frozen_decoder_never_loads_env_user_data_or_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            other = folder / DYLIB_NAME  # user folder and legacy env override
            other.write_bytes(b"untrusted")
            contents = folder / "Bofrot.app" / "Contents"
            framework = contents / "Frameworks"
            framework.mkdir(parents=True)
            exe = contents / "MacOS" / "Bofrot"
            exe.parent.mkdir()
            exe.touch()
            bundled = framework / DYLIB_NAME
            with patch.object(sys, "frozen", False, create=True), patch.object(sys, "executable", str(exe)):
                bundled.touch()
                self.assertIsNone(find_dylib())
                bundled.unlink()
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)), \
                    patch.dict(os.environ, {"BOFROT_WHISPER_LIB": str(other)}):
                self.assertIsNone(find_dylib())
                bundled.symlink_to(other)
                self.assertIsNone(find_dylib())
                bundled.unlink()
                bundled.touch()
                self.assertEqual(find_dylib(), bundled.resolve())

    def test_decoder_availability_requires_arm64_supported_macos_and_loadable_binary(self):
        with patch("mac.whisper_local.platform.machine") as machine, \
                patch("mac.whisper_local.platform.mac_ver") as version, \
                patch("mac.whisper_local._load_dylib") as load:
            machine.return_value = "x86_64"
            version.return_value = ("15.1", (), "")
            self.assertFalse(decoder_available())
            load.assert_not_called()
            machine.return_value = "arm64"
            version.return_value = ("14.3.1", (), "")
            self.assertFalse(decoder_available())
            load.assert_not_called()
            version.return_value = ("14.4", (), "")
            load.side_effect = RuntimeError("missing decoder")
            self.assertFalse(decoder_available())
            load.side_effect = None
            self.assertTrue(decoder_available())


class LocalDecoderContextTests(unittest.TestCase):
    def setUp(self):
        self.model = _fixture_model(b"test model bytes")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "Speech Models"
        self.folder.mkdir(mode=0o700)
        self.path = self.folder / self.model.name
        self.replace_model(b"test model bytes")
        self.decoder = LocalDecoder(self.folder)
        self.lib = Mock()
        self.lib.bofrot_whisper_has_signal.return_value = 1
        self.lib.bofrot_whisper_open_fd.side_effect = self.open_fd
        self.lib.bofrot_whisper_decode_context.side_effect = self.transcribe
        self.decoder._lib = self.lib
        self.timer = patch("mac.whisper_local.threading.Timer")
        self.mock_timer = self.timer.start()
        self.addCleanup(self.timer.stop)
        self.addCleanup(self.decoder._drop_context)
        model = patch.object(M, "LARGE_TURBO", self.model)
        model.start()
        self.addCleanup(model.stop)
        self.samples = np.ones(RATE, dtype=np.int16)

    def replace_model(self, data):
        new = self.folder / "replacement"
        new.write_bytes(data)
        new.chmod(0o600)
        new.replace(self.path)

    def open_fd(self, fd):
        self.assertEqual(os.read(fd, self.model.size), b"test model bytes")
        return self.lib.bofrot_whisper_open_fd.call_count

    @staticmethod
    def transcribe(_ctx, _pcm, _count, result, _size):
        result.value = b"local text"
        return 1

    def test_reuses_verified_context_and_ignores_stale_idle_timer(self):
        first, second = Mock(), Mock()
        self.mock_timer.side_effect = [first, second]
        self.assertEqual(self.decoder.decode(self.samples), "local text")
        self.assertEqual(self.decoder.decode(self.samples), "local text")
        self.lib.bofrot_whisper_open_fd.assert_called_once()
        first.cancel.assert_called_once()
        with patch("mac.whisper_local.threading.current_thread", return_value=first):
            self.decoder._expire_context()
        self.lib.bofrot_whisper_close.assert_not_called()
        with patch("mac.whisper_local.threading.current_thread", return_value=second):
            self.decoder._expire_context()
        self.lib.bofrot_whisper_close.assert_called_once_with(1)

    def test_changed_model_is_reverified_and_tampered_model_never_decodes(self):
        self.decoder.decode(self.samples)
        self.replace_model(b"test model bytes")
        self.decoder.decode(self.samples)
        self.assertEqual(self.lib.bofrot_whisper_open_fd.call_count, 2)
        self.lib.bofrot_whisper_close.assert_called_once_with(1)
        self.replace_model(b"test model bytes".upper())
        with self.assertRaises(M.InstallError):
            self.decoder.decode(self.samples)
        self.assertEqual(self.lib.bofrot_whisper_decode_context.call_count, 2)
        self.lib.bofrot_whisper_close.assert_called_with(2)

    def test_silence_and_cancel_do_not_load_a_context(self):
        self.lib.bofrot_whisper_has_signal.return_value = 0
        self.assertEqual(self.decoder.decode(self.samples), "")
        stop = threading.Event()
        stop.set()
        self.assertEqual(self.decoder.decode(self.samples, stop), "")
        self.lib.bofrot_whisper_open_fd.assert_not_called()

    def test_decode_error_releases_context(self):
        self.lib.bofrot_whisper_decode_context.side_effect = None
        self.lib.bofrot_whisper_decode_context.return_value = -1
        with self.assertRaises(RuntimeError):
            self.decoder.decode(self.samples)
        self.lib.bofrot_whisper_close.assert_called_once_with(1)


class OfflineVoiceRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    @staticmethod
    def controller(listener, offline=True):
        ctl = VoiceController.__new__(VoiceController)
        ctl.app = SimpleNamespace(settings={"mac_offline_voice": offline})
        ctl.listener = listener
        ctl.whisper = Mock(busy=False)
        ctl.whisper.ready.return_value = True  # shared or Groq, same hosted path
        ctl._wake_timer = Mock(isActive=Mock(return_value=False))
        ctl._ptt_poll = Mock(isActive=Mock(return_value=False))
        ctl.stop = Mock()
        return ctl

    def test_default_mac_and_windows_keep_hosted_route(self):
        local = Mock(busy=False)
        for mac, offline in ((True, False), (False, True)):
            with self.subTest(mac=mac), patch('voice.controller.MAC', mac):
                ctl = self.controller(local, offline)
                ctl._mic_clicked()
                ctl.whisper.listen_once.assert_called_once_with()
                local.listen_once.assert_not_called()

    def test_offline_mode_uses_only_local_backend_even_with_hosted_service(self):
        quiet = np.zeros(BLOCK, dtype=np.int16)
        loud = np.full(BLOCK, 4000, dtype=np.int16)
        blocks = [quiet] * 12 + [loud] * (int(MAX_S * RATE / BLOCK) - 12)
        decoder = _FakeDecoder(text='A long local dictation')
        recorder = LocalRecorder(decoder, stream_factory=lambda feed: _FakeStream(feed, blocks))
        listener = MacListener(offline_enabled=lambda: True, local_recorder=recorder)
        ctl = self.controller(listener)
        heard = []
        listener.heard.connect(heard.append)
        with patch('voice.controller.MAC', True), patch('brain.shared.speech') as shared_speech:
            ctl._ptt_down()
            self.assertTrue(_wait_until(lambda: bool(heard)))
            self.assertEqual(heard, ['A long local dictation'])
            self.assertTrue(20 * RATE < decoder.calls[0] <= MAX_S * RATE)
            ctl.whisper.ready.assert_not_called()
            ctl.whisper.begin_hold.assert_not_called()
            shared_speech.assert_not_called()

    def test_offline_mode_fails_before_capture_when_model_invalid(self):
        stream = Mock(side_effect=AssertionError('must not open a microphone'))
        decoder = _FakeDecoder(prepare_error=M.InstallError('bad model checksum'))
        listener = MacListener(offline_enabled=lambda: True, local_recorder=LocalRecorder(decoder, stream_factory=stream))
        ctl = self.controller(listener)
        errors = []
        listener.error.connect(errors.append)
        with patch('voice.controller.MAC', True), patch('brain.shared.speech') as shared_speech:
            ctl._mic_clicked()
            self.assertTrue(_wait_until(lambda: bool(errors)))
            self.assertEqual(errors, ['offline_model'])
            self.assertEqual(decoder.calls, [])
            stream.assert_not_called()
            ctl.whisper.ready.assert_not_called()
            ctl.whisper.listen_once.assert_not_called()
            shared_speech.assert_not_called()

    def test_offline_mode_blocks_queued_hosted_callbacks(self):
        ctl = self.controller(Mock())
        ctl.app.chat = Mock()
        ctl.app.handle_text = Mock()
        ctl.app.say = Mock()
        with patch('voice.controller.MAC', True), patch.object(ctl, 'sender', return_value=ctl.whisper):
            ctl._heard('stale hosted transcript')
            ctl._partial('stale hosted transcript')
            ctl._error('server')
            ctl._listening(True)
        self.assertEqual(ctl.app.chat.mock_calls, [])
        ctl.app.handle_text.assert_not_called()
        ctl.app.say.assert_not_called()

    def test_offline_mode_blocks_pending_hosted_capture_open(self):
        ears = WhisperEars(lambda: None, capture_enabled=lambda: False)
        with patch('sounddevice.InputStream', side_effect=AssertionError('must not open a microphone')) as stream:
            ears._safe_open()  # warmup worker already queued before opting in
            ears.begin_hold()
            stream.assert_not_called()
            self.assertIsNone(ears._stream)
            self.assertFalse(ears.busy)

    def test_delayed_callbacks_do_not_start_recording_after_enabling_offline_mode(self):
        listener = Mock(busy=False)
        ctl = self.controller(listener, offline=False)
        settings = ctl.app.settings
        ctl.app.settings = SimpleNamespace(get=settings.get, set=settings.__setitem__)
        ctl.app.chat = Mock(isVisible=Mock(return_value=False))
        ctl.app.life = Mock(state='awake', busy=Mock(return_value=False))
        ctl.app.pet = Mock(isVisible=Mock(return_value=True))
        ctl.app.commands = Mock()
        ctl.app.say = Mock()
        ctl.app._alerting = False
        ctl.wake = None
        ctl.speaking_sid = None
        ctl._back_timer = Mock()
        ctl._back_from, ctl._back_by = time.monotonic() - 1, time.monotonic() + 5
        ctl._follow_up = False
        with patch('voice.controller.MAC', True):
            self.assertTrue(ctl.set_offline_voice(True))
            self.assertTrue(ctl.offline_voice)
            ctl._yes_when_free()
            ctl._say_yes()
            ctl._listen_after_wake()
            ctl._back_to_you()
            self.assertFalse(ctl.in_conversation)
            ctl.in_conversation = True  # guard also protects a stale follow-up flag
            ctl._listen_for_reply()
        listener.listen_once.assert_not_called()
        ctl.whisper.listen_once.assert_not_called()
        ctl.app.say.assert_not_called()

    def test_offline_mode_does_not_enter_hands_free_or_wake_training(self):
        listener = Mock(busy=False)
        ctl = self.controller(listener)
        ctl.wake = Mock()
        ctl._learning = 1
        with patch('voice.controller.MAC', True):
            ctl._listen_for_name(True)
            ctl._woke()
            ctl.learn_next()
        ctl.wake.set_on.assert_called_once_with(False)
        ctl.whisper.set_tap.assert_called_once_with(None)
        ctl.whisper.listen_once.assert_not_called()
        listener.listen_once.assert_not_called()


class SpeechModelDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_dialog_requires_confirmation_and_updates_state(self):
        payload = b"fixture"
        model = _fixture_model(payload)
        installed: list[bool] = []
        states: list[bool] = []

        def fake_verify(_folder, _model, _cancel):
            raise FileNotFoundError

        def fake_install(_folder, _model, _cancel, progress):
            installed.append(True)
            progress(len(payload))
            return ("stamp",)

        with tempfile.TemporaryDirectory() as tmp:
            dlg = SpeechModelDialog(
                Path(tmp),
                model=model,
                installer=fake_install,
                verifier=fake_verify,
                on_changed=states.append,
            )
            dlg.show()
            self.assertTrue(_wait_until(lambda: dlg.state == "missing"))
            with patch("mac.speech_model_dialog.QMessageBox.question", return_value=QMessageBox.StandardButton.Cancel):
                dlg._approve_download()
            self.assertEqual(installed, [])
            with patch("mac.speech_model_dialog.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
                dlg._approve_download()
            self.assertTrue(_wait_until(lambda: dlg.ready))
            self.assertEqual(installed, [True])
            self.assertTrue(states[-1])
            self.assertEqual(dlg.note, 'Model verified. Turn on Offline voice in Settings to use it.')
            dlg.close()


if __name__ == "__main__":
    unittest.main()
