from __future__ import annotations

import argparse
import colorsys
import math
import sys
from pathlib import Path

from .animations import ANIMATION_NAMES, HARDWARE_ANIMATIONS, SOFTWARE_ANIMATION_NAMES, animation_frame
from .audio import AudioCaptureError, PulseAudioLevelSource, default_monitor_source
from .controller import AK820Controller
from .hidraw import HidrawError, list_hidraw_devices, packet_to_hex, read_report_descriptor
from .input_events import find_keyboards, input_devices, read_key_events_multi, read_key_events_multi_timeout
from .keymap import INDEX_TO_KEY, key_index
from .live_animations import (
    DEFAULT_LIVE_ANIMATION,
    LIVE_ANIMATION_NAMES,
    decay_key_boosts,
    live_animation_frame,
    register_key_boost,
)
from .lyrics import SpotifyLyricsTracker
from .pcapng import hid_reports_from_usbpcap
from .protocol import (
    CUSTOM_RGB_SLOTS,
    Direction,
    LightingMode,
    Rgb,
    SLEEP_ALIASES,
    SleepTime,
    AUDIOMODE_CUSTOM_RGB_BYTES,
    custom_rgb_sequence,
    evision_light_sequence,
    empty_custom_rgb_table,
    mode_sequence,
    parse_rgb,
    set_rgb_slot,
    sleep_sequence,
)


def _hex_packet(value: str) -> bytes:
    text = value.replace(" ", "").replace(":", "").replace("-", "")
    if len(text) % 2:
        raise argparse.ArgumentTypeError("hex packet must contain complete bytes")
    try:
        data = bytes.fromhex(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if len(data) != 64:
        raise argparse.ArgumentTypeError(f"raw HID packet must be 64 bytes, got {len(data)}")
    return data


def _enum_names(enum_type: type) -> list[str]:
    return [item.name.replace("_", "-") for item in enum_type]


def _lighting_mode(value: str) -> LightingMode:
    key = value.replace("-", "_")
    try:
        return LightingMode[key]
    except KeyError as exc:
        choices = ", ".join(_enum_names(LightingMode))
        raise argparse.ArgumentTypeError(f"unknown mode '{value}', choices: {choices}") from exc


def _direction(value: str) -> Direction:
    key = value.replace("-", "_")
    try:
        return Direction[key]
    except KeyError as exc:
        choices = ", ".join(_enum_names(Direction))
        raise argparse.ArgumentTypeError(f"unknown direction '{value}', choices: {choices}") from exc


def _sleep_time(value: str) -> SleepTime:
    key = value.lower().replace(" ", "")
    try:
        return SLEEP_ALIASES[key]
    except KeyError as exc:
        choices = ", ".join(sorted(SLEEP_ALIASES))
        raise argparse.ArgumentTypeError(f"unknown sleep timeout '{value}', choices: {choices}") from exc


def _color(value: str) -> Rgb:
    try:
        return parse_rgb(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _key(value: str) -> int:
    try:
        return key_index(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ak820ctl")
    parser.add_argument("--hidraw", help="force /dev/hidrawN instead of auto-detection")
    parser.add_argument(
        "--transport",
        choices=["auto", "set-output", "output", "feature"],
        default="auto",
        help="HID report transport to use for writes",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("devices", help="list detected AK820 hidraw devices")
    subparsers.add_parser("input-devices", help="list /dev/input event devices")
    subparsers.add_parser("dump-descriptor", help="print HID report descriptors as hex")

    mode_parser = subparsers.add_parser("mode", help="set keyboard lighting mode")
    mode_parser.add_argument("mode", type=_lighting_mode, choices=list(LightingMode))
    mode_parser.add_argument("--color", type=_color, default=Rgb(255, 0, 0), help="'#rrggbb' or 'r,g,b'")
    mode_parser.add_argument("--brightness", type=int, default=5, choices=range(0, 6))
    mode_parser.add_argument("--speed", type=int, default=5, choices=range(0, 6))
    mode_parser.add_argument("--direction", type=_direction, default=Direction.left, choices=list(Direction))
    mode_parser.add_argument("--rainbow", action="store_true", help="use keyboard rainbow palette where mode supports it")
    mode_parser.add_argument("--dry-run", action="store_true", help="print packets without sending them")

    off_parser = subparsers.add_parser("off", help="turn lighting off")
    off_parser.add_argument("--dry-run", action="store_true")

    sleep_parser = subparsers.add_parser("sleep", help="set lighting sleep timeout")
    sleep_parser.add_argument("timeout", type=_sleep_time)
    sleep_parser.add_argument("--dry-run", action="store_true")

    raw_parser = subparsers.add_parser("raw", help="send one raw 64-byte HID report")
    raw_parser.add_argument("packet", type=_hex_packet)
    raw_parser.add_argument("--dry-run", action="store_true")

    replay_parser = subparsers.add_parser("replay-pcap", help="replay 64-byte report_id 04 packets from USBPcap")
    replay_parser.add_argument("pcapng", type=Path)
    replay_parser.add_argument("--usb-control", action="store_true", help="send via libusb SET_REPORT control transfers")
    replay_parser.add_argument("--usbfs-control", action="store_true", help="send via /dev/bus/usb USBDEVFS_CONTROL ioctl")
    replay_parser.add_argument("--hiddev", action="store_true", help="send via /dev/usb/hiddev HIDIOCSREPORT")
    replay_parser.add_argument("--hiddev-path", default="/dev/usb/hiddev1", help="hiddev node for --hiddev")
    replay_parser.add_argument("--interface", type=int, default=1, help="USB interface for --usb-control")
    replay_parser.add_argument("--detach-kernel", action="store_true", help="detach kernel HID driver before --usb-control")
    replay_parser.add_argument("--disconnect-claim", action="store_true", help="temporarily disconnect usbhid before --usbfs-control")
    replay_parser.add_argument(
        "--pcap-source",
        choices=["auto", "control", "interrupt"],
        default="auto",
        help="which USBPcap payloads to replay",
    )
    replay_parser.add_argument("--limit", type=int, help="send only the first N matching reports")
    replay_parser.add_argument("--dry-run", action="store_true")

    paint_parser = subparsers.add_parser("paint-index", help="paint one custom RGB slot by index")
    paint_parser.add_argument("index", type=int, choices=range(CUSTOM_RGB_SLOTS))
    paint_parser.add_argument("color", type=_color)
    paint_parser.add_argument("--base", choices=["off", "white"], default="off")
    paint_parser.add_argument("--usb-control", action="store_true", help="send via libusb SET_REPORT control transfers")
    paint_parser.add_argument("--usbfs-control", action="store_true", help="send via /dev/bus/usb USBDEVFS_CONTROL ioctl")
    paint_parser.add_argument("--hiddev", action="store_true", help="send via /dev/usb/hiddev HIDIOCSREPORT")
    paint_parser.add_argument("--hiddev-path", default="/dev/usb/hiddev1", help="hiddev node for --hiddev")
    paint_parser.add_argument("--interface", type=int, default=1, help="USB interface for --usb-control")
    paint_parser.add_argument("--detach-kernel", action="store_true", help="detach kernel HID driver before --usb-control")
    paint_parser.add_argument("--disconnect-claim", action="store_true", help="temporarily disconnect usbhid before --usbfs-control")
    paint_parser.add_argument("--dry-run", action="store_true")

    paint_key_parser = subparsers.add_parser("paint-key", help="paint one mapped key by name")
    paint_key_parser.add_argument("key", type=_key)
    paint_key_parser.add_argument("color", type=_color)
    paint_key_parser.add_argument("--base", choices=["off", "white"], default="off")
    paint_key_parser.add_argument("--dry-run", action="store_true")

    map_parser = subparsers.add_parser("keymap", help="print known custom RGB slot mapping")
    map_parser.add_argument("--all", action="store_true", help="include unknown scanned slots")

    scan_parser = subparsers.add_parser("scan-index", help="light each RGB slot one-by-one for mapping")
    scan_parser.add_argument("--color", type=_color, default=Rgb(255, 0, 0))
    scan_parser.add_argument("--base", choices=["off", "white"], default="off")
    scan_parser.add_argument("--delay", type=float, default=0.7)
    scan_parser.add_argument("--start", type=int, default=0, choices=range(CUSTOM_RGB_SLOTS))
    scan_parser.add_argument("--end", type=int, default=CUSTOM_RGB_SLOTS - 1, choices=range(CUSTOM_RGB_SLOTS))

    scan_keys_parser = subparsers.add_parser("scan-keys", help="light mapped keys one-by-one by name")
    scan_keys_parser.add_argument("--color", type=_color, default=Rgb(255, 0, 0))
    scan_keys_parser.add_argument("--base", choices=["off", "white"], default="white")
    scan_keys_parser.add_argument("--delay", type=float, default=2.0)
    scan_keys_parser.add_argument("--start", type=int, default=0, choices=range(CUSTOM_RGB_SLOTS))
    scan_keys_parser.add_argument("--end", type=int, default=CUSTOM_RGB_SLOTS - 1, choices=range(CUSTOM_RGB_SLOTS))
    scan_keys_parser.add_argument("--dry-run", action="store_true")

    listen_parser = subparsers.add_parser("listen-keys", help="print keys pressed on the AK820 input device")
    listen_parser.add_argument("--event", help="force one /dev/input/eventN instead of listening to all AK820 key interfaces")
    listen_parser.add_argument("--release", action="store_true", help="also print release events")
    listen_parser.add_argument("--hold", action="store_true", help="also print autorepeat hold events")
    listen_parser.add_argument("--pressed", action="store_true", help="print the currently pressed key set after every event")
    listen_parser.add_argument("--limit", type=int, help="stop after N printed events")

    shortcut_parser = subparsers.add_parser("shortcut-help", help="highlight available shortcuts while modifier keys are held")
    shortcut_parser.add_argument("--event", help="force one /dev/input/eventN instead of listening to all AK820 key interfaces")
    shortcut_parser.add_argument("--app", default="auto", help="active app profile: auto, all, browser, terminal, code, firefox, etc")
    shortcut_parser.add_argument("--config", help="JSON shortcut profile; defaults to ~/.config/ak820-driver/shortcuts.json")
    shortcut_parser.add_argument("--list", action="store_true", help="print loaded shortcuts and exit")
    shortcut_parser.add_argument("--dry-run", action="store_true", help="read keys and print suggestions without lighting")
    shortcut_parser.add_argument("--no-system", action="store_true", help="do not import GNOME/gsettings shortcuts")
    shortcut_parser.add_argument("--no-builtins", action="store_true", help="do not include built-in common/app shortcuts")
    shortcut_parser.add_argument(
        "--idle-color",
        type=_color,
        default=Rgb(8, 10, 18),
        help="base color while helper is active; use '#000000' for no background",
    )
    shortcut_parser.add_argument("--held-color", type=_color, default=Rgb(0, 150, 255), help="color for held keys")
    shortcut_parser.add_argument("--candidate-color", type=_color, default=Rgb(255, 180, 0), help="color for possible next keys")
    shortcut_parser.add_argument("--match-color", type=_color, default=Rgb(0, 255, 120), help="color for matched shortcut keys")
    shortcut_parser.add_argument("--no-restore", action="store_true", help="do not restore static white mode on exit")
    shortcut_parser.add_argument("--stop-key", default="esc", help="single key that exits the helper; default: esc")
    shortcut_parser.add_argument("--allow-ctrl-c-stop", action="store_true", help="let terminal Ctrl+C stop the helper")
    shortcut_parser.add_argument("--refresh-rate", type=float, default=20.0, help="frame refreshes per second while keys are held")

    studio_parser = subparsers.add_parser("studio", help="interactive terminal RGB editor")
    studio_parser.add_argument("--base", choices=["off", "white"], default="white")

    animate_parser = subparsers.add_parser("animate", help="run generated per-key RGB animations")
    animate_parser.add_argument("effect", choices=ANIMATION_NAMES)
    animate_parser.add_argument("--fps", type=float, default=2.0, help="target frames per second")
    animate_parser.add_argument("--duration", type=float, default=20.0, help="seconds to run; 0 means forever")
    animate_parser.add_argument("--brightness", type=float, default=0.8, help="0.0 to 1.0")
    animate_parser.add_argument("--base", choices=["off", "white"], default="off")
    animate_parser.add_argument("--packet-delay", type=float, default=0.0, help="delay between HID packets in each frame")
    animate_parser.add_argument("--dry-run", action="store_true", help="generate frames without sending to the keyboard")
    animate_parser.add_argument(
        "--stream",
        choices=["apply", "chunks", "full", "openrgb", "openrgb-apply"],
        default="apply",
        help="frame write strategy after the first full setup frame; openrgb uses EVision 0x11 custom writes",
    )
    animate_parser.add_argument(
        "--engine",
        choices=["auto", "software", "hardware"],
        default="auto",
        help="hardware uses built-in keyboard effects and does not stream frames",
    )

    live_parser = subparsers.add_parser("live-animation", help="run flicker-free live RGB animations")
    live_parser.add_argument("effect", nargs="?", choices=LIVE_ANIMATION_NAMES, default=DEFAULT_LIVE_ANIMATION)
    live_parser.add_argument("--event", help="force one /dev/input/eventN for typing-reactive effects")
    live_parser.add_argument("--fps", type=float, default=45.0, help="target frames per second")
    live_parser.add_argument("--duration", type=float, default=0.0, help="seconds to run; 0 means forever")
    live_parser.add_argument("--brightness", type=float, default=0.9, help="0.0 to 1.0")
    live_parser.add_argument("--dry-run", action="store_true", help="generate frames without sending to the keyboard")

    game_parser = subparsers.add_parser("game", help="run LED games on the keyboard")
    game_subparsers = game_parser.add_subparsers(dest="game", required=True)
    snake_parser = game_subparsers.add_parser("snake", help="play Snake on the keyboard LEDs")
    snake_parser.add_argument("--event", help="force one /dev/input/eventN for arrow controls")
    snake_parser.add_argument("--fps", type=float, default=7.0, help="game ticks per second")
    snake_parser.add_argument("--duration", type=float, default=0.0, help="seconds to run; 0 means forever")
    snake_parser.add_argument("--dry-run", action="store_true", help="simulate the game without sending to the keyboard")

    music_parser = subparsers.add_parser("music-reactive", help="drive hardware lighting from PipeWire/PulseAudio output level")
    music_parser.add_argument("--source", help="PulseAudio/PipeWire source, defaults to the current sink monitor")
    music_parser.add_argument("--fps", type=float, default=0.0, help="lighting updates per second; 0 chooses the driver-like default")
    music_parser.add_argument("--duration", type=float, default=0.0, help="seconds to run; 0 means forever")
    music_parser.add_argument("--gain", type=float, default=3.0, help="audio gain before mapping to brightness")
    music_parser.add_argument("--mode", type=int, default=6, help="EVision hardware mode to update; 6 is static")
    music_parser.add_argument("--color", type=_color, help="fixed color when --color-mode fixed")
    music_parser.add_argument(
        "--color-mode",
        choices=["random", "fixed"],
        default="random",
        help="random keeps the current per-key random hues; fixed uses --color",
    )
    music_parser.add_argument(
        "--style",
        choices=["smooth", "bars", "type1", "type1text", "type2", "type3", "type4"],
        default="type1",
        help="audio visualization style; type1text is type1 with lyrics overlay",
    )
    music_parser.add_argument(
        "--lyrics-overlay",
        action="store_true",
        help="overlay Spotify lyrics letters on top of any type-style music mode",
    )
    music_parser.add_argument("--decay", type=float, default=0.82, help="0..1 smoothing/decay amount")
    music_parser.add_argument(
        "--engine",
        choices=["auto", "software", "hardware"],
        default="auto",
        help="hardware uses the keyboard's 0x12 audio stream instead of per-frame RGB resets",
    )
    music_parser.add_argument("--dry-run", action="store_true", help="read audio and print levels without sending")

    daemon_parser = subparsers.add_parser("daemon", help="run or control the background lighting driver")
    daemon_parser.add_argument("action", choices=["start", "run", "stop", "status", "install-autostart", "uninstall-autostart"])
    daemon_parser.add_argument("--style", choices=["type1", "type2", "type1text"])
    daemon_parser.add_argument("--lyrics-overlay", action="store_true", help="overlay Spotify lyrics letters")
    daemon_parser.add_argument("--color-mode", choices=["random", "fixed"])
    daemon_parser.add_argument("--color", type=_color, help="fixed color for --color-mode fixed")
    daemon_parser.add_argument("--gain", type=float)
    daemon_parser.add_argument("--fps", type=float)
    daemon_parser.add_argument("--source", help="PulseAudio/PipeWire source; defaults to current sink monitor")

    return parser


def _print_packets(packets: list[bytes]) -> None:
    for index, packet in enumerate(packets, start=1):
        print(f"{index}: {packet_to_hex(packet)}")


def _devices(args: argparse.Namespace) -> int:
    devices = list_hidraw_devices()
    if not devices:
        print("AK820 320f:505b not found")
        return 1
    for device in devices:
        print(f"{device.path} {device.interface} {device.name} {device.phys}")
    return 0


def _input_devices(args: argparse.Namespace) -> int:
    devices = input_devices()
    if not devices:
        print("no /dev/input/event* devices found")
        return 1
    for device in devices:
        marker = " AK820" if device.is_ak820 else ""
        print(f"{device.path} {device.vendor}:{device.product} {device.name}{marker}")
    return 0


def _dump_descriptor(args: argparse.Namespace) -> int:
    devices = list_hidraw_devices()
    if args.hidraw:
        devices = [device for device in devices if str(device.path) == args.hidraw]
    if not devices:
        print("AK820 hidraw device not found", file=sys.stderr)
        return 1
    for device in devices:
        print(f"{device.path} {device.interface}")
        print(packet_to_hex(read_report_descriptor(device)))
    return 0


def _send_mode(args: argparse.Namespace, mode: LightingMode) -> int:
    packets = mode_sequence(mode, args.color, args.rainbow, args.brightness, args.speed, args.direction)
    if args.dry_run:
        _print_packets(packets)
        return 0
    result = AK820Controller(args.hidraw, transport=args.transport).set_mode(
        mode, args.color, args.rainbow, args.brightness, args.speed, args.direction
    )
    print(f"sent {result.packets_sent} packets via {result.device}")
    return 0


def _sleep(args: argparse.Namespace) -> int:
    packets = sleep_sequence(args.timeout)
    if args.dry_run:
        _print_packets(packets)
        return 0
    result = AK820Controller(args.hidraw, transport=args.transport).set_sleep(args.timeout)
    print(f"sent {result.packets_sent} packets via {result.device}")
    return 0


def _raw(args: argparse.Namespace) -> int:
    if args.dry_run:
        _print_packets([args.packet])
        return 0
    result = AK820Controller(args.hidraw, transport=args.transport)._send_sequence([args.packet])
    print(f"sent {result.packets_sent} packets via {result.device}")
    return 0


def _replay_pcap(args: argparse.Namespace) -> int:
    reports = hid_reports_from_usbpcap(args.pcapng, source=args.pcap_source)
    if args.limit is not None:
        reports = reports[: args.limit]
    if not reports:
        print("no 64-byte report_id 04 HID reports found", file=sys.stderr)
        return 1
    if args.dry_run:
        print(f"reports={len(reports)}")
        _print_packets(reports[:10])
        if len(reports) > 10:
            print(f"... {len(reports) - 10} more")
        return 0
    if args.usb_control:
        from .usb_control import send_reports

        result = send_reports(reports, interface=args.interface, detach_kernel=args.detach_kernel)
        print(f"sent {result.packets_sent} USB control packets via bus={result.bus} address={result.address}")
        return 0
    if args.usbfs_control:
        from .usbfs_control import send_reports

        result = send_reports(reports, interface=args.interface, disconnect_claim=args.disconnect_claim)
        print(f"sent {result.packets_sent} usbfs control packets via {result.path}")
        return 0
    if args.hiddev:
        from .hiddev import send_reports

        result = send_reports(reports, path=args.hiddev_path)
        print(f"sent {result.packets_sent} hiddev reports via {result.path}")
        return 0
    result = AK820Controller(args.hidraw, transport=args.transport)._send_sequence(reports)
    print(f"sent {result.packets_sent} packets via {result.device}")
    return 0


def _base_table(kind: str) -> bytearray:
    if kind == "white":
        return bytearray([255, 255, 255] * CUSTOM_RGB_SLOTS)
    return empty_custom_rgb_table()


def _paint_index(args: argparse.Namespace) -> int:
    table = _base_table(args.base)
    set_rgb_slot(table, args.index, args.color)
    packets = custom_rgb_sequence(bytes(table), apply_color=args.color)
    if args.dry_run:
        _print_packets(packets)
        return 0
    if args.usb_control:
        from .usb_control import send_reports

        result = send_reports(packets, interface=args.interface, detach_kernel=args.detach_kernel)
        print(f"painted index {args.index}; sent {result.packets_sent} USB control packets")
        return 0
    if args.usbfs_control:
        from .usbfs_control import send_reports

        result = send_reports(packets, interface=args.interface, disconnect_claim=args.disconnect_claim)
        print(f"painted index {args.index}; sent {result.packets_sent} usbfs control packets")
        return 0
    if args.hiddev:
        from .hiddev import send_reports

        result = send_reports(packets, path=args.hiddev_path)
        print(f"painted index {args.index}; sent {result.packets_sent} hiddev reports via {result.path}")
        return 0
    result = AK820Controller(args.hidraw, transport=args.transport).set_custom_rgb(bytes(table), apply_color=args.color)
    print(f"painted index {args.index}; sent {result.packets_sent} packets via {result.device}")
    return 0


def _paint_key(args: argparse.Namespace) -> int:
    table = _base_table(args.base)
    set_rgb_slot(table, args.key, args.color)
    packets = custom_rgb_sequence(bytes(table), apply_color=args.color)
    if args.dry_run:
        _print_packets(packets)
        return 0
    result = AK820Controller(args.hidraw, transport=args.transport).set_custom_rgb(bytes(table), apply_color=args.color)
    print(f"painted key index {args.key}; sent {result.packets_sent} packets via {result.device}")
    return 0


def _keymap(args: argparse.Namespace) -> int:
    for index in sorted(INDEX_TO_KEY):
        name = INDEX_TO_KEY[index]
        if name is None and not args.all:
            continue
        print(f"{index}: {name or 'unknown'}")
    return 0


def _scan_index(args: argparse.Namespace) -> int:
    import time

    if args.end < args.start:
        raise argparse.ArgumentTypeError("--end must be greater than or equal to --start")
    controller = AK820Controller(args.hidraw, transport=args.transport)
    for index in range(args.start, args.end + 1):
        table = _base_table(args.base)
        set_rgb_slot(table, index, args.color)
        result = controller.set_custom_rgb(bytes(table), apply_color=args.color)
        print(f"index {index} via {result.device}", flush=True)
        time.sleep(args.delay)
    return 0


def _scan_keys(args: argparse.Namespace) -> int:
    import time

    if args.end < args.start:
        raise argparse.ArgumentTypeError("--end must be greater than or equal to --start")
    controller = AK820Controller(args.hidraw, transport=args.transport)
    for index in range(args.start, args.end + 1):
        name = INDEX_TO_KEY.get(index)
        if name is None:
            continue
        table = _base_table(args.base)
        set_rgb_slot(table, index, args.color)
        if args.dry_run:
            print(f"{index}: {name}", flush=True)
            continue
        result = controller.set_custom_rgb(bytes(table), apply_color=args.color)
        print(f"{index}: {name} via {result.device}", flush=True)
        time.sleep(args.delay)
    return 0


def _listen_keys(args: argparse.Namespace) -> int:
    devices = find_keyboards(args.event)
    pressed: dict[tuple[str, int], str] = {}
    printed = 0
    if not devices:
        print("error: no AK820 input event devices found", file=sys.stderr)
        return 2
    for device in devices:
        print(f"listening on {device.path} {device.vendor}:{device.product} {device.name}", flush=True)
    multiple_devices = len(devices) > 1
    for event in read_key_events_multi(devices):
        if event.value == 1:
            pressed[(event.device.name, event.code)] = event.name
        elif event.value == 0:
            pressed.pop((event.device.name, event.code), None)

        if event.value == 0 and not args.release:
            continue
        if event.value == 2 and not args.hold:
            continue

        try:
            led_index = key_index(event.name)
            led = f" led={led_index}"
        except ValueError:
            led = " led=?"
        source = f" dev={event.device.name}" if multiple_devices else ""
        line = f"{event.action:7}{source} code={event.code:<3} key={event.name}{led}"
        if args.pressed:
            names = "+".join(name for _, name in sorted(pressed.items())) or "none"
            line += f" pressed={names}"
        print(line, flush=True)

        printed += 1
        if args.limit is not None and printed >= args.limit:
            return 0
    return 0


def _animate(args: argparse.Namespace) -> int:
    import time

    if args.engine == "hardware" or (args.engine == "auto" and args.effect in HARDWARE_ANIMATIONS):
        if args.effect not in HARDWARE_ANIMATIONS:
            choices = ", ".join(HARDWARE_ANIMATIONS)
            print(f"error: hardware engine effect must be one of: {choices}", file=sys.stderr)
            return 2
        controller = AK820Controller(args.hidraw, delay=args.packet_delay, transport=args.transport)
        effect = HARDWARE_ANIMATIONS[args.effect]
        if args.dry_run:
            _print_packets(evision_light_sequence(effect.mode, effect.color, brightness=effect.brightness, speed=effect.speed))
            return 0
        result = controller.set_evision_light(effect.mode, effect.color, brightness=effect.brightness, speed=effect.speed)
        print(f"hardware animation={args.effect} mode={effect.mode}; sent {result.packets_sent} packets via {result.device}")
        if args.duration > 0:
            time.sleep(args.duration)
        return 0

    if args.effect not in SOFTWARE_ANIMATION_NAMES:
        choices = ", ".join(SOFTWARE_ANIMATION_NAMES)
        print(f"error: software engine effect must be one of: {choices}", file=sys.stderr)
        return 2

    fps = max(0.1, args.fps)
    frame_delay = 1.0 / fps
    base = Rgb(255, 255, 255) if args.base == "white" else Rgb(0, 0, 0)
    controller = AK820Controller(args.hidraw, delay=args.packet_delay, transport=args.transport)
    frame = 0
    started = time.monotonic()
    dry_run_frames = max(1, int(args.duration * fps)) if args.dry_run and args.duration > 0 else 3
    print(f"animation={args.effect} fps={fps:g} duration={args.duration:g}s; Ctrl+C to stop", flush=True)
    while (args.duration <= 0 or time.monotonic() - started < args.duration) and (not args.dry_run or frame < dry_run_frames):
        frame_started = time.monotonic()
        table, apply = animation_frame(args.effect, frame, fps=fps, brightness=args.brightness, base=base)
        if args.dry_run:
            print(f"frame {frame} bytes={len(table)} apply=#{apply.red:02x}{apply.green:02x}{apply.blue:02x}", flush=True)
            frame += 1
            continue
        if args.stream == "openrgb-apply":
            result = controller.apply_custom_rgb_openrgb(table, apply_color=apply)
        elif frame == 0 or args.stream == "full":
            result = controller.set_custom_rgb(table, apply_color=apply)
        elif args.stream == "openrgb":
            result = controller.update_custom_rgb_openrgb(table)
        else:
            result = controller.update_custom_rgb(table, apply_color=apply, apply=args.stream == "apply")
        print(f"frame {frame} via {result.device}", flush=True)
        frame += 1
        elapsed = time.monotonic() - frame_started
        if elapsed < frame_delay:
            time.sleep(frame_delay - elapsed)
    return 0


def _live_animation(args: argparse.Namespace) -> int:
    import time

    fps = max(1.0, args.fps)
    frame_delay = 1.0 / fps
    brightness = max(0.0, min(1.0, args.brightness))
    controller = AK820Controller(args.hidraw, transport=args.transport)
    started = time.monotonic()
    frame = 0
    last_status = 0.0
    stream_started = False
    key_heat: dict[int, float] = {}
    global_heat = 0.0
    key_events = None
    if not args.dry_run:
        try:
            devices = find_keyboards(args.event)
            key_events = read_key_events_multi_timeout(devices, timeout_ms=0)
            print(f"typing-reactive devices={','.join(device.path.name for device in devices)}", flush=True)
        except FileNotFoundError as exc:
            print(f"typing-reactive disabled: {exc}", flush=True)
    dry_run_frames = max(1, int(args.duration * fps)) if args.dry_run and args.duration > 0 else 3
    print(f"live-animation={args.effect} fps={fps:g} duration={args.duration:g}s; Ctrl+C to stop", flush=True)
    try:
        while (args.duration <= 0 or time.monotonic() - started < args.duration) and (not args.dry_run or frame < dry_run_frames):
            frame_started = time.monotonic()
            if key_events is not None:
                try:
                    global_heat = _drain_live_key_events(key_events, key_heat, global_heat)
                except OSError as exc:
                    print(f"typing-reactive disabled: {exc}", flush=True)
                    key_events = None
            table = live_animation_frame(
                args.effect,
                frame,
                fps=fps,
                brightness=brightness,
                key_heat=key_heat,
                global_heat=global_heat,
            )
            if args.dry_run:
                print(f"frame {frame} bytes={len(table)} first=#{table[0]:02x}{table[1]:02x}{table[2]:02x}", flush=True)
                frame += 1
                continue
            if not stream_started:
                result = controller.set_audio_stream(table)
                stream_started = True
            else:
                result = controller.update_audio_stream(table)
            now = time.monotonic()
            if now - last_status >= 1.0:
                print(f"frame {frame} via {result.device}", flush=True)
                last_status = now
            frame += 1
            global_heat = decay_key_boosts(key_heat, global_heat, fps)
            elapsed = time.monotonic() - frame_started
            if elapsed < frame_delay:
                time.sleep(frame_delay - elapsed)
    except KeyboardInterrupt:
        print("live-animation stopped", flush=True)
    return 0


def _game(args: argparse.Namespace) -> int:
    if args.game == "snake":
        from .games import run_snake_game

        return run_snake_game(
            hidraw=args.hidraw,
            transport=args.transport,
            event=args.event,
            fps=args.fps,
            duration=args.duration,
            dry_run=args.dry_run,
        )
    print(f"error: unknown game '{args.game}'", file=sys.stderr)
    return 2


def _drain_live_key_events(key_events, key_heat: dict[int, float], global_heat: float) -> float:
    for _ in range(128):
        event = next(key_events)
        if event is None:
            return global_heat
        if event.value == 1:
            global_heat = register_key_boost(key_heat, event.name, global_heat)
    return global_heat


def _music_reactive(args: argparse.Namespace) -> int:
    import time

    source = args.source or default_monitor_source()
    controller = AK820Controller(args.hidraw, transport=args.transport)
    previous: tuple[int, Rgb] | None = None
    started = time.monotonic()
    smoothed = 0.0
    decay = max(0.0, min(0.98, args.decay))
    bar_state = [0.0, 0.0, 0.0]
    driver_styles = {"bars", "type1", "type1text", "type2", "type3", "type4"}
    use_hardware_stream = (args.engine == "hardware") or (args.engine == "auto" and args.style in driver_styles)
    fps = max(1.0, args.fps if args.fps > 0 else (90.0 if use_hardware_stream else 12.0))
    audio_chunk_ms = max(5, round(1000 / fps)) if use_hardware_stream else max(20, round(1000 / fps))
    audio_stream_started = False
    type1_state = [0.0, 0.0, 0.0]
    type1_peak = [0.0, 0.0, 0.0]
    type1_radius = 0.0
    lyrics_enabled = args.style == "type1text" or args.lyrics_overlay
    lyrics = SpotifyLyricsTracker() if lyrics_enabled else None
    last_status = 0.0
    frame = 0

    print(
        f"music-reactive source={source or 'default'} fps={fps:g} gain={args.gain:g} engine={args.engine} colors={args.color_mode} lyrics={'on' if lyrics_enabled else 'off'}; Ctrl+C to stop",
        flush=True,
    )
    with PulseAudioLevelSource(source=source, chunk_ms=audio_chunk_ms) as audio:
        for bands in audio.bands():
            if args.duration > 0 and time.monotonic() - started >= args.duration:
                return 0

            if args.style in driver_styles:
                values = [bands.bass * args.gain, bands.mid * args.gain, bands.high * args.gain]
                active_word = None
                lyrics_error = None
                if args.style in {"type1", "type1text", "type2", "type3", "type4"}:
                    type1_like = args.style in {"type1", "type1text"}
                    silent_type1 = type1_like and max(values) < 0.015
                    for index, value in enumerate(values):
                        scale = 0.38 if type1_like else 1.0
                        value = max(0.0, min(1.0, value * scale))
                        if silent_type1:
                            type1_state[index] = 0.0
                        elif value >= type1_state[index]:
                            type1_state[index] = value
                        else:
                            release = 0.42 if type1_like else 0.78
                            type1_state[index] = type1_state[index] * release + value * (1.0 - release)
                        peak_decay = 0.70 if type1_like else 0.93
                        type1_peak[index] = 0.0 if silent_type1 else max(type1_state[index], type1_peak[index] * peak_decay)
                    if type1_like:
                        target_radius = _type1_target_radius(type1_state)
                        if silent_type1:
                            type1_radius = 0.0
                        elif target_radius > type1_radius:
                            type1_radius = min(target_radius, type1_radius + 0.056)
                        else:
                            type1_radius = max(target_radius, type1_radius - 0.016)
                    else:
                        type1_radius = max(type1_state)
                    frame_style = "type1" if args.style == "type1text" else args.style
                    if use_hardware_stream:
                        table, apply_color = _music_driver_style_frame(
                            frame_style,
                            type1_state,
                            type1_peak,
                            frame,
                            type1_radius,
                            color_mode=args.color_mode,
                            fixed_color=args.color,
                        )
                        apply_color = Rgb(255, 255, 255)
                    else:
                        table, apply_color = _music_driver_style_frame(
                            frame_style,
                            type1_state,
                            type1_peak,
                            frame,
                            type1_radius,
                            color_mode=args.color_mode,
                            fixed_color=args.color,
                        )
                    if lyrics is not None:
                        active_word, lyrics_error = lyrics.update()
                        if active_word:
                            table = _overlay_text_word(table, active_word)
                else:
                    for index, value in enumerate(values):
                        value = max(0.0, min(1.0, value))
                        bar_state[index] = max(value, bar_state[index] * decay)
                    if use_hardware_stream:
                        table = _music_audio_frame(bar_state)
                        apply_color = Rgb(255, 255, 255)
                    else:
                        table, apply_color = _music_bars_frame(bar_state)
                if args.dry_run:
                    active = type1_state if args.style.startswith("type") else bar_state
                    print(f"bass={active[0]:.3f} mid={active[1]:.3f} high={active[2]:.3f}")
                elif use_hardware_stream:
                    active = type1_state if args.style.startswith("type") else bar_state
                    if not audio_stream_started:
                        result = controller.set_audio_stream(table)
                        audio_stream_started = True
                    else:
                        result = controller.update_audio_stream(table)
                    now = time.monotonic()
                    if now - last_status >= 1.0:
                        print(
                            _music_status_line(active, result.device, active_word, lyrics_error),
                            flush=True,
                        )
                        last_status = now
                else:
                    active = type1_state if args.style.startswith("type") else bar_state
                    result = controller.set_custom_rgb(table, apply_color=apply_color)
                    print(
                        f"bass={active[0]:.2f} mid={active[1]:.2f} high={active[2]:.2f} via {result.device}",
                        flush=True,
                    )
                frame += 1
                continue

            smoothed = smoothed * decay + bands.level * (1.0 - decay)
            level = max(0.0, min(1.0, smoothed * args.gain))
            brightness = max(0, min(5, round(level * 5)))
            color = args.color or _level_color(level)

            if args.dry_run:
                print(f"level={level:.3f} brightness={brightness} color=#{color.red:02x}{color.green:02x}{color.blue:02x}")
            elif previous != (brightness, color):
                result = controller.set_evision_light(args.mode, color, brightness=brightness, speed=2)
                print(f"level={level:.2f} brightness={brightness} via {result.device}", flush=True)
                previous = (brightness, color)

    return 0


def _daemon(args: argparse.Namespace) -> int:
    from .background import (
        DaemonConfig,
        daemon_status,
        install_autostart,
        read_config,
        run_daemon,
        start_daemon,
        stop_daemon,
        uninstall_autostart,
        write_config,
    )

    if args.action == "run":
        return run_daemon(hidraw=args.hidraw, transport=args.transport)
    if args.action == "stop":
        stopped = stop_daemon(hidraw=args.hidraw, transport=args.transport)
        print("daemon stopped" if stopped else "daemon is not running")
        return 0
    if args.action == "status":
        status = daemon_status()
        config = read_config()
        state = "running" if status["running"] else "stopped"
        pid_text = status["pid"] if status["running"] else "-"
        print(f"daemon {state} pid={pid_text}")
        print(f"autostart={'installed' if status['autostart'] else 'not-installed'} service={status['service']}")
        print(f"config={status['config']}")
        print(f"log={status['log']}")
        print(
            f"style={config.style} lyrics={'on' if config.lyrics_overlay else 'off'} colors={config.color_mode} color=#{config.fixed_color.red:02x}{config.fixed_color.green:02x}{config.fixed_color.blue:02x}",
        )
        return 0

    previous_config = read_config()
    requested_style = args.style or previous_config.style
    lyrics_overlay = previous_config.lyrics_overlay or args.lyrics_overlay or requested_style == "type1text"
    style = "type1" if requested_style == "type1text" else requested_style
    config = DaemonConfig(
        style=style,
        lyrics_overlay=lyrics_overlay,
        color_mode=args.color_mode or previous_config.color_mode,
        fixed_color=args.color or previous_config.fixed_color,
        gain=args.gain if args.gain is not None else previous_config.gain,
        fps=args.fps if args.fps is not None else previous_config.fps,
        source=args.source if args.source is not None else previous_config.source,
    )
    if args.action == "install-autostart":
        path = install_autostart(config, hidraw=args.hidraw, transport=args.transport)
        print(f"autostart installed {path}")
        return 0
    if args.action == "uninstall-autostart":
        removed = uninstall_autostart()
        print("autostart uninstalled" if removed else "autostart was not installed")
        return 0

    pid, started = start_daemon(config, hidraw=args.hidraw, transport=args.transport)
    write_config(config)
    print(("daemon started" if started else "daemon updated") + f" pid={pid or '-'}")
    return 0


def _shortcut_help(args: argparse.Namespace) -> int:
    from .shortcuts import run_shortcut_help

    return run_shortcut_help(
        hidraw=args.hidraw,
        transport=args.transport,
        event=args.event,
        app=args.app,
        config=args.config,
        include_system=not args.no_system,
        include_builtins=not args.no_builtins,
        list_only=args.list,
        dry_run=args.dry_run,
        idle_color=args.idle_color,
        held_color=args.held_color,
        candidate_color=args.candidate_color,
        match_color=args.match_color,
        restore=not args.no_restore,
        stop_key=args.stop_key,
        allow_ctrl_c_stop=args.allow_ctrl_c_stop,
        refresh_rate=args.refresh_rate,
    )


def _level_color(level: float) -> Rgb:
    hue = 0.66 - max(0.0, min(1.0, level)) * 0.66
    red, green, blue = colorsys.hsv_to_rgb(hue, 1.0, max(0.08, min(1.0, level)))
    return Rgb(round(red * 255), round(green * 255), round(blue * 255))


def _music_status_line(active: list[float], device: str, word: str | None, lyrics_error: str | None) -> str:
    text = f"bass={active[0]:.2f} mid={active[1]:.2f} high={active[2]:.2f}"
    if word:
        text += f" word={word}"
    elif lyrics_error:
        text += f" lyrics={lyrics_error}"
    return f"{text} via {device}"


def _overlay_text_word(table: bytes, word: str) -> bytes:
    from .layout import CHAR_TO_KEY

    cyrillic_to_key = {
        "й": "q", "ц": "w", "у": "e", "к": "r", "е": "t", "н": "y", "г": "u", "ш": "i", "щ": "o", "з": "p",
        "х": "left-bracket", "ъ": "right-bracket", "ф": "a", "ы": "s", "в": "d", "а": "f", "п": "g", "р": "h",
        "о": "j", "л": "k", "д": "l", "ж": "semicolon", "э": "apostrophe", "я": "z", "ч": "x", "с": "c",
        "м": "v", "и": "b", "т": "n", "ь": "m", "б": "comma", "ю": "dot", "ё": "grave",
    }
    frame = bytearray(table)
    for char in word.lower():
        key = CHAR_TO_KEY.get(char) or cyrillic_to_key.get(char)
        if not key:
            continue
        _set_audio_index(frame, key_index(key), Rgb(255, 0, 0))
    return bytes(frame)


def _music_bars_frame(values: list[float]) -> tuple[bytes, Rgb]:
    from .layout import layout_boxes
    from .protocol import set_rgb_slot

    colors = (Rgb(0, 130, 255), Rgb(0, 255, 120), Rgb(255, 70, 0))
    table = bytearray(CUSTOM_RGB_SLOTS * 3)
    boxes = layout_boxes()
    max_x = max(box.x + box.width for box in boxes)
    max_y = max(box.y for box in boxes) or 1
    band_width = max_x / 3.0
    apply = colors[1]

    for box in boxes:
        center = box.x + box.width / 2
        band = min(2, int(center / band_width))
        height = round(max(0.0, min(1.0, values[band])) * (max_y + 1))
        row_from_bottom = max_y - box.y
        if row_from_bottom < height:
            color = colors[band]
            apply = color
        else:
            color = Rgb(0, 0, 0)
        set_rgb_slot(table, box.index, color)

    return bytes(table), apply


def _music_audio_frame(values: list[float]) -> bytes:
    from .layout import layout_boxes

    colors = (Rgb(0, 130, 255), Rgb(0, 255, 120), Rgb(255, 70, 0))
    frame = bytearray(AUDIOMODE_CUSTOM_RGB_BYTES)
    boxes = layout_boxes()
    max_x = max(box.x + box.width for box in boxes)
    max_y = max(box.y for box in boxes) or 1
    band_width = max_x / 3.0

    for slot, box in enumerate(boxes):
        center = box.x + box.width / 2
        band = min(2, int(center / band_width))
        height = round(max(0.0, min(1.0, values[band])) * (max_y + 1))
        row_from_bottom = max_y - box.y
        if row_from_bottom < height:
            color = colors[band]
        else:
            color = Rgb(0, 0, 0)
        offset = slot * 3
        if offset + 3 <= len(frame):
            frame[offset : offset + 3] = bytes((color.red, color.green, color.blue))

    return bytes(frame)


def _scale_color(color: Rgb, scale: float) -> Rgb:
    scale = max(0.0, min(1.0, scale))
    return Rgb(round(color.red * scale), round(color.green * scale), round(color.blue * scale))


def _set_audio_index(frame: bytearray, index: int, color: Rgb) -> None:
    offset = index * 3
    if offset + 3 <= len(frame):
        frame[offset : offset + 3] = bytes((color.red, color.green, color.blue))


def _type1_level(values: list[float]) -> float:
    weighted = values[0] * 0.52 + values[1] * 0.28 + values[2] * 0.20
    punch = max(values)
    level = max(weighted, punch * 0.82) + max(0.0, punch - 0.45) * 0.18
    return max(0.0, min(1.0, level))


def _type1_target_radius(values: list[float]) -> float:
    level = _type1_level(values)
    if level < 0.035:
        return 0.0
    normalized = max(0.0, min(1.0, (level - 0.035) / 0.965))
    return min(1.0, 0.36 + normalized ** 1.25 * 0.64)


def _type1_key_position(index: int) -> tuple[float, float]:
    column = index // 8
    row = min(index % 8, 5)
    return column / 15.0, (5 - row) / 5.0


def _type1_random_color(index: int, progress: float, frame_index: int) -> Rgb:
    seed = (index * 1103515245 + 12345) & 0xFFFFFFFF
    base_hue = ((seed >> 8) & 0xFFFF) / 0x10000
    hue = (base_hue + progress * 0.22 + frame_index * 0.004) % 1.0
    red, green, blue = colorsys.hsv_to_rgb(hue, 0.92, 1.0)
    return Rgb(round(red * 255), round(green * 255), round(blue * 255))


def _type2_random_color(index: int, depth: float, frame_index: int) -> Rgb:
    seed = (index * 1103515245 + 12345) & 0xFFFFFFFF
    base_hue = ((seed >> 8) & 0xFFFF) / 0x10000
    hue = (base_hue + depth * 0.18 + frame_index * 0.003) % 1.0
    red, green, blue = colorsys.hsv_to_rgb(hue, 0.92, 1.0)
    return Rgb(round(red * 255), round(green * 255), round(blue * 255))


def _type_random_color(index: int, depth: float, frame_index: int, mode: str, fixed_color: Rgb | None) -> Rgb:
    if mode == "fixed":
        return fixed_color or Rgb(255, 255, 255)
    return _type2_random_color(index, depth, frame_index)


def _type2_sector_value(angle: float, values: list[float], peaks: list[float]) -> float:
    sector = int(((angle + 22.5) % 360.0) // 45.0)
    bass, mid, high = values
    peak = max(peaks)
    mixes = (
        bass * 0.95 + mid * 0.34 + high * 0.18,
        bass * 0.56 + mid * 0.46 + high * 0.24,
        mid * 0.60 + high * 0.35 + bass * 0.05,
        high * 0.70 + mid * 0.25 + bass * 0.05,
        high * 0.55 + mid * 0.35 + bass * 0.10,
        mid * 0.55 + bass * 0.30 + high * 0.15,
        bass * 0.65 + high * 0.25 + mid * 0.10,
        bass * 0.50 + mid * 0.25 + high * 0.25,
    )
    return max(0.0, min(1.0, mixes[sector] + peak * 0.08))


def _type2_right_zone(values: list[float], peaks: list[float]) -> float:
    bass, mid, high = values
    peak = max(peaks)
    zone = high * 0.85 + mid * 0.25 + bass * 0.10 + peak * 0.35
    return max(0.0, min(1.0, zone))


def _type2_far_right_zone(values: list[float], peaks: list[float]) -> float:
    bass, mid, high = values
    peak = max(peaks)
    zone = high * 1.10 + mid * 0.40 + bass * 0.08 + peak * 0.45
    return max(0.0, min(1.0, zone))


def _type2_key_position(box, max_x: float, max_y: float) -> tuple[float, float]:
    return (box.x + box.width / 2) / max_x, box.y / max_y


def _type2_center_point(boxes) -> tuple[float, float]:
    anchors: list[tuple[float, float]] = []
    for name in ("y", "u", "h", "j"):
        box = next((box for box in boxes if box.name == name), None)
        if box is not None:
            anchors.append((box.x + box.width / 2, float(box.y)))
    if not anchors:
        return 0.49, 0.52
    return (
        sum(x for x, _ in anchors) / len(anchors),
        sum(y for _, y in anchors) / len(anchors),
    )


def _type2_sector_mix(angle: float, values: list[float]) -> float:
    bass, mid, high = values
    sector = int(((angle + 22.5) % 360.0) // 45.0)
    mixes = (
        high * 0.62 + mid * 0.24 + bass * 0.14,
        high * 0.54 + mid * 0.30 + bass * 0.16,
        mid * 0.58 + high * 0.22 + bass * 0.20,
        mid * 0.52 + bass * 0.32 + high * 0.16,
        bass * 0.60 + mid * 0.24 + high * 0.16,
        bass * 0.70 + mid * 0.18 + high * 0.12,
        bass * 0.52 + mid * 0.26 + high * 0.22,
        mid * 0.36 + high * 0.34 + bass * 0.30,
    )
    return max(0.0, min(1.0, mixes[sector]))


def _music_driver_style_frame(
    style: str,
    values: list[float],
    peaks: list[float],
    frame_index: int,
    type1_radius: float | None = None,
    color_mode: str = "random",
    fixed_color: Rgb | None = None,
) -> tuple[bytes, Rgb]:
    from .layout import layout_boxes

    base_colors = (Rgb(0, 160, 255), Rgb(0, 255, 140), Rgb(255, 110, 0))
    palette = (Rgb(255, 0, 80), Rgb(255, 150, 0), Rgb(0, 230, 120), Rgb(0, 150, 255), Rgb(170, 80, 255))
    peak_color = Rgb(255, 255, 255)
    frame = bytearray(AUDIOMODE_CUSTOM_RGB_BYTES)
    boxes = layout_boxes()
    max_x = max(box.x + box.width for box in boxes)
    max_y = max(box.y for box in boxes) or 1
    band_width = max_x / 3.0
    level = _type1_level(values) if style == "type1" else max(values)
    phase = frame_index * 0.18
    center_raw_x, center_raw_y = _type2_center_point(boxes)
    center_x = center_raw_x / max_x
    center_y = center_raw_y / max_y
    max_center_distance = ((max(center_x, 1.0 - center_x) ** 2 + max(center_y, 1.0 - center_y) ** 2) ** 0.5) or 1.0

    for slot, box in enumerate(boxes):
        center = box.x + box.width / 2
        band = min(2, int(center / band_width))
        height = round(max(0.0, min(1.0, values[band])) * (max_y + 1))
        peak_height = round(max(0.0, min(1.0, peaks[band])) * (max_y + 1))
        row_from_bottom = max_y - box.y

        if style == "type1":
            x_progress, y_progress = _type1_key_position(box.index)
            progress = (x_progress + y_progress) / 2.0
            off_axis = abs(y_progress - x_progress)
            if type1_radius is None:
                type1_radius = _type1_target_radius(values)
            if type1_radius <= 0.0:
                color = Rgb(0, 0, 0)
                offset = slot * 3
                if offset + 3 <= len(frame):
                    frame[offset : offset + 3] = bytes((color.red, color.green, color.blue))
                continue
            target = type1_radius
            axis_width = 0.22 + target * 0.38
            color_seed = _type1_random_color(box.index, progress, frame_index)
            if color_mode == "fixed":
                color_seed = fixed_color or Rgb(255, 255, 255)
            lower_base_score = ((x_progress / 0.70) ** 2 + (y_progress / 0.74) ** 2) ** 0.5
            upper_left_score = ((x_progress / 0.50) ** 2 + ((1.0 - y_progress) / 0.42) ** 2) ** 0.5
            base_score = min(lower_base_score, upper_left_score)
            base_floor = 0.0
            if base_score <= 1.0 and progress <= max(target, 0.64):
                base_intensity = (0.30 + (1.0 - base_score) * 0.70) * min(1.0, level * 2.1)
                if base_score <= 0.58:
                    base_intensity = max(base_intensity, 1.0 - base_score * 0.42)
                base_floor = base_intensity
                color = _scale_color(color_seed, base_intensity)
            else:
                color = Rgb(0, 0, 0)

            if progress <= target and off_axis <= axis_width:
                edge_width = 0.085 + level * 0.035
                fill = 0.16 + 0.84 * min(1.0, progress / max(target, 0.01))
                edge = max(0.0, 1.0 - (target - progress) / edge_width)
                axis_fade = max(0.0, 1.0 - off_axis / max(axis_width, 0.01))
                intensity = max(fill * min(1.0, level * 1.55), edge * min(1.0, level * 1.95))
                intensity *= 0.50 + axis_fade * 0.50
                intensity = max(intensity, base_floor)
                color = _scale_color(color_seed, intensity)
                if edge > 0.55:
                    edge_color = Rgb(
                        max(color.red, round(255 * edge * axis_fade)),
                        max(color.green, round(220 * edge * axis_fade)),
                        max(color.blue, round(150 * edge * axis_fade)),
                    )
                    color = Rgb(max(color.red, edge_color.red), max(color.green, edge_color.green), max(color.blue, edge_color.blue))
        elif style == "type2":
            x_progress, y_progress = _type2_key_position(box, max_x, max_y)
            dx = x_progress - center_x
            dy = y_progress - center_y
            distance = ((dx * dx * 0.98) + (dy * dy * 1.02)) ** 0.5 / max_center_distance
            angle = (math.degrees(math.atan2(dy, dx)) + 360.0) % 360.0
            sector_level = _type2_sector_mix(angle, values)
            peak_boost = max(peaks) * 0.10
            radius = 0.10 + min(1.0, sector_level + peak_boost) ** 1.22 * 0.58
            core = max(0.0, 1.0 - distance / 0.15) * (0.48 + level * 0.52)
            ring = max(0.0, 1.0 - abs(distance - radius) / 0.08) * (0.22 + sector_level * 0.78)
            ripple = max(0.0, 1.0 - abs(distance - (0.16 + sector_level * 0.08)) / 0.07) * sector_level * 0.10
            directional = max(0.0, 1.0 - abs(math.sin(math.radians(angle))) * 0.55) * sector_level * 0.18
            intensity = max(core, ring, ripple, directional)
            color = _scale_color(_type_random_color(box.index, distance, frame_index, color_mode, fixed_color), intensity)
        elif style == "type3":
            sweep = ((center / max_x) * 2.0 - phase) % 2.0
            intensity = max(0.0, 1.0 - abs(sweep - 1.0) * 1.8) * (0.25 + level * 0.75)
            color = _scale_color(base_colors[band], intensity)
        elif style == "type4":
            beat = max(0.0, min(1.0, peaks[0] * 0.65 + peaks[1] * 0.25 + peaks[2] * 0.10))
            distance = abs((box.x + box.width / 2) - max_x / 2) / (max_x / 2)
            intensity = max(0.0, beat - distance * 0.45)
            color = _scale_color(palette[(frame_index // 8) % len(palette)], intensity)
        elif row_from_bottom < height:
            distance = height - row_from_bottom
            color = _scale_color(base_colors[band], max(0.2, 1.0 - distance * 0.18))
        else:
            color = Rgb(0, 0, 0)

        if style in {"type1", "type2"}:
            _set_audio_index(frame, box.index, color)
        else:
            offset = slot * 3
            if offset + 3 <= len(frame):
                frame[offset : offset + 3] = bytes((color.red, color.green, color.blue))

    return bytes(frame), peak_color


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "devices":
            return _devices(args)
        if args.command == "input-devices":
            return _input_devices(args)
        if args.command == "dump-descriptor":
            return _dump_descriptor(args)
        if args.command == "mode":
            return _send_mode(args, args.mode)
        if args.command == "off":
            args.color = Rgb(0, 0, 0)
            args.brightness = 0
            args.speed = 0
            args.direction = Direction.left
            args.rainbow = False
            return _send_mode(args, LightingMode.off)
        if args.command == "sleep":
            return _sleep(args)
        if args.command == "raw":
            return _raw(args)
        if args.command == "replay-pcap":
            return _replay_pcap(args)
        if args.command == "paint-index":
            return _paint_index(args)
        if args.command == "paint-key":
            return _paint_key(args)
        if args.command == "keymap":
            return _keymap(args)
        if args.command == "scan-index":
            return _scan_index(args)
        if args.command == "scan-keys":
            return _scan_keys(args)
        if args.command == "listen-keys":
            return _listen_keys(args)
        if args.command == "shortcut-help":
            return _shortcut_help(args)
        if args.command == "studio":
            from .tui import run_studio

            run_studio(hidraw=args.hidraw, transport=args.transport, base=args.base)
            return 0
        if args.command == "animate":
            return _animate(args)
        if args.command == "live-animation":
            return _live_animation(args)
        if args.command == "game":
            return _game(args)
        if args.command == "music-reactive":
            return _music_reactive(args)
        if args.command == "daemon":
            return _daemon(args)
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return 130
    except (FileNotFoundError, PermissionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except HidrawError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except AudioCaptureError as exc:
        print(f"audio error: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
