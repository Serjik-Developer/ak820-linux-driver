from __future__ import annotations

from dataclasses import dataclass

from .keymap import key_index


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


LAYOUT_ROWS: list[list[tuple[str, str, int]]] = [
    [("esc", "Esc", 6), ("f1", "F1", 6), ("f2", "F2", 6), ("f3", "F3", 6), ("f4", "F4", 6), ("f5", "F5", 6), ("f6", "F6", 6), ("f7", "F7", 6), ("f8", "F8", 6), ("f9", "F9", 6), ("f10", "F10", 6), ("f11", "F11", 6), ("f12", "F12", 6)],
    [("grave", "`", 6), ("1", "1", 6), ("2", "2", 6), ("3", "3", 6), ("4", "4", 6), ("5", "5", 6), ("6", "6", 6), ("7", "7", 6), ("8", "8", 6), ("9", "9", 6), ("0", "0", 6), ("minus", "-", 6), ("equals", "=", 6), ("backspace", "Back", 8), ("delete", "Del", 6)],
    [("tab", "Tab", 8), ("q", "Q", 6), ("w", "W", 6), ("e", "E", 6), ("r", "R", 6), ("t", "T", 6), ("y", "Y", 6), ("u", "U", 6), ("i", "I", 6), ("o", "O", 6), ("p", "P", 6), ("left-bracket", "[", 6), ("right-bracket", "]", 6), ("backslash", "\\", 6), ("home", "Home", 6), ("page-up", "PgUp", 6)],
    [("caps-lock", "Caps", 9), ("a", "A", 6), ("s", "S", 6), ("d", "D", 6), ("f", "F", 6), ("g", "G", 6), ("h", "H", 6), ("j", "J", 6), ("k", "K", 6), ("l", "L", 6), ("semicolon", ";", 6), ("apostrophe", "'", 6), ("enter", "Enter", 10), ("end", "End", 6), ("page-down", "PgDn", 6)],
    [("left-shift", "Shift", 11), ("z", "Z", 6), ("x", "X", 6), ("c", "C", 6), ("v", "V", 6), ("b", "B", 6), ("n", "N", 6), ("m", "M", 6), ("comma", ",", 6), ("dot", ".", 6), ("slash", "/", 6), ("right-shift", "Shift", 11), ("up-arrow", "Up", 6)],
    [("left-ctrl", "Ctrl", 8), ("left-win", "Win", 8), ("left-alt", "Alt", 8), ("space", "Space", 34), ("right-alt", "Alt", 8), ("fn", "Fn", 8), ("right-ctrl", "Ctrl", 8), ("left-arrow", "Left", 6), ("down-arrow", "Down", 6), ("right-arrow", "Right", 7)],
]


CHAR_TO_KEY = {
    "`": "grave", "~": "grave", "-": "minus", "_": "minus", "=": "equals", "+": "equals",
    "[": "left-bracket", "{": "left-bracket", "]": "right-bracket", "}": "right-bracket",
    "\\": "backslash", "|": "backslash", ";": "semicolon", ":": "semicolon", "'": "apostrophe",
    '"': "apostrophe", ",": "comma", "<": "comma", ".": "dot", ">": "dot", "/": "slash",
    "?": "slash", " ": "space",
}

for _char in "abcdefghijklmnopqrstuvwxyz0123456789":
    CHAR_TO_KEY[_char] = _char


def layout_boxes() -> list[KeyBox]:
    boxes: list[KeyBox] = []
    for y, row in enumerate(LAYOUT_ROWS):
        x = 0
        for name, label, width in row:
            boxes.append(KeyBox(name=name, label=label, x=x, y=y, width=width))
            x += width + 1
    return boxes
