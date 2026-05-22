from __future__ import annotations

import errno
import fcntl
import os
import select
from dataclasses import dataclass
from pathlib import Path


AK820_VENDOR_ID = 0x320F
AK820_PRODUCT_ID = 0x505B
PACKET_LENGTH = 64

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


def hid_set_feature(length: int) -> int:
    return _ioc(_IOC_READ | _IOC_WRITE, ord("H"), 0x06, length)


def hid_set_output(length: int) -> int:
    return _ioc(_IOC_READ | _IOC_WRITE, ord("H"), 0x0B, length)


@dataclass(frozen=True)
class HidrawDevice:
    path: Path
    sysfs_path: Path
    hid_id: str
    name: str
    phys: str
    interface: str

    @property
    def vid_pid(self) -> tuple[int, int] | None:
        parts = self.hid_id.split(":")
        if len(parts) != 3:
            return None
        try:
            return int(parts[1], 16), int(parts[2], 16)
        except ValueError:
            return None


class HidrawError(RuntimeError):
    pass


def _read_uevent(hid_device_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in (hid_device_path / "uevent").read_text().splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
    except FileNotFoundError:
        pass
    return values


def list_hidraw_devices(
    vendor_id: int = AK820_VENDOR_ID,
    product_id: int = AK820_PRODUCT_ID,
) -> list[HidrawDevice]:
    devices: list[HidrawDevice] = []
    for hidraw_dir in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        resolved = hidraw_dir.resolve()
        hid_device_path = resolved.parent.parent
        uevent = _read_uevent(hid_device_path)
        hid_id = uevent.get("HID_ID", "")
        parts = hid_id.split(":")
        if len(parts) != 3:
            continue
        try:
            vid = int(parts[1], 16)
            pid = int(parts[2], 16)
        except ValueError:
            continue
        if vid != vendor_id or pid != product_id:
            continue
        devices.append(
            HidrawDevice(
                path=Path("/dev") / hidraw_dir.name,
                sysfs_path=hid_device_path,
                hid_id=hid_id,
                name=uevent.get("HID_NAME", ""),
                phys=uevent.get("HID_PHYS", ""),
                interface=hid_device_path.name,
            )
        )
    return devices


def read_report_descriptor(device: HidrawDevice) -> bytes:
    return (device.sysfs_path / "report_descriptor").read_bytes()


def packet_to_hex(packet: bytes) -> str:
    return " ".join(f"{byte:02x}" for byte in packet)


class HidrawTransport:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._fd: int | None = None

    def __enter__(self) -> HidrawTransport:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self._fd is not None:
            return
        try:
            self._fd = os.open(self.path, os.O_RDWR | os.O_CLOEXEC)
        except PermissionError as exc:
            raise HidrawError(
                f"Нет прав на {self.path}. Запусти через sudo или установи packaging/60-ak820.rules."
            ) from exc
        except FileNotFoundError as exc:
            raise HidrawError(f"hidraw-устройство не найдено: {self.path}") from exc

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def send_output_report(self, packet: bytes) -> None:
        if self._fd is None:
            raise HidrawError("hidraw transport is not open")
        if len(packet) != PACKET_LENGTH:
            raise ValueError(f"HID packet must be {PACKET_LENGTH} bytes, got {len(packet)}")
        try:
            written = os.write(self._fd, packet)
        except OSError as exc:
            if exc.errno in {errno.EINVAL, errno.EPIPE, errno.ENODEV, errno.EIO}:
                raise HidrawError(f"{self.path} не принял HID output report: {exc.strerror}") from exc
            raise
        if written != len(packet):
            raise HidrawError(f"{self.path} записал только {written} из {len(packet)} байт")

    def read_pending_reports(self, timeout: float = 0.02) -> int:
        if self._fd is None:
            raise HidrawError("hidraw transport is not open")

        read_count = 0
        while True:
            ready, _, _ = select.select([self._fd], [], [], timeout if read_count == 0 else 0)
            if not ready:
                return read_count
            try:
                os.read(self._fd, PACKET_LENGTH)
            except BlockingIOError:
                return read_count
            except OSError as exc:
                if exc.errno in {errno.EAGAIN, errno.EWOULDBLOCK}:
                    return read_count
                if exc.errno in {errno.EINVAL, errno.EPIPE, errno.ENODEV, errno.EIO}:
                    raise HidrawError(f"{self.path} не отдал HID input report: {exc.strerror}") from exc
                raise
            read_count += 1

    def send_feature_report(self, packet: bytes) -> None:
        if self._fd is None:
            raise HidrawError("hidraw transport is not open")
        if len(packet) != PACKET_LENGTH:
            raise ValueError(f"HID packet must be {PACKET_LENGTH} bytes, got {len(packet)}")
        try:
            fcntl.ioctl(self._fd, hid_set_feature(len(packet)), bytearray(packet), True)
        except OSError as exc:
            if exc.errno in {errno.EINVAL, errno.EPIPE, errno.ENODEV, errno.EIO}:
                raise HidrawError(f"{self.path} не принял HID feature report: {exc.strerror}") from exc
            raise

    def set_output_report(self, packet: bytes) -> None:
        if self._fd is None:
            raise HidrawError("hidraw transport is not open")
        if len(packet) != PACKET_LENGTH:
            raise ValueError(f"HID packet must be {PACKET_LENGTH} bytes, got {len(packet)}")
        try:
            fcntl.ioctl(self._fd, hid_set_output(len(packet)), bytearray(packet), True)
        except OSError as exc:
            if exc.errno in {errno.EINVAL, errno.EPIPE, errno.ENODEV, errno.EIO}:
                raise HidrawError(f"{self.path} не принял HID output set_report: {exc.strerror}") from exc
            raise

    def send_report(self, packet: bytes) -> None:
        try:
            self.set_output_report(packet)
        except HidrawError as set_output_error:
            try:
                self.send_output_report(packet)
            except HidrawError as write_output_error:
                try:
                    self.send_feature_report(packet)
                except HidrawError as feature_error:
                    raise HidrawError(
                        f"{set_output_error}; {write_output_error}; {feature_error}"
                    ) from feature_error
