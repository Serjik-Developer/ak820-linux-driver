from __future__ import annotations

import curses
from dataclasses import dataclass

from .controller import AK820Controller
from .keymap import KEY_TO_INDEX, INDEX_TO_KEY, key_index
from .protocol import CUSTOM_RGB_SLOTS, Rgb, set_rgb_slot


@dataclass(frozen=True)
class KeyBox:
    name: str
    label: str
    x: int
    y: int
    width: int = 6

    @property
    def index(self) -> int:
        return key_index(self.name)

    def contains(self, x: int, y: int) -> bool:
        return self.y == y and self.x <= x < self.x + self.width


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


LAYOUT_ROWS: list[list[tuple[str, str, int]]] = [
    [
        ("esc", "Esc", 6),
        ("f1", "F1", 6),
        ("f2", "F2", 6),
        ("f3", "F3", 6),
        ("f4", "F4", 6),
        ("f5", "F5", 6),
        ("f6", "F6", 6),
        ("f7", "F7", 6),
        ("f8", "F8", 6),
        ("f9", "F9", 6),
        ("f10", "F10", 6),
        ("f11", "F11", 6),
        ("f12", "F12", 6),
    ],
    [
        ("grave", "`", 6),
        ("1", "1", 6),
        ("2", "2", 6),
        ("3", "3", 6),
        ("4", "4", 6),
        ("5", "5", 6),
        ("6", "6", 6),
        ("7", "7", 6),
        ("8", "8", 6),
        ("9", "9", 6),
        ("0", "0", 6),
        ("minus", "-", 6),
        ("equals", "=", 6),
        ("backspace", "Back", 8),
        ("delete", "Del", 6),
    ],
    [
        ("tab", "Tab", 8),
        ("q", "Q", 6),
        ("w", "W", 6),
        ("e", "E", 6),
        ("r", "R", 6),
        ("t", "T", 6),
        ("y", "Y", 6),
        ("u", "U", 6),
        ("i", "I", 6),
        ("o", "O", 6),
        ("p", "P", 6),
        ("left-bracket", "[", 6),
        ("right-bracket", "]", 6),
        ("backslash", "\\", 6),
        ("home", "Home", 6),
        ("page-up", "PgUp", 6),
    ],
    [
        ("caps-lock", "Caps", 9),
        ("a", "A", 6),
        ("s", "S", 6),
        ("d", "D", 6),
        ("f", "F", 6),
        ("g", "G", 6),
        ("h", "H", 6),
        ("j", "J", 6),
        ("k", "K", 6),
        ("l", "L", 6),
        ("semicolon", ";", 6),
        ("apostrophe", "'", 6),
        ("enter", "Enter", 10),
        ("end", "End", 6),
        ("page-down", "PgDn", 6),
    ],
    [
        ("left-shift", "Shift", 11),
        ("z", "Z", 6),
        ("x", "X", 6),
        ("c", "C", 6),
        ("v", "V", 6),
        ("b", "B", 6),
        ("n", "N", 6),
        ("m", "M", 6),
        ("comma", ",", 6),
        ("dot", ".", 6),
        ("slash", "/", 6),
        ("right-shift", "Shift", 11),
        ("up-arrow", "Up", 6),
    ],
    [
        ("left-ctrl", "Ctrl", 8),
        ("left-win", "Win", 8),
        ("left-alt", "Alt", 8),
        ("space", "Space", 34),
        ("right-alt", "Alt", 8),
        ("fn", "Fn", 8),
        ("right-ctrl", "Ctrl", 8),
        ("left-arrow", "Left", 6),
        ("down-arrow", "Down", 6),
        ("right-arrow", "Right", 7),
    ],
]


CHAR_TO_KEY = {
    "`": "grave",
    "~": "grave",
    "-": "minus",
    "_": "minus",
    "=": "equals",
    "+": "equals",
    "[": "left-bracket",
    "{": "left-bracket",
    "]": "right-bracket",
    "}": "right-bracket",
    "\\": "backslash",
    "|": "backslash",
    ";": "semicolon",
    ":": "semicolon",
    "'": "apostrophe",
    '"': "apostrophe",
    ",": "comma",
    "<": "comma",
    ".": "dot",
    ">": "dot",
    "/": "slash",
    "?": "slash",
    " ": "space",
}


for _char in "abcdefghijklmnopqrstuvwxyz0123456789":
    CHAR_TO_KEY[_char] = _char


def _layout_boxes() -> list[KeyBox]:
    boxes: list[KeyBox] = []
    for y, row in enumerate(LAYOUT_ROWS):
        x = 0
        for name, label, width in row:
            boxes.append(KeyBox(name=name, label=label, x=x, y=y, width=width))
            x += width + 1
    return boxes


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
        self.controller = AK820Controller(hidraw, transport=transport)
        self.boxes = _layout_boxes()
        self.table = _base_table(base)
        self.colors: dict[int, Rgb] = {}
        base_color = Rgb(255, 255, 255) if base == "white" else Rgb(0, 0, 0)
        for index, name in INDEX_TO_KEY.items():
            if name is not None:
                self.colors[index] = base_color
        self.selected = self.boxes[0].index
        self.brush = Rgb(255, 0, 0)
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
        brush_text = f"Brush {_to_hex(self.brush)} | Enter paint | mouse/type select | S sync | W white | O off | H hex | Q quit"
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
        if key in (ord("Q"), 27):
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
        elif key == ord("S"):
            self._sync()
        elif key == ord("W"):
            self._fill(Rgb(255, 255, 255))
        elif key == ord("O"):
            self._fill(Rgb(0, 0, 0))
        elif key == ord("H"):
            self._set_hex_brush(stdscr)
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


def run_studio(hidraw: str | None = None, transport: str = "auto", base: str = "white") -> None:
    studio = KeyboardStudio(hidraw=hidraw, transport=transport, base=base)
    curses.wrapper(studio.run)
