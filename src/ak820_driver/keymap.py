from __future__ import annotations

KEY_TO_INDEX = {
    "esc": 0,
    "escape": 0,
    "grave": 1,
    "tilde": 1,
    "`": 1,
    "~": 1,
    "tab": 2,
    "caps": 3,
    "capslock": 3,
    "caps-lock": 3,
    "shift": 4,
    "left-shift": 4,
    "lshift": 4,
    "ctrl": 5,
    "control": 5,
    "left-ctrl": 5,
    "lctrl": 5,
    "f1": 8,
    "1": 9,
    "q": 10,
    "a": 11,
    "win": 13,
    "super": 13,
    "meta": 13,
    "left-win": 13,
    "f2": 16,
    "2": 17,
    "w": 18,
    "s": 19,
    "z": 20,
}

INDEX_TO_KEY = {
    0: "esc",
    1: "grave",
    2: "tab",
    3: "caps-lock",
    4: "left-shift",
    5: "left-ctrl",
    6: None,
    7: None,
    8: "f1",
    9: "1",
    10: "q",
    11: "a",
    12: None,
    13: "left-win",
    14: None,
    15: None,
    16: "f2",
    17: "2",
    18: "w",
    19: "s",
    20: "z",
}


def key_index(name: str) -> int:
    key = name.strip().lower().replace("_", "-")
    try:
        return KEY_TO_INDEX[key]
    except KeyError as exc:
        known = ", ".join(sorted(KEY_TO_INDEX))
        raise ValueError(f"unknown key '{name}', known keys: {known}") from exc
