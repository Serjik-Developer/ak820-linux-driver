from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .audio import _demote_if_sudo, _user_env


class LyricsError(RuntimeError):
    pass


@dataclass(frozen=True)
class TrackInfo:
    title: str
    artist: str
    album: str
    duration: int
    position: float
    playing: bool

    @property
    def signature(self) -> tuple[str, str, str, int]:
        return (self.title, self.artist, self.album, self.duration)


@dataclass(frozen=True)
class LyricLine:
    time: float
    text: str


def _run_playerctl(args: list[str]) -> str:
    player = _spotify_player() or "spotify"
    command = ["playerctl", "-p", player, *args]
    try:
        completed = subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_user_env(),
            preexec_fn=_demote_if_sudo,
            timeout=1.0,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise LyricsError("playerctl не смог получить данные Spotify") from exc
    return completed.stdout.strip()


def _spotify_player() -> str | None:
    try:
        completed = subprocess.run(
            ["playerctl", "-l"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_user_env(),
            preexec_fn=_demote_if_sudo,
            timeout=1.0,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    players = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    for player in players:
        if "spotify" in player.lower():
            return player
    return players[0] if players else None


def spotify_track() -> TrackInfo:
    payload = _run_playerctl(
        [
            "metadata",
            "--format",
            "{{xesam:title}}\n{{xesam:artist}}\n{{xesam:album}}\n{{mpris:length}}\n{{status}}",
        ]
    ).splitlines()
    if len(payload) < 5:
        raise LyricsError("Spotify не вернул полные metadata")

    title = payload[0].strip()
    artist = payload[1].strip()
    album = payload[2].strip()
    try:
        duration = round(int(payload[3].strip() or "0") / 1_000_000)
    except ValueError:
        duration = 0
    status = payload[4].strip().lower()

    try:
        position = float(_run_playerctl(["position"]))
    except (LyricsError, ValueError):
        position = 0.0

    if not title or not artist:
        raise LyricsError("Spotify не вернул title/artist")
    return TrackInfo(title=title, artist=artist, album=album, duration=duration, position=position, playing=status == "playing")


def fetch_synced_lyrics(track: TrackInfo) -> list[LyricLine]:
    params = {
        "track_name": track.title,
        "artist_name": track.artist,
    }
    if track.album:
        params["album_name"] = track.album
    if track.duration:
        params["duration"] = str(track.duration)

    url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "ak820-linux-driver/0.1 (https://github.com/local/ak820-linux-driver)"},
    )
    try:
        with urllib.request.urlopen(request, timeout=4.0) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise LyricsError("не удалось получить synced lyrics из LRCLIB") from exc

    synced = data.get("syncedLyrics")
    if not synced:
        raise LyricsError("для трека нет synced lyrics")
    lines = parse_lrc(synced)
    if not lines:
        raise LyricsError("synced lyrics пустые или не распознаны")
    return lines


_LRC_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)")


def parse_lrc(text: str) -> list[LyricLine]:
    lines: list[LyricLine] = []
    for raw_line in text.splitlines():
        match = _LRC_RE.match(raw_line.strip())
        if not match:
            continue
        minutes = int(match.group(1))
        seconds = float(match.group(2))
        lyric_text = match.group(3).strip()
        lines.append(LyricLine(minutes * 60 + seconds, lyric_text))
    return sorted(lines, key=lambda line: line.time)


def active_word(lines: list[LyricLine], position: float) -> str | None:
    if not lines:
        return None

    active_index = -1
    for index, line in enumerate(lines):
        if line.time <= position:
            active_index = index
        else:
            break
    if active_index < 0:
        return None

    line = lines[active_index]
    words = re.findall(r"[A-Za-z0-9]+", line.text.lower())
    if not words:
        return None

    next_time = lines[active_index + 1].time if active_index + 1 < len(lines) else line.time + max(1.0, len(words) * 0.45)
    duration = max(0.35, next_time - line.time)
    progress = max(0.0, min(0.999, (position - line.time) / duration))
    return words[min(len(words) - 1, int(progress * len(words)))]


class SpotifyLyricsTracker:
    def __init__(self, metadata_interval: float = 1.0, position_interval: float = 0.20) -> None:
        self.metadata_interval = metadata_interval
        self.position_interval = position_interval
        self.track: TrackInfo | None = None
        self.lines: list[LyricLine] = []
        self.error: str | None = None
        self._last_metadata_check = 0.0
        self._last_position_check = 0.0
        self._base_position = 0.0
        self._base_monotonic = time.monotonic()

    def update(self) -> tuple[str | None, str | None]:
        now = time.monotonic()
        if self.track is None or now - self._last_metadata_check >= self.metadata_interval:
            self._last_metadata_check = now
            try:
                track = spotify_track()
            except LyricsError as exc:
                self.error = str(exc)
                return None, self.error
            if self.track is None or track.signature != self.track.signature:
                self.track = track
                self._set_position(track.position)
                try:
                    self.lines = fetch_synced_lyrics(track)
                    self.error = None
                except LyricsError as exc:
                    self.lines = []
                    self.error = str(exc)
            elif now - self._last_position_check >= self.position_interval:
                self._last_position_check = now
                self.track = track
                self._set_position(track.position)

        if self.track is None or not self.track.playing:
            return None, self.error
        return active_word(self.lines, self.position()), self.error

    def position(self) -> float:
        return self._base_position + (time.monotonic() - self._base_monotonic)

    def _set_position(self, position: float) -> None:
        self._base_position = position
        self._base_monotonic = time.monotonic()
