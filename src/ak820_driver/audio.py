from __future__ import annotations

import math
import os
import pwd
import signal
import select
import struct
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass


class AudioCaptureError(RuntimeError):
    pass


@dataclass(frozen=True)
class AudioBands:
    level: float
    bass: float
    mid: float
    high: float


def _sudo_user_ids() -> tuple[int, int] | None:
    uid = os.environ.get("SUDO_UID") or os.environ.get("AK820_USER_UID")
    gid = os.environ.get("SUDO_GID") or os.environ.get("AK820_USER_GID")
    if uid is None or gid is None:
        return None
    try:
        return int(uid), int(gid)
    except ValueError:
        return None


def _user_env() -> dict[str, str]:
    env = os.environ.copy()
    ids = _sudo_user_ids()
    if ids is None:
        return env

    uid, _ = ids
    user = pwd.getpwuid(uid)
    env["HOME"] = user.pw_dir
    env["USER"] = user.pw_name
    env["LOGNAME"] = user.pw_name
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    env.setdefault("PULSE_SERVER", f"unix:/run/user/{uid}/pulse/native")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    return env


def _demote_if_sudo() -> None:
    ids = _sudo_user_ids()
    if ids is None:
        return
    uid, gid = ids
    os.setgid(gid)
    os.setuid(uid)


def _run_user_command(command: list[str]) -> str:
    try:
        completed = subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_user_env(),
            preexec_fn=_demote_if_sudo if os.geteuid() == 0 else None,
        )
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise AudioCaptureError(f"не удалось выполнить {' '.join(command)}") from exc
    return completed.stdout.strip()


def default_monitor_source() -> str | None:
    try:
        sink = _run_user_command(["pactl", "get-default-sink"])
    except AudioCaptureError:
        return None
    return f"{sink}.monitor" if sink else None


class PulseAudioLevelSource:
    def __init__(self, source: str | None = None, rate: int = 44100, channels: int = 2, chunk_ms: int = 80) -> None:
        self.source = source
        self.rate = rate
        self.channels = channels
        self.chunk_ms = chunk_ms
        self.process: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> PulseAudioLevelSource:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self.process is not None:
            return

        source = self.source or default_monitor_source()
        command = [
            "parec",
            "--record",
            "--raw",
            "--format=s16le",
            f"--rate={self.rate}",
            f"--channels={self.channels}",
            f"--latency-msec={max(5, min(50, self.chunk_ms))}",
        ]
        if source:
            command.append(f"--device={source}")

        try:
            self.process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_user_env(),
                preexec_fn=_demote_if_sudo if os.geteuid() == 0 else None,
            )
        except FileNotFoundError as exc:
            raise AudioCaptureError("parec не найден; нужен pulseaudio-utils/pipewire-pulse") from exc

    def close(self) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None

    def levels(self) -> Iterator[float]:
        if self.process is None or self.process.stdout is None:
            raise AudioCaptureError("audio source is not open")

        bytes_per_sample = 2
        chunk_size = max(1, self.rate * self.chunk_ms // 1000) * self.channels * bytes_per_sample
        while True:
            data = self.process.stdout.read(chunk_size)
            if not data:
                stderr = b""
                if self.process.stderr is not None:
                    stderr = self.process.stderr.read() or b""
                message = stderr.decode(errors="replace").strip()
                raise AudioCaptureError(message or "audio stream ended")
            yield rms_level(data)

    def bands(self) -> Iterator[AudioBands]:
        if self.process is None or self.process.stdout is None:
            raise AudioCaptureError("audio source is not open")

        bytes_per_sample = 2
        frames = max(1, self.rate * self.chunk_ms // 1000)
        chunk_size = frames * self.channels * bytes_per_sample
        previous = (0.0, 0.0)
        fd = self.process.stdout.fileno()
        os.set_blocking(fd, False)
        buffer = bytearray()
        while True:
            select.select([fd], [], [])
            while True:
                try:
                    data = os.read(fd, max(chunk_size * 8, 65536))
                except BlockingIOError:
                    break
                if not data:
                    stderr = b""
                    if self.process.stderr is not None:
                        stderr = self.process.stderr.read() or b""
                    message = stderr.decode(errors="replace").strip()
                    raise AudioCaptureError(message or "audio stream ended")
                buffer.extend(data)

            if len(buffer) < chunk_size:
                continue

            usable = len(buffer) // chunk_size * chunk_size
            data = bytes(buffer[usable - chunk_size : usable])
            del buffer[:usable]
            if not data:
                stderr = b""
                if self.process.stderr is not None:
                    stderr = self.process.stderr.read() or b""
                message = stderr.decode(errors="replace").strip()
                raise AudioCaptureError(message or "audio stream ended")
            bands, previous = audio_bands(data, previous)
            yield bands


def rms_level(data: bytes) -> float:
    sample_count = len(data) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack_from(f"<{sample_count}h", data)
    square_sum = sum(sample * sample for sample in samples)
    rms = math.sqrt(square_sum / sample_count) / 32768.0
    return max(0.0, min(1.0, rms))


def audio_bands(data: bytes, previous: tuple[float, float] = (0.0, 0.0)) -> tuple[AudioBands, tuple[float, float]]:
    sample_count = len(data) // 2
    if sample_count == 0:
        return AudioBands(0.0, 0.0, 0.0, 0.0), previous

    samples = struct.unpack_from(f"<{sample_count}h", data)
    low_state, mid_state = previous
    level_sum = bass_sum = mid_sum = high_sum = 0.0

    for raw_sample in samples:
        sample = raw_sample / 32768.0
        low_state += 0.05 * (sample - low_state)
        mid_state += 0.25 * (sample - mid_state)
        bass = low_state
        mid = mid_state - low_state
        high = sample - mid_state
        level_sum += sample * sample
        bass_sum += bass * bass
        mid_sum += mid * mid
        high_sum += high * high

    count = float(sample_count)
    bands = AudioBands(
        level=max(0.0, min(1.0, math.sqrt(level_sum / count))),
        bass=max(0.0, min(1.0, math.sqrt(bass_sum / count) * 2.6)),
        mid=max(0.0, min(1.0, math.sqrt(mid_sum / count) * 3.6)),
        high=max(0.0, min(1.0, math.sqrt(high_sum / count) * 5.0)),
    )
    return bands, (low_state, mid_state)
