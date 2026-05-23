from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from .hidraw import HidrawDevice, HidrawError, HidrawTransport, list_hidraw_devices
from .protocol import Direction, LightingMode, Rgb, SleepTime, mode_sequence, sleep_sequence
from .protocol import (
    audio_stream_sequence,
    audio_stream_update_sequence,
    custom_rgb_sequence,
    custom_rgb_update_sequence,
    evision_light_sequence,
    openrgb_custom_rgb_apply_sequence,
    openrgb_custom_rgb_update_sequence,
)


@dataclass(frozen=True)
class CommandResult:
    device: Path
    packets_sent: int


class AK820Controller:
    def __init__(self, hidraw_path: str | None = None, delay: float = 0.02, transport: str = "auto"):
        self.hidraw_path = Path(hidraw_path) if hidraw_path else None
        self.delay = delay
        self.transport = transport

    def _candidate_devices(self) -> list[HidrawDevice | Path]:
        if self.hidraw_path:
            return [self.hidraw_path]
        devices = list_hidraw_devices()
        if not devices:
            raise HidrawError("AK820 320f:505b не найден в /sys/class/hidraw")
        return sorted(devices, key=lambda device: (not device.phys.endswith("/input1"), device.path.name))

    def _send_sequence(
        self,
        packets: list[bytes],
        transport_override: str | None = None,
        read_replies: bool = False,
        delay: float | None = None,
    ) -> CommandResult:
        errors: list[str] = []
        packet_delay = self.delay if delay is None else delay
        for candidate in self._candidate_devices():
            path = candidate.path if isinstance(candidate, HidrawDevice) else candidate
            try:
                with HidrawTransport(path) as transport:
                    for packet in packets:
                        transport_name = transport_override or self.transport
                        if transport_name == "output":
                            transport.send_output_report(packet)
                        elif transport_name == "set-output":
                            transport.set_output_report(packet)
                        elif transport_name == "feature":
                            transport.send_feature_report(packet)
                        else:
                            transport.send_report(packet)
                        if read_replies:
                            transport.read_pending_reports()
                        if packet_delay:
                            time.sleep(packet_delay)
                return CommandResult(device=path, packets_sent=len(packets))
            except HidrawError as exc:
                errors.append(str(exc))
        raise HidrawError("Не удалось отправить команду ни через один hidraw: " + "; ".join(errors))

    def set_mode(
        self,
        mode: LightingMode,
        color: Rgb,
        rainbow: bool,
        brightness: int,
        speed: int,
        direction: Direction,
    ) -> CommandResult:
        return self._send_sequence(mode_sequence(mode, color, rainbow, brightness, speed, direction))

    def set_sleep(self, sleep_time: SleepTime) -> CommandResult:
        return self._send_sequence(sleep_sequence(sleep_time))

    def set_custom_rgb(self, rgb_data: bytes, apply_color: Rgb = Rgb(255, 0, 0)) -> CommandResult:
        return self._send_sequence(custom_rgb_sequence(rgb_data, apply_color=apply_color))

    def update_custom_rgb(self, rgb_data: bytes, apply_color: Rgb = Rgb(255, 0, 0), apply: bool = True) -> CommandResult:
        return self._send_sequence(custom_rgb_update_sequence(rgb_data, apply_color=apply_color, apply=apply))

    def update_custom_rgb_openrgb(self, rgb_data: bytes) -> CommandResult:
        return self._send_sequence(
            openrgb_custom_rgb_update_sequence(rgb_data), transport_override="output", read_replies=True
        )

    def set_audio_stream(self, rgb_data: bytes) -> CommandResult:
        return self._send_sequence(audio_stream_sequence(rgb_data), delay=0.0)

    def update_audio_stream(self, rgb_data: bytes) -> CommandResult:
        return self._send_sequence(audio_stream_update_sequence(rgb_data), delay=0.0)

    def apply_custom_rgb_openrgb(self, rgb_data: bytes, apply_color: Rgb = Rgb(255, 0, 0)) -> CommandResult:
        return self._send_sequence(
            openrgb_custom_rgb_apply_sequence(rgb_data, apply_color=apply_color),
            transport_override="output",
            read_replies=True,
        )

    def set_evision_light(self, mode: int, color: Rgb = Rgb(255, 0, 0), brightness: int = 4, speed: int = 2) -> CommandResult:
        return self._send_sequence(evision_light_sequence(mode, color, brightness, speed))
