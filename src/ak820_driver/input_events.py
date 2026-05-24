from __future__ import annotations

import os
import select
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

AK820_VENDOR = "320f"
AK820_PRODUCT = "505b"
EV_KEY = 0x01
INPUT_EVENT = struct.Struct("llHHi")


LINUX_KEY_NAMES = {
    1: "esc",
    2: "1",
    3: "2",
    4: "3",
    5: "4",
    6: "5",
    7: "6",
    8: "7",
    9: "8",
    10: "9",
    11: "0",
    12: "minus",
    13: "equals",
    14: "backspace",
    15: "tab",
    16: "q",
    17: "w",
    18: "e",
    19: "r",
    20: "t",
    21: "y",
    22: "u",
    23: "i",
    24: "o",
    25: "p",
    26: "left-bracket",
    27: "right-bracket",
    28: "enter",
    29: "left-ctrl",
    30: "a",
    31: "s",
    32: "d",
    33: "f",
    34: "g",
    35: "h",
    36: "j",
    37: "k",
    38: "l",
    39: "semicolon",
    40: "apostrophe",
    41: "grave",
    42: "left-shift",
    43: "backslash",
    44: "z",
    45: "x",
    46: "c",
    47: "v",
    48: "b",
    49: "n",
    50: "m",
    51: "comma",
    52: "dot",
    53: "slash",
    54: "right-shift",
    56: "left-alt",
    57: "space",
    58: "caps-lock",
    59: "f1",
    60: "f2",
    61: "f3",
    62: "f4",
    63: "f5",
    64: "f6",
    65: "f7",
    66: "f8",
    67: "f9",
    68: "f10",
    87: "f11",
    88: "f12",
    97: "right-ctrl",
    100: "right-alt",
    102: "home",
    103: "up-arrow",
    105: "left-arrow",
    106: "right-arrow",
    107: "end",
    108: "down-arrow",
    109: "page-down",
    110: "insert",
    111: "delete",
    119: "pause",
    125: "left-win",
    126: "right-win",
    127: "menu",
    104: "page-up",
    464: "fn",
}


@dataclass(frozen=True)
class InputDevice:
    path: Path
    name: str
    vendor: str
    product: str

    @property
    def is_ak820(self) -> bool:
        return self.vendor.lower() == AK820_VENDOR and self.product.lower() == AK820_PRODUCT


@dataclass(frozen=True)
class KeyEvent:
    device: Path
    timestamp: float
    code: int
    value: int
    name: str

    @property
    def action(self) -> str:
        if self.value == 1:
            return "press"
        if self.value == 0:
            return "release"
        if self.value == 2:
            return "hold"
        return f"value-{self.value}"


def _event_name(path: Path) -> str:
    return path.name if path.name.startswith("event") else path.resolve().name


def _sys_input_dir(path: Path) -> Path:
    return Path("/sys/class/input") / _event_name(path) / "device"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def input_devices() -> list[InputDevice]:
    devices: list[InputDevice] = []
    for path in sorted(Path("/dev/input").glob("event*")):
        sys_dir = _sys_input_dir(path)
        devices.append(
            InputDevice(
                path=path,
                name=_read_text(sys_dir / "name"),
                vendor=_read_text(sys_dir / "id" / "vendor"),
                product=_read_text(sys_dir / "id" / "product"),
            )
        )
    return devices


def find_keyboard(path: str | None = None) -> InputDevice:
    if path:
        event_path = Path(path)
        sys_dir = _sys_input_dir(event_path)
        return InputDevice(
            path=event_path,
            name=_read_text(sys_dir / "name"),
            vendor=_read_text(sys_dir / "id" / "vendor"),
            product=_read_text(sys_dir / "id" / "product"),
        )

    devices = input_devices()
    ak820_devices = [device for device in devices if device.is_ak820]
    if not ak820_devices:
        raise FileNotFoundError("AK820 input event device not found in /dev/input/event*")
    keyboard_like = [device for device in ak820_devices if "keyboard" in device.name.lower()]
    return (keyboard_like or ak820_devices)[0]


def find_keyboards(path: str | None = None) -> list[InputDevice]:
    if path:
        return [find_keyboard(path)]

    devices = input_devices()
    ak820_devices = [device for device in devices if device.is_ak820]
    if not ak820_devices:
        raise FileNotFoundError("AK820 input event device not found in /dev/input/event*")
    return [device for device in ak820_devices if "mouse" not in device.name.lower()]


def read_key_events(device: InputDevice) -> Iterator[KeyEvent]:
    with device.path.open("rb", buffering=0) as file:
        poller = select.poll()
        poller.register(file.fileno(), select.POLLIN)
        while True:
            poller.poll()
            yield from _read_ready_events(file, device.path)


def read_key_events_multi(devices: list[InputDevice]) -> Iterator[KeyEvent]:
    files: dict[int, tuple[BinaryIO, Path]] = {}
    poller = select.poll()
    try:
        for device in devices:
            file = device.path.open("rb", buffering=0)
            files[file.fileno()] = (file, device.path)
            poller.register(file.fileno(), select.POLLIN)
        while True:
            for fd, _ in poller.poll():
                file, path = files[fd]
                yield from _read_ready_events(file, path)
    finally:
        for file, _ in files.values():
            file.close()


def read_key_events_multi_timeout(devices: list[InputDevice], timeout_ms: int) -> Iterator[KeyEvent | None]:
    files: dict[int, tuple[BinaryIO, Path]] = {}
    poller = select.poll()
    try:
        for device in devices:
            file = device.path.open("rb", buffering=0)
            files[file.fileno()] = (file, device.path)
            poller.register(file.fileno(), select.POLLIN)
        while True:
            ready = poller.poll(timeout_ms)
            if not ready:
                yield None
                continue
            for fd, _ in ready:
                file, path = files[fd]
                yield from _read_ready_events(file, path)
    finally:
        for file, _ in files.values():
            file.close()


def _read_ready_events(file: BinaryIO, path: Path) -> Iterator[KeyEvent]:
    data = os.read(file.fileno(), INPUT_EVENT.size * 64)
    for offset in range(0, len(data) - INPUT_EVENT.size + 1, INPUT_EVENT.size):
        sec, usec, event_type, code, value = INPUT_EVENT.unpack_from(data, offset)
        if event_type != EV_KEY:
            continue
        yield KeyEvent(
            device=path,
            timestamp=sec + usec / 1_000_000,
            code=code,
            value=value,
            name=LINUX_KEY_NAMES.get(code, f"key-{code}"),
        )
