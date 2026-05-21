from __future__ import annotations

import struct
from pathlib import Path
from typing import Iterator

SECTION_HEADER = 0x0A0D0D0A
INTERFACE_DESCRIPTION = 0x00000001
ENHANCED_PACKET = 0x00000006
SIMPLE_PACKET = 0x00000003


def read_blocks(path: Path) -> Iterator[tuple[int, bytes, str]]:
    data = path.read_bytes()
    offset = 0
    endian = "<"
    while offset + 12 <= len(data):
        block_type_le, total_length_le = struct.unpack_from("<II", data, offset)
        block_type_be, total_length_be = struct.unpack_from(">II", data, offset)
        block_type = block_type_le
        total_length = total_length_le
        if block_type_le == SECTION_HEADER:
            bom = struct.unpack_from("<I", data, offset + 8)[0]
            endian = "<" if bom == 0x1A2B3C4D else ">"
            block_type, total_length = struct.unpack_from(endian + "II", data, offset)
        elif total_length_le < 12 or offset + total_length_le > len(data):
            block_type = block_type_be
            total_length = total_length_be
        if total_length < 12 or offset + total_length > len(data):
            raise ValueError(f"bad pcapng block at offset {offset}")
        body = data[offset + 8 : offset + total_length - 4]
        yield block_type, body, endian
        offset += total_length


def packets(path: Path) -> Iterator[bytes]:
    for block_type, body, endian in read_blocks(path):
        if block_type == INTERFACE_DESCRIPTION:
            continue
        if block_type == ENHANCED_PACKET and len(body) >= 20:
            captured_len = struct.unpack_from(endian + "I", body, 12)[0]
            yield body[20 : 20 + captured_len]
        elif block_type == SIMPLE_PACKET and len(body) >= 4:
            original_len = struct.unpack_from(endian + "I", body, 0)[0]
            yield body[4 : 4 + original_len]


def usbpcap_payload(packet: bytes) -> bytes | None:
    if len(packet) < 28:
        return None
    # USBPcap uses a variable header. The first little-endian u16 is its length.
    header_len = int.from_bytes(packet[0:2], "little")
    if header_len < 27 or header_len >= len(packet):
        return None
    return packet[header_len:]


def hid_reports_from_usbpcap(
    path: Path,
    report_id: int = 0x04,
    report_len: int = 64,
    source: str = "auto",
) -> list[bytes]:
    control_reports: list[bytes] = []
    interrupt_reports: list[bytes] = []
    for packet in packets(path):
        payload = usbpcap_payload(packet)
        if not payload:
            continue
        # Prefer host-to-device SET_REPORT control payloads. USBPcap stores the
        # 8-byte setup packet before the HID report: bmRequestType, bRequest,
        # wValue, wIndex, wLength.
        if (
            len(payload) == report_len + 8
            and payload[:8] == bytes((0x21, 0x09, report_id, 0x02, 0x01, 0x00, report_len, 0x00))
        ):
            control_reports.append(payload[8:])
        elif len(payload) == report_len and payload[0] == report_id:
            interrupt_reports.append(payload)
    if source == "control":
        return control_reports
    if source == "interrupt":
        return interrupt_reports
    return control_reports or interrupt_reports
