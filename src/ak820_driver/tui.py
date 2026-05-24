from __future__ import annotations

import curses
import time

from .animations import ANIMATION_NAMES, HARDWARE_ANIMATIONS, animation_frame
from .audio import AudioCaptureError, PulseAudioLevelSource, default_monitor_source
from .background import DaemonConfig, daemon_status, install_autostart, read_config, start_daemon, stop_daemon, uninstall_autostart, write_config
from .controller import AK820Controller
from .cli import _music_driver_style_frame, _music_status_line, _overlay_text_word
from .games import SnakeGame
from .keymap import INDEX_TO_KEY, key_index
from .layout import CHAR_TO_KEY, layout_boxes
from .live_animations import (
    LIVE_ANIMATION_NAMES,
    LIVE_ANIMATION_TITLES,
    decay_key_boosts,
    live_animation_frame,
    register_key_boost,
)
from .lyrics import SpotifyLyricsTracker
from .protocol import CUSTOM_RGB_SLOTS, Rgb, set_rgb_slot


PALETTE = [
    ("red", Rgb(255, 0, 0)),
    ("green", Rgb(0, 255, 0)),
    ("blue", Rgb(0, 80, 255)),
    ("cyan", Rgb(0, 255, 255)),
    ("magenta", Rgb(255, 0, 255)),
    ("yellow", Rgb(255, 255, 0)),
    ("orange", Rgb(255, 114, 0)),
    ("white", Rgb(255, 255, 255)),
    ("off", Rgb(0, 0, 0)),
]




def _to_hex(color: Rgb) -> str:
    return f"#{color.red:02x}{color.green:02x}{color.blue:02x}"


def _base_table(kind: str) -> bytearray:
    if kind == "white":
        return bytearray([255, 255, 255] * CUSTOM_RGB_SLOTS)
    return bytearray(CUSTOM_RGB_SLOTS * 3)


def _prompt(stdscr: curses.window, prompt: str) -> str:
    height, width = stdscr.getmaxyx()
    curses.echo()
    curses.curs_set(1)
    stdscr.move(height - 1, 0)
    stdscr.clrtoeol()
    stdscr.addstr(height - 1, 0, prompt[: width - 1], curses.A_BOLD)
    value = stdscr.getstr(height - 1, min(len(prompt), width - 1), 32).decode("utf-8", errors="ignore")
    curses.noecho()
    curses.curs_set(0)
    return value


class KeyboardStudio:
    def __init__(self, hidraw: str | None, transport: str, base: str) -> None:
        self.hidraw = hidraw
        self.transport = transport
        self.controller = AK820Controller(hidraw, transport=transport)
        self.boxes = layout_boxes()
        self.table = _base_table(base)
        self.colors: dict[int, Rgb] = {}
        base_color = Rgb(255, 255, 255) if base == "white" else Rgb(0, 0, 0)
        for index, name in INDEX_TO_KEY.items():
            if name is not None:
                self.colors[index] = base_color
        self.selected = self.boxes[0].index
        self.brush = Rgb(255, 0, 0)
        music_config = read_config()
        self.music_style = music_config.style
        self.music_lyrics_overlay = music_config.lyrics_overlay
        self.music_color_mode = music_config.color_mode
        self.music_fixed_color = music_config.fixed_color
        self.status = "Ready"
        self.palette_hits: list[tuple[int, int, int, str, Rgb]] = []

    def run(self, stdscr: curses.window) -> None:
        curses.curs_set(0)
        curses.mousemask(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
        stdscr.keypad(True)
        stdscr.timeout(100)
        self._init_colors()
        while True:
            self._draw(stdscr)
            key = stdscr.getch()
            if key == -1:
                continue
            if not self._handle_key(stdscr, key):
                return

    def _init_colors(self) -> None:
        if not curses.has_colors():
            return
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_WHITE)
        curses.init_pair(2, curses.COLOR_WHITE, curses.COLOR_RED)
        curses.init_pair(3, curses.COLOR_BLACK, curses.COLOR_GREEN)
        curses.init_pair(4, curses.COLOR_WHITE, curses.COLOR_BLUE)
        curses.init_pair(5, curses.COLOR_BLACK, curses.COLOR_CYAN)
        curses.init_pair(6, curses.COLOR_WHITE, curses.COLOR_MAGENTA)
        curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_YELLOW)

    def _draw(self, stdscr: curses.window) -> None:
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        layout_width = max(box.x + box.width for box in self.boxes)
        start_y = max(2, (height - 10) // 2)
        start_x = max(0, (width - layout_width) // 2)
        title = "AK820 RGB Studio"
        stdscr.addstr(0, max(0, (width - len(title)) // 2), title, curses.A_BOLD)
        brush_text = f"Brush {_to_hex(self.brush)} | Enter paint | mouse/type select | A animate | L live | G game | M music | S sync | W white | O off | H hex | Q quit"
        stdscr.addstr(1, max(0, (width - len(brush_text)) // 2), brush_text[: width - 1])

        for box in self.boxes:
            y = start_y + box.y * 2
            x = start_x + box.x
            color = self.colors.get(box.index, Rgb(0, 0, 0))
            attr = self._color_attr(color)
            if box.index == self.selected:
                attr |= curses.A_REVERSE | curses.A_BOLD
            label = box.label.center(box.width - 2)
            text = f"[{label}]"
            try:
                stdscr.addstr(y, x, text[:box.width], attr)
            except curses.error:
                pass

        self._draw_palette(stdscr, start_y + 13, width)

        selected_name = INDEX_TO_KEY.get(self.selected) or "unknown"
        selected_color = self.colors.get(self.selected, Rgb(0, 0, 0))
        footer = f"Selected {self.selected}: {selected_name} {_to_hex(selected_color)} | {self.status}"
        stdscr.addstr(height - 2, 0, footer[: width - 1])
        stdscr.refresh()

    def _draw_palette(self, stdscr: curses.window, y: int, width: int) -> None:
        parts = [(name, color, f" {name} ") for name, color in PALETTE]
        total = sum(len(text) + 1 for _, _, text in parts) - 1
        x = max(0, (width - total) // 2)
        self.palette_hits = []
        for name, color, text in parts:
            attr = self._color_attr(color)
            if color == self.brush:
                attr |= curses.A_REVERSE | curses.A_BOLD
            try:
                stdscr.addstr(y, x, text, attr)
            except curses.error:
                pass
            self.palette_hits.append((x, y, len(text), name, color))
            x += len(text) + 1

    def _color_attr(self, color: Rgb) -> int:
        if not curses.has_colors():
            return curses.A_NORMAL
        if color.red > 220 and color.green > 220 and color.blue > 220:
            return curses.color_pair(1)
        if color.red > color.green and color.red > color.blue:
            return curses.color_pair(2)
        if color.green > color.red and color.green > color.blue:
            return curses.color_pair(3)
        if color.blue > color.red and color.blue > color.green:
            return curses.color_pair(4)
        if color.green > 100 and color.blue > 100:
            return curses.color_pair(5)
        if color.red > 100 and color.blue > 100:
            return curses.color_pair(6)
        if color.red > 100 and color.green > 100:
            return curses.color_pair(7)
        return curses.A_DIM

    def _handle_key(self, stdscr: curses.window, key: int) -> bool:
        if key in (ord("Q"), ord("q"), 27):
            return False
        if key == curses.KEY_MOUSE:
            self._handle_mouse(stdscr)
            return True
        if key == curses.KEY_RIGHT:
            self._move(1)
        elif key == curses.KEY_LEFT:
            self._move(-1)
        elif key == curses.KEY_DOWN:
            self._move_row(1)
        elif key == curses.KEY_UP:
            self._move_row(-1)
        elif key in (9,):
            self._move(1)
        elif key in (10, 13, ord(" ")):
            self._paint_selected()
        elif key in (ord("S"), ord("s")):
            self._sync()
        elif key in (ord("W"), ord("w")):
            self._fill(Rgb(255, 255, 255))
        elif key in (ord("O"), ord("o")):
            self._fill(Rgb(0, 0, 0))
        elif key in (ord("H"), ord("h")):
            self._set_hex_brush(stdscr)
        elif key in (ord("A"), ord("a")):
            self._run_animation(stdscr)
        elif key in (ord("L"), ord("l")):
            self._run_live_animation_menu(stdscr)
        elif key in (ord("G"), ord("g")):
            self._run_game_menu(stdscr)
        elif key in (ord("M"), ord("m")):
            self._run_music_menu(stdscr)
        elif curses.KEY_F1 <= key <= curses.KEY_F12:
            self._select_name(f"f{key - curses.KEY_F0}")
        elif 0 <= key <= 255:
            char = chr(key).lower()
            if char in CHAR_TO_KEY:
                self._select_name(CHAR_TO_KEY[char])
        return True

    def _handle_mouse(self, stdscr: curses.window) -> None:
        try:
            _, x, y, _, state = curses.getmouse()
        except curses.error:
            return
        if not state & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED):
            return
        for px, py, pwidth, name, color in self.palette_hits:
            if py == y and px <= x < px + pwidth:
                self.brush = color
                self.status = f"Brush {name} {_to_hex(color)}"
                return
        height, width = stdscr.getmaxyx()
        layout_width = max(box.x + box.width for box in self.boxes)
        start_y = max(2, (height - 10) // 2)
        start_x = max(0, (width - layout_width) // 2)
        for box in self.boxes:
            if box.contains(x - start_x, (y - start_y) // 2) and (y - start_y) % 2 == 0:
                self.selected = box.index
                self.status = f"Selected {box.name}"
                return

    def _select_name(self, name: str) -> None:
        try:
            self.selected = key_index(name)
            self.status = f"Selected {name}"
        except ValueError:
            self.status = f"No mapped key for {name}"

    def _move(self, step: int) -> None:
        indexes = [box.index for box in self.boxes]
        pos = indexes.index(self.selected)
        self.selected = indexes[(pos + step) % len(indexes)]

    def _move_row(self, step: int) -> None:
        current = next(box for box in self.boxes if box.index == self.selected)
        candidates = [box for box in self.boxes if box.y == current.y + step]
        if not candidates:
            candidates = [box for box in self.boxes if box.y == (0 if step > 0 else max(b.y for b in self.boxes))]
        nearest = min(candidates, key=lambda box: abs(box.x - current.x))
        self.selected = nearest.index

    def _paint_selected(self) -> None:
        set_rgb_slot(self.table, self.selected, self.brush)
        self.colors[self.selected] = self.brush
        self._sync()

    def _fill(self, color: Rgb) -> None:
        for index, name in INDEX_TO_KEY.items():
            if name is None:
                continue
            set_rgb_slot(self.table, index, color)
            self.colors[index] = color
        self.brush = color
        self._sync()

    def _sync(self) -> None:
        try:
            result = self.controller.set_custom_rgb(bytes(self.table), apply_color=self.brush)
            self.status = f"Sent {result.packets_sent} packets via {result.device}"
        except Exception as exc:  # curses UI should keep running after send errors.
            self.status = f"Send failed: {exc}"

    def _store_audio_table(self, table: bytes) -> None:
        self.table = _base_table("off")
        self.table[: min(len(self.table), len(table))] = table[: min(len(self.table), len(table))]
        for index, name in INDEX_TO_KEY.items():
            if name is None:
                continue
            offset = index * 3
            if offset + 3 <= len(table):
                self.colors[index] = Rgb(table[offset], table[offset + 1], table[offset + 2])

    def _set_hex_brush(self, stdscr: curses.window) -> None:
        value = _prompt(stdscr, "Brush color #rrggbb: ")
        text = value.strip().lstrip("#")
        if len(text) != 6:
            self.status = "Bad color"
            return
        try:
            self.brush = Rgb(int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
            self.status = f"Brush {_to_hex(self.brush)}"
        except ValueError as exc:
            self.status = str(exc)

    def _run_animation(self, stdscr: curses.window) -> None:
        value = self._choose_animation(stdscr)
        if value is None:
            self.status = "Animation cancelled"
            return
        self.status = f"Running {value}; press any key to stop"
        if value in HARDWARE_ANIMATIONS:
            try:
                effect = HARDWARE_ANIMATIONS[value]
                result = self.controller.set_evision_light(
                    effect.mode,
                    effect.color,
                    brightness=effect.brightness,
                    speed=effect.speed,
                )
                self.status = f"Hardware {value} via {result.device}"
            except Exception as exc:
                self.status = f"Animation failed: {exc}"
            return
        fps = 2.0
        frame = 0
        stdscr.nodelay(True)
        try:
            while True:
                started = time.monotonic()
                table, apply = animation_frame(value, frame, fps=fps, brightness=0.85, base=Rgb(0, 0, 0))
                if frame == 0:
                    result = self.controller.set_custom_rgb(table, apply_color=apply)
                else:
                    result = self.controller.update_custom_rgb(table, apply_color=apply)
                self.status = f"{value} frame {frame} via {result.device}; press any key to stop"
                self._draw(stdscr)
                frame += 1
                if stdscr.getch() != -1:
                    self.table = bytearray(table)
                    self.brush = apply
                    self.status = f"Stopped {value}"
                    return
                elapsed = time.monotonic() - started
                if elapsed < 1.0 / fps:
                    time.sleep(1.0 / fps - elapsed)
        except Exception as exc:
            self.status = f"Animation failed: {exc}"
        finally:
            stdscr.timeout(100)

    def _run_live_animation_menu(self, stdscr: curses.window) -> None:
        value = self._choose_live_animation(stdscr)
        if value is None:
            self.status = "Live animation cancelled"
            return
        self._run_live_animation(stdscr, value)

    def _run_live_animation(self, stdscr: curses.window, effect: str) -> None:
        fps = 45.0
        frame = 0
        stream_started = False
        last_status = 0.0
        key_heat: dict[int, float] = {}
        global_heat = 0.0
        stdscr.nodelay(True)
        stdscr.timeout(0)
        self.status = f"Live {effect}; Esc/q stop, typing boosts"
        try:
            while True:
                started = time.monotonic()
                table = live_animation_frame(
                    effect,
                    frame,
                    fps=fps,
                    brightness=0.9,
                    key_heat=key_heat,
                    global_heat=global_heat,
                )
                if not stream_started:
                    result = self.controller.set_audio_stream(table)
                    stream_started = True
                else:
                    result = self.controller.update_audio_stream(table)
                now = time.monotonic()
                if now - last_status >= 1.0:
                    self.status = f"Live {effect} frame {frame} via {result.device}; Esc/q stop, typing boosts"
                    last_status = now
                self._draw(stdscr)
                frame += 1
                key = stdscr.getch()
                if key in (27, ord("q"), ord("Q")):
                    self._store_audio_table(table)
                    self.status = f"Stopped live {effect}"
                    return
                if key != -1:
                    global_heat = self._register_tui_live_key(key_heat, global_heat, key)
                global_heat = decay_key_boosts(key_heat, global_heat, fps)
                elapsed = time.monotonic() - started
                if elapsed < 1.0 / fps:
                    time.sleep(1.0 / fps - elapsed)
        except Exception as exc:
            self.status = f"Live animation failed: {exc}"
        finally:
            stdscr.nodelay(False)
            stdscr.timeout(100)

    def _register_tui_live_key(self, key_heat: dict[int, float], global_heat: float, key: int) -> float:
        name = None
        if curses.KEY_F1 <= key <= curses.KEY_F12:
            name = f"f{key - curses.KEY_F0}"
        elif key == curses.KEY_LEFT:
            name = "left-arrow"
        elif key == curses.KEY_RIGHT:
            name = "right-arrow"
        elif key == curses.KEY_UP:
            name = "up-arrow"
        elif key == curses.KEY_DOWN:
            name = "down-arrow"
        elif key in (10, 13):
            name = "enter"
        elif key in (8, 127, curses.KEY_BACKSPACE):
            name = "backspace"
        elif key == 9:
            name = "tab"
        elif 0 <= key <= 255:
            name = CHAR_TO_KEY.get(chr(key).lower())
        if name:
            return register_key_boost(key_heat, name, global_heat)
        return min(1.0, global_heat + 0.12)

    def _run_game_menu(self, stdscr: curses.window) -> None:
        choice = self._choose_game(stdscr)
        if choice is None:
            self.status = "Game cancelled"
            return
        if choice == "snake":
            self._run_snake_game(stdscr)

    def _run_snake_game(self, stdscr: curses.window) -> None:
        fps = 7.0
        game = SnakeGame()
        frame = 0
        stream_started = False
        last_status = 0.0
        stdscr.nodelay(True)
        stdscr.timeout(0)
        self.status = "Snake; arrows move, Esc/q stop"
        try:
            while True:
                started = time.monotonic()
                key = stdscr.getch()
                if key in (27, ord("q"), ord("Q")):
                    self.status = f"Stopped snake score={game.score}"
                    return
                if key in (ord("r"), ord("R")):
                    game.reset()
                direction = self._snake_direction_from_key(key)
                if direction:
                    game.turn(direction)

                game.step()
                table = game.frame(frame)
                if not stream_started:
                    result = self.controller.set_audio_stream(table)
                    stream_started = True
                else:
                    result = self.controller.update_audio_stream(table)
                self._store_audio_table(table)
                now = time.monotonic()
                if now - last_status >= 0.6:
                    self.status = f"Snake score={game.score} via {result.device}; arrows move, r reset, Esc/q stop"
                    last_status = now
                self._draw(stdscr)
                frame += 1
                elapsed = time.monotonic() - started
                if elapsed < 1.0 / fps:
                    time.sleep(1.0 / fps - elapsed)
        except Exception as exc:
            self.status = f"Snake failed: {exc}"
        finally:
            stdscr.nodelay(False)
            stdscr.timeout(100)

    def _snake_direction_from_key(self, key: int) -> str | None:
        if key == curses.KEY_LEFT:
            return "left"
        if key == curses.KEY_RIGHT:
            return "right"
        if key == curses.KEY_UP:
            return "up"
        if key == curses.KEY_DOWN:
            return "down"
        return None

    def _run_music_menu(self, stdscr: curses.window) -> None:
        choice = self._choose_music_mode(stdscr)
        if choice is None:
            self.status = "Music cancelled"
            return
        if choice == "run":
            self._start_music_daemon()
        elif choice == "stop":
            stopped = stop_daemon(hidraw=self.hidraw, transport=self.transport)
            self.status = "Music daemon stopped" if stopped else "Music daemon is not running"

    def _choose_music_mode(self, stdscr: curses.window) -> str | None:
        items = ["type1", "type2", "lyrics", "color", "fixed color", "run", "stop", "autostart", "cancel"]
        selected = 0
        stdscr.timeout(-1)
        while True:
            self._draw(stdscr)
            height, width = stdscr.getmaxyx()
            box_width = 42
            box_height = len(items) + 9
            start_y = max(2, (height - box_height) // 2)
            start_x = max(0, (width - box_width) // 2)
            self._draw_menu_box(stdscr, start_y, start_x, box_height, box_width, "Music")
            lines = [
                f"style: {self.music_style}",
                f"lyrics: {'on' if self.music_lyrics_overlay else 'off'}",
                f"colors: {self.music_color_mode}",
                f"fixed: {_to_hex(self.music_fixed_color)}",
                f"autostart: {'on' if daemon_status()['autostart'] else 'off'}",
            ]
            for row, line in enumerate(lines, start=1):
                stdscr.addstr(start_y + row, start_x + 2, line[: box_width - 4], curses.A_DIM)
            for index, name in enumerate(items):
                prefix = ">" if index == selected else " "
                if name == "type1":
                    label = "type1"
                elif name == "type2":
                    label = "type2"
                elif name == "lyrics":
                    label = f"lyrics: {'on' if self.music_lyrics_overlay else 'off'}"
                elif name == "color":
                    label = f"colors: {self.music_color_mode}"
                elif name == "fixed color":
                    label = f"fixed: {_to_hex(self.music_fixed_color)}"
                elif name == "autostart":
                    label = f"autostart: {'on' if daemon_status()['autostart'] else 'off'}"
                else:
                    label = name
                attr = curses.A_REVERSE | curses.A_BOLD if index == selected else curses.A_NORMAL
                stdscr.addstr(start_y + 6 + index, start_x + 2, f"{prefix} {label}".ljust(box_width - 4), attr)
            hint = "Enter select | arrows move | Esc cancel"
            stdscr.addstr(start_y + box_height - 1, start_x + 2, hint[: box_width - 4], curses.A_DIM)
            stdscr.refresh()

            key = stdscr.getch()
            if key in (27, ord("q"), ord("Q")):
                stdscr.timeout(100)
                return None
            if key in (curses.KEY_UP, ord("k"), ord("K")):
                selected = (selected - 1) % len(items)
            elif key in (curses.KEY_DOWN, ord("j"), ord("J"), 9):
                selected = (selected + 1) % len(items)
            elif key in (10, 13, ord(" ")):
                choice = items[selected]
                if choice == "type1":
                    self.music_style = "type1"
                    self.status = "Music style type1"
                    self._update_running_music_daemon()
                elif choice == "type2":
                    self.music_style = "type2"
                    self.status = "Music style type2"
                    self._update_running_music_daemon()
                elif choice == "lyrics":
                    self.music_lyrics_overlay = not self.music_lyrics_overlay
                    self.status = f"Lyrics {'on' if self.music_lyrics_overlay else 'off'}"
                    self._update_running_music_daemon()
                elif choice == "color":
                    self.music_color_mode = "fixed" if self.music_color_mode == "random" else "random"
                    self.status = f"Colors {self.music_color_mode}"
                    self._update_running_music_daemon()
                elif choice == "fixed color":
                    if self._set_music_fixed_color(stdscr):
                        self.music_color_mode = "fixed"
                        self._update_running_music_daemon()
                elif choice == "run":
                    stdscr.timeout(100)
                    return "run"
                elif choice == "stop":
                    stdscr.timeout(100)
                    return "stop"
                elif choice == "autostart":
                    self._toggle_autostart()

    def _start_music_daemon(self) -> None:
        config = self._music_daemon_config()
        pid, started = start_daemon(config, hidraw=self.hidraw, transport=self.transport)
        state = "started" if started else "updated"
        status = daemon_status()
        self.status = f"Music daemon {state} pid={pid or '-'} log={status['log']}"

    def _update_running_music_daemon(self) -> None:
        if daemon_status()["running"]:
            write_config(self._music_daemon_config())
            self.status += " | daemon updated"

    def _toggle_autostart(self) -> None:
        try:
            if daemon_status()["autostart"]:
                removed = uninstall_autostart()
                self.status = "Autostart removed" if removed else "Autostart was not installed"
            else:
                path = install_autostart(self._music_daemon_config(), hidraw=self.hidraw, transport=self.transport)
                self.status = f"Autostart installed {path}"
        except Exception as exc:
            self.status = f"Autostart failed: {exc}"

    def _music_daemon_config(self) -> DaemonConfig:
        return DaemonConfig(
            style=self.music_style,
            lyrics_overlay=self.music_lyrics_overlay,
            color_mode=self.music_color_mode,
            fixed_color=self.music_fixed_color,
        )

    def _set_music_fixed_color(self, stdscr: curses.window) -> bool:
        value = _prompt(stdscr, "Music fixed color #rrggbb: ")
        text = value.strip().lstrip("#")
        if len(text) != 6:
            self.status = "Bad color"
            return False
        try:
            self.music_fixed_color = Rgb(int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
            self.status = f"Music fixed {_to_hex(self.music_fixed_color)}"
            return True
        except ValueError as exc:
            self.status = str(exc)
            return False

    def _run_music_live(self, stdscr: curses.window) -> None:
        style = self.music_style
        lyrics = SpotifyLyricsTracker() if self.music_lyrics_overlay else None
        source = default_monitor_source()
        fps = 90.0
        audio_chunk_ms = max(5, round(1000 / fps))
        type1_state = [0.0, 0.0, 0.0]
        type1_peak = [0.0, 0.0, 0.0]
        type1_radius = 0.0
        audio_stream_started = False
        frame = 0
        last_status = 0.0
        active_word: str | None = None
        lyrics_error: str | None = None
        stdscr.nodelay(True)
        stdscr.timeout(0)
        self.status = f"Music {style}; press any key to stop"
        try:
            with PulseAudioLevelSource(source=source, chunk_ms=audio_chunk_ms) as audio:
                for bands in audio.bands():
                    values = [bands.bass * 3.0, bands.mid * 3.0, bands.high * 3.0]
                    if style == "type1":
                        type1_like = True
                    else:
                        type1_like = False
                    silent_type1 = type1_like and max(values) < 0.015
                    for index, value in enumerate(values):
                        scale = 0.38 if type1_like else 1.0
                        value = max(0.0, min(1.0, value * scale))
                        if silent_type1:
                            type1_state[index] = 0.0
                        elif value >= type1_state[index]:
                            type1_state[index] = value
                        else:
                            release = 0.42 if type1_like else 0.78
                            type1_state[index] = type1_state[index] * release + value * (1.0 - release)
                        peak_decay = 0.70 if type1_like else 0.93
                        type1_peak[index] = 0.0 if silent_type1 else max(type1_state[index], type1_peak[index] * peak_decay)
                    if type1_like:
                        target_radius = self._music_target_radius(type1_state)
                        if silent_type1:
                            type1_radius = 0.0
                        elif target_radius > type1_radius:
                            type1_radius = min(target_radius, type1_radius + 0.056)
                        else:
                            type1_radius = max(target_radius, type1_radius - 0.016)
                    else:
                        type1_radius = max(type1_state)

                    table, apply_color = _music_driver_style_frame(
                        style,
                        type1_state,
                        type1_peak,
                        frame,
                        type1_radius,
                        color_mode=self.music_color_mode,
                        fixed_color=self.music_fixed_color,
                    )
                    if lyrics is not None:
                        active_word, lyrics_error = lyrics.update()
                        if active_word:
                            table = _overlay_text_word(table, active_word)

                    if not audio_stream_started:
                        result = self.controller.set_audio_stream(table)
                        audio_stream_started = True
                    else:
                        result = self.controller.update_audio_stream(table)

                    now = time.monotonic()
                    if now - last_status >= 1.0:
                        self.status = _music_status_line(type1_state, result.device, active_word, lyrics_error)
                        self.status += f" | {style} lyrics={'on' if self.music_lyrics_overlay else 'off'} colors={self.music_color_mode}"
                        self._draw(stdscr)
                        last_status = now
                    else:
                        self._draw(stdscr)
                    frame += 1
                    if stdscr.getch() != -1:
                        self.table = bytearray(table)
                        self.status = f"Stopped {style}"
                        return
        except (AudioCaptureError, Exception) as exc:
            self.status = f"Music failed: {exc}"
        finally:
            stdscr.nodelay(False)
            stdscr.timeout(100)

    def _music_target_radius(self, values: list[float]) -> float:
        weighted = values[0] * 0.52 + values[1] * 0.28 + values[2] * 0.20
        punch = max(values)
        level = max(weighted, punch * 0.82) + max(0.0, punch - 0.45) * 0.18
        if level < 0.035:
            return 0.0
        normalized = max(0.0, min(1.0, (level - 0.035) / 0.965))
        return min(1.0, 0.36 + normalized ** 1.25 * 0.64)

    def _choose_animation(self, stdscr: curses.window) -> str | None:
        selected = 0
        stdscr.timeout(-1)
        while True:
            self._draw(stdscr)
            height, width = stdscr.getmaxyx()
            box_width = 34
            box_height = len(ANIMATION_NAMES) + 4
            start_y = max(2, (height - box_height) // 2)
            start_x = max(0, (width - box_width) // 2)
            self._draw_menu_box(stdscr, start_y, start_x, box_height, box_width, "Animation")
            for index, name in enumerate(ANIMATION_NAMES):
                prefix = ">" if index == selected else " "
                text = f"{prefix} {name}"
                attr = curses.A_REVERSE | curses.A_BOLD if index == selected else curses.A_NORMAL
                stdscr.addstr(start_y + 2 + index, start_x + 2, text.ljust(box_width - 4), attr)
            hint = "Enter run | Esc cancel"
            stdscr.addstr(start_y + box_height - 1, start_x + 2, hint[: box_width - 4], curses.A_DIM)
            stdscr.refresh()

            key = stdscr.getch()
            if key in (27, ord("q"), ord("Q")):
                stdscr.timeout(100)
                return None
            if key in (curses.KEY_UP, ord("k"), ord("K")):
                selected = (selected - 1) % len(ANIMATION_NAMES)
            elif key in (curses.KEY_DOWN, ord("j"), ord("J"), 9):
                selected = (selected + 1) % len(ANIMATION_NAMES)
            elif key in (10, 13, ord(" ")):
                stdscr.timeout(100)
                return ANIMATION_NAMES[selected]
            elif key == curses.KEY_MOUSE:
                try:
                    _, x, y, _, state = curses.getmouse()
                except curses.error:
                    continue
                if not state & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED):
                    continue
                row = y - (start_y + 2)
                if 0 <= row < len(ANIMATION_NAMES) and start_x <= x < start_x + box_width:
                    stdscr.timeout(100)
                    return ANIMATION_NAMES[row]

    def _choose_live_animation(self, stdscr: curses.window) -> str | None:
        selected = 0
        stdscr.timeout(-1)
        while True:
            self._draw(stdscr)
            height, width = stdscr.getmaxyx()
            box_width = 42
            box_height = len(LIVE_ANIMATION_NAMES) + 5
            start_y = max(2, (height - box_height) // 2)
            start_x = max(0, (width - box_width) // 2)
            self._draw_menu_box(stdscr, start_y, start_x, box_height, box_width, "Live Animation")
            stdscr.addstr(start_y + 1, start_x + 2, "audio-stream RGB, no full refresh"[: box_width - 4], curses.A_DIM)
            for index, name in enumerate(LIVE_ANIMATION_NAMES):
                prefix = ">" if index == selected else " "
                label = LIVE_ANIMATION_TITLES.get(name, name)
                text = f"{prefix} {label}"
                attr = curses.A_REVERSE | curses.A_BOLD if index == selected else curses.A_NORMAL
                stdscr.addstr(start_y + 2 + index, start_x + 2, text.ljust(box_width - 4), attr)
            hint = "Enter run | Esc cancel"
            stdscr.addstr(start_y + box_height - 1, start_x + 2, hint[: box_width - 4], curses.A_DIM)
            stdscr.refresh()

            key = stdscr.getch()
            if key in (27, ord("q"), ord("Q")):
                stdscr.timeout(100)
                return None
            if key in (curses.KEY_UP, ord("k"), ord("K")):
                selected = (selected - 1) % len(LIVE_ANIMATION_NAMES)
            elif key in (curses.KEY_DOWN, ord("j"), ord("J"), 9):
                selected = (selected + 1) % len(LIVE_ANIMATION_NAMES)
            elif key in (10, 13, ord(" ")):
                stdscr.timeout(100)
                return LIVE_ANIMATION_NAMES[selected]
            elif key == curses.KEY_MOUSE:
                try:
                    _, x, y, _, state = curses.getmouse()
                except curses.error:
                    continue
                if not state & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED):
                    continue
                row = y - (start_y + 2)
                if 0 <= row < len(LIVE_ANIMATION_NAMES) and start_x <= x < start_x + box_width:
                    stdscr.timeout(100)
                    return LIVE_ANIMATION_NAMES[row]

    def _choose_game(self, stdscr: curses.window) -> str | None:
        items = ["snake"]
        selected = 0
        stdscr.timeout(-1)
        while True:
            self._draw(stdscr)
            height, width = stdscr.getmaxyx()
            box_width = 36
            box_height = len(items) + 5
            start_y = max(2, (height - box_height) // 2)
            start_x = max(0, (width - box_width) // 2)
            self._draw_menu_box(stdscr, start_y, start_x, box_height, box_width, "Game Mode")
            stdscr.addstr(start_y + 1, start_x + 2, "LED keyboard games"[: box_width - 4], curses.A_DIM)
            for index, name in enumerate(items):
                prefix = ">" if index == selected else " "
                label = "Snake"
                attr = curses.A_REVERSE | curses.A_BOLD if index == selected else curses.A_NORMAL
                stdscr.addstr(start_y + 2 + index, start_x + 2, f"{prefix} {label}".ljust(box_width - 4), attr)
            hint = "Enter run | Esc cancel"
            stdscr.addstr(start_y + box_height - 1, start_x + 2, hint[: box_width - 4], curses.A_DIM)
            stdscr.refresh()

            key = stdscr.getch()
            if key in (27, ord("q"), ord("Q")):
                stdscr.timeout(100)
                return None
            if key in (curses.KEY_UP, ord("k"), ord("K")):
                selected = (selected - 1) % len(items)
            elif key in (curses.KEY_DOWN, ord("j"), ord("J"), 9):
                selected = (selected + 1) % len(items)
            elif key in (10, 13, ord(" ")):
                stdscr.timeout(100)
                return items[selected]
            elif key == curses.KEY_MOUSE:
                try:
                    _, x, y, _, state = curses.getmouse()
                except curses.error:
                    continue
                if not state & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED):
                    continue
                row = y - (start_y + 2)
                if 0 <= row < len(items) and start_x <= x < start_x + box_width:
                    stdscr.timeout(100)
                    return items[row]

    def _draw_menu_box(
        self,
        stdscr: curses.window,
        y: int,
        x: int,
        height: int,
        width: int,
        title: str,
    ) -> None:
        try:
            stdscr.addstr(y, x, "+" + "-" * (width - 2) + "+", curses.A_BOLD)
            for row in range(1, height - 1):
                stdscr.addstr(y + row, x, "|" + " " * (width - 2) + "|")
            stdscr.addstr(y + height - 1, x, "+" + "-" * (width - 2) + "+", curses.A_BOLD)
            stdscr.addstr(y, x + 2, f" {title} ", curses.A_BOLD)
        except curses.error:
            pass


def run_studio(hidraw: str | None = None, transport: str = "auto", base: str = "white") -> None:
    studio = KeyboardStudio(hidraw=hidraw, transport=transport, base=base)
    curses.wrapper(studio.run)
