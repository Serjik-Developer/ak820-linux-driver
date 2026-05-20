from __future__ import annotations

from dataclasses import dataclass

from .hidraw import AK820_PRODUCT_ID, AK820_VENDOR_ID, PACKET_LENGTH, HidrawError


@dataclass(frozen=True)
class UsbControlResult:
    bus: int | None
    address: int | None
    packets_sent: int


class UsbControlTransport:
    def __init__(self, interface: int = 1, detach_kernel: bool = False):
        try:
            import usb.core
            import usb.util
        except ModuleNotFoundError as exc:
            raise HidrawError("python3-pyusb не установлен") from exc
        self.usb_core = usb.core
        self.usb_util = usb.util
        self.interface = interface
        self.detach_kernel = detach_kernel
        self.device = None
        self.detached = False

    def __enter__(self) -> UsbControlTransport:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        device = self.usb_core.find(idVendor=AK820_VENDOR_ID, idProduct=AK820_PRODUCT_ID)
        if device is None:
            raise HidrawError("USB device 320f:505b не найден через libusb")
        self.device = device
        try:
            if self.detach_kernel and device.is_kernel_driver_active(self.interface):
                device.detach_kernel_driver(self.interface)
                self.detached = True
        except (NotImplementedError, self.usb_core.USBError):
            pass
        try:
            device.set_configuration()
        except self.usb_core.USBError:
            pass

    def close(self) -> None:
        if self.device is None:
            return
        try:
            self.usb_util.dispose_resources(self.device)
            if self.detached:
                try:
                    self.device.attach_kernel_driver(self.interface)
                except self.usb_core.USBError:
                    pass
        finally:
            self.device = None

    @property
    def bus(self) -> int | None:
        return getattr(self.device, "bus", None)

    @property
    def address(self) -> int | None:
        return getattr(self.device, "address", None)

    def send_output_report(self, packet: bytes) -> None:
        if self.device is None:
            raise HidrawError("USB control transport is not open")
        if len(packet) != PACKET_LENGTH:
            raise ValueError(f"HID packet must be {PACKET_LENGTH} bytes, got {len(packet)}")
        try:
            written = self.device.ctrl_transfer(
                0x21,  # host-to-device, class, interface
                0x09,  # SET_REPORT
                0x0200 | packet[0],
                self.interface,
                packet,
                timeout=1000,
            )
        except self.usb_core.USBError as exc:
            if getattr(exc, "errno", None) == 16 and not self.detach_kernel:
                raise HidrawError(
                    "USB interface занят usbhid. Для libusb нужен --detach-kernel; "
                    "после команды может потребоваться переподключить клавиатуру."
                ) from exc
            raise
        if written != len(packet):
            raise HidrawError(f"USB control transfer wrote {written} of {len(packet)} bytes")


def send_reports(packets: list[bytes], interface: int = 1, detach_kernel: bool = False) -> UsbControlResult:
    with UsbControlTransport(interface=interface, detach_kernel=detach_kernel) as transport:
        for packet in packets:
            transport.send_output_report(packet)
        return UsbControlResult(transport.bus, transport.address, len(packets))
