from __future__ import annotations

import colorsys
import math
from dataclasses import dataclass
from functools import lru_cache

from .layout import layout_boxes
from .protocol import AUDIOMODE_CUSTOM_RGB_BYTES, Rgb


LIVE_ANIMATION_NAMES = ("cosmic-rift", "aurora-storm", "neon-comets")
DEFAULT_LIVE_ANIMATION = "cosmic-rift"
LIVE_ANIMATION_TITLES = {
    "cosmic-rift": "Cosmic Rift",
    "aurora-storm": "Aurora Storm",
    "neon-comets": "Neon Comets",
}


@dataclass(frozen=True)
class LivePoint:
    index: int
    name: str
    x: float
    y: float
    nx: float
    ny: float


def live_animation_frame(effect: str, frame: int, fps: float, brightness: float = 0.9) -> bytes:
    points = _live_points()
    if not points:
        return bytes(AUDIOMODE_CUSTOM_RGB_BYTES)

    brightness = max(0.0, min(1.0, brightness))
    t = frame / max(1.0, fps)
    center_x, center_y = _center_point(points)
    table = bytearray(AUDIOMODE_CUSTOM_RGB_BYTES)

    for point in points:
        if effect == "cosmic-rift":
            color = _cosmic_rift(point, t, frame, center_x, center_y, brightness)
        elif effect == "aurora-storm":
            color = _aurora_storm(point, t, frame, brightness)
        elif effect == "neon-comets":
            color = _neon_comets(point, t, frame, brightness)
        else:
            raise ValueError(f"unknown live animation '{effect}'")
        _set_audio_index(table, point.index, color)

    return bytes(table)


@lru_cache(maxsize=1)
def _live_points() -> tuple[LivePoint, ...]:
    boxes = layout_boxes()
    if not boxes:
        return ()
    max_x = max(box.x + box.width / 2 for box in boxes) or 1.0
    max_y = max(float(box.y) for box in boxes) or 1.0
    return tuple(
        LivePoint(
            index=box.index,
            name=box.name,
            x=box.x + box.width / 2,
            y=float(box.y),
            nx=(box.x + box.width / 2) / max_x,
            ny=float(box.y) / max_y,
        )
        for box in boxes
    )


def _center_point(points: tuple[LivePoint, ...]) -> tuple[float, float]:
    anchors = [point for point in points if point.name in {"y", "u", "h", "j"}]
    if not anchors:
        return 0.50, 0.52
    return (
        sum(point.nx for point in anchors) / len(anchors),
        sum(point.ny for point in anchors) / len(anchors),
    )


def _cosmic_rift(point: LivePoint, t: float, frame: int, center_x: float, center_y: float, brightness: float) -> Rgb:
    dx = (point.nx - center_x) * 1.34
    dy = (point.ny - center_y) * 1.05
    distance = math.hypot(dx, dy)
    angle = math.atan2(dy, dx)

    core_pulse = 0.70 + 0.30 * _wave(t * 1.15)
    core = max(0.0, 1.0 - distance / 0.18) ** 2.2 * core_pulse

    ring_radius = 0.18 + 0.12 * _wave(t * 0.70)
    ring = max(0.0, 1.0 - abs(distance - ring_radius) / 0.055) ** 2


    outward_radius = 0.10 + ((t * 0.34) % 0.62)
    shockwave = max(0.0, 1.0 - abs(distance - outward_radius) / 0.065) ** 2

    diagonal_phase = ((point.nx * 0.78 + (1.0 - point.ny) * 0.68 - t * 0.42) % 1.0)
    diagonal = max(0.0, 1.0 - abs(diagonal_phase - 0.50) / 0.105) ** 1.5

    comet = 0.0
    comet_hue = 0.0
    for seed in range(4):
        orbit = t * (0.54 + seed * 0.08) + seed * 0.245
        radius = 0.22 + 0.055 * seed + 0.025 * math.sin(t * 2.0 + seed)
        comet_x = center_x + math.cos(orbit * math.tau) * radius * 0.82
        comet_y = center_y + math.sin(orbit * math.tau) * radius * 0.56
        comet_distance = math.hypot((point.nx - comet_x) * 1.38, (point.ny - comet_y) * 1.55)
        value = max(0.0, 1.0 - comet_distance / 0.095) ** 2.8
        if value > comet:
            comet = value
            comet_hue = (seed * 0.18 + t * 0.10) % 1.0

    intensity = min(1.0, 0.07 + core * 1.28 + ring * 0.82 + shockwave * 0.65 + diagonal * 0.36 + comet * 1.10)
    vortex = (angle / math.tau + distance * 0.20 + t * 0.075) % 1.0
    hue = (0.62 + vortex * 0.36 + frame * 0.0008) % 1.0
    if comet > 0.12:
        hue = (hue * (1.0 - comet) + comet_hue * comet) % 1.0
    saturation = 0.78 + min(0.20, distance * 0.35)
    return _hsv(hue, saturation, intensity * brightness)


def _aurora_storm(point: LivePoint, t: float, frame: int, brightness: float) -> Rgb:
    curtain_a = _wave(point.nx * 1.15 + point.ny * 0.74 - t * 0.35)
    curtain_b = _wave(point.nx * 0.48 - point.ny * 1.80 + t * 0.47)
    lightning = max(0.0, math.sin((point.nx * 6.2 + point.ny * 3.4 - t * 4.0) * math.tau)) ** 10
    shimmer = 0.5 + 0.5 * math.sin((point.x * 0.37 + frame * 0.17) + point.y * 1.4)
    intensity = 0.07 + curtain_a * 0.44 + curtain_b * 0.30 + lightning * 0.70 + shimmer * 0.08
    hue = (0.43 + point.ny * 0.20 + t * 0.055 + curtain_b * 0.10) % 1.0
    return _hsv(hue, 0.82, min(1.0, intensity) * brightness)


def _neon_comets(point: LivePoint, t: float, frame: int, brightness: float) -> Rgb:
    base_hue = (0.78 + point.nx * 0.16 + t * 0.04) % 1.0
    base = _hsv(base_hue, 0.90, 0.035 * brightness)
    best = 0.0
    hue = base_hue
    for seed in range(5):
        speed = 0.42 + seed * 0.055
        head = (t * speed + seed * 0.26) % 1.55 - 0.25
        track = point.nx * 0.92 + point.ny * 0.42
        lane = 0.12 + seed * 0.18 + 0.04 * math.sin(t * 1.4 + seed)
        lane_distance = abs(point.ny - lane)
        head_distance = track - head
        if head_distance < -0.03 or head_distance > 0.34:
            continue
        trail = math.exp(-(head_distance * head_distance) / 0.030)
        lane_focus = math.exp(-(lane_distance * lane_distance) / 0.020)
        value = trail * lane_focus
        if value > best:
            best = value
            hue = (seed * 0.17 + t * 0.09) % 1.0
    pulse = max(0.0, math.sin((point.nx * 1.4 - t * 0.7) * math.tau)) ** 4 * 0.16
    comet_color = _hsv(hue, 0.95, min(1.0, best + pulse) * brightness)
    return _max_rgb(base, comet_color)


def _wave(value: float) -> float:
    return (math.sin(value * math.tau) + 1.0) / 2.0


def _hsv(hue: float, saturation: float, value: float) -> Rgb:
    red, green, blue = colorsys.hsv_to_rgb(
        hue % 1.0,
        max(0.0, min(1.0, saturation)),
        max(0.0, min(1.0, value)),
    )
    return Rgb(round(red * 255), round(green * 255), round(blue * 255))


def _max_rgb(left: Rgb, right: Rgb) -> Rgb:
    return Rgb(max(left.red, right.red), max(left.green, right.green), max(left.blue, right.blue))


def _set_audio_index(frame: bytearray, index: int, color: Rgb) -> None:
    offset = index * 3
    if offset + 3 <= len(frame):
        frame[offset : offset + 3] = bytes((color.red, color.green, color.blue))
