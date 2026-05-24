from __future__ import annotations

import ast
import json
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .audio import _demote_if_sudo, _user_env
from .controller import AK820Controller
from .input_events import find_keyboards, read_key_events_multi_timeout
from .keymap import INDEX_TO_KEY, KEY_TO_INDEX, key_index
from .protocol import AUDIOMODE_CUSTOM_RGB_BYTES, Rgb, parse_rgb


DEFAULT_IDLE_COLOR = Rgb(8, 10, 18)
TRIGGER_KEYS = {"ctrl", "alt", "shift", "win", "fn", "caps-lock"}
GLOBAL_CONTEXTS = {"global", "system", "common"}
BROWSER_APPS = {"firefox", "chrome", "chromium", "brave", "vivaldi", "browser"}
TERMINAL_APPS = {"terminal", "gnome-terminal", "konsole", "kitty", "alacritty", "wezterm", "tilix"}
EDITOR_APPS = {"code", "vscode", "codium", "zed", "sublime", "text-editor", "editor"}

KEY_ALIASES = {
    "above-tab": "grave",
    "apostrophe": "apostrophe",
    "backspace": "backspace",
    "bracketleft": "left-bracket",
    "bracketright": "right-bracket",
    "caps": "caps-lock",
    "capslock": "caps-lock",
    "cmd": "win",
    "command": "win",
    "control": "ctrl",
    "ctl": "ctrl",
    "del": "delete",
    "down": "down-arrow",
    "downarrow": "down-arrow",
    "equal": "equals",
    "escape": "esc",
    "grave": "grave",
    "hyper": "win",
    "kp-enter": "enter",
    "left": "left-arrow",
    "leftarrow": "left-arrow",
    "lwin": "win",
    "meta": "win",
    "option": "alt",
    "pagedown": "page-down",
    "pageup": "page-up",
    "pgdn": "page-down",
    "pgup": "page-up",
    "plus": "equals",
    "primary": "ctrl",
    "return": "enter",
    "right": "right-arrow",
    "rightarrow": "right-arrow",
    "rwin": "win",
    "spacebar": "space",
    "super": "win",
    "up": "up-arrow",
    "uparrow": "up-arrow",
    "windows": "win",
}

PHYSICAL_ALIASES = {
    "ctrl": ("left-ctrl", "right-ctrl"),
    "alt": ("left-alt", "right-alt"),
    "shift": ("left-shift", "right-shift"),
    "win": ("left-win",),
    "caps-lock": ("caps-lock",),
    "fn": ("fn",),
}


@dataclass(frozen=True)
class Shortcut:
    keys: frozenset[str]
    title: str
    context: str = "common"
    source: str = "built-in"

    @property
    def combo(self) -> str:
        return "+".join(sorted(self.keys, key=_combo_sort_key))


@dataclass(frozen=True)
class ShortcutState:
    pressed_names: frozenset[str]
    pressed_keys: frozenset[str]
    candidate_keys: frozenset[str]
    matched: tuple[Shortcut, ...]
    active_app: str | None


class ActiveAppDetector:
    def __init__(self, forced_app: str | None = None, interval: float = 1.0) -> None:
        self.forced_app = canonical_app(forced_app) if forced_app and forced_app not in {"auto", "all"} else forced_app
        self.interval = interval
        self._last_check = 0.0
        self._cached: str | None = None

    def current(self) -> str | None:
        if self.forced_app == "all":
            return "all"
        if self.forced_app and self.forced_app != "auto":
            return self.forced_app

        now = time.monotonic()
        if now - self._last_check < self.interval:
            return self._cached
        self._last_check = now
        self._cached = detect_active_app()
        return self._cached


def run_shortcut_help(
    *,
    hidraw: str | None = None,
    transport: str = "auto",
    event: str | None = None,
    app: str | None = None,
    config: str | None = None,
    include_system: bool = True,
    include_builtins: bool = True,
    list_only: bool = False,
    dry_run: bool = False,
    idle_color: Rgb = DEFAULT_IDLE_COLOR,
    held_color: Rgb = Rgb(0, 150, 255),
    candidate_color: Rgb = Rgb(255, 180, 0),
    match_color: Rgb = Rgb(0, 255, 120),
    restore: bool = True,
    stop_key: str = "esc",
    allow_ctrl_c_stop: bool = False,
    refresh_rate: float = 20.0,
) -> int:
    shortcuts = load_shortcuts(config_path=config, include_system=include_system, include_builtins=include_builtins)
    detector = ActiveAppDetector(app or "auto")

    if list_only:
        active_app = detector.current()
        for shortcut in visible_shortcuts(shortcuts, active_app):
            print(f"{shortcut.combo:24} {shortcut.context:12} {shortcut.title} [{shortcut.source}]")
        return 0

    devices = find_keyboards(event)
    controller = AK820Controller(hidraw, transport=transport)
    pressed_names: set[str] = set()
    previous_signature: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], str | None] | None = None
    last_frame: bytes | None = None
    last_refresh = 0.0
    refresh_interval = 1.0 / max(1.0, refresh_rate)
    audio_stream_started = False
    stop_token = normalize_key(stop_key) if stop_key else None
    previous_sigint = signal.getsignal(signal.SIGINT)
    if not allow_ctrl_c_stop:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    print(
        f"shortcut-help shortcuts={len(shortcuts)} app={app or 'auto'} devices={','.join(device.path.name for device in devices)}; {stop_key} to stop",
        flush=True,
    )

    try:
        for key_event in read_key_events_multi_timeout(devices, timeout_ms=25):
            changed = False
            if key_event is not None:
                if key_event.value == 1:
                    pressed_names.add(key_event.name)
                    changed = True
                elif key_event.value == 0:
                    pressed_names.discard(key_event.name)
                    changed = True
                else:
                    continue

            active_app = detector.current()
            state = shortcut_state(shortcuts, pressed_names, active_app)
            if key_event is not None and stop_token and key_event.value == 1 and normalize_key(key_event.name) == stop_token and state.pressed_keys <= {stop_token}:
                print("shortcut-help stopped", flush=True)
                return 0
            signature = _state_signature(state)
            now = time.monotonic()
            should_refresh = last_frame is not None and bool(state.pressed_keys) and now - last_refresh >= refresh_interval
            if signature != previous_signature:
                previous_signature = signature
                last_frame = shortcut_frame(state, idle_color, held_color, candidate_color, match_color)
                changed = True
            elif not should_refresh:
                continue

            assert last_frame is not None

            if dry_run:
                if changed:
                    print(format_state(state), flush=True)
                continue
            if not audio_stream_started:
                controller.set_audio_stream(last_frame)
                audio_stream_started = True
            else:
                controller.update_audio_stream(last_frame)
            last_refresh = now
            if changed:
                print(format_state(state), flush=True)
    finally:
        if not allow_ctrl_c_stop:
            signal.signal(signal.SIGINT, previous_sigint)
        if restore and audio_stream_started and not dry_run:
            try:
                controller.set_evision_light(6, Rgb(255, 255, 255), brightness=5, speed=2)
            except Exception as exc:
                print(f"shortcut-help restore skipped: {exc}", flush=True)
    return 0


def shortcut_state(shortcuts: list[Shortcut], pressed_names: Iterable[str], active_app: str | None) -> ShortcutState:
    pressed_name_set = frozenset(pressed_names)
    pressed_keys = frozenset(normalize_key(name) for name in pressed_name_set if normalize_key(name))
    visible = visible_shortcuts(shortcuts, active_app)
    if not (pressed_keys & TRIGGER_KEYS):
        matched = [shortcut for shortcut in visible if shortcut.keys == pressed_keys]
        if not matched:
            return ShortcutState(pressed_name_set, pressed_keys, frozenset(), tuple(), active_app)
        return ShortcutState(pressed_name_set, pressed_keys, frozenset(), tuple(matched[:8]), active_app)

    candidates: set[str] = set()
    matched: list[Shortcut] = []
    for shortcut in visible:
        if shortcut.keys == pressed_keys:
            matched.append(shortcut)
        elif pressed_keys <= shortcut.keys:
            candidates.update(shortcut.keys - pressed_keys)

    return ShortcutState(pressed_name_set, pressed_keys, frozenset(candidates), tuple(matched[:8]), active_app)


def shortcut_frame(state: ShortcutState, idle_color: Rgb, held_color: Rgb, candidate_color: Rgb, match_color: Rgb) -> bytes:
    frame = bytearray(AUDIOMODE_CUSTOM_RGB_BYTES)
    for index, name in INDEX_TO_KEY.items():
        if name is not None:
            _set_frame_index(frame, index, idle_color)

    for key in state.candidate_keys:
        for physical in physical_keys(key):
            _set_frame_key(frame, physical, candidate_color)

    for physical in state.pressed_names:
        _set_frame_key(frame, physical, held_color)

    for shortcut in state.matched:
        for key in shortcut.keys:
            for physical in physical_keys(key):
                _set_frame_key(frame, physical, match_color)

    return bytes(frame)


def format_state(state: ShortcutState) -> str:
    pressed = "+".join(sorted(state.pressed_keys, key=_combo_sort_key)) or "none"
    candidates = "+".join(sorted(state.candidate_keys, key=_combo_sort_key)) or "none"
    app = state.active_app or "unknown"
    if state.matched:
        matched = "; ".join(f"{shortcut.combo}={shortcut.title}" for shortcut in state.matched[:4])
    else:
        matched = "none"
    return f"app={app} pressed={pressed} next={candidates} matched={matched}"


def load_shortcuts(config_path: str | None = None, include_system: bool = True, include_builtins: bool = True) -> list[Shortcut]:
    shortcuts: list[Shortcut] = []
    if include_builtins:
        shortcuts.extend(builtin_shortcuts())
    if include_system:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        shortcuts.extend(hyprland_shortcuts())
        if not desktop or "gnome" in desktop:
            shortcuts.extend(gnome_shortcuts())
    shortcuts.extend(config_shortcuts(config_path))
    return _dedupe_shortcuts(shortcuts)


def visible_shortcuts(shortcuts: list[Shortcut], active_app: str | None) -> list[Shortcut]:
    if active_app == "all":
        return shortcuts
    contexts = app_contexts(active_app)
    return [shortcut for shortcut in shortcuts if shortcut.context in GLOBAL_CONTEXTS or shortcut.context in contexts]


def app_contexts(active_app: str | None) -> set[str]:
    app = canonical_app(active_app) if active_app else None
    contexts = set(GLOBAL_CONTEXTS)
    if not app:
        return contexts
    contexts.add(app)
    if app in BROWSER_APPS:
        contexts.add("browser")
    if app in TERMINAL_APPS:
        contexts.add("terminal")
    if app in EDITOR_APPS:
        contexts.add("editor")
    return contexts


def builtin_shortcuts() -> list[Shortcut]:
    specs = [
        ("ctrl+c", "Copy", "common"),
        ("ctrl+v", "Paste", "common"),
        ("ctrl+x", "Cut", "common"),
        ("ctrl+z", "Undo", "common"),
        ("ctrl+y", "Redo", "common"),
        ("ctrl+a", "Select all", "common"),
        ("ctrl+s", "Save", "common"),
        ("ctrl+f", "Find", "common"),
        ("ctrl+p", "Print or quick open", "common"),
        ("ctrl+o", "Open", "common"),
        ("ctrl+n", "New", "common"),
        ("ctrl+w", "Close tab/window", "common"),
        ("ctrl+q", "Quit", "common"),
        ("alt+tab", "Switch application", "system"),
        ("alt+shift+tab", "Switch application reverse", "system"),
        ("alt+f4", "Close window", "system"),
        ("win+a", "Show applications", "system"),
        ("win+d", "Show desktop", "system"),
        ("win+l", "Lock screen", "system"),
        ("win+tab", "Overview", "system"),
        ("win+left-arrow", "Tile window left", "system"),
        ("win+right-arrow", "Tile window right", "system"),
        ("win+up-arrow", "Maximize window", "system"),
        ("win+down-arrow", "Restore window", "system"),
        ("ctrl+alt+t", "Open terminal", "system"),
        ("shift+tab", "Focus previous", "common"),
        ("ctrl+tab", "Next tab", "common"),
        ("ctrl+shift+tab", "Previous tab", "common"),
        ("ctrl+shift+t", "Reopen closed tab", "browser"),
        ("ctrl+t", "New tab", "browser"),
        ("ctrl+l", "Address bar", "browser"),
        ("ctrl+r", "Reload", "browser"),
        ("ctrl+shift+r", "Hard reload", "browser"),
        ("ctrl+d", "Bookmark page", "browser"),
        ("ctrl+shift+delete", "Clear browsing data", "browser"),
        ("alt+left-arrow", "Back", "browser"),
        ("alt+right-arrow", "Forward", "browser"),
        ("ctrl+1", "Tab 1", "browser"),
        ("ctrl+2", "Tab 2", "browser"),
        ("ctrl+3", "Tab 3", "browser"),
        ("ctrl+4", "Tab 4", "browser"),
        ("ctrl+5", "Tab 5", "browser"),
        ("ctrl+6", "Tab 6", "browser"),
        ("ctrl+7", "Tab 7", "browser"),
        ("ctrl+8", "Tab 8", "browser"),
        ("ctrl+9", "Last tab", "browser"),
        ("ctrl+shift+c", "Copy", "terminal"),
        ("ctrl+shift+v", "Paste", "terminal"),
        ("ctrl+shift+t", "New terminal tab", "terminal"),
        ("ctrl+shift+w", "Close terminal tab", "terminal"),
        ("ctrl+l", "Clear terminal", "terminal"),
        ("ctrl+d", "End shell input", "terminal"),
        ("ctrl+p", "Quick open", "editor"),
        ("ctrl+shift+p", "Command palette", "editor"),
        ("ctrl+grave", "Toggle terminal", "editor"),
        ("ctrl+b", "Toggle sidebar", "editor"),
        ("ctrl+slash", "Toggle comment", "editor"),
        ("ctrl+shift+f", "Search workspace", "editor"),
        ("ctrl+shift+e", "Explorer", "editor"),
        ("ctrl+shift+g", "Source control", "editor"),
        ("ctrl+shift+x", "Extensions", "editor"),
    ]
    shortcuts: list[Shortcut] = []
    for combo, title, context in specs:
        shortcut = shortcut_from_combo(combo, title=title, context=context, source="built-in")
        if shortcut:
            shortcuts.append(shortcut)
    shortcuts.extend(firefox_shortcuts())
    return shortcuts


def firefox_shortcuts() -> list[Shortcut]:
    # Keep Firefox-only bindings here; the generic browser/common bindings are
    # already loaded separately and are still visible for the Firefox profile.
    specs = [
        ("f5", "Reload", "firefox"),
        ("ctrl+f5", "Reload and bypass cache", "firefox"),
        ("f3", "Find again", "firefox"),
        ("shift+f3", "Find previous", "firefox"),
        ("esc", "Stop loading or close find bar", "firefox"),
        ("f6", "Focus address bar", "firefox"),
        ("f7", "Caret browsing", "firefox"),
        ("f10", "Activate menu bar", "firefox"),
        ("shift+f10", "Context menu", "firefox"),
        ("f11", "Full screen", "firefox"),
        ("f12", "Toggle developer tools", "firefox"),
        ("ctrl+plus", "Zoom in", "firefox"),
        ("ctrl+minus", "Zoom out", "firefox"),
        ("ctrl+0", "Zoom reset", "firefox"),
        ("ctrl+left-bracket", "Back", "firefox"),
        ("ctrl+right-bracket", "Forward", "firefox"),
        ("ctrl+shift+p", "New private window", "firefox"),
        ("ctrl+shift+n", "Undo close window", "firefox"),
        ("alt+enter", "Open address or search in new foreground tab", "firefox"),
        ("alt+shift+enter", "Open address or search in new background tab", "firefox"),
        ("shift+enter", "Open address or search in new window", "firefox"),
        ("alt+d", "Focus address bar", "firefox"),
        ("ctrl+k", "Focus search bar", "firefox"),
        ("ctrl+e", "Focus address or search", "firefox"),
        ("ctrl+g", "Find again", "firefox"),
        ("ctrl+shift+g", "Find previous", "firefox"),
        ("ctrl+h", "History sidebar", "firefox"),
        ("ctrl+shift+h", "History library", "firefox"),
        ("ctrl+b", "Bookmarks sidebar", "firefox"),
        ("ctrl+shift+b", "Bookmarks toolbar", "firefox"),
        ("ctrl+shift+d", "Bookmark all tabs", "firefox"),
        ("ctrl+shift+o", "All bookmarks", "firefox"),
        ("ctrl+j", "Downloads", "firefox"),
        ("ctrl+shift+y", "Downloads", "firefox"),
        ("ctrl+shift+a", "Add-ons", "firefox"),
        ("ctrl+shift+i", "Developer tools", "firefox"),
        ("ctrl+shift+k", "Web console", "firefox"),
        ("ctrl+shift+c", "Inspector", "firefox"),
        ("ctrl+shift+s", "Take screenshot", "firefox"),
        ("ctrl+shift+e", "Network monitor", "firefox"),
        ("ctrl+shift+m", "Responsive design view", "firefox"),
        ("ctrl+u", "Page source", "firefox"),
        ("ctrl+shift+j", "Browser console", "firefox"),
        ("ctrl+i", "Page info", "firefox"),
        ("ctrl+alt+r", "Reader mode", "firefox"),
        ("ctrl+m", "Mute or unmute audio", "firefox"),
        ("ctrl+shift+page-up", "Move tab left", "firefox"),
        ("ctrl+shift+page-down", "Move tab right", "firefox"),
        ("ctrl+page-up", "Previous tab", "firefox"),
        ("ctrl+page-down", "Next tab", "firefox"),
        ("ctrl+shift+home", "Move tab to start", "firefox"),
        ("ctrl+shift+end", "Move tab to end", "firefox"),
        ("ctrl+space", "Select tab with border", "firefox"),
        ("ctrl+backspace", "Delete word left", "firefox"),
        ("ctrl+delete", "Delete word right", "firefox"),
        ("ctrl+left-arrow", "Move one word left", "firefox"),
        ("ctrl+right-arrow", "Move one word right", "firefox"),
        ("ctrl+home", "Move to beginning of text", "firefox"),
        ("ctrl+end", "Move to end of text", "firefox"),
        ("ctrl+shift+z", "Redo", "firefox"),
        ("ctrl+shift+delete", "Clear browsing data", "firefox"),
        ("ctrl+shift+r", "Hard reload", "firefox"),
        ("ctrl+enter", "Open search from field", "firefox"),
        ("ctrl+shift+enter", "Open search in new foreground tab", "firefox"),
        ("ctrl+alt+p", "Presentation mode in PDF viewer", "firefox"),
        ("ctrl+alt+g", "Focus page number in PDF viewer", "firefox"),
    ]
    shortcuts: list[Shortcut] = []
    for combo, title, context in specs:
        shortcut = shortcut_from_combo(combo, title=title, context=context, source="mozilla-firefox")
        if shortcut:
            shortcuts.append(shortcut)
    return shortcuts


def gnome_shortcuts() -> list[Shortcut]:
    shortcuts: list[Shortcut] = []
    for schema in ("org.gnome.desktop.wm.keybindings", "org.gnome.settings-daemon.plugins.media-keys"):
        try:
            output = _run_user(["gsettings", "list-recursively", schema], timeout=1.5)
        except RuntimeError:
            continue
        for line in output.splitlines():
            parts = line.split(" ", 2)
            if len(parts) != 3:
                continue
            _, action, value = parts
            for combo in _binding_values(value):
                shortcut = shortcut_from_combo(combo, title=action.replace("-", " "), context="system", source="gsettings")
                if shortcut:
                    shortcuts.append(shortcut)

    shortcuts.extend(_gnome_custom_shortcuts())
    return shortcuts


def hyprland_shortcuts() -> list[Shortcut]:
    try:
        data = json.loads(_run_user(["hyprctl", "binds", "-j"], timeout=1.5))
    except (RuntimeError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []

    shortcuts: list[Shortcut] = []
    for item in data:
        if not isinstance(item, dict) or item.get("mouse") or item.get("catch_all"):
            continue
        key = str(item.get("key") or "").strip()
        if not key:
            continue
        combo_parts = [*_hyprland_modifiers(item.get("modmask")), key]
        title = str(item.get("description") or item.get("dispatcher") or item.get("arg") or "hyprland shortcut")
        shortcut = shortcut_from_combo("+".join(combo_parts), title=title, context="system", source="hyprland")
        if shortcut:
            shortcuts.append(shortcut)
    return shortcuts


def _hyprland_modifiers(value: object) -> list[str]:
    try:
        mask = int(value or 0)
    except (TypeError, ValueError):
        return []
    modifiers: list[str] = []
    if mask & 4:
        modifiers.append("ctrl")
    if mask & 8:
        modifiers.append("alt")
    if mask & 1:
        modifiers.append("shift")
    if mask & 64:
        modifiers.append("win")
    return modifiers


def _gnome_custom_shortcuts() -> list[Shortcut]:
    try:
        value = _run_user(["gsettings", "get", "org.gnome.settings-daemon.plugins.media-keys", "custom-keybindings"], timeout=1.5)
    except RuntimeError:
        return []
    paths = _binding_values(value)
    shortcuts: list[Shortcut] = []
    for path in paths:
        schema = f"org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:{path}"
        try:
            name = _strip_gsettings_string(_run_user(["gsettings", "get", schema, "name"], timeout=1.0)) or "custom shortcut"
            binding = _strip_gsettings_string(_run_user(["gsettings", "get", schema, "binding"], timeout=1.0))
        except RuntimeError:
            continue
        shortcut = shortcut_from_combo(binding, title=name, context="system", source="gsettings-custom")
        if shortcut:
            shortcuts.append(shortcut)
    return shortcuts


def config_shortcuts(config_path: str | None = None) -> list[Shortcut]:
    path = Path(config_path) if config_path else default_shortcut_config_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    entries = data.get("shortcuts", data) if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return []

    shortcuts: list[Shortcut] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or entry.get("name") or entry.get("action") or "custom shortcut")
        context = canonical_app(str(entry.get("app") or entry.get("context") or "common"))
        combo = entry.get("combo") or entry.get("binding") or entry.get("keys")
        if isinstance(combo, list):
            combo = "+".join(str(part) for part in combo)
        if not isinstance(combo, str):
            continue
        shortcut = shortcut_from_combo(combo, title=title, context=context, source=str(path))
        if shortcut:
            shortcuts.append(shortcut)
    return shortcuts


def default_shortcut_config_path() -> Path:
    home = Path(_user_env().get("HOME") or Path.home())
    return home / ".config" / "ak820-driver" / "shortcuts.json"


def shortcut_from_combo(combo: str, title: str, context: str, source: str) -> Shortcut | None:
    keys = frozenset(parse_combo(combo))
    if not keys:
        return None
    if not any(physical_keys(key) for key in keys):
        return None
    return Shortcut(keys=keys, title=title, context=canonical_app(context), source=source)


def parse_combo(combo: str) -> list[str]:
    combo = combo.strip()
    if not combo or combo.lower() in {"disabled", "none"}:
        return []

    parts: list[str] = []
    matches = re.findall(r"<([^>]+)>|([^+]+)", combo)
    if matches:
        for modifier, key in matches:
            token = normalize_key(modifier or key)
            if token:
                parts.append(token)
    else:
        for raw in combo.split("+"):
            token = normalize_key(raw)
            if token:
                parts.append(token)
    return _dedupe_keys(parts)


def normalize_key(name: str) -> str | None:
    token = name.strip().lower().replace("_", "-").replace(" ", "-")
    token = token.strip("<>")
    token = token.removeprefix("key-")
    token = KEY_ALIASES.get(token, token)
    if token in {"disabled", "none", ""}:
        return None
    if token in {"left-ctrl", "right-ctrl", "lctrl", "rctrl"}:
        return "ctrl"
    if token in {"left-alt", "right-alt", "lalt", "ralt"}:
        return "alt"
    if token in {"left-shift", "right-shift", "lshift", "rshift"}:
        return "shift"
    if token in {"left-win", "right-win"}:
        return "win"
    if token in KEY_ALIASES:
        return KEY_ALIASES[token]
    if token in KEY_TO_INDEX or token in TRIGGER_KEYS:
        return token
    if len(token) == 1 and token.isalnum():
        return token
    return None


def physical_keys(key: str) -> tuple[str, ...]:
    if key in PHYSICAL_ALIASES:
        return PHYSICAL_ALIASES[key]
    try:
        key_index(key)
    except ValueError:
        return ()
    return (key,)


def detect_active_app() -> str | None:
    try:
        data = json.loads(_run_user(["hyprctl", "activewindow", "-j"], timeout=0.7))
        if isinstance(data, dict):
            app = canonical_app(str(data.get("class") or data.get("initialClass") or ""))
            if app:
                return app
    except (RuntimeError, json.JSONDecodeError):
        pass

    try:
        shell_value = _run_user(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell",
                "--object-path",
                "/org/gnome/Shell",
                "--method",
                "org.gnome.Shell.Eval",
                "global.display.focus_window && global.display.focus_window.get_wm_class()",
            ],
            timeout=0.7,
        )
        app = canonical_app(_parse_gnome_shell_eval(shell_value))
        if app:
            return app
    except RuntimeError:
        pass

    for command in (
        ["xdotool", "getactivewindow", "getwindowclassname"],
        ["xdotool", "getactivewindow", "getwindowname"],
    ):
        try:
            value = _run_user(command, timeout=0.7).strip()
        except RuntimeError:
            continue
        app = canonical_app(value)
        if app:
            return app
    return None


def _parse_gnome_shell_eval(value: str) -> str:
    match = re.search(r"\(true,\s*'(?P<value>.*)'\)", value.strip())
    if not match:
        return ""
    text = match.group("value").strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    return text.replace("\\'", "'").replace('\\"', '"')


def canonical_app(value: str | None) -> str:
    if not value:
        return ""
    text = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    aliases = {
        "google-chrome": "chrome",
        "google-chrome-stable": "chrome",
        "code-oss": "code",
        "firefox-bin": "firefox",
        "firefox-developer-edition": "firefox",
        "firefox-esr": "firefox",
        "mozilla-firefox": "firefox",
        "navigator": "firefox",
        "visual-studio-code": "code",
        "org-gnome-terminal": "gnome-terminal",
        "org-gnome-console": "terminal",
        "org-gnome-texteditor": "text-editor",
    }
    return aliases.get(text, text)


def _set_frame_index(frame: bytearray, index: int, color: Rgb) -> None:
    offset = index * 3
    if offset + 3 <= len(frame):
        frame[offset : offset + 3] = bytes((color.red, color.green, color.blue))


def _set_frame_key(frame: bytearray, key: str, color: Rgb) -> None:
    try:
        index = key_index(key)
    except ValueError:
        return
    _set_frame_index(frame, index, color)


def _state_signature(state: ShortcutState) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], str | None]:
    return (
        tuple(sorted(state.pressed_keys, key=_combo_sort_key)),
        tuple(sorted(state.candidate_keys, key=_combo_sort_key)),
        tuple(shortcut.combo for shortcut in state.matched),
        state.active_app,
    )


def _combo_sort_key(key: str) -> tuple[int, str]:
    order = {"ctrl": 0, "alt": 1, "shift": 2, "win": 3, "fn": 4, "caps-lock": 5}
    return order.get(key, 20), key


def _dedupe_keys(keys: Iterable[str]) -> list[str]:
    result: list[str] = []
    for key in keys:
        if key not in result:
            result.append(key)
    return result


def _dedupe_shortcuts(shortcuts: Iterable[Shortcut]) -> list[Shortcut]:
    seen: set[tuple[frozenset[str], str, str]] = set()
    result: list[Shortcut] = []
    for shortcut in shortcuts:
        key = (shortcut.keys, shortcut.context, shortcut.title.lower())
        if key in seen:
            continue
        seen.add(key)
        result.append(shortcut)
    return result


def _binding_values(value: str) -> list[str]:
    text = value.strip()
    if not text or text == "@as []":
        return []
    try:
        parsed = ast.literal_eval(text)
    except (SyntaxError, ValueError):
        parsed = _strip_gsettings_string(text)
    if isinstance(parsed, str):
        return [parsed] if parsed and parsed.lower() != "disabled" else []
    if isinstance(parsed, list):
        return [str(item) for item in parsed if str(item).lower() != "disabled"]
    return []


def _strip_gsettings_string(value: str) -> str:
    try:
        parsed = ast.literal_eval(value.strip())
    except (SyntaxError, ValueError):
        return value.strip().strip("'")
    return parsed if isinstance(parsed, str) else ""


def _run_user(command: list[str], timeout: float) -> str:
    try:
        completed = subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_user_env(),
            preexec_fn=_demote_if_sudo if os.geteuid() == 0 else None,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("user command failed") from exc
    return completed.stdout.strip()


def rgb_arg(value: str) -> Rgb:
    return parse_rgb(value)
