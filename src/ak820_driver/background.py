from __future__ import annotations

import json
import os
import pwd
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioCaptureError, PulseAudioLevelSource, default_monitor_source
from .controller import AK820Controller
from .hidraw import HidrawError
from .lyrics import SpotifyLyricsTracker
from .protocol import Rgb, parse_rgb


@dataclass(frozen=True)
class DaemonConfig:
    style: str = "type1"
    lyrics_overlay: bool = False
    color_mode: str = "random"
    fixed_color: Rgb = Rgb(255, 0, 0)
    gain: float = 3.0
    fps: float = 90.0
    source: str | None = None


def target_user_ids() -> tuple[int, int]:
    uid_text = os.environ.get("SUDO_UID") or os.environ.get("AK820_USER_UID") or str(os.getuid())
    gid_text = os.environ.get("SUDO_GID") or os.environ.get("AK820_USER_GID")
    try:
        uid = int(uid_text)
    except ValueError:
        uid = os.getuid()
    try:
        gid = int(gid_text) if gid_text is not None else pwd.getpwuid(uid).pw_gid
    except (KeyError, ValueError):
        gid = os.getgid()
    return uid, gid


def target_user_home() -> Path:
    uid, _ = target_user_ids()
    try:
        return Path(pwd.getpwuid(uid).pw_dir)
    except KeyError:
        return Path.home()


def runtime_dir() -> Path:
    uid, _ = target_user_ids()
    base = Path(os.environ.get("AK820_RUNTIME_DIR", Path("/tmp") / f"ak820-{uid}"))
    path = base / "ak820-driver"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        path = Path("/tmp") / f"ak820-{uid}" / "ak820-driver"
        path.mkdir(parents=True, exist_ok=True)
    return path


def state_dir() -> Path:
    path = target_user_home() / ".config" / "ak820-driver"
    path.mkdir(parents=True, exist_ok=True)
    _chown_target(path)
    return path


def config_path() -> Path:
    return state_dir() / "config.json"


def pid_path() -> Path:
    return runtime_dir() / "daemon.pid"


def log_path() -> Path:
    return runtime_dir() / "daemon.log"


def service_path() -> Path:
    return Path("/etc/systemd/system/ak820-driver.service")


def service_name() -> str:
    return service_path().name


def _chown_target(path: Path) -> None:
    if os.geteuid() != 0:
        return
    uid, gid = target_user_ids()
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


def _rgb_to_hex(color: Rgb) -> str:
    return f"#{color.red:02x}{color.green:02x}{color.blue:02x}"


def config_to_dict(config: DaemonConfig) -> dict[str, object]:
    return {
        "style": config.style,
        "lyrics_overlay": config.lyrics_overlay,
        "color_mode": config.color_mode,
        "fixed_color": _rgb_to_hex(config.fixed_color),
        "gain": config.gain,
        "fps": config.fps,
        "source": config.source,
    }


def config_from_dict(data: dict[str, object]) -> DaemonConfig:
    style = str(data.get("style") or "type1")
    if style == "type1text":
        style = "type1"
        lyrics_overlay = True
    else:
        lyrics_overlay = bool(data.get("lyrics_overlay", False))
    if style not in {"type1", "type2"}:
        style = "type1"

    color_mode = str(data.get("color_mode") or "random")
    if color_mode not in {"random", "fixed"}:
        color_mode = "random"

    fixed_color_value = str(data.get("fixed_color") or "#ff0000")
    try:
        fixed_color = parse_rgb(fixed_color_value)
    except ValueError:
        fixed_color = Rgb(255, 0, 0)

    try:
        gain = float(data.get("gain", 3.0))
    except (TypeError, ValueError):
        gain = 3.0
    try:
        fps = float(data.get("fps", 90.0))
    except (TypeError, ValueError):
        fps = 90.0

    source_value = data.get("source")
    source = str(source_value) if source_value else None
    return DaemonConfig(
        style=style,
        lyrics_overlay=lyrics_overlay,
        color_mode=color_mode,
        fixed_color=fixed_color,
        gain=max(0.1, min(20.0, gain)),
        fps=max(1.0, min(180.0, fps)),
        source=source,
    )


def read_config() -> DaemonConfig:
    path = config_path()
    if not path.exists():
        return DaemonConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DaemonConfig()
    if not isinstance(data, dict):
        return DaemonConfig()
    return config_from_dict(data)


def write_config(config: DaemonConfig) -> Path:
    path = config_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(config_to_dict(config), ensure_ascii=True, indent=2), encoding="utf-8")
    _chown_target(tmp)
    tmp.replace(path)
    _chown_target(path)
    return path


def read_pid() -> int | None:
    try:
        return int(pid_path().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def is_process_running(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _cmdline_is_daemon(parts: set[str]) -> bool:
    return "daemon" in parts and "run" in parts and any(part.endswith("ak820ctl") for part in parts)


def is_daemon_running(pid: int | None) -> bool:
    if not is_process_running(pid):
        return False
    assert pid is not None
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return True
    parts = {part.decode(errors="ignore") for part in cmdline if part}
    return _cmdline_is_daemon(parts)


def discover_daemon_pids() -> list[int]:
    pids: list[int] = []
    proc = Path("/proc")
    try:
        entries = list(proc.iterdir())
    except OSError:
        return pids
    current_pid = os.getpid()
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            pid = int(entry.name)
        except ValueError:
            continue
        if pid == current_pid:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        parts = {part.decode(errors="ignore") for part in cmdline if part}
        if _cmdline_is_daemon(parts):
            pids.append(pid)
    return sorted(set(pids))


def _remember_pid(pid: int | None) -> None:
    if not pid:
        return
    try:
        pid_path().write_text(str(pid), encoding="utf-8")
    except OSError:
        pass


def is_autostart_service_active() -> bool:
    if not service_path().exists():
        return False
    try:
        result = subprocess.run(
            ["systemctl", "is-active", "--quiet", service_name()],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False
    return result.returncode == 0


def autostart_service_pid() -> int | None:
    if not service_path().exists():
        return None
    try:
        result = subprocess.run(
            ["systemctl", "show", "--property", "MainPID", "--value", service_name()],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    try:
        pid = int(result.stdout.strip() or "0")
    except ValueError:
        return None
    return pid or None


def daemon_status() -> dict[str, object]:
    pid = read_pid()
    pid_running = is_daemon_running(pid)
    service_active = is_autostart_service_active()
    service_pid = autostart_service_pid() if service_active else None
    discovered = discover_daemon_pids()
    fallback_pid = discovered[0] if discovered else None
    active_pid = pid if pid_running else service_pid or fallback_pid
    if active_pid and not pid_running:
        _remember_pid(active_pid)
    return {
        "running": pid_running or service_active or bool(discovered),
        "pid": active_pid,
        "config": config_path(),
        "log": log_path(),
        "runtime": runtime_dir(),
        "service": service_path(),
        "autostart": service_path().exists(),
        "service_active": service_active,
    }


def install_autostart(config: DaemonConfig, hidraw: str | None = None, transport: str = "auto") -> Path:
    if os.geteuid() != 0:
        raise PermissionError("autostart install needs root; run with sudo")
    write_config(config)
    uid, gid = target_user_ids()
    root = Path(__file__).resolve().parents[2]
    executable = root / "bin" / "ak820ctl"
    argv = [sys.executable, str(executable)]
    if hidraw:
        argv.extend(["--hidraw", hidraw])
    if transport != "auto":
        argv.extend(["--transport", transport])
    argv.extend(["daemon", "run"])
    exec_start = " ".join(_systemd_quote(part) for part in argv)
    content = f"""[Unit]
Description=AK820 background lighting daemon
After=multi-user.target sound.target

[Service]
Type=simple
WorkingDirectory={root}
Environment=AK820_USER_UID={uid}
Environment=AK820_USER_GID={gid}
Environment=PYTHONUNBUFFERED=1
ExecStart={exec_start}
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""
    path = service_path()
    path.write_text(content, encoding="utf-8")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", service_name()], check=True)
    return path


def uninstall_autostart() -> bool:
    if os.geteuid() != 0:
        raise PermissionError("autostart uninstall needs root; run with sudo")
    path = service_path()
    subprocess.run(["systemctl", "disable", "--now", service_name()], check=False)
    existed = path.exists()
    if existed:
        path.unlink()
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    return existed


def _systemd_quote(value: str) -> str:
    if not value or any(char.isspace() or char in "'\\" for char in value):
        return "'" + value.replace("'", "'\\''") + "'"
    return value


def start_daemon(config: DaemonConfig, hidraw: str | None = None, transport: str = "auto") -> tuple[int | None, bool]:
    write_config(config)
    pid = read_pid()
    if is_daemon_running(pid):
        return pid, False
    if is_autostart_service_active():
        return autostart_service_pid(), False
    discovered = discover_daemon_pids()
    if discovered:
        _remember_pid(discovered[0])
        return discovered[0], False

    root = Path(__file__).resolve().parents[2]
    executable = root / "bin" / "ak820ctl"
    argv = [sys.executable, str(executable)]
    if hidraw:
        argv.extend(["--hidraw", hidraw])
    if transport != "auto":
        argv.extend(["--transport", transport])
    argv.extend(["daemon", "run"])

    with log_path().open("ab") as log_file:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    pid_path().write_text(str(process.pid), encoding="utf-8")
    return process.pid, True


def stop_daemon(timeout: float = 2.0, hidraw: str | None = None, transport: str = "auto", reset_lighting: bool = True) -> bool:
    stopped = False
    service_was_active = is_autostart_service_active()
    service_pid = autostart_service_pid() if service_was_active else None
    if service_path().exists() and os.geteuid() == 0:
        result = subprocess.run(["systemctl", "stop", service_name()], check=False)
        stopped = service_was_active and (result.returncode == 0 or not is_autostart_service_active())
    candidates = [read_pid(), service_pid, *discover_daemon_pids()]
    for pid in sorted({candidate for candidate in candidates if candidate}):
        if not is_daemon_running(pid):
            continue
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not is_process_running(pid):
                stopped = True
                break
            time.sleep(0.05)
        stopped = stopped or not is_process_running(pid)

    if stopped and reset_lighting:
        _reset_lighting_after_stop(hidraw, transport)
    return stopped


def _reset_lighting_after_stop(hidraw: str | None, transport: str) -> None:
    try:
        config = read_config()
        color = config.fixed_color if config.color_mode == "fixed" else Rgb(255, 255, 255)
        AK820Controller(hidraw, transport=transport).set_evision_light(6, color, brightness=5, speed=2)
    except (HidrawError, OSError, ValueError) as exc:
        print(f"daemon stop reset skipped: {exc}", flush=True)


def run_daemon(hidraw: str | None = None, transport: str = "auto") -> int:
    pid_path().write_text(str(os.getpid()), encoding="utf-8")
    if not config_path().exists():
        write_config(DaemonConfig())

    running = True

    def _stop(_signum, _frame) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    controller = AK820Controller(hidraw, transport=transport)
    print(f"daemon started pid={os.getpid()} config={config_path()}", flush=True)
    try:
        while running:
            try:
                _run_daemon_once(controller, lambda: running)
            except (AudioCaptureError, HidrawError, OSError) as exc:
                if not running:
                    break
                print(f"daemon waiting: {exc}", flush=True)
                time.sleep(3.0)
    finally:
        try:
            if read_pid() == os.getpid():
                pid_path().unlink()
        except OSError:
            pass
        print("daemon stopped", flush=True)
    return 0


def _run_daemon_once(controller: AK820Controller, should_run) -> None:
    from .cli import _music_driver_style_frame, _music_status_line, _overlay_text_word

    current = read_config()
    source = current.source or default_monitor_source()
    chunk_ms = max(5, round(1000 / current.fps))
    type_state = [0.0, 0.0, 0.0]
    type_peak = [0.0, 0.0, 0.0]
    type_radius = 0.0
    lyrics = SpotifyLyricsTracker() if current.lyrics_overlay else None
    audio_stream_started = False
    frame = 0
    last_status = 0.0
    last_config_mtime = 0.0

    with PulseAudioLevelSource(source=source, chunk_ms=chunk_ms) as audio:
        for bands in audio.bands():
            if not should_run():
                break

            try:
                mtime = config_path().stat().st_mtime
            except OSError:
                mtime = 0.0
            if mtime != last_config_mtime:
                previous = current
                current = read_config()
                if current.style != previous.style:
                    type_state = [0.0, 0.0, 0.0]
                    type_peak = [0.0, 0.0, 0.0]
                    type_radius = 0.0
                if current.lyrics_overlay != previous.lyrics_overlay:
                    lyrics = SpotifyLyricsTracker() if current.lyrics_overlay else None
                last_config_mtime = mtime

            values = [bands.bass * current.gain, bands.mid * current.gain, bands.high * current.gain]
            type1_like = current.style == "type1"
            silent_type1 = type1_like and max(values) < 0.015
            for index, value in enumerate(values):
                scale = 0.38 if type1_like else 1.0
                value = max(0.0, min(1.0, value * scale))
                if silent_type1:
                    type_state[index] = 0.0
                elif value >= type_state[index]:
                    type_state[index] = value
                else:
                    release = 0.42 if type1_like else 0.78
                    type_state[index] = type_state[index] * release + value * (1.0 - release)
                peak_decay = 0.70 if type1_like else 0.93
                type_peak[index] = 0.0 if silent_type1 else max(type_state[index], type_peak[index] * peak_decay)

            if type1_like:
                target_radius = _daemon_type1_target_radius(type_state)
                if silent_type1:
                    type_radius = 0.0
                elif target_radius > type_radius:
                    type_radius = min(target_radius, type_radius + 0.056)
                else:
                    type_radius = max(target_radius, type_radius - 0.016)
            else:
                type_radius = max(type_state)

            table, _ = _music_driver_style_frame(
                current.style,
                type_state,
                type_peak,
                frame,
                type_radius,
                color_mode=current.color_mode,
                fixed_color=current.fixed_color,
            )
            active_word = None
            lyrics_error = None
            if lyrics is not None:
                active_word, lyrics_error = lyrics.update()
                if active_word:
                    table = _overlay_text_word(table, active_word)

            if not audio_stream_started:
                result = controller.set_audio_stream(table)
                audio_stream_started = True
            else:
                result = controller.update_audio_stream(table)

            now = time.monotonic()
            if now - last_status >= 2.0:
                print(_music_status_line(type_state, result.device, active_word, lyrics_error), flush=True)
                last_status = now
            frame += 1


def _daemon_type1_target_radius(values: list[float]) -> float:
    weighted = values[0] * 0.52 + values[1] * 0.28 + values[2] * 0.20
    punch = max(values)
    level = max(weighted, punch * 0.82) + max(0.0, punch - 0.45) * 0.18
    if level < 0.035:
        return 0.0
    normalized = max(0.0, min(1.0, (level - 0.035) / 0.965))
    return min(1.0, 0.36 + normalized ** 1.25 * 0.64)
