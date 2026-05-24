from __future__ import annotations

import math
import os
import random
import select
import sys
import termios
import time
import tty
from dataclasses import dataclass
from functools import lru_cache

from .controller import AK820Controller
from .input_events import find_keyboards, read_key_events_multi_timeout
from .layout import layout_boxes
from .protocol import AUDIOMODE_CUSTOM_RGB_BYTES, Rgb


DIRECTION_KEYS = {
    "left-arrow": "left",
    "right-arrow": "right",
    "up-arrow": "up",
    "down-arrow": "down",
}
OPPOSITE = {"left": "right", "right": "left", "up": "down", "down": "up"}
SNAKE_GAME_NAMES = ("snake",)


@dataclass(frozen=True)
class SnakeCell:
    index: int
    name: str
    row: int
    x: float


@dataclass(frozen=True)
class SnakeBoard:
    cells: tuple[SnakeCell, ...]
    rows: tuple[tuple[SnakeCell, ...], ...]

    def by_name(self, name: str) -> SnakeCell | None:
        return next((cell for cell in self.cells if cell.name == name), None)

    def by_index(self, index: int) -> SnakeCell:
        return next(cell for cell in self.cells if cell.index == index)

    def neighbor(self, index: int, direction: str) -> int:
        cell = self.by_index(index)
        row = self.rows[cell.row]
        if direction in {"left", "right"}:
            pos = next(pos for pos, item in enumerate(row) if item.index == index)
            step = -1 if direction == "left" else 1
            return row[(pos + step) % len(row)].index

        step = -1 if direction == "up" else 1
        target_row = self.rows[(cell.row + step) % len(self.rows)]
        return min(target_row, key=lambda item: abs(item.x - cell.x)).index


class SnakeGame:
    def __init__(self, seed: int | None = None) -> None:
        self.board = snake_board()
        self.rng = random.Random(seed)
        self.snake: list[int] = []
        self.food = 0
        self.direction = "right"
        self.pending_direction = "right"
        self.score = 0
        self.crash_frames = 0
        self.reset()

    def reset(self) -> None:
        names = ("j", "h", "g", "f")
        indexes = [cell.index for name in names if (cell := self.board.by_name(name)) is not None]
        if len(indexes) < 4:
            indexes = [cell.index for cell in self.board.cells[:4]]
        self.snake = indexes
        self.direction = "right"
        self.pending_direction = "right"
        self.score = 0
        self.crash_frames = 0
        self.food = self._spawn_food()

    def turn(self, direction: str) -> None:
        if direction not in OPPOSITE:
            return
        if direction == OPPOSITE[self.direction]:
            return
        self.pending_direction = direction

    def step(self) -> None:
        if self.crash_frames > 0:
            self.crash_frames -= 1
            if self.crash_frames == 0:
                self.reset()
            return

        self.direction = self.pending_direction
        head = self.snake[0]
        next_head = self.board.neighbor(head, self.direction)
        grow = next_head == self.food
        occupied = set(self.snake if grow else self.snake[:-1])
        if next_head in occupied:
            self.snake.insert(0, next_head)
            self.crash_frames = 5
            return

        self.snake.insert(0, next_head)
        if grow:
            self.score += 1
            self.food = self._spawn_food()
        else:
            self.snake.pop()

    def frame(self, tick: int) -> bytes:
        frame = bytearray(AUDIOMODE_CUSTOM_RGB_BYTES)
        for cell in self.board.cells:
            _set_index(frame, cell.index, Rgb(0, 5, 8))

        _draw_direction_hints(frame, self.direction)
        _draw_score(frame, self.score)

        food_pulse = 0.62 + 0.38 * ((math.sin(tick * 0.35) + 1.0) / 2.0)
        _set_index(frame, self.food, _scale(Rgb(255, 45, 0), food_pulse))

        crashed = self.crash_frames > 0
        length = max(1, len(self.snake) - 1)
        for pos, index in reversed(list(enumerate(self.snake))):
            if crashed:
                color = Rgb(255, 0, 20) if tick % 2 == 0 else Rgb(120, 0, 0)
            elif pos == 0:
                color = Rgb(120, 255, 80)
            else:
                scale = 0.32 + 0.58 * (1.0 - pos / max(1, length))
                color = _scale(Rgb(0, 220, 95), scale)
            _set_index(frame, index, color)

        return bytes(frame)

    def _spawn_food(self) -> int:
        choices = [cell.index for cell in self.board.cells if cell.index not in set(self.snake)]
        return self.rng.choice(choices) if choices else self.snake[-1]


@lru_cache(maxsize=1)
def snake_board() -> SnakeBoard:
    boxes = layout_boxes()
    row_numbers = sorted({box.y for box in boxes})
    row_index = {row: index for index, row in enumerate(row_numbers)}
    rows: list[list[SnakeCell]] = [[] for _ in row_numbers]
    for box in boxes:
        cell = SnakeCell(index=box.index, name=box.name, row=row_index[box.y], x=box.x + box.width / 2)
        rows[cell.row].append(cell)
    sorted_rows = tuple(tuple(sorted(row, key=lambda cell: cell.x)) for row in rows)
    cells = tuple(cell for row in sorted_rows for cell in row)
    return SnakeBoard(cells=cells, rows=sorted_rows)


def run_snake_game(
    *,
    hidraw: str | None = None,
    transport: str = "auto",
    event: str | None = None,
    fps: float = 7.0,
    duration: float = 0.0,
    dry_run: bool = False,
) -> int:
    fps = max(1.0, fps)
    frame_delay = 1.0 / fps
    controller = AK820Controller(hidraw, transport=transport)
    game = SnakeGame()
    key_events = None
    if not dry_run:
        devices = find_keyboards(event)
        key_events = read_key_events_multi_timeout(devices, timeout_ms=0)
        print(f"game=snake devices={','.join(device.path.name for device in devices)} fps={fps:g}; arrows move, Esc stops", flush=True)
    else:
        print(f"game=snake fps={fps:g} dry-run", flush=True)
    started = time.monotonic()
    tick = 0
    stream_started = False
    try:
        with _TerminalGuard(enabled=not dry_run) as terminal:
            while duration <= 0 or time.monotonic() - started < duration:
                frame_started = time.monotonic()
                terminal.drain()
                if key_events is not None:
                    try:
                        if _drain_snake_events(key_events, game):
                            print("snake stopped", flush=True)
                            return 0
                    except OSError as exc:
                        print(f"snake input stopped: {exc}", flush=True)
                        key_events = None

                game.step()
                table = game.frame(tick)
                if dry_run:
                    print(f"tick={tick} score={game.score} head={game.snake[0]} food={game.food} bytes={len(table)}", flush=True)
                    if tick >= 4 and duration <= 0:
                        return 0
                elif not stream_started:
                    result = controller.set_audio_stream(table)
                    stream_started = True
                    print(f"score={game.score} via {result.device}", flush=True)
                else:
                    result = controller.update_audio_stream(table)
                    if tick % max(1, round(fps * 2)) == 0:
                        print(f"score={game.score} via {result.device}", flush=True)

                tick += 1
                elapsed = time.monotonic() - frame_started
                if elapsed < frame_delay:
                    time.sleep(frame_delay - elapsed)
    except KeyboardInterrupt:
        print("snake stopped", flush=True)
    return 0


class _TerminalGuard:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled and sys.stdin.isatty()
        self.fd = sys.stdin.fileno() if self.enabled else -1
        self.saved: list[int | list[bytes]] | None = None

    def __enter__(self) -> _TerminalGuard:
        if not self.enabled:
            return self
        self.saved = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd)
        attrs = termios.tcgetattr(self.fd)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(self.fd, termios.TCSADRAIN, attrs)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self.enabled or self.saved is None:
            return
        termios.tcflush(self.fd, termios.TCIFLUSH)
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def drain(self) -> None:
        if not self.enabled:
            return
        while select.select([self.fd], [], [], 0)[0]:
            os.read(self.fd, 4096)


def direction_from_key_name(name: str) -> str | None:
    return DIRECTION_KEYS.get(name)


def _drain_snake_events(key_events, game: SnakeGame) -> bool:
    for _ in range(128):
        event = next(key_events)
        if event is None:
            return False
        if event.value != 1:
            continue
        if event.name == "esc":
            return True
        if event.name == "space" and game.crash_frames > 0:
            game.reset()
            continue
        direction = direction_from_key_name(event.name)
        if direction:
            game.turn(direction)
    return False


def _draw_direction_hints(frame: bytearray, active: str) -> None:
    colors = {
        "left": Rgb(0, 40, 80),
        "right": Rgb(0, 40, 80),
        "up": Rgb(0, 40, 80),
        "down": Rgb(0, 40, 80),
    }
    colors[active] = Rgb(0, 120, 255)
    for key_name, direction in DIRECTION_KEYS.items():
        cell = snake_board().by_name(key_name)
        if cell is not None:
            _set_index(frame, cell.index, colors[direction])


def _draw_score(frame: bytearray, score: int) -> None:
    for index in range(min(score, 12)):
        cell = snake_board().by_name(f"f{index + 1}")
        if cell is not None:
            _set_index(frame, cell.index, Rgb(255, 160, 0))


def _set_index(frame: bytearray, index: int, color: Rgb) -> None:
    offset = index * 3
    if offset + 3 <= len(frame):
        frame[offset : offset + 3] = bytes((color.red, color.green, color.blue))


def _scale(color: Rgb, amount: float) -> Rgb:
    amount = max(0.0, min(1.0, amount))
    return Rgb(round(color.red * amount), round(color.green * amount), round(color.blue * amount))
