"""Optional UI dialog to download, verify, or cancel the per-user offline Whisper model."""
from __future__ import annotations

from pathlib import Path
from threading import Event, Thread
from typing import Callable

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QVBoxLayout,
)

from mac import speech_model as M


class SpeechModelDialog(QObject):
    """Confirmation-gated installer dialog for `mac.speech_model.LARGE_TURBO`."""

    progress = Signal(int)
    completed = Signal(str, str, object)

    def __init__(
        self,
        folder: Path,
        parent=None,
        *,
        model: M.Model = M.LARGE_TURBO,
        installer: Callable = M.install,
        verifier: Callable = M.verify,
        on_changed: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.folder = folder
        self.model = model
        self.installer = installer
        self.verifier = verifier
        self.on_changed = on_changed or (lambda _ready: None)
        self.state = "unknown"
        self.note = "Checking for a verified offline speech model…"
        self.stamp = None
        self.task: str | None = None
        self.cancel_event: Event | None = None
        self.progress_value = 0
        self.closed = False
        self.dialog: QDialog | None = None
        self.progress.connect(self._on_progress)
        self.completed.connect(self._on_done)

    @property
    def ready(self) -> bool:
        return self.state == "ready" and self.stamp is not None

    def check(self) -> None:
        self._launch("verify")

    def _launch(self, task: str) -> None:
        if self.task is not None or self.closed:
            return
        self.task = task
        self.cancel_event = Event()
        self.progress_value = 0
        self.note = "Verifying existing model…" if task == "verify" else "Downloading Whisper Large v3 Turbo Q5…"
        self._refresh()
        cancel = self.cancel_event

        def work() -> None:
            try:
                if task == "verify":
                    stamp = self.verifier(self.folder, self.model, cancel)
                else:
                    stamp = self.installer(self.folder, self.model, cancel, self.progress.emit)
                self.completed.emit("ready", "Model verified. Turn on Offline voice in Settings to use it.", stamp)
            except FileNotFoundError:
                self.completed.emit("missing", "No verified offline model installed.", None)
            except M.Cancelled:
                self.completed.emit("cancelled", "Download canceled. No partial model was saved.", None)
            except M.InstallError as exc:
                self.completed.emit("error", str(exc), None)
            except Exception:
                self.completed.emit("error", "Model setup failed. Check disk space and your connection.", None)

        Thread(target=work, name="bofrot-speech-model", daemon=True).start()

    def _on_progress(self, received: int) -> None:
        if not self.closed and self.task == "install" and self.model.size > 0:
            self.progress_value = min(100, int(100 * received / self.model.size))
            if self.dialog is not None:
                self.bar.setValue(self.progress_value)

    def _on_done(self, state: str, message: str, stamp) -> None:
        if self.closed:
            return
        self.task = None
        self.cancel_event = None
        self.state = state
        self.note = message
        self.stamp = stamp
        self._refresh()

    def _refresh(self) -> None:
        if self.dialog is not None:
            self.label.setText(self.note)
            self.bar.setVisible(self.task is not None)
            self.bar.setRange(0, 0 if self.task == "verify" else 100)
            if self.task == "install":
                self.bar.setValue(self.progress_value)
            self.download_btn.setVisible(not self.ready and self.task is None)
            self.verify_btn.setVisible(not self.ready and self.task is None)
            self.cancel_btn.setVisible(self.task == "install")
        self.on_changed(self.ready)

    def _approve_download(self) -> None:
        if self.task is not None or self.ready:
            return
        answer = QMessageBox.question(
            self.dialog,
            "Download offline speech model?",
            "Download Whisper Large v3 Turbo Q5 (574 MB) from Hugging Face and save it "
            "privately under Application Support for this Mac user? Bofrot verifies the "
            "SHA-256 digest before use. This download does not change your voice provider.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._launch("install")

    def cancel_download(self) -> None:
        if self.task == "install" and self.cancel_event is not None:
            self.cancel_event.set()
            self.note = "Canceling download…"
            self._refresh()

    def show(self) -> None:
        if self.dialog is None:
            self.dialog = QDialog()
            self.dialog.setWindowTitle("Offline Speech Model")
            self.dialog.setMinimumWidth(410)
            layout = QVBoxLayout(self.dialog)
            overview = QLabel(
                "Whisper Large v3 Turbo Q5 • 574 MB\n"
                "Downloads once per user. Turn on Offline voice in Settings to use it."
            )
            overview.setWordWrap(True)
            layout.addWidget(overview)
            self.label = QLabel()
            self.label.setWordWrap(True)
            layout.addWidget(self.label)
            self.bar = QProgressBar()
            layout.addWidget(self.bar)
            row = QHBoxLayout()
            self.download_btn = QPushButton("Download Model…")
            self.download_btn.clicked.connect(self._approve_download)
            row.addWidget(self.download_btn)
            self.verify_btn = QPushButton("Verify Existing")
            self.verify_btn.clicked.connect(self.check)
            row.addWidget(self.verify_btn)
            self.cancel_btn = QPushButton("Cancel Download")
            self.cancel_btn.clicked.connect(self.cancel_download)
            row.addWidget(self.cancel_btn)
            close_btn = QPushButton("Close")
            close_btn.setAutoDefault(False)
            close_btn.clicked.connect(self.dialog.close)
            row.addStretch()
            row.addWidget(close_btn)
            layout.addLayout(row)
        self._refresh()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        if self.state == "unknown" and self.task is None:
            self.check()

    def close(self) -> None:
        self.closed = True
        if self.cancel_event is not None:
            self.cancel_event.set()
        if self.dialog is not None:
            self.dialog.close()
