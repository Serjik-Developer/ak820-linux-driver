from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from .hidraw import PACKET_LENGTH

COMMAND_PREFIX = 0x04
START_COMMAND = 0x18
FINISH_COMMAND = 0xF0
MODE_COMMAND = 0x13
SLEEP_COMMAND = 0x17

MAX_BRIGHTNESS = 5
MAX_SPEED = 5
CUSTOM_RGB_SLOTS = 128
CUSTOM_RGB_BYTES = CUSTOM_RGB_SLOTS * 3
CUSTOM_RGB_BASE_OFFSET = 0x0400
CUSTOM_RGB_CHUNK = 0x38
CUSTOM_RGB_REPORT_DATA = PACKET_LENGTH - 8
CUSTOM_RGB_PAYLOAD_BYTES = CUSTOM_RGB_CHUNK * 7
OPENRGB_CUSTOM_RGB_SLOTS = 126
OPENRGB_CUSTOM_RGB_BYTES = OPENRGB_CUSTOM_RGB_SLOTS * 3
OPENRGB_CUSTOM_RGB_CHUNK = 0x36
# Windows audio mode uses seven 0x12 reports with 54-byte RGB payload slices
# and a shorter tail packet. The payload layout matches the captured stream.
AUDIOMODE_CUSTOM_RGB_BYTES = 364
AUDIOMODE_CUSTOM_RGB_CHUNK = 0x36
AUDIOMODE_ENABLE_SEQUENCE = (
    bytes.fromhex("04 20 00 1a 06 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"),
    bytes.fromhex("04 01 00 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"),
    bytes.fromhex("04 6d 04 06 1d 00 00 00 00 fe 04 02 ff 00 ff 46 00 00 00 00 00 00 00 00 01 00 ff 00 00 00 00 02 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"),
    bytes.fromhex("04 02 00 02 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"),
)
CUSTOM_RGB_ACTIVATE_PACKET = bytes.fromhex(
    "04 20 00 1a 06 00 00 00 00 00 00 00 00 00 00 00 "
    "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 "
    "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 "
    "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"
)


class LightingMode(IntEnum):
    off = 0
    static = 1
    single_on = 2
    single_off = 3
    glittering = 4
    falling = 5
    colourful = 6
    breath = 7
    spectrum = 8
    outward = 9
    scrolling = 10
    rolling = 11
    rotating = 12
    explode = 13
    launch = 14
    ripples = 15
    flowing = 16
    pulsating = 17
    tilt = 18
    shuttle = 19


class Direction(IntEnum):
    left = 0
    up = 1
    down = 2
    right = 3


class SleepTime(IntEnum):
    none = 0
    one_min = 1
    five_min = 2
    thirty_min = 3


SLEEP_ALIASES = {
    "none": SleepTime.none,
    "off": SleepTime.none,
    "0": SleepTime.none,
    "1m": SleepTime.one_min,
    "1min": SleepTime.one_min,
    "5m": SleepTime.five_min,
    "5min": SleepTime.five_min,
    "30m": SleepTime.thirty_min,
    "30min": SleepTime.thirty_min,
}


@dataclass(frozen=True)
class Rgb:
    red: int
    green: int
    blue: int

    def __post_init__(self) -> None:
        for channel in (self.red, self.green, self.blue):
            if channel < 0 or channel > 255:
                raise ValueError("RGB channels must be between 0 and 255")


def parse_rgb(value: str) -> Rgb:
    text = value.strip()
    if text.startswith("#"):
        text = text[1:]
    if len(text) == 6 and all(char in "0123456789abcdefABCDEF" for char in text):
        return Rgb(int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))

    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 3:
        raise ValueError("color must be '#rrggbb' or 'r,g,b'")
    return Rgb(*(int(part, 10) for part in parts))


def _packet(*prefix: int) -> bytes:
    data = bytearray(PACKET_LENGTH)
    data[: len(prefix)] = bytes(prefix)
    return bytes(data)


def checksummed_report(command: int, payload: bytes = b"") -> bytes:
    if len(payload) > PACKET_LENGTH - 7:
        raise ValueError("payload is too large for one AK820 report")
    data = bytearray(PACKET_LENGTH)
    data[0] = COMMAND_PREFIX
    data[3] = command
    data[4] = len(payload)
    data[7 : 7 + len(payload)] = payload
    checksum = sum(data[3:]) & 0xFFFF
    data[1] = checksum & 0xFF
    data[2] = checksum >> 8
    return bytes(data)


def custom_rgb_start_packet() -> bytes:
    return checksummed_report(0x01)


def custom_rgb_finish_packet() -> bytes:
    return checksummed_report(0x02)


def custom_rgb_apply_packet(color: Rgb) -> bytes:
    # Captured from the Windows driver around custom per-key table writes. The
    # 0x14 field is the custom-lighting mode, and bytes 7..9 mirror the edited
    # color selected in the UI before the table is committed.
    payload = bytes(
        (
            0x00,
            0x00,
            0x14,
            0x04,
            0x02,
            0xFF,
            0x00,
            color.red,
            color.green,
            color.blue,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x01,
            0x00,
            0xFF,
            0x00,
            0x00,
            0x00,
            0x00,
            0x02,
            0x00,
            0x00,
        )
    )
    return checksummed_report(0x06, payload)


def evision_light_packet(mode: int, color: Rgb = Rgb(255, 0, 0), brightness: int = 4, speed: int = 2) -> bytes:
    payload = bytes(
        (
            0x00,
            0x00,
            mode & 0xFF,
            max(0, min(5, brightness)),
            max(0, min(5, speed)),
            0xFF,
            0x00,
            color.red,
            color.green,
            color.blue,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x01,
            0x00,
            0xFF,
            0x00,
            0x00,
            0x00,
            0x00,
            0x02,
            0x00,
            0x00,
        )
    )
    return checksummed_report(0x06, payload)


def evision_light_sequence(mode: int, color: Rgb = Rgb(255, 0, 0), brightness: int = 4, speed: int = 2) -> list[bytes]:
    return [custom_rgb_start_packet(), evision_light_packet(mode, color, brightness, speed), custom_rgb_finish_packet()]


def custom_rgb_chunks(rgb_data: bytes) -> list[bytes]:
    if len(rgb_data) != CUSTOM_RGB_BYTES:
        raise ValueError(f"custom RGB table must be {CUSTOM_RGB_BYTES} bytes")
    padded_rgb_data = rgb_data + bytes(CUSTOM_RGB_PAYLOAD_BYTES - len(rgb_data))
    packets: list[bytes] = []
    for offset in range(0, CUSTOM_RGB_PAYLOAD_BYTES, CUSTOM_RGB_CHUNK):
        chunk = padded_rgb_data[offset : offset + CUSTOM_RGB_REPORT_DATA]
        chunk_size = min(CUSTOM_RGB_CHUNK, CUSTOM_RGB_BYTES - offset)
        data = bytearray(PACKET_LENGTH)
        data[0] = COMMAND_PREFIX
        data[3] = 0x0B
        data[4] = chunk_size
        absolute_offset = CUSTOM_RGB_BASE_OFFSET + offset
        data[5] = absolute_offset & 0xFF
        data[6] = absolute_offset >> 8
        data[8 : 8 + len(chunk)] = chunk
        checksum = sum(data[3:]) & 0xFFFF
        data[1] = checksum & 0xFF
        data[2] = checksum >> 8
        packets.append(bytes(data))
    return packets


def openrgb_custom_rgb_chunks(rgb_data: bytes) -> list[bytes]:
    """EVision v1 custom-color writes used by OpenRGB for 320f:505b.

    OpenRGB marks this controller as not supporting direct mode, but it updates
    custom colors with command 0x11 in seven 54-byte packets and no mode apply.
    This is useful to test whether frame streaming can avoid the firmware blink
    caused by the Windows-driver 0x0b/apply path.
    """
    if len(rgb_data) != CUSTOM_RGB_BYTES:
        raise ValueError(f"custom RGB table must be {CUSTOM_RGB_BYTES} bytes")

    color_data = rgb_data[:OPENRGB_CUSTOM_RGB_BYTES]
    packets: list[bytes] = []
    for offset in range(0, OPENRGB_CUSTOM_RGB_BYTES, OPENRGB_CUSTOM_RGB_CHUNK):
        chunk = color_data[offset : offset + OPENRGB_CUSTOM_RGB_CHUNK]
        data = bytearray(PACKET_LENGTH)
        data[0] = COMMAND_PREFIX
        data[3] = 0x11
        data[4] = len(chunk)
        data[5] = offset & 0xFF
        data[6] = offset >> 8
        data[8 : 8 + len(chunk)] = chunk
        checksum = sum(data[3:]) & 0xFFFF
        data[1] = checksum & 0xFF
        data[2] = checksum >> 8
        packets.append(bytes(data))
    return packets


def audio_stream_chunks(rgb_data: bytes) -> list[bytes]:
    if len(rgb_data) != AUDIOMODE_CUSTOM_RGB_BYTES:
        raise ValueError(f"audio RGB table must be {AUDIOMODE_CUSTOM_RGB_BYTES} bytes")

    packets: list[bytes] = []
    for packet_index, offset in enumerate(range(0, AUDIOMODE_CUSTOM_RGB_BYTES, AUDIOMODE_CUSTOM_RGB_CHUNK)):
        chunk = rgb_data[offset : offset + AUDIOMODE_CUSTOM_RGB_CHUNK]
        data = bytearray(PACKET_LENGTH)
        data[0] = COMMAND_PREFIX
        data[3] = 0x12
        data[4] = len(chunk) + 2
        packet_offset = packet_index * 0x38
        data[5] = packet_offset & 0xFF
        data[6] = packet_offset >> 8
        data[7] = 0x00
        data[8] = 0x00
        data[9 : 9 + len(chunk)] = chunk
        checksum = sum(data[3:]) & 0xFFFF
        data[1] = checksum & 0xFF
        data[2] = checksum >> 8
        packets.append(bytes(data))
    return packets


def custom_rgb_sequence(rgb_data: bytes, apply_color: Rgb = Rgb(255, 0, 0), repeats: int = 1) -> list[bytes]:
    packets = [CUSTOM_RGB_ACTIVATE_PACKET]
    chunks = custom_rgb_chunks(rgb_data)
    for _ in range(repeats):
        packets.extend(chunks)
    packets.extend((custom_rgb_start_packet(), custom_rgb_apply_packet(apply_color), custom_rgb_finish_packet()))
    packets.extend(chunks)
    packets.extend(chunks)
    packets.append(CUSTOM_RGB_ACTIVATE_PACKET)
    return packets


def custom_rgb_update_sequence(rgb_data: bytes, apply_color: Rgb = Rgb(255, 0, 0), apply: bool = True) -> list[bytes]:
    packets = custom_rgb_chunks(rgb_data)
    if apply:
        packets.extend((custom_rgb_start_packet(), custom_rgb_apply_packet(apply_color), custom_rgb_finish_packet()))
    return packets


def openrgb_custom_rgb_update_sequence(rgb_data: bytes) -> list[bytes]:
    return openrgb_custom_rgb_chunks(rgb_data)


def openrgb_custom_rgb_apply_sequence(rgb_data: bytes, apply_color: Rgb = Rgb(255, 0, 0)) -> list[bytes]:
    packets = openrgb_custom_rgb_chunks(rgb_data)
    packets.extend(evision_light_sequence(0x14, apply_color, brightness=4, speed=2))
    return packets


def audio_stream_sequence(rgb_data: bytes) -> list[bytes]:
    packets = list(AUDIOMODE_ENABLE_SEQUENCE)
    packets.extend(audio_stream_chunks(rgb_data))
    return packets


def audio_stream_update_sequence(rgb_data: bytes) -> list[bytes]:
    return audio_stream_chunks(rgb_data)


def empty_custom_rgb_table() -> bytearray:
    return bytearray(CUSTOM_RGB_BYTES)


def set_rgb_slot(rgb_data: bytearray, index: int, color: Rgb) -> None:
    if index < 0 or index >= CUSTOM_RGB_SLOTS:
        raise ValueError(f"key index must be between 0 and {CUSTOM_RGB_SLOTS - 1}")
    offset = index * 3
    rgb_data[offset : offset + 3] = bytes((color.red, color.green, color.blue))


START_PACKET = _packet(COMMAND_PREFIX, START_COMMAND, 0, 0, 0, 0, 0, 0, 1)
FINISH_PACKET = _packet(COMMAND_PREFIX, FINISH_COMMAND, 0, 0, 0, 0, 0, 0, 1)
START_MODE_PACKET = _packet(COMMAND_PREFIX, MODE_COMMAND, 0, 0, 0, 0, 0, 0, 1)
START_SLEEP_PACKET = _packet(COMMAND_PREFIX, SLEEP_COMMAND, 1, 0, 0, 0, 0, 0, 1)


def mode_packet(
    mode: LightingMode,
    color: Rgb,
    rainbow: bool,
    brightness: int,
    speed: int,
    direction: Direction,
) -> bytes:
    if brightness < 0 or brightness > MAX_BRIGHTNESS:
        raise ValueError(f"brightness must be between 0 and {MAX_BRIGHTNESS}")
    if speed < 0 or speed > MAX_SPEED:
        raise ValueError(f"speed must be between 0 and {MAX_SPEED}")

    data = bytearray(PACKET_LENGTH)
    data[0] = int(mode)
    data[1] = color.red
    data[2] = color.green
    data[3] = color.blue
    data[8] = 1 if rainbow else 0
    data[9] = brightness
    data[10] = speed
    data[11] = int(direction)
    data[14] = 0x55
    data[15] = 0xAA
    return bytes(data)


def mode_sequence(
    mode: LightingMode,
    color: Rgb,
    rainbow: bool,
    brightness: int,
    speed: int,
    direction: Direction,
) -> list[bytes]:
    return [
        START_PACKET,
        START_MODE_PACKET,
        mode_packet(mode, color, rainbow, brightness, speed, direction),
        FINISH_PACKET,
    ]


def sleep_packet(sleep_time: SleepTime) -> bytes:
    data = bytearray(PACKET_LENGTH)
    data[8] = int(sleep_time)
    data[62] = 0xAA
    data[63] = 0x55
    return bytes(data)


def sleep_sequence(sleep_time: SleepTime) -> list[bytes]:
    return [START_PACKET, START_SLEEP_PACKET, sleep_packet(sleep_time)]
