#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ak820_driver.hidraw import packet_to_hex
from ak820_driver.pcapng import hid_reports_from_usbpcap, packets, usbpcap_payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("pcapng", type=Path)
    parser.add_argument("--limit", type=int, default=80)
    args = parser.parse_args()

    lengths = Counter()
    total = 0
    for packet in packets(args.pcapng):
        total += 1
        payload = usbpcap_payload(packet)
        if payload is not None:
            lengths[len(payload)] += 1
    print(f"packets={total} usbpcap_payload_lengths={dict(lengths)}")

    reports = hid_reports_from_usbpcap(args.pcapng)
    print(f"report_id_04_len_64={len(reports)}")
    for index, report in enumerate(reports[: args.limit], start=1):
        print(f"#{index} {packet_to_hex(report)}")
    if len(reports) > args.limit:
        print(f"... {len(reports) - args.limit} more")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
