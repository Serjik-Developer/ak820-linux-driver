from __future__ import annotations

import ctypes
import fcntl
import os
from dataclasses import dataclass
from pathlib import Path

from .hidraw import AK820_PRODUCT_ID, AK820_VENDOR_ID, PACKET_LENGTH, HidrawError

_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS
_IOC_READ = 2
_IOC_WRITE = 1
USBDEVFS_MAXDRIVERNAME = 255
USBDEVFS_DISCONNECT_CLAIM_IF_DRIVER = 0x01


class UsbdevfsCtrlTransfer(ctypes.Structure):
    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


class UsbdevfsDisconnectClaim(ctypes.Structure):
    _fields_ = [
        ("interface", ctypes.c_uint),
        ("flags", ctypes.c_uint),
        ("driver", ctypes.c_char * (USBDEVFS_MAXDRIVERNAME + 1)),
    ]


def _ioc(direction: int, number: int, size: int = 0) -> int:
    return (
        (direction << _IOC_DIRSHIFT)
        | (ord("U") << _IOC_TYPESHIFT)
        | (number << _IOC_NRSHIFT)
        | (size << _IOC_SIZESHIFT)
    )


USBDEVFS_CONTROL = _ioc(_IOC_READ | _IOC_WRITE, 0, ctypes.sizeof(UsbdevfsCtrlTransfer))
USBDEVFS_CLAIMINTERFACE = _ioc(_IOC_READ, 15, ctypes.sizeof(ctypes.c_uint))
USBDEVFS_RELEASEINTERFACE = _ioc(_IOC_READ, 16, ctypes.sizeof(ctypes.c_uint))
USBDEVFS_CONNECT = _ioc(0, 23)
USBDEVFS_DISCONNECT_CLAIM = _ioc(_IOC_READ, 27, ctypes.sizeof(UsbdevfsDisconnectClaim))


@dataclass(frozen=True)
class UsbfsResult:
    path: Path
    packets_sent: int


def find_usbfs_path() -> Path:
    try:
        import usb.core
    except ModuleNotFoundError as exc:
        raise HidrawError("python3-pyusb не установлен") from exc
    device = usb.core.find(idVendor=AK820_VENDOR_ID, idProduct=AK820_PRODUCT_ID)
    if device is None:
        raise HidrawError("USB device 320f:505b не найден")
    return Path(f"/dev/bus/usb/{device.bus:03d}/{device.address:03d}")


def send_reports(
    packets: list[bytes],
    interface: int = 1,
    path: Path | None = None,
    disconnect_claim: bool = False,
) -> UsbfsResult:
    usb_path = path or find_usbfs_path()
    fd = os.open(usb_path, os.O_RDWR | os.O_CLOEXEC)
    claimed = False
    try:
        if disconnect_claim:
            claim = UsbdevfsDisconnectClaim(
                interface=interface,
                flags=USBDEVFS_DISCONNECT_CLAIM_IF_DRIVER,
                driver=b"usbhid",
            )
            fcntl.ioctl(fd, USBDEVFS_DISCONNECT_CLAIM, claim)
            fcntl.ioctl(fd, USBDEVFS_CLAIMINTERFACE, ctypes.c_uint(interface))
            claimed = True
        for packet in packets:
            if len(packet) != PACKET_LENGTH:
                raise ValueError(f"HID packet must be {PACKET_LENGTH} bytes, got {len(packet)}")
            buffer = ctypes.create_string_buffer(packet, len(packet))
            transfer = UsbdevfsCtrlTransfer(
                bRequestType=0x21,
                bRequest=0x09,
                wValue=0x0200 | packet[0],
                wIndex=interface,
                wLength=len(packet),
                timeout=1000,
                data=ctypes.cast(buffer, ctypes.c_void_p),
            )
            fcntl.ioctl(fd, USBDEVFS_CONTROL, transfer)
        return UsbfsResult(usb_path, len(packets))
    finally:
        if claimed:
            try:
                fcntl.ioctl(fd, USBDEVFS_RELEASEINTERFACE, ctypes.c_uint(interface))
            except OSError:
                pass
            try:
                fcntl.ioctl(fd, USBDEVFS_CONNECT, 0)
            except OSError:
                pass
        os.close(fd)
