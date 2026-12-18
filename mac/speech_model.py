"""Offline voice weights are private, size- and digest-pinned, and never auto-downloaded."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import secrets
import stat
from threading import Event
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


@dataclass(frozen=True)
class Model:
    name: str
    url: str
    size: int
    digest: str


_FILE = "ggml-large-v3-turbo-q5_0.bin"
LARGE_TURBO = Model(
    _FILE,
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/"
    "fb5ed9369c26eaf08392504d8446da431e0fffb9/" + _FILE,
    574_041_195,
    "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
)
BLOCK = 1024 * 1024
_HOSTS = frozenset((
    "huggingface.co", "cas-bridge.xethub.hf.co", "cas-bridge.xethub-eu.hf.co",
    "cdn-lfs.huggingface.co", "cdn-lfs.hf.co", "cdn-lfs-us-1.hf.co", "cdn-lfs-eu-1.hf.co",
    "us.aws.cdn.hf.co", "us.gcp.cdn.hf.co",
))


class InstallError(Exception):
    """A user-readable model operation error."""


class Cancelled(InstallError):
    pass


def _check_cancel(cancel: Event) -> None:
    if cancel.is_set():
        raise Cancelled("Model installation canceled.")


def _allow_url(url: str) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in _HOSTS or parsed.port not in (None, 443)
            or parsed.username or parsed.password):
        raise InstallError("The download redirected outside the trusted model host.")


class _TrustedRedirect(HTTPRedirectHandler):
    max_redirections = 4
    max_repeats = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _allow_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_model(url: str):
    _allow_url(url)
    return build_opener(_TrustedRedirect()).open(
        Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "Bofrot-Offline-Model/1"}),
        timeout=12,
    )


def _read_flags() -> int:
    # Keep platform-specific flags off the module import path for Windows test discovery.
    return os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


def _open_dir(folder: Path, create=False) -> int:
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(folder, _read_flags() | os.O_DIRECTORY)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise InstallError("The speech-model folder must be private to this Mac user.")
    return fd


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _checked_file(fd: int, model: Model):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_size != model.size or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise InstallError("The local speech model has an unexpected size or unsafe permissions.")
    return _fingerprint(info)


def open_verified(folder: Path, model: Model, fingerprint) -> int:
    """Open the same inode previously SHA-256 verified; caller owns the descriptor."""
    directory = _open_dir(folder)
    fd = None
    try:
        fd = os.open(model.name, _read_flags() | os.O_NONBLOCK, dir_fd=directory)
        if _checked_file(fd, model) != fingerprint:
            raise InstallError("The offline model changed. Reopen Offline Speech Model to verify it again.")
        result, fd = fd, None
        return result
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


def verify(folder: Path, model: Model, cancel: Event):
    directory = _open_dir(folder)
    try:
        fd = os.open(model.name, _read_flags() | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as local:
            stamp = _checked_file(local.fileno(), model)
            digest = sha256()
            for chunk in iter(lambda: local.read(BLOCK), b""):
                _check_cancel(cancel)
                digest.update(chunk)
            _check_cancel(cancel)
            if stamp != _checked_file(local.fileno(), model) or digest.hexdigest() != model.digest:
                raise InstallError("The offline model failed verification. Reinstall it before using voice.")
            return stamp
    finally:
        os.close(directory)


def install(folder: Path, model: Model, cancel: Event, progress, *, opener=_open_model):
    """Fetch only after explicit confirmation. No partial becomes an installed model."""
    directory = _open_dir(folder, create=True)
    partial = None
    try:
        free = os.fstatvfs(directory)
        if free.f_bavail * free.f_frsize < model.size + 64 * 1024 * 1024:
            raise InstallError("Not enough free disk space for the model and its download buffer.")
        _check_cancel(cancel)
        partial = ".download-" + secrets.token_hex(16)
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        digest = sha256()
        count = 0
        deadline = monotonic() + 3600
        with os.fdopen(fd, "wb") as target, opener(model.url) as source:
            if source.status != 200:
                raise InstallError("The model server did not return a full download.")
            length = source.headers.get("Content-Length")
            if length is not None and length != str(model.size):
                raise InstallError("The model server returned the wrong download size.")
            read = getattr(source, "read1", source.read)  # respect per-read timeout
            while True:
                _check_cancel(cancel)
                if monotonic() > deadline:
                    raise InstallError("The download timed out. You can try again.")
                chunk = read(BLOCK)
                if not chunk:
                    break
                count += len(chunk)
                if count > model.size:
                    raise InstallError("The download exceeded the expected size.")
                target.write(chunk)
                digest.update(chunk)
                progress(count)
            if count != model.size or digest.hexdigest() != model.digest:
                raise InstallError("Downloaded model failed its size or SHA-256 check.")
            target.flush()
            os.fchmod(target.fileno(), 0o400)
            os.fsync(target.fileno())
            original = _checked_file(target.fileno(), model)
            _check_cancel(cancel)
            os.replace(partial, model.name, src_dir_fd=directory, dst_dir_fd=directory)
            partial = None
            stamp = _checked_file(target.fileno(), model)
            published = _fingerprint(os.stat(model.name, dir_fd=directory, follow_symlinks=False))
            if original[:4] != stamp[:4] or published != stamp:
                raise InstallError("The downloaded model changed while it was being saved.")
            return stamp
    finally:
        if partial is not None:
            try:
                os.unlink(partial, dir_fd=directory)
            except FileNotFoundError:
                pass
        os.close(directory)
