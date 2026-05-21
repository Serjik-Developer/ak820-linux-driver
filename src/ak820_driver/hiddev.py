from __future__ import annotations

import fcntl
import os
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from .hidraw import PACKET_LENGTH

HID_REPORT_TYPE_OUTPUT = 2
HID_REPORT_ID = 0x04
HIDDEV_MULTI_VALUES = 1024

_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14
_IOC_DIRBITS = 2

_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS

_IOC_WRITE = 1
_IOC_READ = 2


def _ioc(direction: int, type_: int, number: int, size: int) -> int:
    return (
        (direction << _IOC_DIRSHIFT)
        | (type_ << _IOC_TYPESHIFT)
        | (number << _IOC_NRSHIFT)
        | (size << _IOC_SIZESHIFT)
    )


HIDDEV_REPORT_INFO_SIZE = struct.calcsize("III")
HIDDEV_USAGE_REF_SIZE = struct.calcsize("IIIIIi")
HIDDEV_USAGE_REF_MULTI_SIZE = HIDDEV_USAGE_REF_SIZE + struct.calcsize("I") + HIDDEV_MULTI_VALUES * 4

HIDIOCSREPORT = _ioc(_IOC_WRITE, ord("H"), 0x08, HIDDEV_REPORT_INFO_SIZE)
HIDIOCSUSAGES = _ioc(_IOC_WRITE, ord("H"), 0x14, HIDDEV_USAGE_REF_MULTI_SIZE)


@dataclass(frozen=True)
class HiddevResult:
    path: Path
    packets_sent: int


class HiddevTransport:
    def __init__(self, path: str | os.PathLike[str] = "/dev/usb/hiddev1", delay: float = 0.02):
        self.path = Path(path)
        self.delay = delay
        self._fd: int | None = None

    def __enter__(self) -> HiddevTransport:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self._fd is not None:
            return
        self._fd = os.open(self.path, os.O_RDWR | os.O_CLOEXEC)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def send_output_report(self, packet: bytes) -> None:
        if self._fd is None:
            raise RuntimeError("hiddev transport is not open")
        if len(packet) != PACKET_LENGTH:
            raise ValueError(f"HID packet must be {PACKET_LENGTH} bytes, got {len(packet)}")
        if packet[0] != HID_REPORT_ID:
            raise ValueError(f"expected report id {HID_REPORT_ID:02x}, got {packet[0]:02x}")

        # hiddev keeps the report id separately. The 63 remaining report bytes
        # are written as consecutive usages in field 0, then flushed as report 4.
        multi = bytearray(HIDDEV_USAGE_REF_MULTI_SIZE)
        struct.pack_into(
            "IIIIIiI",
            multi,
            0,
            HID_REPORT_TYPE_OUTPUT,
            HID_REPORT_ID,
            0,
            0,
            0,
            0,
            PACKET_LENGTH - 1,
        )
        offset = HIDDEV_USAGE_REF_SIZE + 4
        for index, value in enumerate(packet[1:]):
            struct.pack_into("i", multi, offset + index * 4, value)
        fcntl.ioctl(self._fd, HIDIOCSUSAGES, multi, True)

        report = struct.pack("III", HID_REPORT_TYPE_OUTPUT, HID_REPORT_ID, 1)
        fcntl.ioctl(self._fd, HIDIOCSREPORT, report)
        if self.delay:
            time.sleep(self.delay)


def send_reports(
    reports: list[bytes],
    path: str | os.PathLike[str] = "/dev/usb/hiddev1",
    delay: float = 0.02,
) -> HiddevResult:
    with HiddevTransport(path, delay=delay) as transport:
        for report in reports:
            transport.send_output_report(report)
    return HiddevResult(path=Path(path), packets_sent=len(reports))
