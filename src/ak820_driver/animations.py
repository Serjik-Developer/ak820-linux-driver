from __future__ import annotations

import colorsys
import math
from dataclasses import dataclass

from .keymap import INDEX_TO_KEY, key_index
from .protocol import CUSTOM_RGB_SLOTS, Rgb, set_rgb_slot
from .layout import layout_boxes

SOFTWARE_ANIMATION_NAMES = ("rainbow", "wave", "ripple", "scanner", "pulse", "letters", "qwerty")
ALPHABET_SEQUENCE = tuple("abcdefghijklmnopqrstuvwxyz")
QWERTY_SEQUENCE = tuple("qwertyuiopasdfghjklzxcvbnm")


@dataclass(frozen=True)
class HardwareEffect:
    mode: int
    color: Rgb = Rgb(255, 0, 0)
    brightness: int = 4
    speed: int = 2


HARDWARE_ANIMATIONS = {
    "wave": HardwareEffect(1),
    "cloud": HardwareEffect(2),
    "vortex": HardwareEffect(3),
    "mix-color": HardwareEffect(4),
    "breath": HardwareEffect(5),
    "static": HardwareEffect(6),
    "reaction": HardwareEffect(7),
    "stone": HardwareEffect(8),
    "traverse": HardwareEffect(9),
    "stars": HardwareEffect(10),
    "firework": HardwareEffect(11),
    "roll": HardwareEffect(12),
    "wave-bar": HardwareEffect(13),
    "cartoon": HardwareEffect(14),
    "rain": HardwareEffect(15),
    "scan": HardwareEffect(16),
    "zzcc": HardwareEffect(17),
    "speed": HardwareEffect(18),
    "music": HardwareEffect(29, Rgb(0, 180, 255), brightness=5, speed=2),
    "audio": HardwareEffect(29, Rgb(0, 180, 255), brightness=5, speed=2),
    "audio-record": HardwareEffect(29, Rgb(0, 180, 255), brightness=5, speed=2),
    "capture-color": HardwareEffect(30, Rgb(255, 255, 255), brightness=5, speed=2),
    "smooth-wave": HardwareEffect(1, Rgb(0, 180, 255), brightness=5, speed=2),
    "spectrum": HardwareEffect(4, Rgb(255, 0, 255), brightness=5, speed=3),
    "flowing": HardwareEffect(9, Rgb(0, 255, 255), brightness=5, speed=2),
    "ripples": HardwareEffect(7, Rgb(0, 120, 255), brightness=5, speed=2),
    "rolling": HardwareEffect(12, Rgb(255, 114, 0), brightness=5, speed=2),
    "pulsating": HardwareEffect(18, Rgb(0, 255, 120), brightness=5, speed=1),
    "aurora": HardwareEffect(1, Rgb(0, 255, 190), brightness=5, speed=1),
    "cyberpunk": HardwareEffect(4, Rgb(255, 0, 180), brightness=5, speed=3),
    "matrix": HardwareEffect(15, Rgb(0, 255, 80), brightness=4, speed=2),
    "ember": HardwareEffect(11, Rgb(255, 70, 0), brightness=5, speed=2),
    "ocean": HardwareEffect(9, Rgb(0, 90, 255), brightness=5, speed=1),
    "ice-scan": HardwareEffect(16, Rgb(150, 230, 255), brightness=5, speed=2),
    "violet-stars": HardwareEffect(10, Rgb(150, 0, 255), brightness=5, speed=2),
    "sunset-roll": HardwareEffect(12, Rgb(255, 95, 30), brightness=5, speed=1),
}
ANIMATION_NAMES = tuple(dict.fromkeys(SOFTWARE_ANIMATION_NAMES + tuple(HARDWARE_ANIMATIONS)))


@dataclass(frozen=True)
class KeyPoint:
    index: int
    x: float
    y: float


def key_points() -> list[KeyPoint]:
    return [KeyPoint(box.index, box.x + box.width / 2, float(box.y)) for box in layout_boxes()]


def animation_frame(
    effect: str,
    frame: int,
    fps: float,
    brightness: float = 1.0,
    base: Rgb = Rgb(0, 0, 0),
) -> tuple[bytes, Rgb]:
    points = key_points()
    if not points:
        return bytes(CUSTOM_RGB_SLOTS * 3), Rgb(255, 0, 0)

    brightness = max(0.0, min(1.0, brightness))
    t = frame / max(fps, 0.1)
    max_x = max(point.x for point in points) or 1.0
    max_y = max(point.y for point in points) or 1.0
    center_x = max_x / 2
    center_y = max_y / 2
    table = bytearray(CUSTOM_RGB_SLOTS * 3)

    for index, name in INDEX_TO_KEY.items():
        if name is not None:
            set_rgb_slot(table, index, base)

    if effect == "letters":
        return _sequence_frame(table, ALPHABET_SEQUENCE, frame, brightness)
    if effect == "qwerty":
        return _sequence_frame(table, QWERTY_SEQUENCE, frame, brightness)

    apply = Rgb(255, 0, 0)
    for point in points:
        if effect == "rainbow":
            hue = (point.x / max_x * 0.8 + point.y / max_y * 0.18 + t * 0.18) % 1.0
            color = _hsv(hue, 1.0, brightness)
        elif effect == "wave":
            phase = point.x / max_x * math.tau - t * 3.2
            value = 0.18 + 0.82 * ((math.sin(phase) + 1.0) / 2.0)
            hue = (0.52 + point.y / max_y * 0.10 + t * 0.04) % 1.0
            color = _hsv(hue, 1.0, value * brightness)
        elif effect == "ripple":
            distance = math.hypot((point.x - center_x) / max_x * 4.0, (point.y - center_y) / max_y * 4.0)
            ring = (math.sin(distance * 5.0 - t * 5.2) + 1.0) / 2.0
            value = (ring**3) * brightness
            hue = (0.78 + distance * 0.04 + t * 0.03) % 1.0
            color = _hsv(hue, 0.95, max(0.04, value))
        elif effect == "scanner":
            scanner_x = (math.sin(t * 1.8) + 1.0) / 2.0 * max_x
            distance = abs(point.x - scanner_x)
            value = max(0.04, 1.0 - distance / 18.0) * brightness
            color = _mix(Rgb(255, 0, 40), Rgb(0, 20, 0), value)
        elif effect == "pulse":
            value = (0.15 + 0.85 * ((math.sin(t * math.tau * 0.7) + 1.0) / 2.0)) * brightness
            color = _hsv((0.57 + t * 0.03) % 1.0, 0.9, value)
        else:
            raise ValueError(f"unknown animation '{effect}'")
        set_rgb_slot(table, point.index, color)
        apply = color

    return bytes(table), apply


def _sequence_frame(table: bytearray, sequence: tuple[str, ...], frame: int, brightness: float) -> tuple[bytes, Rgb]:
    active = frame % len(sequence)
    apply = Rgb(255, 0, 0)
    for trail, value_scale in enumerate((1.0, 0.45, 0.18)):
        key = sequence[(active - trail) % len(sequence)]
        hue = active / len(sequence)
        color = _hsv(hue, 0.95, brightness * value_scale)
        set_rgb_slot(table, key_index(key), color)
        if trail == 0:
            apply = color
    return bytes(table), apply


def _hsv(hue: float, saturation: float, value: float) -> Rgb:
    red, green, blue = colorsys.hsv_to_rgb(hue % 1.0, max(0.0, min(1.0, saturation)), max(0.0, min(1.0, value)))
    return Rgb(round(red * 255), round(green * 255), round(blue * 255))


def _mix(color: Rgb, base: Rgb, amount: float) -> Rgb:
    amount = max(0.0, min(1.0, amount))
    return Rgb(
        round(base.red + (color.red - base.red) * amount),
        round(base.green + (color.green - base.green) * amount),
        round(base.blue + (color.blue - base.blue) * amount),
    )
